"""Pipeline entry point. Each step is re-runnable on its own:

    python scripts/run_pipeline.py gfw-summary     GFW detections per scene
    python scripts/run_pipeline.py search          Sentinel-1 scenes covering the area (Copernicus catalogue)
    python scripts/run_pipeline.py fetch           download the chip of the chosen scene
    python scripts/run_pipeline.py detect          CFAR detection on the chosen scene
    python scripts/run_pipeline.py validate        compare with GFW for the chosen scene
    python scripts/run_pipeline.py batch           fetch + detect + validate for ALL scenes with GFW detections
    python scripts/run_pipeline.py analyze         sweep, pooled metrics, recall tables and figures over all scenes
"""
import argparse

import pandas as pd

from shipdet.config import current_scene, load_aoi, load_config, repo_path


def cmd_gfw_summary(cfg):
    from shipdet.access.gfw import load_gfw_table

    aoi = load_aoi(cfg)
    gfw = load_gfw_table(repo_path(cfg["gfw"]["detections_csv"]), aoi.bounds)
    print(f"{len(gfw)} GFW detections inside the AOI bounding box")
    if "scene_id" in gfw.columns:
        by_scene = (gfw.groupby("scene_id")
                       .agg(n=("scene_id", "size"), first=("timestamp", "min"), last=("timestamp", "max"),
                            n_ais_matched=("matched", "sum"))
                       .sort_values("n", ascending=False).head(15))
        print(by_scene.to_string())


def cmd_search(cfg):
    from shipdet.access.cdse_stac import search_s1_scenes

    s = cfg["search"]
    rows = search_s1_scenes(s["stac_url"], s["collection"], load_aoi(cfg), s["start"], s["end"])
    df = pd.DataFrame(rows)
    if df.empty:
        print("No scenes found. Check the dates, the AOI and the STAC URL.")
        return
    ok = df[(df["mode"] == "IW") & df["polarizations"].str.contains("VV") &
            df["polarizations"].str.contains("VH") & df["covers_aoi"]]
    if ok.empty:
        print("No candidate passed the filters. First rows of the raw result:")
        print(df.head().to_string(index=False))
        return
    ok.to_csv(repo_path("results/tables/scene_candidates.csv"), index=False)
    print(ok.to_string(index=False))
    print("\nChoose a scene on the Data & scene page (or fill the pilot section in config/study.yaml).")


def cmd_fetch(cfg):
    from shipdet.pipeline import fetch_scene

    fetch_scene(cfg, current_scene(cfg))


def cmd_detect(cfg):
    from shipdet.pipeline import detect_scene

    detect_scene(cfg, current_scene(cfg))


def cmd_validate(cfg):
    from shipdet.pipeline import validate_scene

    validate_scene(cfg, current_scene(cfg))


def cmd_batch(cfg):
    from shipdet.pipeline import run_batch

    run_batch(cfg)


def cmd_analyze(cfg):
    from shipdet.pipeline import analyze

    analyze(cfg)


STEPS = {"gfw-summary": cmd_gfw_summary, "search": cmd_search, "fetch": cmd_fetch, "detect": cmd_detect,
         "validate": cmd_validate, "batch": cmd_batch, "analyze": cmd_analyze}


def main():
    parser = argparse.ArgumentParser(description="Dark-vessel pipeline")
    parser.add_argument("step", choices=STEPS)
    args = parser.parse_args()
    STEPS[args.step](load_config())


if __name__ == "__main__":
    main()