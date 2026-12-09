"""Load study configuration, resolve paths relative to the repository root and describe scenes."""
import csv
import json
import re
from pathlib import Path

import yaml
from shapely.geometry import shape

REPO_ROOT = Path(__file__).resolve().parents[2]
_NAME_TIMES = re.compile(r"_(\d{8}T\d{6})_(\d{8}T\d{6})_")


def load_config(path="config/study.yaml"):
    with open(REPO_ROOT / path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def repo_path(relative):
    """Absolute path inside the repo; creates the parent folder."""
    p = REPO_ROOT / relative
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def repo_dir(relative):
    """Absolute path of a folder inside the repo; creates it."""
    p = REPO_ROOT / relative
    p.mkdir(parents=True, exist_ok=True)
    return p


def load_aoi(cfg):
    """Return the study area as a shapely geometry in EPSG:4326 (.bounds = west, south, east, north)."""
    with open(REPO_ROOT / cfg["aoi_file"], "r", encoding="utf-8") as f:
        gj = json.load(f)
    return shape(gj["features"][0]["geometry"])


def compact_to_iso(c):
    """'20260615T155229' -> '2026-06-15T15:52:29Z'"""
    return f"{c[:4]}-{c[4:6]}-{c[6:8]}T{c[9:11]}:{c[11:13]}:{c[13:15]}Z"


def iso_to_compact(s):
    """'2026-06-15T15:52:29Z' -> '20260615T155229'"""
    return re.sub(r"[-:]", "", s).rstrip("Z")


def scene_from_name(name):
    """Scene dict from a Sentinel-1 scene name (the acquisition times are part of the name)."""
    m = _NAME_TIMES.search(name or "")
    if not m:
        return None
    return {"scene_id": name, "start": compact_to_iso(m.group(1)), "end": compact_to_iso(m.group(2))}


def current_scene(cfg):
    """The scene chosen in config/study.yaml (pilot section)."""
    p = cfg["pilot"]
    if not (p.get("scene_start") and p.get("scene_end")):
        raise SystemExit("No scene chosen yet. Pick one on the Data & scene page or fill the pilot section in config/study.yaml.")
    return {"scene_id": p.get("scene_id") or "", "start": p["scene_start"], "end": p["scene_end"]}


def scene_paths(scene):
    """Every file belonging to one scene lives in results/scenes/<key>/ (the chip in data/cache/chips/)."""
    key = iso_to_compact(scene["start"])
    base = f"results/scenes/{key}"
    pols = ("VV", "VH")
    return {
        "key": key,
        "dir": base,
        "chip": f"data/cache/chips/{key}.tif",
        "reference": f"{base}/reference.csv",
        "context": f"{base}/context.json",
        "metrics": f"{base}/metrics.csv",
        "det": {p: f"{base}/detections_{p}.csv" for p in pols},
        "ours": {p: f"{base}/ours_{p}.csv" for p in pols},
        "matches": {p: f"{base}/matches_{p}.csv" for p in pols},
        "overview": {p: f"{base}/overview_{p}.png" for p in pols},
        "gallery": {p: f"{base}/gallery_{p}.png" for p in pols},
    }


def scenes_from_gfw(cfg, min_detections=1):
    """All Sentinel-1 scenes that appear in the extracted GFW detections, oldest first."""
    p = REPO_ROOT / cfg["gfw"]["detections_csv"]
    if not p.is_file():
        return []
    counts = {}
    with open(p, newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            sid = (row.get("scene_id") or "").strip()
            if sid:
                counts[sid] = counts.get(sid, 0) + 1
    scenes = []
    for sid, n in counts.items():
        sc = scene_from_name(sid)
        if sc and n >= min_detections:
            sc["n_gfw"] = n
            scenes.append(sc)
    return sorted(scenes, key=lambda s: s["start"])