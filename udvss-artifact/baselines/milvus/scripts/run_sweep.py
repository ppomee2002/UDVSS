#!/usr/bin/env python3
"""The whole Milvus side, one dataset at a time.

Per dataset:  load -> tune C -> pick C -> finals -> ef curve -> drop -> verify space

The Ceph study runs its three phases across all seven workloads each time,
because re-activating an OSD is seconds.  Here a dataset costs an insert and an
HNSW build, and only one may be resident at a time, so all of that dataset's
phases run while it is up.  The protocol itself is unchanged: tuning rows are
repeat 1 and are never reused, C is the arg-max of QPS, and the finals are fresh
repeats tagged f1..f3.

Cases that already hold an OK row are skipped, so an interrupted sweep resumes
by being started again.
"""
import argparse, os, subprocess, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bench_env as E
from run_one import COLS
I = {c: i for i, c in enumerate(COLS)}
PY_BIN = f"{E.ROOT}/.venv/bin/python"
S = os.path.dirname(os.path.abspath(__file__))

def row_path(ds, ef, c, rep, waves=4):
    w = "" if waves == 4 else f"_w{waves}"
    return f"{E.RESULTS}/{ds}/ef{ef}_nq{E.NQ}_c{c}{w}_r{rep}.row"

def have_ok(ds, ef, c, rep, waves=4):
    p = row_path(ds, ef, c, rep, waves)
    if not os.path.exists(p): return False
    f = open(p).read().rstrip("\n").split("\t")
    return len(f) in (len(COLS), len(COLS) - 1) and f[I["status"]] == "OK"

def run_case(ds, ef, c, rep, waves=4, force=False):
    if not force and have_ok(ds, ef, c, rep, waves):
        print(f"  skip (already OK): {ds} ef{ef} c{c} w{waves} r{rep}"); return True
    r = subprocess.run([PY_BIN, f"{S}/run_one.py", "--dataset", ds, "--ef", str(ef),
                        "--concurrency", str(c), "--repeat", str(rep), "--waves", str(waves)])
    return r.returncode == 0

def qps_of(ds, ef, c, rep, waves=4):
    f = open(row_path(ds, ef, c, rep, waves)).read().rstrip("\n").split("\t")
    return float(f[I["qps_vectors"]])

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--datasets", default=" ".join(E.DATASETS))
    ap.add_argument("--ef-tuning", default=" ".join(str(x) for x in E.EF_TUNING))
    ap.add_argument("--ef-curve", default=" ".join(str(x) for x in E.EF_CURVE))
    ap.add_argument("--c-list", default=" ".join(str(x) for x in E.C_LADDER))
    ap.add_argument("--repeat", type=int, default=3)
    ap.add_argument("--near-pct", type=float, default=2.0)
    ap.add_argument("--coarse-c", default="", help="if set, search C over these first "
                    "and then only the ladder neighbours of the winner")
    ap.add_argument("--search-waves", type=int, default=4, help="waves for the C search")
    ap.add_argument("--curve-waves", type=int, default=4, help="waves for the ef curve")
    ap.add_argument("--keep-loaded", action="store_true", help="do not drop at the end")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    DS = a.datasets.split(); EFT = [int(x) for x in a.ef_tuning.split()]
    EFC = [int(x) for x in a.ef_curve.split()]; CL = [int(x) for x in a.c_list.split()]

    n_tune = len(DS) * len(EFT) * len(CL)
    n_final = len(DS) * len(EFT) * a.repeat
    n_curve = len(DS) * len([e for e in EFC if e not in EFT])
    print(f"datasets : {DS}")
    print(f"ef tuning: {EFT}   ef curve: {EFC}   C ladder: {CL}   repeats: {a.repeat}")
    print(f"cases    : tune {n_tune} + finals {n_final} + curve {n_curve} = "
          f"{n_tune + n_final + n_curve}")
    print(f"fixed    : nq={E.NQ} topk={E.TOPK} {E.INDEX_TYPE} {E.INDEX_PARAMS} "
          f"shards={E.NUM_SHARDS} replica={E.REPLICA_NUMBER}")
    if a.dry_run: return 0

    for ds in DS:
        print(f"\n{'='*70}\n### {ds}\n{'='*70}", flush=True)
        if subprocess.run([PY_BIN, f"{S}/load_dataset.py", "--dataset", ds]).returncode != 0:
            print(f"FATAL: {ds} did not load", file=sys.stderr); return 1

        COARSE = [int(x) for x in a.coarse_c.split()] if a.coarse_c else CL
        SW = a.search_waves
        print(f"\n--- {ds}: phase 1, searching C over {COARSE} at {SW} waves ---", flush=True)
        for ef in EFT:
            for c in COARSE:
                run_case(ds, ef, c, 1, waves=SW)
        if a.coarse_c:
            # Only the ladder neighbours of the winner are worth paying for: QPS is
            # flat in C once the eight cores saturate, so the peak is broad and one
            # point either side of it settles the arg-max.
            for ef in EFT:
                got = [(c, qps_of(ds, ef, c, 1, SW)) for c in COARSE if have_ok(ds, ef, c, 1, SW)]
                if not got: continue
                best = max(got, key=lambda t: t[1])[0]
                i = CL.index(best)
                nbrs = [CL[j] for j in (i - 1, i + 1) if 0 <= j < len(CL) and CL[j] not in COARSE]
                if nbrs:
                    print(f"  ef={ef}: best of the coarse points is C={best}; "
                          f"refining with {nbrs}", flush=True)
                for c in nbrs:
                    run_case(ds, ef, c, 1, waves=SW)

        print(f"\n--- {ds}: choosing C (arg-max QPS) ---", flush=True)
        chosen = {}
        for ef in EFT:
            pairs = sorted((c, qps_of(ds, ef, c, 1, SW)) for c in CL if have_ok(ds, ef, c, 1, SW))
            if not pairs:
                print(f"  ef={ef}: no OK rows"); continue
            best_c, best_q = max(pairs, key=lambda t: t[1])
            note = ""
            if best_c == max(c for c, _ in pairs) and len(pairs) > 1:
                prev = [q for c, q in pairs if c < best_c][-1]
                if (best_q - prev) / prev * 100 > a.near_pct: note = "  NOT-PLATEAUED"
            print("  ef=%-5d %s -> C=%d%s" % (ef, "  ".join(f"C{c}:{q:.0f}" for c, q in pairs),
                                              best_c, note))
            chosen[ef] = best_c
        if not chosen:
            print(f"FATAL: no C chosen for {ds}", file=sys.stderr); return 1

        print(f"\n--- {ds}: phase 2, finals (fresh repeats f1..f{a.repeat}) ---", flush=True)
        for ef in EFT:
            for k in range(1, a.repeat + 1):
                run_case(ds, ef, chosen[ef], f"f{k}")

        # The curve needs one C.  Two tuned ef points can disagree; take the larger
        # and record which, exactly as the Ceph M curve ran at one fixed C.
        curve_c = max(chosen.values())
        src = [str(ef) for ef, c in chosen.items() if c == curve_c]
        print(f"\n--- {ds}: phase 3, ef curve at C={curve_c} (from ef {'/'.join(src)}"
              f"{'; the tuned ef points disagreed' if len(set(chosen.values())) > 1 else ''}) ---",
              flush=True)
        with open(f"{E.RESULTS}/{ds}_chosen_c.tsv", "w") as fh:
            fh.write("ef\tchosen_c\n")
            for ef in sorted(chosen): fh.write(f"{ef}\t{chosen[ef]}\n")
            fh.write(f"curve\t{curve_c}\n")
        # The top of an IVF curve degenerates to a full scan: at nprobe == nlist
        # every posting list is read, so one case at C=80 waves=4 pushes 327,680
        # vectors through a ~150 qps engine. Measured on sift1m (128d): nprobe=512
        # took 1409s, and cohere1m (768d) / gist1m (960d) are 6-7x wider, which
        # put the two of them at an estimated 18-24h for the top three points.
        #
        # recall_at_10 is DETERMINISTIC in nprobe -- the five repeated nprobe=16
        # rows on nytimes all read 0.727510 to six places -- so cutting waves
        # changes only the window the QPS is averaged over, not the recall the
        # point reports. 80*1024 vectors is still a long measurement, and these
        # points sit at 150-230 qps, far from any operating point one would pick.
        #
        # Applied only to the named datasets and only above the threshold; the
        # waves used are recorded per row (column `waves`, and `_w<n>` in the
        # filename), so a mixed curve is visible rather than silent.
        cheap_ds = set(os.environ.get("MVB_CHEAP_WAVES_DATASETS", "").split())
        cheap_above = int(os.environ.get("MVB_CHEAP_WAVES_ABOVE", 0) or 0)
        cheap_waves = int(os.environ.get("MVB_CHEAP_WAVES", 1) or 1)
        for ef in EFC:
            w = a.curve_waves
            if ds in cheap_ds and cheap_above and ef > cheap_above:
                w = cheap_waves
                print(f"  ef={ef}: waves {a.curve_waves} -> {w} "
                      f"(knob > {cheap_above} on {ds}; recall is unaffected)", flush=True)
            if ef in EFT and chosen.get(ef) == curve_c and w == 4:
                print(f"  ef={ef} already covered by the finals at C={curve_c}"); continue
            run_case(ds, ef, curve_c, 1, waves=w)

        if a.keep_loaded:
            print(f"\n--- {ds}: leaving loaded (--keep-loaded) ---")
        else:
            print(f"\n--- {ds}: dropping and verifying space ---", flush=True)
            if subprocess.run([PY_BIN, f"{S}/load_dataset.py", "--dataset", ds,
                               "--drop"]).returncode != 0:
                print(f"FATAL: {ds} space not returned -- stopping before the next dataset",
                      file=sys.stderr)
                return 1
    print("\n=== sweep done ===")
    return 0

if __name__ == "__main__":
    sys.exit(main())
