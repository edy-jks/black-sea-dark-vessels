"""Scene-level pipeline: fetch -> detect -> validate for one scene or for all scenes, then the analysis across scenes."""
import json

import numpy as np
import pandas as pd

from .config import (current_scene, load_aoi, repo_dir, repo_path, scene_paths, scenes_from_gfw)


# ----------------------------------------------------------------------------- helpers

def _transformers(crs):
    from pyproj import Transformer

    return (Transformer.from_crs("EPSG:4326", str(crs), always_xy=True),
            Transformer.from_crs(str(crs), "EPSG:4326", always_xy=True))


def _aoi_polygon(cfg, fwd):
    """The study area as a polygon in the chip CRS."""
    from shapely.geometry import Polygon

    xs, ys = zip(*list(load_aoi(cfg).exterior.coords))
    X, Y = fwd.transform(list(xs), list(ys))
    return Polygon(list(zip(X, Y)))


def _inside_fn(aoi_poly, footprint):
    from shapely import contains_xy

    def inside(x, y):
        keep = contains_xy(aoi_poly, x, y)
        if footprint is not None:
            keep = keep & contains_xy(footprint, x, y)
        return np.asarray(keep, dtype=bool)

    return inside


def _exclusion_mask(shape, transform, crs):
    """Optional land / port polygons in data/external/exclusion.geojson (drawn in QGIS)."""
    p = repo_path("data/external/exclusion.geojson")
    if not p.exists():
        return None
    import geopandas as gpd

    from .preprocess.masks import polygon_mask

    return polygon_mask(list(gpd.read_file(p).to_crs(crs).geometry), shape, transform)


# ----------------------------------------------------------------------------- one scene

def fetch_scene(cfg, scene):
    from .access.cdse_openeo import fetch_chip

    sp = scene_paths(scene)
    out = repo_path(sp["chip"])
    if out.exists():
        print(f"Chip for {sp['key']} already exists, skipping ({out.stat().st_size / 1e6:.1f} MB).")
        return out
    f = cfg["fetch"]
    fetch_chip(load_aoi(cfg).bounds, scene["start"], scene["end"], out,
               backend=f["openeo_backend"], resolution_m=f["resolution_m"], utm_epsg=f["utm_epsg"])
    print(f"Saved {out} ({out.stat().st_size / 1e6:.1f} MB)")
    return out


def detect_scene(cfg, scene):
    from .access.cdse_openeo import load_chip
    from .detect.cfar import two_parameter_cfar
    from .detect.points import mask_to_points
    from .preprocess.masks import valid_mask
    from .preprocess.sar_calibration import to_db

    c = cfg["cfar"]
    sp = scene_paths(scene)
    vv, vh, transform, crs = load_chip(repo_path(sp["chip"]))
    _, inv = _transformers(crs)
    exclude = _exclusion_mask(vv.shape, transform, crs)
    repo_dir(sp["dir"])
    counts = {}
    for pol, lin in {"VV": vv, "VH": vh}.items():
        if lin is None:
            continue
        db = to_db(lin)
        valid = valid_mask(db, exclude=exclude)
        flagged, bg_mean, _ = two_parameter_cfar(
            db, valid, guard_px=c["guard_px"], background_px=c["background_px"], k=c["k"],
            min_db=c["min_db"][pol], min_valid_fraction=c["min_valid_fraction"])
        pts = mask_to_points(flagged, db, transform, bg_mean=bg_mean, merge_dilate_px=c["merge_dilate_px"],
                             min_pixels=c["min_pixels"], max_pixels=c["max_pixels"])
        if len(pts):
            lon, lat = inv.transform(pts["x"].to_numpy(), pts["y"].to_numpy())
            pts["lon"], pts["lat"] = lon, lat
        else:
            pts["lon"], pts["lat"] = [], []
        pts.to_csv(repo_path(sp["det"][pol]), index=False)
        counts[pol] = len(pts)
        print(f"{pol}: {int(flagged.sum())} flagged pixels -> {len(pts)} detections")
    return counts


def validate_scene(cfg, scene):
    from shapely import union_all
    from shapely.ops import transform as shp_transform

    from .access.cdse_openeo import load_chip
    from .access.gfw import load_footprints, load_gfw_table
    from .preprocess.sar_calibration import to_db
    from .validate.matching import match_detections
    from .validate.metrics import prf
    from .viz.summary_figures import plot_gallery, plot_overview_xy

    g, v = cfg["gfw"], cfg["validate"]
    sp = scene_paths(scene)
    aoi = load_aoi(cfg)
    vv, vh, transform, crs = load_chip(repo_path(sp["chip"]))
    fwd, _ = _transformers(crs)
    aoi_poly = _aoi_polygon(cfg, fwd)

    # reference: GFW detections of this scene inside the study area
    ref = load_gfw_table(repo_path(g["detections_csv"]), aoi.bounds, scene["start"], scene["end"], g["time_tolerance_s"])
    if len(ref):
        ref["x"], ref["y"] = fwd.transform(ref["lon"].to_numpy(), ref["lat"].to_numpy())
        from shapely import contains_xy
        ref = ref[contains_xy(aoi_poly, ref["x"].to_numpy(), ref["y"].to_numpy())].reset_index(drop=True)
    else:
        ref["x"], ref["y"] = [], []
    print(f"{len(ref)} GFW detections inside the study area for this scene")

    # footprint of the scene (where GFW actually looked for vessels)
    footprint, fp_note = None, "no footprint file: detections outside the GFW processed area count as false alarms"
    fp_file = repo_path(g["footprints_csv"])
    if fp_file.exists():
        geoms, fp_note = load_footprints(fp_file, scene.get("scene_id"), scene["start"], scene["end"])
        if geoms:
            footprint = union_all([shp_transform(fwd.transform, geom) for geom in geoms])
    print(fp_note)

    category = ref["matched_category"].fillna("").astype(str) if "matched_category" in ref else pd.Series([""] * len(ref))
    ref_out = pd.DataFrame({"idx": range(len(ref)), "x": ref["x"], "y": ref["y"], "lon": ref["lon"], "lat": ref["lat"],
                            "length_m": ref["length_m"] if "length_m" in ref else np.nan,
                            "category": category.to_numpy(), "matched": ref["matched"].astype("object").to_numpy()})
    ref_out.to_csv(repo_path(sp["reference"]), index=False)
    ctx = {"crs": str(crs), "aoi_wkt": aoi_poly.wkt, "footprint_wkt": footprint.wkt if footprint is not None else None,
           "footprint_note": fp_note, "scene": scene}
    repo_path(sp["context"]).write_text(json.dumps(ctx), encoding="utf-8")

    inside = _inside_fn(aoi_poly, footprint)
    rows = []
    for pol, lin in {"VV": vv, "VH": vh}.items():
        det_file = repo_path(sp["det"][pol])
        if lin is None or not det_file.exists():
            continue
        ours = pd.read_csv(det_file)
        if len(ours):
            ours = ours[inside(ours["x"].to_numpy(), ours["y"].to_numpy())]
        ours = ours.reset_index(drop=True)

        for d in v["match_distances_m"]:
            res = match_detections(ours, ref, d)
            tp = len(res["pairs"])
            row = {"scene": sp["key"], "polarisation": pol, "max_distance_m": d, "n_ours": len(ours), "n_gfw": len(ref),
                   **prf(tp, len(ours) - tp, len(ref) - tp)}
            known = ref["matched"].notna().to_numpy()
            if known.any():
                found = set(res["pairs"]["ref_idx"])
                for flag, name in [(True, "recall_ais_matched"), (False, "recall_ais_unmatched")]:
                    idx = ref.index[(ref["matched"].eq(flag).fillna(False).to_numpy(dtype=bool)) & known]
                    row[name] = len(found & set(idx)) / len(idx) if len(idx) else float("nan")
            rows.append(row)
            if d == v["primary_distance_m"]:
                pairs = res["pairs"]
                pairs.to_csv(repo_path(sp["matches"][pol]), index=False)
                flagged = ours.copy()
                flagged["matched"] = flagged.index.isin(pairs["ours_idx"])
                flagged.to_csv(repo_path(sp["ours"][pol]), index=False)
                db = to_db(lin)
                title = f"{pol}, scene {sp['key']}, match radius {d} m"
                plot_overview_xy(db, transform, ours, ref, res, repo_path(sp["overview"][pol]), title)
                plot_gallery(db, transform, ours, ref, res, repo_path(sp["gallery"][pol]), title)

    metrics = pd.DataFrame(rows)
    metrics.to_csv(repo_path(sp["metrics"]), index=False)
    print(metrics.round(3).to_string(index=False))
    return metrics


# ----------------------------------------------------------------------------- all scenes

def run_batch(cfg):
    scenes = scenes_from_gfw(cfg, cfg.get("batch", {}).get("min_detections", 3))
    if not scenes:
        raise SystemExit("No scenes found. Extract the GFW area first (Data page).")
    print(f"{len(scenes)} scenes with at least {cfg.get('batch', {}).get('min_detections', 3)} GFW detections")
    summary = []
    for i, sc in enumerate(scenes, 1):
        print(f"\n=== Scene {i}/{len(scenes)}: {sc['start']}  ({sc['n_gfw']} GFW detections) ===")
        status = "ok"
        try:
            fetch_scene(cfg, sc)
            detect_scene(cfg, sc)
            validate_scene(cfg, sc)
        except Exception as exc:  # noqa: BLE001  keep going with the other scenes
            status = f"FAILED: {exc}"
            print(status)
        summary.append((sc["start"], sc["n_gfw"], status))
    print("\n=== Batch summary ===")
    for start, n, status in summary:
        print(f"{start}  {n:>3} GFW  {status}")
    print("Next: run 'Analyze all scenes'.")


def analyze(cfg):
    from shapely import wkt

    from .access.cdse_openeo import load_chip
    from .analysis.summary import choose_k, feature_table, recall_table, split_scenes
    from .analysis.sweep import add_scores, pool_sweep, sweep_scene
    from .detect.cfar import cfar_zscore
    from .preprocess.masks import valid_mask
    from .preprocess.sar_calibration import to_db
    from .viz.summary_figures import plot_pr, plot_recall_bars

    v, a, c = cfg["validate"], cfg.get("analyze", {}), cfg["cfar"]
    out = repo_dir("results/summary")
    scenes = [s for s in scenes_from_gfw(cfg, 1) if repo_path(scene_paths(s)["metrics"]).exists()]
    if not scenes:
        raise SystemExit("No processed scenes yet. Run 'Run all scenes' first.")
    print(f"Analysing {len(scenes)} scenes")

    # 1. per-scene metrics and pooled totals at the main match radius
    metric_rows, hits, feats = [], [], []
    for s in scenes:
        sp = scene_paths(s)
        m = pd.read_csv(repo_path(sp["metrics"]))
        metric_rows.append(m)
        ref = pd.read_csv(repo_path(sp["reference"]))
        for pol in ("VV", "VH"):
            mp, op = repo_path(sp["matches"][pol]), repo_path(sp["ours"][pol])
            if mp.exists():
                found = set(pd.read_csv(mp)["ref_idx"])
                h = ref[["length_m", "category"]].copy()
                h["found"] = ref["idx"].isin(found)
                h["polarisation"], h["scene"] = pol, sp["key"]
                hits.append(h)
            if op.exists():
                o = pd.read_csv(op)
                o["polarisation"], o["scene"] = pol, sp["key"]
                feats.append(o)
    allm = pd.concat(metric_rows, ignore_index=True)
    allm.to_csv(out / "scene_summary.csv", index=False)
    main = allm[allm["max_distance_m"] == v["primary_distance_m"]]
    pooled = main.groupby("polarisation", as_index=False)[["n_ours", "n_gfw", "tp", "fp", "fn"]].sum()
    pooled = add_scores(pooled)
    pooled.to_csv(out / "pooled_metrics.csv", index=False)
    print("\nPooled over all scenes (main radius):")
    print(pooled.round(3).to_string(index=False))

    # 2. recall by length and category, features of matched vs ours-only detections
    if hits:
        hit_df = pd.concat(hits, ignore_index=True)
        by_len = recall_table(hit_df, "length", a.get("length_bins_m"))
        by_cat = recall_table(hit_df, "category")
        by_len.to_csv(out / "recall_by_length.csv", index=False)
        by_cat.to_csv(out / "recall_by_category.csv", index=False)
        plot_recall_bars(by_len, out / "recall_by_length.png", "Recall by GFW vessel length")
        plot_recall_bars(by_cat, out / "recall_by_category.png", "Recall by GFW category")
    if feats:
        ft = feature_table(pd.concat([f for f in feats if len(f)], ignore_index=True))
        ft.to_csv(out / "ours_features.csv", index=False)
        print("\nMedian features of matched vs ours-only detections:")
        print(ft.to_string(index=False))

    # 3. threshold sweep on every scene
    ks = a.get("k_values") or [3, 4, 5, 6, 7, 8]
    sweep_rows = []
    for s in scenes:
        sp = scene_paths(s)
        chip = repo_path(sp["chip"])
        if not chip.exists():
            print(f"{sp['key']}: chip missing, skipped in the sweep")
            continue
        ctx = json.loads(repo_path(sp["context"]).read_text(encoding="utf-8"))
        ref = pd.read_csv(repo_path(sp["reference"]))
        aoi_poly = wkt.loads(ctx["aoi_wkt"])
        footprint = wkt.loads(ctx["footprint_wkt"]) if ctx.get("footprint_wkt") else None
        inside = _inside_fn(aoi_poly, footprint)
        vv, vh, transform, crs = load_chip(chip)
        exclude = _exclusion_mask(vv.shape, transform, crs)
        for pol, lin in {"VV": vv, "VH": vh}.items():
            if lin is None:
                continue
            db = to_db(lin)
            valid = valid_mask(db, exclude=exclude)
            z, _, _ = cfar_zscore(db, valid, c["guard_px"], c["background_px"], c["min_valid_fraction"])
            df = sweep_scene(z, db, transform, ref[["x", "y"]].to_numpy(), ks, min_db=c["min_db"][pol],
                             merge_dilate_px=c["merge_dilate_px"], min_pixels=c["min_pixels"], max_pixels=c["max_pixels"],
                             radius_m=v["primary_distance_m"], inside=inside)
            df.insert(0, "polarisation", pol)
            df.insert(0, "scene", sp["key"])
            sweep_rows.append(df)
        print(f"{sp['key']}: sweep done")
    if not sweep_rows:
        print("No sweep possible (no chips).")
        return
    sweep = add_scores(pd.concat(sweep_rows, ignore_index=True))
    sweep.to_csv(out / "sweep.csv", index=False)
    pooled_sweep = pool_sweep(sweep)
    pooled_sweep.to_csv(out / "sweep_pooled.csv", index=False)

    # 4. choose k on the tuning scenes, report on the other scenes
    keys = sorted(sweep["scene"].unique())
    tuning, test = split_scenes(keys, a.get("tuning_scenes"))
    sel_rows, selected = [], {}
    for pol in sorted(sweep["polarisation"].unique()):
        k_star = choose_k(pool_sweep(sweep, tuning), pol)
        selected[pol] = k_star
        if k_star is None:
            continue
        at_k = pool_sweep(sweep[np.isclose(sweep["k"], k_star)], test)
        at_k = at_k[at_k["polarisation"] == pol]
        row = {"polarisation": pol, "k_selected": k_star, "tuning_scenes": len(tuning), "test_scenes": len(test)}
        if len(at_k):
            r = at_k.iloc[0]
            row.update({"test_n_gfw": int(r["tp"] + r["fn"]), "test_precision": r["precision"],
                        "test_recall": r["recall"], "test_f1": r["f1"]})
        sel_rows.append(row)
    sel = pd.DataFrame(sel_rows)
    sel.to_csv(out / "selected_k.csv", index=False)
    plot_pr(pooled_sweep, selected, out / "pr_curve.png")
    print(f"\nTuning scenes: {tuning}\nTest scenes:   {test}")
    print(sel.round(3).to_string(index=False))
    print(f"\nResults written to {out}")