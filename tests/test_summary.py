import numpy as np
import pandas as pd

from shipdet.analysis.summary import choose_k, feature_table, recall_table, split_scenes


def test_split_scenes_alternates_and_respects_given_tuning():
    keys = ["d", "a", "c", "b"]
    assert split_scenes(keys) == (["a", "c"], ["b", "d"])
    assert split_scenes(keys, tuning=["b"]) == (["b"], ["a", "c", "d"])


def test_choose_k_prefers_larger_k_on_ties():
    pooled = pd.DataFrame({"polarisation": ["VV"] * 3, "k": [3.0, 4.0, 5.0], "f1": [0.8, 0.8, 0.5]})
    assert choose_k(pooled, "VV") == 4.0
    assert choose_k(pooled, "VH") is None


def test_recall_by_length_and_category():
    hits = pd.DataFrame({"polarisation": ["VV"] * 4, "length_m": [30, 60, 100, 200],
                         "category": ["cargo", "cargo", np.nan, "fishing"], "found": [False, True, True, True]})
    by_len = recall_table(hits, "length", [0, 50, 80, 120, 1000])
    assert list(by_len["n"]) == [1, 1, 1, 1] and list(by_len["recall"]) == [0.0, 1.0, 1.0, 1.0]
    by_cat = recall_table(hits, "category")
    assert set(by_cat["group"]) == {"cargo", "unknown", "fishing"}


def test_feature_table_medians():
    ours = pd.DataFrame({"polarisation": ["VV"] * 4, "matched": [True, True, False, False],
                         "n_pixels": [10, 20, 4, 6], "peak_db": [1, 3, -5, -7],
                         "contrast_db": [20, 22, 10, 12], "approx_length_m": [40, 50, 20, 30]})
    ft = feature_table(ours)
    row = ft[~ft["matched"]].iloc[0]
    assert row["n"] == 2 and row["n_pixels"] == 5.0