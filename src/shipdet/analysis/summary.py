"""Tables across scenes: recall by vessel length and category, features of unmatched detections, choice of k."""
import numpy as np
import pandas as pd


def split_scenes(keys, tuning=None):
    """Tuning scenes (used to choose k) and test scenes (used to report). Default: every other scene by date."""
    keys = sorted(keys)
    if tuning:
        t = [k for k in keys if k in set(tuning)]
        return t, [k for k in keys if k not in set(t)]
    return keys[::2], keys[1::2]


def choose_k(pooled, polarisation):
    """k with the best F1 in a pooled sweep table (ties go to the larger k, which gives fewer false alarms)."""
    sub = pooled[(pooled["polarisation"] == polarisation) & pooled["f1"].notna()]
    if sub.empty:
        return None
    best = sub["f1"].max()
    return float(sub[sub["f1"] >= best - 1e-12]["k"].max())


def length_bin_labels(edges):
    labels = []
    for lo, hi in zip(edges[:-1], edges[1:]):
        labels.append(f"{lo:g}-{hi:g} m" if hi < 1000 else f">{lo:g} m")
    return labels


def recall_table(hits, by, edges=None):
    """Recall of the reference vessels per group. hits has columns polarisation, found, length_m, category."""
    h = hits.copy()
    if by == "length":
        edges = edges or [0, 50, 80, 120, 1000]
        h["group"] = pd.cut(h["length_m"], bins=edges, labels=length_bin_labels(edges), right=False)
    else:
        h["group"] = h["category"].replace("", "unknown").fillna("unknown")
    out = (h.dropna(subset=["group"]).groupby(["polarisation", "group"], observed=True)["found"]
             .agg(n="size", found="sum").reset_index())
    out["recall"] = np.where(out["n"] > 0, out["found"] / out["n"], np.nan)
    return out


def feature_table(ours):
    """Median size and contrast of matched vs ours-only detections. ours has polarisation, matched and features."""
    cols = ["n_pixels", "peak_db", "contrast_db", "approx_length_m"]
    g = ours.groupby(["polarisation", "matched"])
    out = g[cols].median().round(2)
    out.insert(0, "n", g.size())
    return out.reset_index()