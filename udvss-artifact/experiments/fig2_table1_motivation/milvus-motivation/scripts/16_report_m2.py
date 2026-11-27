#!/usr/bin/env python3
"""Milvus per-query latency tables and figures.

Reads results/runs_m2.csv and results/trace/*_summary.json, writes results/report_m2/.
"""
from __future__ import annotations

import csv
import glob
import json
import os
import re
import sys

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

ROOT = os.environ.get("MM_ROOT") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RES = os.environ.get("MM_RESULTS") or os.path.join(ROOT, "results")
RUNS = os.path.join(RES, "runs_m2.csv")
TRACE = os.path.join(RES, "trace")
OUT = os.path.join(RES, "report_m2")

INK = "#191919"
BLUE = "#2a78d6"
ORANGE = "#eb6834"
STAGE_COLORS = ["#cde2fb", "#9ec5f4", "#6da7ec", "#3987e5", "#256abf", "#104281"]


REPEAT = re.compile(r"^(.*)_r(\d+)$")
CV_LIMIT = 5.0
R2_MIN = 0.95        # below this the nprobe fit does not support a conclusion
SLOPE_TOL = 0.25     # |b_E2E - b_segcore| / b_segcore above this breaks the model


def qual(r):
    """Quality suffix for a point (single run or high CV)."""
    if not r:
        return ""
    if r.get("_single"):
        return "  **[n=1]**"
    if r.get("_unstable"):
        return f"  **[UNSTABLE: CV {r.get('_cv_pct','?')}% > {CV_LIMIT:g}%]**"
    return ""


def load_rows():
    """Collapse <label>_r1.._rN into one row per label.

    We keep the row whose mean_us
    is the MEDIAN of the repeats, and attach n and the coefficient of variation
    so an unstable point can be excluded instead of quietly believed.
    """
    if not os.path.exists(RUNS):
        sys.exit(f"no {RUNS}; run 15_motivation2.sh first")
    with open(RUNS, newline="") as fh:
        rows = list(csv.DictReader(fh))

    groups = {}
    for r in rows:
        lab = r.get("label", "")
        if lab.startswith("PREWARM_"):
            continue
        m = REPEAT.match(lab)
        groups.setdefault(m.group(1) if m else lab, []).append(r)

    byl = {}
    for lab, g in groups.items():
        g = [r for r in g if f(r, "mean_us") == f(r, "mean_us")]
        if not g:
            continue
        g.sort(key=lambda r: f(r, "mean_us"))
        # lower of the two central runs when n is even, so the row stays one run
        chosen = dict(g[(len(g) - 1) // 2])
        means = [f(r, "mean_us") for r in g]
        n = len(means)
        mu = sum(means) / n
        # sample sd (n-1)
        sd = (sum((x - mu) ** 2 for x in means) / (n - 1)) ** 0.5 if n >= 2 else float("nan")
        cv = 100 * sd / mu if (n >= 2 and mu) else float("nan")
        chosen["_n"] = str(n)
        chosen["_cv_pct"] = "" if cv != cv else f"{cv:.1f}"
        chosen["_unstable"] = "1" if (cv == cv and cv > CV_LIMIT) else ""
        # n=1 has no CV
        chosen["_single"] = "1" if n < 2 else ""
        chosen["_sd"] = "" if sd != sd else f"{sd:.1f}"      # us
        byl[lab] = chosen
    return byl


def f(r, k, d=float("nan")):
    try:
        return float(r[k])
    except (KeyError, TypeError, ValueError):
        return d


def ms(r):
    return f(r, "mean_us") / 1000.0


def traces():
    out = {}
    # 12_trace_breakdown.py writes "<label>_summary.json"; the TRACE_ prefix on
    # the older files is part of THEIR label, not something the writer adds.
    for p in sorted(glob.glob(os.path.join(TRACE, "M2T_*_summary.json"))
                    + glob.glob(os.path.join(TRACE, "TRACE_M2T_*_summary.json"))
                    + glob.glob(os.path.join(TRACE, "M2LAT_*_summary.json"))):
        d = json.load(open(p))
        out[d["label"]] = d
    return out


def stage_pct(d):
    """Stage shares, as fractions of the ACCOUNTED critical path.

    Dividing by root_mean_us is wrong: the per-trace critical path is averaged
    over the traces that had one, root_mean over all of them, and the overlap
    clustering clamps each node's own time at zero. The two totals differ by
    2.5-9.6% in this data, so every row read 102-110%. Normalising to the
    accounted total makes the shares sum to exactly 100%; how well that total
    covers the root is reported separately by `coverage()`.
    """
    tot = d.get("critical_path_total_us") or d["root_mean_us"]
    return {k: v / tot for k, v in d["critical_path_grouped"].items()}, tot


def coverage(d):
    """accounted critical path / mean root duration."""
    root = d.get("root_mean_us") or 0
    tot = d.get("critical_path_total_us") or 0
    return (tot / root) if root else float("nan")


def trace_ok(d):
    """A trace sample whose mean is far from its median is not one population:
    its stage percentages are an average over two different things."""
    if not d:
        return False, "no trace"
    mean, p50 = d.get("root_mean_us", 0), d.get("root_p50_us", 0)
    if d.get("bimodal") or (p50 and abs(mean - p50) / p50 > 0.25):
        return False, (f"bimodal (mean {mean:.0f}us vs p50 {p50:.0f}us) "
                       "mixed sample")
    n = d.get("traces", 0)
    if n and n < 20:
        return False, f"only {n} traces"
    return True, ""


def segcore_key(g):
    for k in g:
        if "segcore" in k.lower():
            return k
    return None


# ------------------------------------------------------------------ tables
def table1(byl, tr, md):
    """E2E vs the part that is actually vector search."""
    md.append("## T1. Per-query latency (baseline S=1, N=1, M=1, topK=10, NQ=1, C=1)\n")
    r = byl.get("M2_BASE_S1_Q1_M1")
    if not r:
        md.append("_M2_BASE_S1_Q1_M1 row missing._\n")
        return
    t = tr.get("M2T_M_S1_Q1_C1") or tr.get("M2T_S1_Q1")
    e2e = ms(r)
    md.append(f"n={r.get('_n','?')}, CV={r.get('_cv_pct','n/a')}%{qual(r)}\n")
    md.append(f"E2E median (trace off) {e2e:.3f} ms "
              f"(p50 {f(r,'p50_us')/1000:.3f} / p95 {f(r,'p95_us')/1000:.3f} / "
              f"p99 {f(r,'p99_us')/1000:.3f}), recall@10 {r.get('recall_at_k','')}\n")
    ok, why = trace_ok(t)
    if not ok:
        md.append(f"_traced twin unusable ({why}); rerun `15_motivation2.sh traces`._\n")
        return
    g, root = stage_pct(t)
    md.append(f"critical path total / root = {100*coverage(t):.1f}%\n")
    md.append("| stage | share of critical path | ms at the untraced E2E |")
    md.append("|---|---:|---:|")
    for k, frac in g.items():
        md.append(f"| {k} | {100*frac:.1f}% | {frac*e2e:.3f} |")
    sk = segcore_key(g)
    if sk:
        v = g[sk]
        md.append("")


def ladder(byl, tr, md, labels, xlabel, title, figname):
    md.append(f"## {title}\n")
    md.append("| " + xlabel + " | E2E median (ms) | n | CV | p95 | segcore (ms) | "
              "segcore share | E2E - segcore (ms) | traffic KB/q | recall |")
    md.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    pts, seg, struct = [], [], []
    for x, lab, tlab in labels:
        r = byl.get(lab)
        if not r:
            md.append(f"| {x} | _missing ({lab})_ | | | | | | | | |")
            continue
        e2e = ms(r)
        traf = f(r, "rx_kb_per_query_total") + f(r, "tx_kb_per_query_total")
        t = tr.get(tlab)
        sv = float("nan")
        if t and not trace_ok(t)[0]:
            t = None
        if t:
            g, _ = stage_pct(t)
            sk = segcore_key(g)
            if sk:
                sv = g[sk] * e2e
        pts.append((x, e2e))
        seg.append((x, sv))
        struct.append((x, e2e - sv))
        share = "" if sv != sv else f"{100*sv/e2e:.1f}%"
        svs = "" if sv != sv else f"{sv:.3f}"
        sts = "" if sv != sv else f"{e2e-sv:.3f}"
        flag = " ⚠" if r.get("_unstable") else ""
        md.append(f"| {x} | {e2e:.3f}{flag} | {r.get('_n','')} | {r.get('_cv_pct','')}% | "
                  f"{f(r,'p95_us')/1000:.3f} | {svs} | {share} | "
                  f"{sts} | {traf:.2f} | {r.get('recall_at_k','')} |")
    md.append("")

    if len(pts) >= 2:
        fig, ax = plt.subplots(figsize=(5.2, 3.6))
        xv = [p[0] for p in pts]
        ax.bar(range(len(xv)), [p[1] for p in pts], color="#dbe7f7", edgecolor=BLUE,
               linewidth=1.2, label="E2E")
        if any(s[1] == s[1] for s in seg):
            ax.bar(range(len(xv)), [s[1] if s[1] == s[1] else 0 for s in seg],
                   color=BLUE, label="segcore (actual vector search)")
        ax.set_xticks(range(len(xv)))
        ax.set_xticklabels([str(v) for v in xv])
        ax.set_xlabel(xlabel)
        ax.set_ylabel("ms per query")
        ax.set_title(title, color=INK, fontsize=10)
        ax.legend(frameon=False, fontsize=8)
        ax.spines[["top", "right"]].set_visible(False)
        fig.tight_layout()
        fig.savefig(os.path.join(OUT, figname), dpi=160)
        plt.close(fig)
        md.append(f"![{title}]({figname})\n")
    return pts, seg


def table_outfields(byl, md):
    md.append("## T3-A. index read vs vector read — `output_fields` A/B (S=1, N=1, M=1)\n")
    a, b = byl.get("M2_OF_none"), byl.get("M2_OF_vec")
    if not (a and b):
        md.append("_M2_OF_* rows missing; run `15_motivation2.sh outfields`._\n")
        return
    ea, eb = ms(a), ms(b)
    ta = f(a, "rx_kb_per_query_total") + f(a, "tx_kb_per_query_total")
    tb = f(b, "rx_kb_per_query_total") + f(b, "tx_kb_per_query_total")
    md.append("| run | output_fields | E2E (ms) | p95 (ms) | traffic KB/q | n | CV |")
    md.append("|---|---|---:|---:|---:|---:|---:|")
    md.append(f"| A0 | (none: id+distance) | {ea:.3f} | {f(a,'p95_us')/1000:.3f} | {ta:.2f} | "
              f"{a.get('_n','')} | {a.get('_cv_pct','')}% |")
    md.append(f"| A1 | `vector` | {eb:.3f} | {f(b,'p95_us')/1000:.3f} | {tb:.2f} | "
              f"{b.get('_n','')} | {b.get('_cv_pct','')}% |")
    md.append(f"| **Δ** | | **{eb-ea:+.3f}** | | **{tb-ta:+.2f}** | | |")
    md.append("")

    def se(r):
        sd = f(r, "_sd")
        n = int(r.get("_n") or 1)
        return (sd / (n ** 0.5) / 1000.0) if (sd == sd and n >= 2) else float("nan")
    sa, sb = se(a), se(b)
    if sa == sa and sb == sb:
        sed = (sa ** 2 + sb ** 2) ** 0.5
        ratio = abs(eb - ea) / sed if sed else float("inf")
        md.append(f"| | n | CV | SE (ms) |")
        md.append("|---|---:|---:|---:|")
        md.append(f"| A0 | {a.get('_n')} | {a.get('_cv_pct')}% | {sa:.3f} |")
        md.append(f"| A1 | {b.get('_n')} | {b.get('_cv_pct')}% | {sb:.3f} |")
        md.append(f"| **Δ** | | | **{sed:.3f}** |")
        md.append("")


def table_nprobe(byl, md):
    md.append("## T3-B. index read vs vector read — IVF_FLAT nprobe fit (S=1, N=1, M=1)\n")
    pat = re.compile(r"^M2_NPROBE_(\d+)$")
    pts = []
    for lab, r in byl.items():
        m = pat.match(lab)
        if m:
            pts.append((int(m.group(1)), r))
    pts.sort()
    if len(pts) < 3:
        md.append("_M2_NPROBE_* rows missing; run `15_motivation2.sh nprobe`._\n")
        return
    md.append("| nprobe | E2E mean (ms) | p95 | QueryNode segcore (ms) | traffic KB/q | recall@10 |")
    md.append("|---:|---:|---:|---:|---:|---:|")
    for np_, r in pts:
        sc = f(r, "worker_segcore_ms")
        traf = f(r, "rx_kb_per_query_total") + f(r, "tx_kb_per_query_total")
        md.append(f"| {np_} | {ms(r):.3f} | {f(r,'p95_us')/1000:.3f} | "
                  f"{'' if sc != sc else f'{sc:.4f}'} | {traf:.2f} | {r.get('recall_at_k','')} |")
    md.append("")

    def fit(ys):
        xs = [p[0] for p in pts]
        good = [(x, y) for x, y in zip(xs, ys) if y == y]
        if len(good) < 3:
            return None
        n = len(good)
        sx = sum(x for x, _ in good)
        sy = sum(y for _, y in good)
        sxx = sum(x * x for x, _ in good)
        sxy = sum(x * y for x, y in good)
        den = n * sxx - sx * sx
        if den == 0:
            return None
        b = (n * sxy - sx * sy) / den
        a = (sy - b * sx) / n
        ybar = sy / n
        ss_res = sum((y - (a + b * x)) ** 2 for x, y in good)
        ss_tot = sum((y - ybar) ** 2 for _, y in good)
        r2 = 1 - ss_res / ss_tot if ss_tot else float("nan")
        return a, b, r2

    fe = fit([ms(r) for _, r in pts])
    fs = fit([f(r, "worker_segcore_ms") for _, r in pts])
    md.append("Linear fit `y = a + b·nprobe`\n")
    md.append("| fit | a (intercept, ms) | b (slope, ms/nprobe) | R² |")
    md.append("|---|---:|---:|---:|")
    if fe:
        md.append(f"| E2E | {fe[0]:.3f} | {fe[1]:.4f} | {fe[2]:.4f}"
                  f"{' ⚠' if fe[2] < R2_MIN else ''} |")
    if fs:
        md.append(f"| segcore | {fs[0]:.4f} | {fs[1]:.4f} | {fs[2]:.4f}"
                  f"{' ⚠' if fs[2] < R2_MIN else ''} |")
    md.append("")

    if not (fe and fs):
        return

    fig, ax = plt.subplots(figsize=(5.4, 3.6))
    xs = [p[0] for p in pts]
    ax.plot(xs, [ms(r) for _, r in pts], "o-", color=BLUE, lw=2, ms=5, label="E2E")
    sc = [f(r, "worker_segcore_ms") for _, r in pts]
    if any(v == v for v in sc):
        ax.plot(xs, sc, "s--", color=ORANGE, lw=2, ms=5, label="segcore (index+vector read)")
    ax.set_xscale("log", base=2)
    ax.set_xticks(xs)
    ax.set_xticklabels([str(x) for x in xs])
    ax.set_xlabel("nprobe (IVF_FLAT, nlist=1024)")
    ax.set_ylabel("ms per query")
    ax.set_title("Latency vs nprobe", color=INK, fontsize=10)
    ax.legend(frameon=False, fontsize=8)
    ax.spines[["top", "right"]].set_visible(False)
    fig.tight_layout()
    fig.savefig(os.path.join(OUT, "fig_nprobe.png"), dpi=160)
    plt.close(fig)
    md.append("![nprobe](fig_nprobe.png)\n")


def stage_stack(tr, md):
    allowed = ("M2T_S1_Q1", "M2T_S1_Q2", "M2T_S1_Q4",
               "M2T_S16_Q1", "M2T_S16_Q2", "M2T_S16_Q4")
    bad = [(l, trace_ok(tr[l])[1]) for l in allowed if l in tr and not trace_ok(tr[l])[0]]
    labs = [l for l in allowed if l in tr and trace_ok(tr[l])[0]]
    if not labs:
        return
    md.append("## T2-C. Stage breakdown (traced, % of E2E)\n")
    for l, why in bad:
        md.append(f"- ⚠ **{l} excluded**: {why}")
    if bad:
        md.append("")
    # union over ALL traces, not just labs[0]: a stage that exists only at Q=4
    # (e.g. a delegator->QueryNode hop that Q=1 collapses) is kept.
    keys, seen = [], set()
    for l in labs:
        for k in tr[l]["critical_path_grouped"]:
            if k not in seen:
                seen.add(k); keys.append(k)
    md.append("| condition | " + " | ".join(keys) + " | sum | traces | cov |")
    md.append("|---" * (len(keys) + 4) + "|")
    for l in labs:
        g, _ = stage_pct(tr[l])
        tot = 100 * sum(g.get(k, 0) for k in keys)
        warn = "" if abs(tot - 100) <= 2 else "  ⚠"
        d = tr[l]
        n = d.get("traces", 0)
        cov = 100 * coverage(d)
        # small sample or poor coverage
        weak = "  ⚠" if (n < 100 or cov > 115) else ""
        md.append(f"| {l} | " + " | ".join(f"{100*g.get(k,0):.1f}%" for k in keys)
                  + f" | {tot:.1f}%{warn} | {n} | {cov:.0f}%{weak} |")
    md.append("")

    fig, ax = plt.subplots(figsize=(7.2, 3.8))
    bottom = [0.0] * len(labs)
    for i, k in enumerate(keys):
        vals = [100 * stage_pct(tr[l])[0].get(k, 0) for l in labs]
        ax.bar(range(len(labs)), vals, bottom=bottom,
               color=STAGE_COLORS[i % len(STAGE_COLORS)], label=k,
               edgecolor="white", linewidth=0.6)
        bottom = [b + v for b, v in zip(bottom, vals)]
    ax.set_xticks(range(len(labs)))
    ax.set_xticklabels([l.replace("M2T_", "") for l in labs], fontsize=8)
    ax.set_ylabel("% of E2E")
    ax.set_title("Critical path breakdown", color=INK, fontsize=10)
    ax.legend(frameon=False, fontsize=7, ncol=2, loc="upper center", bbox_to_anchor=(0.5, -0.14))
    ax.spines[["top", "right"]].set_visible(False)
    fig.tight_layout()
    fig.savefig(os.path.join(OUT, "fig_stages.png"), dpi=160)
    plt.close(fig)
    md.append("![stages](fig_stages.png)\n")


# ------------------------------------------------------ T4: layer A/B (L0/L1/L2)
LA_RE = re.compile(r"^M2LA_(L\d[a-z]?)_k(\d+)_r(\d+)$")
# (arm, placement, CPU the delegator / the worker runs on, what it does)
#
# The three nodes are different machines: 94 is a
# Threadripper 7960X (1 NUMA, 5364 MHz max), 109 an Intel Xeon Gold 6548N
# (2 NUMA, 4100 MHz), 110 an Intel Xeon Platinum 8470 (2 NUMA, ~3800 MHz). A
# NQ=1 HNSW search is single-thread and memory-latency bound, so an arm that
# moves the WORKER also changes the CPU running segcore.
LA_ARMS = [
    ("L0",  "deleg 110 / worker 109", "8470 / 6548N", "both hops cross-host (baseline)"),
    ("L1",  "deleg 110 / worker 110", "8470 / **8470**", "deleg→worker same host, different worker CPU"),
    ("L1b", "deleg 109 / worker 109", "6548N / **6548N**", "deleg→worker same host, same worker CPU"),
    ("L2",  "deleg 94 / worker 94", "7960X / **7960X**", "all hops same host, different worker CPU"),
]
# The only arm whose difference from L0 is attributable to the hop alone.
LA_CLEAN = "L1b"
LA_TRAFFIC_TOL = 3.0     # % spread across arms; above this the arms are not the same condition


def _median(v):
    v = sorted(v)
    n = len(v)
    if not n:
        return float("nan")
    return v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2


def load_layerab():
    """Pool M2LA_<arm>_k<round>_r<i> across rounds, per arm.

    load_rows() cannot do this: it collapses on the _rN suffix only, so it would
    hand back one entry per (arm, round) and the interleaving that the design
    exists for would be thrown away. Here every pass of an arm is pooled, and the
    per-round medians are kept so drift stays visible instead of being averaged
    into the arm effect.
    """
    if not os.path.exists(RUNS):
        return {}
    with open(RUNS, newline="") as fh:
        rows = list(csv.DictReader(fh))
    buckets = {}
    for r in rows:
        m = LA_RE.match(r.get("label", ""))
        if not m or f(r, "mean_us") != f(r, "mean_us"):
            continue
        buckets.setdefault(m.group(1), []).append((int(m.group(2)), r))

    out = {}
    for arm, lst in buckets.items():
        lst.sort(key=lambda t: f(t[1], "mean_us"))
        means = [f(r, "mean_us") for _, r in lst]
        n = len(means)
        mu = sum(means) / n
        sd = (sum((x - mu) ** 2 for x in means) / (n - 1)) ** 0.5 if n >= 2 else float("nan")
        by_round = {}
        for k, r in lst:
            by_round.setdefault(k, []).append(f(r, "mean_us"))
        out[arm] = {
            # the whole ROW of the lower-middle pass, so E2E, traffic, the reduce
            # columns and recall on one line always describe the same run
            "row": dict(lst[(n - 1) // 2][1]),
            "n": n,
            "rounds": {k: _median(v) for k, v in sorted(by_round.items())},
            "cv": (100 * sd / mu) if (n >= 2 and mu) else float("nan"),
        }
    return out


def la_conditions_ok(d):
    """S/N/M are measured (they must match the requested values)."""
    r = d["row"]
    got = (f(r, "actual_shards_touched"), f(r, "actual_N_per_shard_avg"),
           f(r, "actual_M_per_worker_per_shard"))
    # compare against what this very row was RUN with, not against a constant, so
    # the check still holds if the arms are ever re-pointed at another S/M point
    want = (f(r, "param_S_num_shards"), 1.0, f(r, "param_M_insert_chunks"))
    ok = all(abs(g - w) < 0.05 for g, w in zip(got, want))
    return ok, f"S={got[0]:.2f} N={got[1]:.2f} M={got[2]:.2f}"


def table_layerab(byl, tr, md):
    la = load_layerab()
    if not la:
        return
    md.append("## T4. additional layer / distributed reduction overhead — placement A/B\n")

    base = la.get("L0")
    md.append("| arm | placement | CPU (deleg / worker) | path | n | E2E (ms) | Δ vs L0 | CV | p95 (ms) | "
              "traffic KB/q | QN reduce | Streaming reduce | Proxy reduce | worker RPC | S/N/M | recall |")
    md.append("|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|")
    traffics = []
    for arm, place, cpu, path in LA_ARMS:
        d = la.get(arm)
        if not d:
            md.append(f"| **{arm}** | {place} | {cpu} | {path} | _missing_ | | | | | | | | | | | |")
            continue
        r = d["row"]
        e2e = ms(r)
        traf = f(r, "rx_kb_per_query_total") + f(r, "tx_kb_per_query_total")
        traffics.append(traf)
        dlt = "—" if (not base or arm == "L0") else f"{e2e - ms(base['row']):+.3f}"
        cv = d["cv"]
        flag = " ⚠" if (cv == cv and cv > CV_LIMIT) else ""
        ok, snm = la_conditions_ok(d)
        md.append(
            f"| **{arm}** | {place} | {cpu} | {path} | {d['n']} | {e2e:.3f}{flag} | {dlt} | "
            f"{'' if cv != cv else f'{cv:.1f}'}% | {f(r,'p95_us')/1000:.3f} | {traf:.2f} | "
            f"{f(r,'worker_reduce_segs_ms'):.4f} | {f(r,'deleg_reduce_shards_ms'):.4f} | "
            f"{f(r,'proxy_reduce_ms'):.4f} | {f(r,'worker_rpc_ms'):.3f} | "
            f"{snm}{'' if ok else ' ⚠'} | {r.get('recall_at_k','')} |")
    md.append("")

    # drift check -- the reason the arms are interleaved at all
    rounds = sorted({k for d in la.values() for k in d["rounds"]})
    if len(rounds) > 1:
        md.append("| arm | " + " | ".join(f"round {k}" for k in rounds) + " |")
        md.append("|---" * (len(rounds) + 1) + "|")
        for arm, _, _, _ in LA_ARMS:
            d = la.get(arm)
            if not d:
                continue
            md.append(f"| {arm} | " + " | ".join(
                f"{d['rounds'][k]:.0f}" if k in d["rounds"] else "—" for k in rounds) + " |")
        md.append("")

    # traffic is the control: same RPCs, same bytes. podnet.py reads each pod's own
    # netns, so co-locating pods does not hide the bytes -- they still cross a veth.
    if len(traffics) >= 2 and min(traffics) > 0:
        spread = 100 * (max(traffics) - min(traffics)) / min(traffics)
        if spread > LA_TRAFFIC_TOL:
            pass

    # L1b removes the delegator->worker hop with the worker CPU unchanged; L1 and L2
    # also change the worker CPU.
    tl = {a: tr.get(f"M2LAT_{a}") for a, _, _, _ in LA_ARMS}

    def seg_ms(arm):
        """segcore absolute ms for an arm: its traced share x its untraced E2E."""
        d = tl.get(arm)
        if not (d and trace_ok(d)[0] and la.get(arm)):
            return float("nan")
        g, _ = stage_pct(d)
        sk = segcore_key(g)
        return g[sk] * ms(la[arm]["row"]) if sk else float("nan")

    if base:
        e0 = ms(base["row"])
        clean = la.get(LA_CLEAN)
        if clean:
            ec = ms(clean["row"])
            sc = seg_ms(LA_CLEAN)
            if sc == sc:
                pass
        md.append("")

        # arms that move the worker
        conf = [a for a in ("L1", "L2") if la.get(a)]
        if conf:
            md.append("| arm | Δ E2E vs L0 | segcore(arm) | segcore(L0) | Δ segcore | Δ E2E - Δ segcore |")
            md.append("|---|---:|---:|---:|---:|---:|")
            s0 = seg_ms("L0")
            for a in conf:
                ea, sa = ms(la[a]["row"]), seg_ms(a)
                dcpu = (sa - s0) if (sa == sa and s0 == s0) else float("nan")
                rest = (ea - e0) - dcpu if dcpu == dcpu else float("nan")
                md.append(f"| {a} | {ea-e0:+.3f} ms | "
                          f"{'—' if sa != sa else f'{sa:.3f}'} | {'—' if s0 != s0 else f'{s0:.3f}'} | "
                          f"{'—' if dcpu != dcpu else f'{dcpu:+.3f} ms'} | "
                          f"{'—' if rest != rest else f'{rest:+.3f} ms'} |")
            md.append("")

    # traced stage shares
    labs = [a for a, _, _, _ in LA_ARMS if tl.get(a) and trace_ok(tl[a])[0]]
    bad = [(a, trace_ok(tl[a])[1]) for a, _, _, _ in LA_ARMS if tl.get(a) and not trace_ok(tl[a])[0]]
    if labs:
        md.append("### T4-b. Critical path stage shares (traced)\n")
        for a, why in bad:
            md.append(f"- ⚠ **{a} excluded**: {why}")
        keys, seen = [], set()
        for a in labs:
            for k in tl[a]["critical_path_grouped"]:
                if k not in seen:
                    seen.add(k); keys.append(k)
        md.append("| arm | " + " | ".join(keys) + " | sum | traces | cov |")
        md.append("|---" * (len(keys) + 4) + "|")
        for a in labs:
            g, _ = stage_pct(tl[a])
            tot = 100 * sum(g.get(k, 0) for k in keys)
            d = tl[a]
            n, cov = d.get("traces", 0), 100 * coverage(d)
            weak = "  ⚠" if (n < 100 or cov > 115) else ""
            md.append(f"| {a} | " + " | ".join(f"{100*g.get(k,0):.1f}%" for k in keys)
                      + f" | {tot:.1f}% | {n} | {cov:.0f}%{weak} |")
        md.append("")

    # figure: E2E bars + the stage stack next to them
    arms_present = [a for a, _, _, _ in LA_ARMS if a in la]
    if len(arms_present) >= 2:
        fig, axes = plt.subplots(1, 2 if labs else 1, figsize=(9.2 if labs else 5.0, 3.8))
        ax = axes[0] if labs else axes
        e = [ms(la[a]["row"]) for a in arms_present]
        ax.bar(range(len(arms_present)), e, color="#dbe7f7", edgecolor=BLUE, linewidth=1.2,
               label="E2E")
        segs = []
        for a in arms_present:
            d = tl.get(a)
            v = float("nan")
            if d and trace_ok(d)[0]:
                g, _ = stage_pct(d)
                sk = segcore_key(g)
                if sk:
                    v = g[sk] * ms(la[a]["row"])
            segs.append(v)
        if any(v == v for v in segs):
            ax.bar(range(len(arms_present)), [v if v == v else 0 for v in segs],
                   color=BLUE, label="segcore (actual vector search)")
        ax.set_xticks(range(len(arms_present)))
        ax.set_xticklabels(arms_present)
        ax.set_ylabel("ms per query")
        ax.set_title("Layer transport removed by co-location", color=INK, fontsize=10)
        ax.legend(frameon=False, fontsize=8)
        ax.spines[["top", "right"]].set_visible(False)

        if labs:
            ax2 = axes[1]
            bottom = [0.0] * len(labs)
            for i, k in enumerate(keys):
                vals = [100 * stage_pct(tl[a])[0].get(k, 0) for a in labs]
                ax2.bar(range(len(labs)), vals, bottom=bottom,
                        color=STAGE_COLORS[i % len(STAGE_COLORS)], label=k,
                        edgecolor="white", linewidth=0.6)
                bottom = [b + v for b, v in zip(bottom, vals)]
            ax2.set_xticks(range(len(labs)))
            ax2.set_xticklabels(labs)
            ax2.set_ylabel("% of E2E")
            ax2.set_title("Critical path by placement", color=INK, fontsize=10)
            ax2.legend(frameon=False, fontsize=6, ncol=2, loc="upper center",
                       bbox_to_anchor=(0.5, -0.12))
            ax2.spines[["top", "right"]].set_visible(False)
        fig.tight_layout()
        fig.savefig(os.path.join(OUT, "fig_layer_ab.png"), dpi=160)
        plt.close(fig)
        md.append("![layer A/B](fig_layer_ab.png)\n")



# ------------------------------------------------ T5: S sweep / N sweep, ID vs +vector
SN_RE = re.compile(r"^M2SN_(ID|VEC)_S(\d+)_Q(\d+)_r(\d+)$")


def load_snsweep():
    """Pool M2SN_<arm>_S<s>_Q<q>_r<i> written by 15_motivation2.sh stage_snsweep.

    These rows existed in runs_m2.csv but no table rendered them, so the S sweep
    lived only in that stage's stdout log.
    """
    if not os.path.exists(RUNS):
        return {}
    out = {}
    with open(RUNS, newline="") as fh:
        for r in csv.DictReader(fh):
            m = SN_RE.match(r.get("label", ""))
            if not m or f(r, "mean_us") != f(r, "mean_us"):
                continue
            out.setdefault((m.group(1), int(m.group(2)), int(m.group(3))), []).append(r)
    res = {}
    for k, g in out.items():
        g.sort(key=lambda r: f(r, "mean_us"))
        means = [f(r, "mean_us") for r in g]
        n = len(means)
        mu = sum(means) / n
        sd = (sum((x - mu) ** 2 for x in means) / (n - 1)) ** 0.5 if n >= 2 else float("nan")
        res[k] = {"row": dict(g[(n - 1) // 2]), "n": n,
                  "cv": (100 * sd / mu) if (n >= 2 and mu) else float("nan")}
    return res


def _sn_line(d):
    r = d["row"]
    traf = f(r, "rx_kb_per_query_total") + f(r, "tx_kb_per_query_total")
    cv = d["cv"]
    flag = " ⚠" if (cv == cv and cv > CV_LIMIT) else ""
    return (f"{ms(r):.3f}{flag} | {d['n']} | {'' if cv != cv else f'{cv:.1f}'}% | "
            f"{f(r,'worker_reduce_segs_ms'):.4f} | {f(r,'deleg_reduce_shards_ms'):.4f} | "
            f"{f(r,'proxy_reduce_ms'):.4f} | {traf:.2f} | "
            f"{f(r,'actual_shards_touched'):.0f}/{f(r,'actual_N_per_shard_avg'):.0f}/"
            f"{f(r,'actual_M_per_worker_per_shard'):.0f} | {r.get('recall_at_k','')} |")


def table_snsweep(md):
    sn = load_snsweep()
    if not sn:
        return
    hdr = ("| {x} | E2E (ms) | n | CV | QN reduce | Streaming reduce | Proxy reduce | "
           "traffic KB/q | S/N/M | recall |")
    sep = "|---|---:|---:|---:|---:|---:|---:|---:|---|---:|"   # 10 columns, matches hdr

    md.append("## T5-A. S sweep (N=1, M=4, NQ=1, C=1, topK=10)\n")
    md.append(hdr.format(x="shard S") + "\n" + sep)
    for s_ in (1, 4, 16):
        d = sn.get(("ID", s_, 1))
        md.append(f"| **{s_}** | " + (_sn_line(d) if d else "_missing_ | | | | | | | | |"))
    md.append("")

    md.append("## T5-B. S sweep with `output_fields=[\"vector\"]`\n")
    md.append(hdr.format(x="shard S") + "\n" + sep)
    for s_ in (1, 4, 16):
        d = sn.get(("VEC", s_, 1))
        md.append(f"| **{s_}** | " + (_sn_line(d) if d else "_missing_ | | | | | | | | |"))
    md.append("")
    rows_ = []
    for s_ in (1, 4, 16):
        a, b = sn.get(("ID", s_, 1)), sn.get(("VEC", s_, 1))
        if a and b:
            rows_.append((s_, ms(a["row"]), ms(b["row"]),
                          f(a["row"], "proxy_reduce_ms"), f(b["row"], "proxy_reduce_ms"),
                          f(a["row"], "rx_kb_per_query_total") + f(a["row"], "tx_kb_per_query_total"),
                          f(b["row"], "rx_kb_per_query_total") + f(b["row"], "tx_kb_per_query_total")))
    if rows_:
        md.append("| S | E2E ID | E2E +vec | Δ E2E | Proxy reduce ID→vec | traffic ID→vec |")
        md.append("|---:|---:|---:|---:|---|---|")
        for s_, e0, e1, p0, p1, t0, t1 in rows_:
            md.append(f"| {s_} | {e0:.3f} | {e1:.3f} | **+{e1-e0:.3f} ms ({e1/e0:.2f}×)** | "
                      f"{p0:.4f} → **{p1:.4f}** | {t0:.1f} → {t1:.1f} KB |")
        md.append("")

    nq = [q for q in (1, 2, 4) if ("ID", 16, q) in sn]
    if len(nq) > 1:
        md.append("## T5-C. N sweep at S=16\n")
        md.append(hdr.format(x="QueryNode pods (N)") + "\n" + sep)
        for q in nq:
            md.append(f"| **{q}** | " + _sn_line(sn[("ID", 16, q)]))
        md.append("")


def main():
    os.makedirs(OUT, exist_ok=True)
    byl = load_rows()
    tr = traces()
    md = ["# Per-query latency decomposition", "",
          f"source: `{os.path.relpath(RUNS, ROOT)}` ({len(byl)} labels), "
          f"`{os.path.relpath(TRACE, ROOT)}` ({len(tr)} traces)", "",
          "NQ=1, concurrency=1, topK=10 throughout.", "",
          "Each point: one discarded prewarm, then n runs; values are medians."
          f" A CV above {CV_LIMIT:g}% is marked.", ""]

    table1(byl, tr, md)
    ladder(byl, tr, md,
           [(q, f"M2_N_S1_Q{q}", f"M2T_S1_Q{q}") for q in (1, 2, 4)],
           "QueryNode pods (N per shard)", "T2-A. N ladder at S=1", "fig_N_S1.png")
    ladder(byl, tr, md,
           [(q, f"M2_N_S16_Q{q}", f"M2T_S16_Q{q}") for q in (1, 2, 4)],
           "QueryNode pods (N per shard)", "T2-B. N ladder at S=16", "fig_N_S16.png")
    ladder(byl, tr, md,
           [(c, ("M2_BASE_S1_Q1_M1" if c == 1 else f"M2_M_S1_Q1_C{c}"), f"M2T_M_S1_Q1_C{c}")
            for c in (1, 4, 16)],
           "insert chunks (-> M segments per QueryNode)",
           "T2-D. M ladder at S=1, N=1", "fig_M.png")
    stage_stack(tr, md)
    table_layerab(byl, tr, md)
    table_snsweep(md)
    table_outfields(byl, md)
    table_nprobe(byl, md)

    p = os.path.join(OUT, "REPORT_M2.md")
    open(p, "w").write("\n".join(md) + "\n")
    print(f"wrote {p}")
    for g in sorted(glob.glob(os.path.join(OUT, "*.png"))):
        print("  " + g)


if __name__ == "__main__":
    main()
