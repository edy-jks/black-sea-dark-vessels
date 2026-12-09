from collections import namedtuple

import numpy as np
import pandas as pd

from shipdet.analysis.sweep import add_scores, pool_sweep, sweep_scene
from shipdet.detect.cfar import cfar_zscore

Affine = namedtuple("Affine", "a b c d e f")
TR = Affine(10.0, 0.0, 500000.0, 0.0, -10.0, 4900000.0)


def scene():
    rng = np.random.default_rng(5)
    db = rng.normal(-20.0, 1.5, (300, 300)).astype("float32")
    ships = [(60, 60), (150, 200), (240, 100)]
    for r, c in ships:
        db[r:r + 3, c:c + 3] = -3.0
    ref = np.array([[TR.c + (c + 1.5) * 10, TR.f - (r + 1.5) * 10] for r, c in ships])
    return db, ref


def test_sweep_finds_planted_ships_and_counts_fall_with_k():
    db, ref = scene()
    z, _, _ = cfar_zscore(db, np.isfinite(db), guard_px=21, background_px=41)
    df = sweep_scene(z, db, TR, ref, ks=[2.0, 4.0, 6.0, 8.0], min_db=-15.0, radius_m=50.0)
    assert (df["tp"] == 3).all()
    assert df["n_ours"].is_monotonic_decreasing or (df["n_ours"].diff().dropna() <= 0).all()
    assert (df["fn"] == 0).all()


def test_sweep_with_inside_filter_removes_detections():
    db, ref = scene()
    z, _, _ = cfar_zscore(db, np.isfinite(db), guard_px=21, background_px=41)
    only_left = lambda x, y: x < TR.c + 800           # keeps only the leftmost ship (column 60)
    df = sweep_scene(z, db, TR, ref, ks=[5.0], min_db=-15.0, radius_m=50.0, inside=only_left)
    assert df["n_ours"].iloc[0] == 1 and df["tp"].iloc[0] == 1 and df["fn"].iloc[0] == 2


def test_pooling_adds_counts_and_scores():
    df = pd.DataFrame({"scene": ["a", "b"], "polarisation": ["VV", "VV"], "k": [5.0, 5.0],
                       "n_ours": [4, 6], "tp": [3, 4], "fp": [1, 2], "fn": [1, 2]})
    pooled = pool_sweep(df)
    assert pooled["tp"].iloc[0] == 7 and pooled["fp"].iloc[0] == 3 and pooled["fn"].iloc[0] == 3
    assert np.isclose(pooled["precision"].iloc[0], 0.7) and np.isclose(pooled["recall"].iloc[0], 0.7)
    assert pool_sweep(df, ["a"])["tp"].iloc[0] == 3
    assert add_scores(pd.DataFrame({"tp": [0], "fp": [0], "fn": [0]}))["f1"].isna().all()