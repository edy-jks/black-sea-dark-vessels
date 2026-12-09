from collections import namedtuple

import numpy as np

from shipdet.detect.cfar import cfar_zscore, two_parameter_cfar
from shipdet.detect.points import mask_to_points

Affine = namedtuple("Affine", "a b c d e f")
TR = Affine(10.0, 0.0, 500000.0, 0.0, -10.0, 4900000.0)


def make_sea(seed=0, shape=(300, 300)):
    return np.random.default_rng(seed).normal(-20.0, 1.5, shape).astype("float32")


def test_points_centroid_position():
    db = make_sea()
    db[100:103, 200:203] = -2.0
    mask = np.zeros(db.shape, dtype=bool)
    mask[100:103, 200:203] = True
    pts = mask_to_points(mask, db, TR, merge_dilate_px=1, min_pixels=3)
    assert len(pts) == 1
    assert abs(pts["x"].iloc[0] - (500000.0 + 201.5 * 10)) < 1.0
    assert abs(pts["y"].iloc[0] - (4900000.0 - 101.5 * 10)) < 1.0
    assert pts["n_pixels"].iloc[0] == 9


def test_points_small_groups_are_dropped_and_close_groups_merge():
    db = make_sea()
    mask = np.zeros(db.shape, dtype=bool)
    mask[50, 50] = True                      # single pixel: dropped (min_pixels=3)
    mask[100:102, 100:102] = True            # two groups two pixels apart merge when dilated
    mask[100:102, 103:105] = True
    pts = mask_to_points(mask, db, TR, merge_dilate_px=2, min_pixels=3)
    assert len(pts) == 1 and pts["n_pixels"].iloc[0] == 8


def test_zscore_and_wrapper_agree():
    db = make_sea(seed=3)
    db[150:153, 150:153] = -2.0
    valid = np.isfinite(db)
    z, _, _ = cfar_zscore(db, valid, guard_px=21, background_px=41)
    flagged, _, _ = two_parameter_cfar(db, valid, guard_px=21, background_px=41, k=5.0, min_db=-15.0)
    expected = (z > 5.0) & (db > -15.0)
    assert np.array_equal(flagged, expected)
    assert np.isnan(z[0, 0])                 # image corner: ring is mostly outside the image