"""How uncertain is the VV vs VH comparison? Bootstrap over scenes.

Reads results/summary/sweep.csv and selected_k.csv (written by 'Analyze all scenes') and resamples the
scenes with replacement. Needs only numpy and pandas. Run from the project root:

    python scripts/bootstrap_scenes.py

Writes results/summary/bootstrap.csv and prints a table.
Two comparisons, VH minus VV:
  1. at the threshold k chosen on the tuning scenes: precision, recall, F1;
  2. at equal recall (threshold-free): the best precision a band reaches while keeping recall >= TARGET_RECALL.
"""
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "results" / "summary"
N_BOOT = 5000
TARGET_RECALL = 0.90
SEED = 7


def scores(tp, fp, fn):
    tp, fp, fn = (np.asarray(x, float) for x in (tp, fp, fn))
    with np.errstate(divide="ignore", invalid="ignore"):
        p = np.where(tp + fp > 0, tp / (tp + fp), np.nan)
        r = np.where(tp + fn > 0, tp / (tp + fn), np.nan)
        f = np.where((p + r) > 0, 2 * p * r / (p + r), np.nan)
    return p, r, f


def tensor(sweep, pol, ks, scenes):
    """Array [scene, k, (tp, fp, fn)] for one band."""
    arr = np.zeros((len(scenes), len(ks), 3))
    sub = sweep[sweep["polarisation"] == pol]
    for si, s in enumerate(scenes):
        for ki, k in enumerate(ks):
            row = sub[(sub["scene"] == s) & np.isclose(sub["k"], k)]
            if len(row):
                arr[si, ki] = row[["tp", "fp", "fn"]].iloc[0].to_numpy(float)
    return arr


def precision_at_recall(arr_pooled, target):
    """arr_pooled: [k, 3]. Best precision among thresholds with recall >= target (NaN if none)."""
    p, r, _ = scores(arr_pooled[:, 0], arr_pooled[:, 1], arr_pooled[:, 2])
    ok = np.isfinite(r) & (r >= target) & np.isfinite(p)
    return float(p[ok].max()) if ok.any() else np.nan


def ci(x):
    x = np.asarray(x, float)
    x = x[np.isfinite(x)]
    if len(x) < 20:
        return np.nan, np.nan, np.nan, len(x)
    return float(np.median(x)), float(np.percentile(x, 2.5)), float(np.percentile(x, 97.5)), len(x)


def main():
    sweep = pd.read_csv(OUT / "sweep.csv")
    sel = pd.read_csv(OUT / "selected_k.csv").set_index("polarisation")["k_selected"].to_dict()
    scenes = sorted(sweep["scene"].unique())
    ks = sorted(sweep["k"].unique())
    pols = [p for p in ("VV", "VH") if p in set(sweep["polarisation"])]
    if len(pols) < 2:
        raise SystemExit("Need both VV and VH in sweep.csv")
    data = {p: tensor(sweep, p, ks, scenes) for p in pols}
    kidx = {p: int(np.argmin(np.abs(np.array(ks) - sel[p]))) for p in pols}

    rng = np.random.default_rng(SEED)
    draws = {"VV_precision": [], "VV_recall": [], "VV_f1": [], "VH_precision": [], "VH_recall": [], "VH_f1": [],
             "VV_prec_at_recall": [], "VH_prec_at_recall": []}
    for _ in range(N_BOOT):
        w = np.bincount(rng.integers(0, len(scenes), len(scenes)), minlength=len(scenes)).astype(float)
        for p in pols:
            pooled = np.tensordot(w, data[p], axes=(0, 0))          # [k, 3] summed over the sampled scenes
            tp, fp, fn = pooled[kidx[p]]
            pr, rc, f1 = scores([tp], [fp], [fn])
            draws[f"{p}_precision"].append(pr[0]); draws[f"{p}_recall"].append(rc[0]); draws[f"{p}_f1"].append(f1[0])
            draws[f"{p}_prec_at_recall"].append(precision_at_recall(pooled, TARGET_RECALL))
    d = {k: np.array(v) for k, v in draws.items()}

    rows = []
    for name, vv, vh in [("precision at chosen k", d["VV_precision"], d["VH_precision"]),
                         ("recall at chosen k", d["VV_recall"], d["VH_recall"]),
                         ("F1 at chosen k", d["VV_f1"], d["VH_f1"]),
                         (f"best precision with recall >= {TARGET_RECALL:.2f}", d["VV_prec_at_recall"], d["VH_prec_at_recall"])]:
        for label, x in (("VV", vv), ("VH", vh), ("VH minus VV", vh - vv)):
            med, lo, hi, n = ci(x)
            rows.append({"quantity": name, "band": label, "median": med, "ci95_low": lo, "ci95_high": hi, "valid_draws": n})
    out = pd.DataFrame(rows)
    out.to_csv(OUT / "bootstrap.csv", index=False)
    print(f"Bootstrap over {len(scenes)} scenes, {N_BOOT} draws. Chosen k: {sel}")
    print(out.round(3).to_string(index=False))
    diff = out[(out["band"] == "VH minus VV")]
    print("\nA difference is only supported when its 95% interval excludes 0.")
    for _, r in diff.iterrows():
        verdict = "interval excludes 0" if (r["ci95_low"] > 0 or r["ci95_high"] < 0) else "interval includes 0 (not distinguishable)"
        print(f"  {r['quantity']}: {r['median']:+.3f} [{r['ci95_low']:+.3f}, {r['ci95_high']:+.3f}] -> {verdict}")


if __name__ == "__main__":
    main()