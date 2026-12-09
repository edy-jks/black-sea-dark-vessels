"""Threshold sweep: how precision and recall change with the CFAR threshold k."""
import numpy as np
import pandas as pd

from ..detect.points import mask_to_points
from ..validate.matching import match_one_to_one


def sweep_scene(z, db, transform, ref_xy, ks, min_db=None, merge_dilate_px=2, min_pixels=3,
                max_pixels=2000, radius_m=200.0, inside=None):
    """For every k: threshold the z-score map, group pixels into detections, match them to the reference.

    z: output of cfar_zscore. inside: optional function (x, y) -> boolean array that keeps only detections
    inside the study area and the reference footprint. Returns one row per k.
    """
    ref_xy = np.asarray(ref_xy, dtype=float).reshape(-1, 2)
    rows = []
    for k in ks:
        with np.errstate(invalid="ignore"):
            flagged = z > k
            if min_db is not None:
                flagged &= db > min_db
        pts = mask_to_points(flagged, db, transform, merge_dilate_px=merge_dilate_px,
                             min_pixels=min_pixels, max_pixels=max_pixels)
        xy = pts[["x", "y"]].to_numpy()
        if inside is not None and len(xy):
            xy = xy[inside(xy[:, 0], xy[:, 1])]
        tp = len(match_one_to_one(xy, ref_xy, radius_m))
        rows.append({"k": float(k), "n_ours": len(xy), "tp": tp, "fp": len(xy) - tp, "fn": len(ref_xy) - tp})
    return pd.DataFrame(rows)


def add_scores(df):
    """Add precision, recall and F1 columns computed from tp, fp, fn."""
    df = df.copy()
    tp, fp, fn = df["tp"].to_numpy(float), df["fp"].to_numpy(float), df["fn"].to_numpy(float)
    with np.errstate(divide="ignore", invalid="ignore"):
        precision = np.where(tp + fp > 0, tp / (tp + fp), np.nan)
        recall = np.where(tp + fn > 0, tp / (tp + fn), np.nan)
        f1 = np.where((precision + recall) > 0, 2 * precision * recall / (precision + recall), np.nan)
    df["precision"], df["recall"], df["f1"] = precision, recall, f1
    return df


def pool_sweep(df, scene_keys=None):
    """Add the counts of several scenes together for every polarisation and k."""
    sub = df if scene_keys is None else df[df["scene"].isin(scene_keys)]
    if sub.empty:
        return sub.assign(precision=[], recall=[], f1=[])
    g = sub.groupby(["polarisation", "k"], as_index=False)[["n_ours", "tp", "fp", "fn"]].sum()
    return add_scores(g)