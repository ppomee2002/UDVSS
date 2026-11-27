#!/usr/bin/env python3
"""One engine's whole sweep, phase-locked against the peer engine.

    load+index -> BARRIER -> query -> BARRIER -> drop -> BARRIER -> next dataset

The barrier exists because feeding and HNSW building saturate memory bandwidth
and the NVMe.  A query phase measured while the other engine is still indexing
is not a measurement of that engine, so neither side starts querying until both
have a settled index, and neither starts the next dataset until both have
dropped.

Per dataset, while it is resident:
  phase 1  C search (repeat 1, SEARCH_WAVES) over the coarse ladder, then the
           ladder neighbours of the winner
  choose   arg-max QPS, as the Milvus arm does
  phase 2  finals at the chosen C, fresh repeats f1..f3, FINAL_WAVES
  phase 3  ef curve at one fixed C (the larger, if the two tuned ef disagree)

Cases holding an OK row are skipped, so an interrupted sweep resumes by being
started again.  Run with --solo to ignore the barrier entirely (the solo control
runs, and any single-engine rerun).
"""
import argparse, importlib, json, os, subprocess, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common as C
from run_one import COLS, row_path
I = {c: i for i, c in enumerate(COLS)}
S = os.path.dirname(os.path.abspath(__file__))
PY = sys.executable

def have_ok(E, ds, ef, c, rep, waves):
    p = row_path(E, ds, ef, c, rep, waves)
    if not os.path.exists(p):
        return False
    f = open(p).read().rstrip("\n").split("\t")
    return len(f) >= len(COLS) - 1 and f[I["status"]] == "OK"

def qps_of(E, ds, ef, c, rep, waves):
    f = open(row_path(E, ds, ef, c, rep, waves)).read().rstrip("\n").split("\t")
    return float(f[I["qps_vectors"]])

def run_case(engine, E, ds, ef, c, rep, waves, co_run, force=False):
    if not force and have_ok(E, ds, ef, c, rep, waves):
        print(f"  skip (already OK): {ds} ef{ef} c{c} w{waves} r{rep}", flush=True)
        return True
    r = subprocess.run([PY, f"{S}/run_one.py", "--engine", engine, "--dataset", ds,
                        "--ef", str(ef), "--concurrency", str(c), "--repeat", str(rep),
                        "--waves", str(waves), "--co-run", str(int(co_run))])
    return r.returncode == 0

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine", required=True, choices=["qdrant", "vespa"])
    ap.add_argument("--datasets", default=" ".join(C.DATASETS))
    ap.add_argument("--ef-tuning", default=" ".join(str(x) for x in C.EF_TUNING))
    ap.add_argument("--ef-curve", default=" ".join(str(x) for x in C.EF_CURVE))
    ap.add_argument("--repeat", type=int, default=C.REPEATS)
    ap.add_argument("--near-pct", type=float, default=2.0)
    ap.add_argument("--search-waves", type=int, default=C.SEARCH_WAVES)
    ap.add_argument("--curve-waves", type=int, default=C.SEARCH_WAVES)
    ap.add_argument("--solo", action="store_true", help="no barrier, no peer expected")
    ap.add_argument("--barrier-timeout", type=int, default=14400)
    ap.add_argument("--keep-loaded", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    E = importlib.import_module(f"engine_{a.engine}")
    DS = a.datasets.split()
    EFT = [int(x) for x in a.ef_tuning.split()]
    EFC = [int(x) for x in a.ef_curve.split()]
    CL, COARSE = E.C_LADDER, E.COARSE_C
    co = 0 if a.solo else 1

    print(f"engine   : {a.engine}  (unit={E.UNIT_VECTORS} vectors/request, "
          f"{E.BATCH_MODE})")
    print(f"datasets : {DS}")
    print(f"ef tuning: {EFT}   ef curve: {EFC}")
    print(f"C ladder : {CL}   coarse: {COARSE}   repeats: {a.repeat}")
    print(f"fixed    : nq={C.NQ} topk={C.TOPK} HNSW M={C.HNSW_M} "
          f"efC={C.HNSW_EFC} shards={C.SHARDS} replica={C.REPLICAS}")
    print(f"mode     : {'SOLO (no barrier)' if a.solo else 'CO-RUN (phase-locked)'}")
    if a.dry_run:
        return 0

    def _one_dataset(ds):
        print(f"\n{'='*70}\n### {a.engine} / {ds}\n{'='*70}", flush=True)
        t0 = time.time()
        info = E.load(ds)
        os.makedirs(f"{E.ROOT}/results", exist_ok=True)
        json.dump(dict(engine=a.engine, dataset=ds, **info),
                  open(f"{E.ROOT}/results/{ds}_build.json", "w"), indent=2)
        print(f"--- {ds}: indexed and settled in {time.time()-t0:.1f}s ---", flush=True)

        if not C.wait(ds, "indexed", a.engine, a.barrier_timeout, solo=a.solo):
            print("FATAL: peer never reached a settled index", file=sys.stderr)
            return 1

        print(f"\n--- {ds}: phase 1, C search over {COARSE} at {a.search_waves} waves ---",
              flush=True)
        for ef in EFT:
            for c in COARSE:
                run_case(a.engine, E, ds, ef, c, 1, a.search_waves, co)
        for ef in EFT:
            got = [(c, qps_of(E, ds, ef, c, 1, a.search_waves))
                   for c in COARSE if have_ok(E, ds, ef, c, 1, a.search_waves)]
            if not got:
                continue
            best = max(got, key=lambda t: t[1])[0]
            i = CL.index(best)
            nbrs = [CL[j] for j in (i - 1, i + 1) if 0 <= j < len(CL) and CL[j] not in COARSE]
            if nbrs:
                print(f"  ef={ef}: coarse winner C={best}; refining with {nbrs}", flush=True)
            for c in nbrs:
                run_case(a.engine, E, ds, ef, c, 1, a.search_waves, co)

        print(f"\n--- {ds}: choosing C (arg-max QPS) ---", flush=True)
        chosen = {}
        for ef in EFT:
            pairs = sorted((c, qps_of(E, ds, ef, c, 1, a.search_waves))
                           for c in CL if have_ok(E, ds, ef, c, 1, a.search_waves))
            if not pairs:
                print(f"  ef={ef}: no OK rows")
                continue
            bc, bq = max(pairs, key=lambda t: t[1])
            note = ""
            if bc == max(c for c, _ in pairs) and len(pairs) > 1:
                prev = [q for c, q in pairs if c < bc][-1]
                if (bq - prev) / prev * 100 > a.near_pct:
                    note = "  NOT-PLATEAUED"
            print("  ef=%-5d %s -> C=%d%s" % (
                ef, "  ".join(f"C{c}:{q:.0f}" for c, q in pairs), bc, note))
            chosen[ef] = bc
        if not chosen:
            print(f"FATAL: no C chosen for {ds}", file=sys.stderr)
            return 1

        print(f"\n--- {ds}: phase 2, finals f1..f{a.repeat} ---", flush=True)
        for ef in EFT:
            for k in range(1, a.repeat + 1):
                run_case(a.engine, E, ds, ef, chosen[ef], f"f{k}", C.FINAL_WAVES, co)

        curve_c = max(chosen.values())
        src = [str(ef) for ef, c in chosen.items() if c == curve_c]
        print(f"\n--- {ds}: phase 3, ef curve at C={curve_c} (from ef {'/'.join(src)}"
              f"{'; the tuned ef points disagreed' if len(set(chosen.values())) > 1 else ''})"
              " ---", flush=True)
        with open(f"{E.ROOT}/results/{ds}_chosen_c.tsv", "w") as fh:
            fh.write("ef\tchosen_c\n")
            for ef in sorted(chosen):
                fh.write(f"{ef}\t{chosen[ef]}\n")
            fh.write(f"curve\t{curve_c}\n")
        for ef in EFC:
            run_case(a.engine, E, ds, ef, curve_c, 1, a.curve_waves, co)

        if not C.wait(ds, "queried", a.engine, a.barrier_timeout, solo=a.solo):
            print("WARN: peer did not finish querying in time", file=sys.stderr)

        if a.keep_loaded:
            print(f"\n--- {ds}: leaving loaded (--keep-loaded) ---")
        else:
            print(f"\n--- {ds}: dropping ---", flush=True)
            if not E.drop(ds):
                print(f"FATAL: {ds} not dropped cleanly", file=sys.stderr)
                return 1
        if not C.wait(ds, "dropped", a.engine, a.barrier_timeout, solo=a.solo):
            print("WARN: peer did not drop in time", file=sys.stderr)
        return 0

    # One dataset must not take the other six down with it. deep1m aborted the
    # whole 7-dataset run after nytimes had already completed, and
    # the remaining five were never attempted. Every case is resume-safe (a case
    # with an OK row is skipped), so a failure is recorded and the sweep carries on.
    failed = []
    for ds in DS:
        try:
            rc = _one_dataset(ds)
        except Exception:
            traceback.print_exc()
            rc = 1
        if rc:
            print(f'!! {ds} FAILED -- continuing with the remaining datasets',
                  file=sys.stderr, flush=True)
            failed.append(ds)
            # Leave the index empty, or the next dataset's feed collides with
            # these leftovers under a different dim.
            w = getattr(E, 'wipe', None)
            if w:
                try:
                    w()
                except Exception:
                    print(f'!! could not wipe after {ds}; next dataset may collide',
                          file=sys.stderr, flush=True)

    if failed:
        print(f'\n=== {a.engine} sweep finished, FAILED datasets: {" ".join(failed)} ===')
        return 1

    print(f"\n=== {a.engine} sweep done ===")
    return 0

if __name__ == "__main__":
    sys.exit(main())
