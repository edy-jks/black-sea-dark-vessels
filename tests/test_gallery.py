from collections import namedtuple

import numpy as np
import pandas as pd

from shipdet.viz.summary_figures import plot_gallery, world_to_pixel

Affine = namedtuple("Affine", "a b c d e f")
TR = Affine(10.0, 0.0, 500000.0, 0.0, -10.0, 4900000.0)


def test_world_to_pixel_roundtrip():
    col, row = world_to_pixel(TR, 500000.0 + 25.0, 4900000.0 - 45.0)
    assert (col, row) == (2.5, 4.5)


def test_gallery_writes_a_png(tmp_path):
    db = np.random.default_rng(1).normal(-20, 1.5, (120, 120)).astype("float32")
    ours = pd.DataFrame({"x": [500300.0], "y": [4899300.0], "peak_db": [0.0], "n_pixels": [9]})
    ref = pd.DataFrame({"x": [500300.0, 500800.0], "y": [4899300.0, 4899600.0], "length_m": [80.0, 40.0]})
    res = {"pairs": pd.DataFrame({"ours_idx": [0], "ref_idx": [0], "distance_m": [0.0]}), "ours_only": [], "ref_only": [1]}
    out = tmp_path / "g.png"
    plot_gallery(db, TR, ours, ref, res, out, "test")
    assert out.exists() and out.stat().st_size > 1000