"""Read Global Fishing Watch SAR vessel detections and footprints from Data Download Portal files."""
import re

import pandas as pd


def _find_col(columns, candidates):
    lowered = {c.lower(): c for c in columns}
    for cand in candidates:
        if cand in lowered:
            return lowered[cand]
    return None


def _utc(value):
    ts = pd.Timestamp(value)
    return ts.tz_localize("UTC") if ts.tzinfo is None else ts.tz_convert("UTC")


def load_gfw_table(csv_path, bounds, t_start=None, t_end=None, tolerance_s=0):
    """GFW detections as a plain DataFrame (lat, lon, timestamp, matched, ...) inside `bounds` and the time window.

    `matched` is a nullable boolean: False only for matched_category == "unmatched",
    True for every other known category, <NA> when the category is empty.
    """
    df = pd.read_csv(csv_path)
    lat = _find_col(df.columns, ["lat", "latitude", "detect_lat"])
    lon = _find_col(df.columns, ["lon", "longitude", "detect_lon"])
    ts = _find_col(df.columns, ["timestamp", "detect_timestamp", "datetime", "time"])
    if None in (lat, lon, ts):
        raise ValueError(f"Cannot find lat/lon/timestamp in columns: {list(df.columns)}")
    df = df.rename(columns={lat: "lat", lon: "lon", ts: "timestamp"})
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True, errors="coerce")

    west, south, east, north = bounds
    df = df[df["lon"].between(west, east) & df["lat"].between(south, north)]
    if t_start is not None and t_end is not None:
        pad = pd.Timedelta(seconds=tolerance_s)
        df = df[(df["timestamp"] >= _utc(t_start) - pad) & (df["timestamp"] <= _utc(t_end) + pad)]
    df = df.reset_index(drop=True)

    cat_col = _find_col(df.columns, ["matched_category"])
    id_col = _find_col(df.columns, ["ssvid", "mmsi", "vessel_id"])
    if cat_col:
        cat = df[cat_col].astype("string").str.lower()
        is_unmatched = (cat == "unmatched").fillna(False).to_numpy(dtype=bool)
        has_category = cat.notna().to_numpy(dtype=bool)
        matched = pd.array([pd.NA] * len(df), dtype="boolean")
        matched[is_unmatched] = False
        matched[has_category & ~is_unmatched] = True
        df["matched"] = matched
    else:
        df["matched"] = df[id_col].notna() if id_col else pd.NA
        df["matched"] = df["matched"].astype("boolean")
    return df


def load_gfw_detections(csv_path, bounds, t_start=None, t_end=None, tolerance_s=0):
    """Same as load_gfw_table but as a GeoDataFrame in EPSG:4326."""
    import geopandas as gpd

    df = load_gfw_table(csv_path, bounds, t_start, t_end, tolerance_s)
    return gpd.GeoDataFrame(df, geometry=gpd.points_from_xy(df["lon"], df["lat"]), crs="EPSG:4326")


def load_footprints(csv_path, scene_id=None, t_start=None, t_end=None):
    """Footprint polygons (WKT, lon/lat) of one scene. Returns (list of shapely geometries, note).

    The file holds many scenes. The footprints of the wanted scene are chosen by the scene name when the
    file has a scene column, otherwise by the time window. If neither works, all polygons are returned
    and the note says so.
    """
    from shapely import wkt

    df = pd.read_csv(csv_path)
    starts = ("POLYGON", "MULTIPOLYGON")
    col = next((c for c in df.columns if df[c].astype(str).str.upper().str.startswith(starts).any()), None)
    if col is None:
        raise ValueError(f"No WKT polygon column found in: {list(df.columns)}")
    df = df[df[col].astype(str).str.upper().str.startswith(starts)]
    note = "footprints: all polygons of the file (could not select the scene)"

    key = None
    m = re.search(r"_(\d{8}T\d{6})_", scene_id or "")
    if m:
        key = m.group(1)
    scene_col = _find_col(df.columns, ["scene_id", "scene", "scene_name", "product", "id", "name"])
    if key and scene_col is not None:
        hit = df[df[scene_col].astype(str).str.contains(key, regex=False)]
        if len(hit):
            return [wkt.loads(s) for s in hit[col]], f"footprints: {len(hit)} polygon(s) selected by scene name"

    time_col = _find_col(df.columns, ["timestamp", "start_time", "start", "datetime", "time", "date", "detect_timestamp"])
    if time_col is not None and t_start and t_end:
        t = pd.to_datetime(df[time_col], utc=True, errors="coerce")
        pad = pd.Timedelta(minutes=5)
        hit = df[(t >= _utc(t_start) - pad) & (t <= _utc(t_end) + pad)]
        if len(hit):
            return [wkt.loads(s) for s in hit[col]], f"footprints: {len(hit)} polygon(s) selected by time"
    return [wkt.loads(s) for s in df[col]], note