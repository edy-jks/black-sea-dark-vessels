"""Local dashboard for the dark-vessel pilot.

Starts a small web server on 127.0.0.1 and opens the interface in your browser.
It runs the same steps as the terminal (scripts/run_pipeline.py) and shows their output live.
Needs only the Python standard library plus PyYAML (already in the project environment).

    python ui/server.py
"""
import codecs
import csv
import json
import mimetypes
import os
import re
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import yaml

ROOT = Path(__file__).resolve().parents[1]
STATIC = Path(__file__).resolve().parent / "static"
CONFIG_FILE = ROOT / "config" / "study.yaml"
PY = sys.executable
HOST = "127.0.0.1"
PORTS = range(8765, 8775)
RAW_DIR = "data/cache/gfw_raw"

# --------------------------------------------------------------------------- steps

STEPS = {
    "gfw-summary": ("GFW summary", [PY, "-u", "scripts/run_pipeline.py", "gfw-summary"]),
    "search": ("Search scenes", [PY, "-u", "scripts/run_pipeline.py", "search"]),
    "fetch": ("Fetch chip", [PY, "-u", "scripts/run_pipeline.py", "fetch"]),
    "detect": ("Detect vessels", [PY, "-u", "scripts/run_pipeline.py", "detect"]),
    "validate": ("Validate vs GFW", [PY, "-u", "scripts/run_pipeline.py", "validate"]),
    "batch": ("Run all scenes", [PY, "-u", "scripts/run_pipeline.py", "batch"]),
    "analyze": ("Analyze all scenes", [PY, "-u", "scripts/run_pipeline.py", "analyze"]),
    "tests": ("Run tests", [PY, "-u", "-m", "pytest", "-q", "--color=no", "-p", "no:cacheprovider"]),
}

# --------------------------------------------------------------------------- config

SCENE_RE = re.compile(r"^S1[A-D]_[A-Za-z0-9_]{10,120}$")
TIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SCENE_TIMES = re.compile(r"_(\d{8})T(\d{6})_(\d{8})T(\d{6})_")

INT_KEYS = {
    "fetch.resolution_m": (5, 100),
    "cfar.guard_px": (3, 401),
    "cfar.background_px": (5, 801),
    "cfar.min_pixels": (1, 1000),
    "cfar.max_pixels": (1, 100000),
    "cfar.merge_dilate_px": (0, 20),
    "validate.primary_distance_m": (10, 5000),
}
FLOAT_KEYS = {
    "cfar.k": (1.0, 20.0),
    "cfar.min_db.VV": (-60.0, 20.0),
    "cfar.min_db.VH": (-60.0, 20.0),
}
STR_KEYS = {
    "pilot.scene_id": SCENE_RE,
    "pilot.scene_start": TIME_RE,
    "pilot.scene_end": TIME_RE,
    "search.start": DATE_RE,
    "search.end": DATE_RE,
}
LIST_KEY = "validate.match_distances_m"


def load_cfg():
    with open(CONFIG_FILE, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def dig(cfg, dotted):
    cur = cfg
    for part in dotted.split("."):
        cur = cur[part]
    return cur


def scene_key(cfg):
    """'2026-06-15T15:52:29Z' -> '20260615T155229' (names the per-scene result folder)."""
    start = cfg["pilot"].get("scene_start") or ""
    return re.sub(r"[-:]", "", start).rstrip("Z") or None


def scene_files(cfg):
    key = scene_key(cfg)
    if not key:
        return {"key": None, "chip": "", "metrics": "", "det": {"VV": "", "VH": ""},
                "fig": {"VV": "", "VH": ""}, "gallery": {"VV": "", "VH": ""}}
    base = f"results/scenes/{key}"
    return {"key": key, "chip": f"data/cache/chips/{key}.tif", "metrics": f"{base}/metrics.csv",
            "det": {p: f"{base}/detections_{p}.csv" for p in ("VV", "VH")},
            "fig": {p: f"{base}/overview_{p}.png" for p in ("VV", "VH")},
            "gallery": {p: f"{base}/gallery_{p}.png" for p in ("VV", "VH")}}


def format_value(key, value):
    """Return the YAML text for a validated value."""
    if key in INT_KEYS:
        v = int(value)
        lo, hi = INT_KEYS[key]
        if not lo <= v <= hi:
            raise ValueError(f"{key} must be between {lo} and {hi}")
        return str(v)
    if key in FLOAT_KEYS:
        v = float(value)
        lo, hi = FLOAT_KEYS[key]
        if not lo <= v <= hi:
            raise ValueError(f"{key} must be between {lo} and {hi}")
        return repr(v)
    if key in STR_KEYS:
        if value in (None, ""):
            if key.startswith("pilot."):
                return "null"
            raise ValueError(f"{key} cannot be empty")
        if not STR_KEYS[key].match(str(value)):
            raise ValueError(f"{key} has an unexpected format")
        return json.dumps(str(value))
    if key == LIST_KEY:
        items = value if isinstance(value, list) else [x for x in re.split(r"[,\s]+", str(value)) if x]
        nums = sorted({int(x) for x in items})
        if not nums or any(n < 10 or n > 5000 for n in nums):
            raise ValueError("Match distances must be numbers between 10 and 5000 metres")
        return "[" + ", ".join(str(n) for n in nums) + "]"
    raise ValueError(f"Setting not allowed: {key}")


def set_yaml_value(text, path, new):
    """Replace one scalar value in the YAML text and keep every comment and the rest of the file."""
    lines = text.splitlines(keepends=True)
    stack = []
    for i, line in enumerate(lines):
        body = line.rstrip("\r\n")
        if not body.strip() or body.lstrip().startswith("#"):
            continue
        m = re.match(r"^(\s*)([A-Za-z0-9_\-]+):(.*)$", body)
        if not m:
            continue
        indent = len(m.group(1))
        while stack and stack[-1][0] >= indent:
            stack.pop()
        stack.append((indent, m.group(2)))
        if [k for _, k in stack] == path:
            comment = re.search(r"\s+#.*$", m.group(3))
            ending = line[len(body):]
            lines[i] = f"{m.group(1)}{m.group(2)}: {new}{comment.group(0) if comment else ''}{ending}"
            return "".join(lines)
    raise KeyError(".".join(path))


def apply_config(values):
    cfg = load_cfg()
    text = CONFIG_FILE.read_text(encoding="utf-8")
    merged = json.loads(json.dumps(cfg))
    for key, value in values.items():
        new_text = format_value(key, value)
        text = set_yaml_value(text, key.split("."), new_text)
        parent = merged
        parts = key.split(".")
        for part in parts[:-1]:
            parent = parent[part]
        parent[parts[-1]] = yaml.safe_load(new_text)
    c, v = merged["cfar"], merged["validate"]
    if c["guard_px"] % 2 == 0 or c["background_px"] % 2 == 0:
        raise ValueError("guard_px and background_px must be odd numbers")
    if c["guard_px"] >= c["background_px"]:
        raise ValueError("guard_px must be smaller than background_px")
    if v["primary_distance_m"] not in v["match_distances_m"]:
        raise ValueError("The primary distance must be one of the match distances")
    CONFIG_FILE.with_suffix(".yaml.bak").write_text(CONFIG_FILE.read_text(encoding="utf-8"), encoding="utf-8")
    CONFIG_FILE.write_text(text, encoding="utf-8")
    return merged


def parse_scene_times(name):
    m = SCENE_TIMES.search(name or "")
    if not m:
        return None

    def iso(d, t):
        return f"{d[:4]}-{d[4:6]}-{d[6:]}T{t[:2]}:{t[2:4]}:{t[4:]}Z"

    return iso(m.group(1), m.group(2)), iso(m.group(3), m.group(4))


def set_scene(scene_id, start=None, end=None):
    if not SCENE_RE.match(scene_id or ""):
        raise ValueError("Unexpected scene name")
    if not (start and end):
        parsed = parse_scene_times(scene_id)
        if not parsed:
            raise ValueError("Could not read the acquisition time from the scene name")
        start, end = parsed
    start = re.sub(r"\.\d+", "", start)
    end = re.sub(r"\.\d+", "", end)
    day = datetime.strptime(start[:10], "%Y-%m-%d")
    values = {
        "pilot.scene_id": scene_id,
        "pilot.scene_start": start,
        "pilot.scene_end": end,
        "search.start": (day - timedelta(days=1)).strftime("%Y-%m-%d"),
        "search.end": (day + timedelta(days=1)).strftime("%Y-%m-%d"),
    }
    apply_config(values)
    return values


def aoi_info(cfg):
    try:
        with open(ROOT / cfg["aoi_file"], "r", encoding="utf-8") as f:
            gj = json.load(f)
        ring = gj["features"][0]["geometry"]["coordinates"][0]
        lons, lats = [p[0] for p in ring], [p[1] for p in ring]
        west, east, south, north = min(lons), max(lons), min(lats), max(lats)
        mid = (south + north) / 2
        import math

        width_km = (east - west) * 111.32 * math.cos(math.radians(mid))
        height_km = (north - south) * 110.57
        return {"west": west, "south": south, "east": east, "north": north,
                "width_km": round(width_km, 1), "height_km": round(height_km, 1)}
    except Exception:
        return None


# --------------------------------------------------------------------------- jobs

class Job:
    def __init__(self, job_id, step, label, cmd):
        self.id, self.step, self.label, self.cmd = job_id, step, label, cmd
        self.lines, self.live, self._cr = [], "", False
        self.status, self.returncode = "running", None
        self.started, self.ended = time.time(), None
        self.proc, self.cancelled = None, False
        self.lock = threading.Lock()

    def feed(self, text):
        """Terminal-like handling: \\n ends a line, \\r rewrites the current one (progress bars)."""
        with self.lock:
            for ch in text:
                if ch == "\n":
                    self.lines.append(self.live)
                    self.live, self._cr = "", False
                elif ch == "\r":
                    self._cr = True
                else:
                    if self._cr:
                        self.live, self._cr = "", False
                    self.live += ch

    def run(self):
        env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            self.proc = subprocess.Popen(
                self.cmd, cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=flags)
            decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
            while True:
                chunk = self.proc.stdout.read1(4096)
                if not chunk:
                    break
                self.feed(decoder.decode(chunk))
            self.feed(decoder.decode(b"", final=True))
            self.proc.wait()
            self.returncode = self.proc.returncode
        except Exception as exc:  # noqa: BLE001
            self.feed(f"Could not start the step: {exc}\n")
            self.returncode = -1
        with self.lock:
            if self.live:
                self.lines.append(self.live)
                self.live = ""
            self.ended = time.time()
            self.status = "cancelled" if self.cancelled else ("done" if self.returncode == 0 else "error")
        LAST[self.step] = {"status": self.status, "ended": self.ended}

    def snapshot(self, since):
        with self.lock:
            return {
                "id": self.id, "step": self.step, "label": self.label, "status": self.status,
                "returncode": self.returncode, "lines": self.lines[since:], "next": len(self.lines),
                "live": self.live, "started": self.started, "ended": self.ended,
            }


JOBS, LAST = {}, {}
STATE = {"counter": 0, "current": None}
STATE_LOCK = threading.Lock()


def start_job(step, files=None):
    with STATE_LOCK:
        cur = STATE["current"]
        if cur and JOBS[cur].status == "running":
            raise RuntimeError("Another step is still running")
        if step == "extract":
            allowed = {p.name for p in (ROOT / RAW_DIR).glob("*") if p.is_file()}
            chosen = [f for f in (files or []) if f in allowed]
            if not chosen:
                raise ValueError("Select at least one file from the GFW raw folder")
            label = "Extract GFW area"
            cmd = [PY, "-u", "scripts/extract_gfw_aoi.py"] + [f"{RAW_DIR}/{f}" for f in chosen]
        elif step in STEPS:
            label, cmd = STEPS[step]
        else:
            raise ValueError("Unknown step")
        STATE["counter"] += 1
        job = Job(STATE["counter"], step, label, cmd)
        JOBS[job.id] = job
        STATE["current"] = job.id
    threading.Thread(target=job.run, daemon=True).start()
    return job


# --------------------------------------------------------------------------- data views

def rel_exists(p):
    return (ROOT / p).is_file()


def file_info(label, rel):
    p = ROOT / rel
    ok = p.is_file()
    return {"label": label, "path": rel, "exists": ok,
            "size": p.stat().st_size if ok else 0,
            "mtime": p.stat().st_mtime if ok else None}


def status():
    cfg = load_cfg()
    sf = scene_files(cfg)
    gfw = cfg["gfw"]["detections_csv"]
    cand = "results/tables/scene_candidates.csv"
    scene_ok = bool(cfg["pilot"].get("scene_start") and cfg["pilot"].get("scene_end"))
    any_det = any(rel_exists(p) for p in sf["det"].values())
    processed = len(list((ROOT / "results" / "scenes").glob("*/metrics.csv"))) if (ROOT / "results" / "scenes").is_dir() else 0
    min_det = (cfg.get("batch") or {}).get("min_detections", 3)
    total = len([sc for sc in gfw_scenes() if sc["n"] >= min_det])

    def step(name, done, blocked="", info=""):
        last = LAST.get(name)
        if blocked:
            state = "blocked"
        elif last and last["status"] == "error":
            state = "error"
        elif done:
            state = "done"
        else:
            state = "ready"
        return {"state": state, "hint": blocked, "info": info}

    steps = {
        "gfw-summary": step("gfw-summary", False, "" if rel_exists(gfw) else "Extract the GFW area first (Data page)"),
        "search": step("search", rel_exists(cand)),
        "fetch": step("fetch", rel_exists(sf["chip"]), "" if scene_ok else "Choose a scene first (Data page)"),
        "detect": step("detect", any_det, "" if rel_exists(sf["chip"]) else "Fetch the chip first"),
        "validate": step("validate", rel_exists(sf["metrics"]),
                         "" if (any_det and rel_exists(gfw) and scene_ok) else "Run detect first"),
        "batch": step("batch", total > 0 and processed >= total, "" if total else "Extract the GFW area first (Data page)",
                      f"{processed} of {total} scenes processed" if total else ""),
        "analyze": step("analyze", rel_exists("results/summary/selected_k.csv"),
                        "" if processed else "Run all scenes first"),
        "tests": step("tests", False),
    }
    current = STATE["current"]
    running = JOBS[current].snapshot(0) if current and JOBS[current].status == "running" else None
    raw = ROOT / RAW_DIR
    return {
        "steps": steps,
        "running": {"id": running["id"], "step": running["step"], "label": running["label"],
                    "started": running["started"]} if running else None,
        "scene": {"id": cfg["pilot"].get("scene_id"), "start": cfg["pilot"].get("scene_start"),
                  "end": cfg["pilot"].get("scene_end")},
        "files": [
            file_info("GFW detections (area)", gfw),
            file_info("Sentinel-1 chip (current scene)", sf["chip"]),
            file_info("Detections VV (current scene)", sf["det"]["VV"]),
            file_info("Detections VH (current scene)", sf["det"]["VH"]),
            file_info("Metrics (current scene)", sf["metrics"]),
            file_info("Summary over all scenes", "results/summary/selected_k.csv"),
        ],
        "raw_files": sorted(({"name": p.name, "size": p.stat().st_size} for p in raw.glob("*") if p.is_file()),
                            key=lambda r: r["name"]) if raw.is_dir() else [],
        "python": sys.version.split()[0],
        "aoi": aoi_info(cfg),
    }


def read_gfw():
    cfg = load_cfg()
    p = ROOT / cfg["gfw"]["detections_csv"]
    if not p.is_file():
        return []
    with open(p, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        return [{(k or "").strip().lower(): v for k, v in row.items()} for row in reader]


def gfw_scenes():
    cfg = load_cfg()
    current = cfg["pilot"].get("scene_start")
    groups = {}
    for r in read_gfw():
        sid = r.get("scene_id") or "unknown"
        g = groups.setdefault(sid, {"scene_id": sid, "n": 0, "unmatched": 0, "unknown": 0, "lengths": [], "ts": r.get("timestamp", "")})
        g["n"] += 1
        cat = (r.get("matched_category") or "").strip().lower()
        if cat == "unmatched":
            g["unmatched"] += 1
        elif not cat:
            g["unknown"] += 1
        try:
            g["lengths"].append(float(r.get("length_m")))
        except (TypeError, ValueError):
            pass
    rows = []
    for g in groups.values():
        times = parse_scene_times(g["scene_id"])
        lengths = g.pop("lengths")
        g["date"] = times[0][:10] if times else g["ts"][:10]
        g["time"] = times[0][11:16] if times else g["ts"][11:16]
        g["mean_length_m"] = round(sum(lengths) / len(lengths), 1) if lengths else None
        g["current"] = bool(times and times[0] == current)
        rows.append(g)
    rows.sort(key=lambda r: (-r["n"], r["date"]))
    return rows


def gfw_points(scene):
    pts = []
    for r in read_gfw():
        if r.get("scene_id") != scene:
            continue
        try:
            pts.append({"lat": float(r["lat"]), "lon": float(r["lon"]),
                        "category": (r.get("matched_category") or "unknown").strip().lower() or "unknown",
                        "length_m": float(r["length_m"]) if r.get("length_m") else None})
        except (KeyError, TypeError, ValueError):
            continue
    return pts


def read_csv_table(rel):
    p = ROOT / rel
    if not p.is_file():
        return []
    with open(p, newline="", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    out = []
    for r in rows:
        clean = {}
        for k, v in r.items():
            try:
                x = float(v)
                clean[k] = None if x != x else x
            except (TypeError, ValueError):
                clean[k] = v
        out.append(clean)
    return out


def results():
    cfg = load_cfg()
    sf = scene_files(cfg)
    counts = {}
    for pol in ("VV", "VH"):
        if rel_exists(sf["det"][pol]):
            counts[pol] = len(read_csv_table(sf["det"][pol]))
    figs = []
    for pol in ("VV", "VH"):
        for kind, label in (("fig", "overview"), ("gallery", "image crops")):
            rel = sf[kind][pol]
            if rel_exists(rel):
                figs.append({"label": f"{pol} {label}", "url": "/files/" + rel, "mtime": (ROOT / rel).stat().st_mtime})
    summary_figs = []
    for name, label in (("pr_curve.png", "Precision and recall against threshold"),
                        ("recall_by_length.png", "Recall by vessel length"),
                        ("recall_by_category.png", "Recall by GFW category")):
        rel = f"results/summary/{name}"
        if rel_exists(rel):
            summary_figs.append({"label": label, "url": "/files/" + rel, "mtime": (ROOT / rel).stat().st_mtime})
    primary = cfg["validate"]["primary_distance_m"]
    per_scene = [r for r in read_csv_table("results/summary/scene_summary.csv") if r.get("max_distance_m") == primary]
    return {
        "metrics": read_csv_table(sf["metrics"]) if sf["metrics"] else [],
        "counts": counts,
        "figures": figs,
        "primary_distance_m": primary,
        "scene": cfg["pilot"].get("scene_id"),
        "summary": {"pooled": read_csv_table("results/summary/pooled_metrics.csv"),
                    "selected": read_csv_table("results/summary/selected_k.csv"),
                    "per_scene": per_scene, "figures": summary_figs},
    }


def chip_stats():
    try:
        import numpy as np
        import rasterio
    except ImportError as exc:
        return {"error": f"Missing package: {exc.name}"}
    cfg = load_cfg()
    p = ROOT / scene_files(cfg)["chip"]
    if not p.is_file():
        return {"error": "The chip does not exist yet. Run 'Fetch chip' first."}
    with rasterio.open(p) as src:
        info = {"width": src.width, "height": src.height, "bands": src.count, "crs": str(src.crs),
                "res_m": round(abs(src.res[0]), 2), "size_mb": round(p.stat().st_size / 1e6, 1), "stats": []}
        for idx, name in ((1, "VV"), (2, "VH")):
            if idx > src.count:
                break
            a = src.read(idx)[::4, ::4].astype("float64")
            a[(a == 0) | ~np.isfinite(a)] = np.nan
            valid = a[np.isfinite(a)]
            if valid.size == 0:
                info["stats"].append({"band": name, "nan_pct": 100.0})
                continue
            p1, p50, p999 = np.percentile(valid, [1, 50, 99.9])

            def db(v):
                return round(float(10 * np.log10(max(v, 1e-6))), 1)

            info["stats"].append({"band": name, "nan_pct": round(float(100 * np.isnan(a).mean()), 2),
                                  "median_db": db(p50), "p1_db": db(p1), "p999_db": db(p999)})
    return info


# --------------------------------------------------------------------------- http

class Handler(BaseHTTPRequestHandler):
    server_version = "ShipdetUI"

    def log_message(self, *args):  # keep the terminal quiet
        pass

    def host_ok(self):
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
        return host in ("127.0.0.1", "localhost")

    def send_json(self, obj, code=200):
        data = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def send_file(self, path, cache=False):
        try:
            data = path.read_bytes()
        except OSError:
            self.send_json({"error": "Not found"}, 404)
            return
        ctype = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        if path.suffix in (".js", ".css", ".html"):
            ctype += "; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "max-age=60" if cache else "no-store")
        self.end_headers()
        self.wfile.write(data)

    def safe_under(self, base, rel):
        target = (base / rel).resolve()
        try:
            target.relative_to(base.resolve())
        except ValueError:
            return None
        return target if target.is_file() else None

    def do_GET(self):
        if not self.host_ok():
            return self.send_json({"error": "Forbidden"}, 403)
        url = urlparse(self.path)
        path, query = url.path, parse_qs(url.query)
        try:
            if path in ("/", "/index.html"):
                return self.send_file(STATIC / "index.html")
            if path.startswith("/static/"):
                target = self.safe_under(STATIC, unquote(path[len("/static/"):]))
                return self.send_file(target) if target else self.send_json({"error": "Not found"}, 404)
            if path.startswith("/files/"):
                rel = unquote(path[len("/files/"):])
                if not rel.startswith("results/"):
                    return self.send_json({"error": "Forbidden"}, 403)
                target = self.safe_under(ROOT / "results", rel[len("results/"):])
                return self.send_file(target) if target else self.send_json({"error": "Not found"}, 404)
            if path == "/api/status":
                return self.send_json(status())
            if path == "/api/config":
                cfg = load_cfg()
                return self.send_json({"config": cfg, "aoi": aoi_info(cfg)})
            if path == "/api/gfw-scenes":
                return self.send_json({"scenes": gfw_scenes()})
            if path == "/api/gfw-points":
                return self.send_json({"points": gfw_points(query.get("scene", [""])[0])})
            if path == "/api/candidates":
                cfg = load_cfg()
                rows = read_csv_table(f'{cfg["outputs"]["tables_dir"]}/scene_candidates.csv')
                return self.send_json({"rows": rows})
            if path == "/api/results":
                return self.send_json(results())
            if path == "/api/chip-stats":
                return self.send_json(chip_stats())
            if path == "/api/job":
                job = JOBS.get(int(query.get("id", ["0"])[0]))
                if not job:
                    return self.send_json({"error": "Unknown job"}, 404)
                return self.send_json(job.snapshot(int(query.get("since", ["0"])[0])))
            return self.send_json({"error": "Not found"}, 404)
        except Exception as exc:  # noqa: BLE001
            return self.send_json({"error": str(exc)}, 500)

    def do_POST(self):
        if not self.host_ok() or self.headers.get("X-Requested-With") != "shipdet-ui":
            return self.send_json({"error": "Forbidden"}, 403)
        length = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return self.send_json({"error": "Invalid request"}, 400)
        path = urlparse(self.path).path
        try:
            if path == "/api/run":
                job = start_job(body.get("step"), body.get("files"))
                return self.send_json({"id": job.id, "label": job.label})
            if path == "/api/cancel":
                cur = STATE["current"]
                job = JOBS.get(cur) if cur else None
                if job and job.status == "running" and job.proc:
                    job.cancelled = True
                    job.proc.terminate()
                return self.send_json({"ok": True})
            if path == "/api/config":
                apply_config(body.get("values", {}))
                return self.send_json({"ok": True})
            if path == "/api/set-scene":
                return self.send_json({"ok": True, "values": set_scene(body.get("scene_id"), body.get("start"), body.get("end"))})
            if path == "/api/quit":
                self.send_json({"ok": True})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return
            return self.send_json({"error": "Not found"}, 404)
        except RuntimeError as exc:
            return self.send_json({"error": str(exc)}, 409)
        except (ValueError, KeyError) as exc:
            return self.send_json({"error": str(exc)}, 400)
        except Exception as exc:  # noqa: BLE001
            return self.send_json({"error": str(exc)}, 500)


def open_window(url):
    """On Windows use Edge in app mode (a clean window without tabs), otherwise the default browser."""
    if os.name == "nt":
        for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles")):
            if base:
                exe = Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
                if exe.exists():
                    subprocess.Popen([str(exe), f"--app={url}", "--window-size=1320,880"])
                    return
    webbrowser.open(url)


def main():
    server = None
    for port in PORTS:
        try:
            server = ThreadingHTTPServer((HOST, port), Handler)
            break
        except OSError:
            continue
    if server is None:
        raise SystemExit("No free port between 8765 and 8774. Close other copies of the interface.")
    server.daemon_threads = True
    url = f"http://{HOST}:{server.server_address[1]}/"
    print(f"DarkWake console running at {url}")
    print("Use the Quit button in the window (or press Ctrl+C here) to stop it.")
    if "--no-browser" not in sys.argv:
        threading.Timer(0.6, open_window, args=(url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()