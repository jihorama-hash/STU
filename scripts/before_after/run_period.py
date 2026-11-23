"""Run the frozen before/after pipeline for one observation period."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
import subprocess
import sys
from pathlib import Path
from collections import defaultdict

import yaml
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/"scripts/before_after"))
from calibration_io import load_vehicle_gates
PYTHON = ROOT / ".venv/bin/python"
FILTER = ROOT / "scripts/diagnostics/task009_filter_and_volume.py"
PET = ROOT / "scripts/diagnostics/task009_pet_dei_v2.py"
SUPPLEMENT = ROOT / "scripts/diagnostics/task009_pet_dei_v2_supplement.py"
HEATMAPS = ROOT / "scripts/before_after/render_heatmaps.py"
REPEAT_DIAG = ROOT / "scripts/before_after/diagnose_repeated_gate_crossings.py"
COMPARE = ROOT / "scripts/before_after/compare.py"


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def call(command: list[str]) -> None:
    subprocess.run(command, cwd=ROOT, check=True)


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def run_tracking(period: str, config: dict, config_path: Path) -> Path:
    period_cfg=config["periods"][period]
    input_key = f"{period}_tracks"
    manifest_path = ROOT / period_cfg["clip_manifest"]
    video_manifest = ROOT / period_cfg["video_manifest"]
    video_root = ROOT / period_cfg["video_root"]
    clip_manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    clips = [c for c in clip_manifest.get("clips", []) if c.get("status") != "superseded"]
    media_rows = {r["video_id"]: r for r in read_csv(video_manifest)}
    if not clips:
        raise ValueError(f"No active clips in {manifest_path.relative_to(ROOT)}")
    track_root = ROOT / config["outputs"][input_key]
    track_root.mkdir(parents=True, exist_ok=True)
    model = ROOT / config["weights"]["path"]
    if not model.is_file() or digest(model) != config["weights"]["sha256"]:
        raise ValueError("Configured best.pt missing or SHA-256 mismatch")
    settings = config["tracking"]
    for clip in clips:
        cid = clip["clip_id"]
        if cid not in media_rows:
            raise ValueError(f"No video manifest row for {cid}")
        media = video_root / media_rows[cid]["filename"]
        expected_sha=media_rows[cid].get("sha256")
        if expected_sha and digest(media)!=expected_sha:
            raise ValueError(f"Video SHA-256 mismatch for {cid}")
        duration = float(clip.get("usable_duration_s", clip.get("duration_s", 0)))
        if duration <= 0 or not media.is_file():
            raise ValueError(f"Invalid after/before input for {cid}: {media}, duration={duration}")
        clip_root = track_root / cid
        complete = next((p for p in sorted(clip_root.glob("attempt_*"))
                         if (p/".complete").is_file() and (p/"tracks.csv").is_file()
                         and json.loads((p/"meta.json").read_text()).get("weights_sha256") == config["weights"]["sha256"]), None) if clip_root.exists() else None
        if complete:
            print(f"{cid}: complete, skip ({complete.relative_to(ROOT)})")
            continue
        clip_root.mkdir(parents=True, exist_ok=True)
        n=1
        while (clip_root/f"attempt_{n:03d}").exists():n+=1
        attempt=clip_root/f"attempt_{n:03d}";attempt.mkdir()
        command=[str(PYTHON),"-u","-m","roundabout.detect_track","--video",str(media),"--model",str(model),"--output-dir",str(attempt),
            "--start-seconds","0","--end-seconds",str(duration),"--frame-step",str(settings["frame_step"]),
            "--slice-width",str(settings["tile_width"]),"--slice-height",str(settings["tile_height"]),"--overlap",str(settings["overlap"]),
            "--image-size",str(settings["image_size"]),"--confidence",str(settings["confidence"]),"--nms-iou",str(settings["nms_iou"]),
            "--class-profile","coco","--lost-seconds",str(settings["lost_seconds"]),"--matching-threshold",str(settings["matching_threshold"]),"--device","0","--require-cuda"]
        env=os.environ.copy();env["PYTHONPATH"]=str(ROOT/"src");env["CUDA_VISIBLE_DEVICES"]="0"
        subprocess.run(command,cwd=ROOT,env=env,check=True)
        if not (attempt/".complete").is_file():raise RuntimeError(f"Tracking attempt did not complete: {attempt}")
    video_hashes={}
    for cid,row in media_rows.items():
        p=video_root/row["filename"]
        if p.is_file():video_hashes[str(p.relative_to(ROOT))]=digest(p)
    telemetry_path=ROOT/period_cfg["telemetry_manifest"]
    telemetry_hashes={}
    if telemetry_path.is_file():
        for row in read_csv(telemetry_path):
            p=video_root/row["filename"]
            if p.is_file():
                actual=digest(p)
                if row.get("sha256") and actual!=row["sha256"]:raise ValueError(f"Telemetry SHA-256 mismatch: {p}")
                telemetry_hashes[str(p.relative_to(ROOT))]=actual
    (track_root/"input_hashes.json").write_text(json.dumps({"period":period,"config_sha256":digest(config_path),
        "clip_manifest_sha256":digest(manifest_path),"video_manifest_sha256":digest(video_manifest),
        "telemetry_manifest_sha256":digest(telemetry_path) if telemetry_path.is_file() else None,
        "video_sha256":video_hashes,"telemetry_sha256":telemetry_hashes},ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    return track_root


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--period", choices=("before", "after"), required=True)
    parser.add_argument("--from-tracks", action="store_true", help="Skip detection/tracking and use the prepared track root")
    parser.add_argument("--run-id", default="v1")
    parser.add_argument("--config", default="configs/before_after_v1.yaml")
    args = parser.parse_args()
    config_path = (ROOT / args.config).resolve()
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    if config.get("schema") != "stu_before_after_pipeline_v1":
        raise ValueError("Unsupported before/after configuration schema")
    run_parts = args.run_id.split("/")
    if (args.run_id.startswith("/") or any(part in {"", ".", ".."} for part in run_parts)
            or any(not part.replace("-", "").replace("_", "").isalnum() for part in run_parts)):
        raise ValueError("run-id components may contain only letters, digits, underscore, and hyphen")
    period_root = ROOT / "outputs/task011/runs" / args.period / args.run_id
    period_root.mkdir(parents=True, exist_ok=True)

    if args.period == "before":
        track_root = ((ROOT / config["periods"]["before"]["track_source"]).resolve() if args.from_tracks
                      else run_tracking("before", config, config_path))
    else:
        if args.from_tracks:
            track_root=ROOT/config["outputs"]["after_tracks"]
            if not track_root.is_dir():raise FileNotFoundError(track_root)
        else:
            track_root=run_tracking("after",config,config_path)

    period_cfg=config["periods"][args.period]
    load_vehicle_gates(period_cfg["vehicle_gates"])
    input_hashes = {}
    for clip_dir in sorted(track_root.glob("DJI_*/attempt_001")):
        for name in ("tracks.csv", "meta.json"):
            path = clip_dir / name
            if path.is_file():
                input_hashes[str(path.relative_to(ROOT))] = digest(path)
    source_hashes={}
    manifest_video=ROOT/period_cfg["video_manifest"]
    manifest_telemetry=ROOT/period_cfg["telemetry_manifest"]
    for manifest_path in (ROOT/period_cfg["clip_manifest"],manifest_video,manifest_telemetry):
        if manifest_path.is_file():source_hashes[str(manifest_path.relative_to(ROOT))]=digest(manifest_path)
    for manifest_path in (manifest_video,manifest_telemetry):
        if manifest_path.is_file():
            for row in read_csv(manifest_path):
                p=ROOT/period_cfg["video_root"]/row["filename"]
                if p.is_file():
                    actual=digest(p)
                    if row.get("sha256") and actual!=row["sha256"]:raise ValueError(f"Manifest SHA-256 mismatch: {p}")
                    source_hashes[str(p.relative_to(ROOT))]=actual
    (period_root / "input_hashes.json").write_text(json.dumps({
        "period": args.period, "config": str(config_path.relative_to(ROOT)),
        "config_sha256": digest(config_path), "tracks_sha256": input_hashes,"source_inputs_sha256":source_hashes,
    }, indent=2) + "\n", encoding="utf-8")

    filtered_root = period_root / "filtered"
    if not (filtered_root / "summary.meta.json").is_file():
        pcfg=period_cfg
        call([str(PYTHON), str(FILTER), "--period",args.period,"--config", str(config_path.relative_to(ROOT)),
              "--run-root", str(track_root.relative_to(ROOT)),
              "--clip-manifest",pcfg["clip_manifest"],"--mask-root",pcfg["mask_root"],"--background-root",pcfg["background_root"],
              "--gate-json", pcfg["vehicle_gates"],
              "--ped-gate-json", pcfg["pedestrian_gates"],
              "--output", str(filtered_root.relative_to(ROOT))])
    else:
        print(f"filter stage complete; reusing {filtered_root.relative_to(ROOT)}")

    # PET always runs to a new run-specific directory; the existing 2026-11-13 results remain untouched.
    pet_root = period_root / "pet_dei"
    if not (pet_root / "summary.meta.json").is_file():
        call([str(PYTHON), str(PET), "--period",args.period,"--config", str(config_path.relative_to(ROOT)),
              "--tracks-root", str(filtered_root.relative_to(ROOT)),
              "--v1-root", "outputs/task009/final_pipeline/pet_dei_20261113",
              "--roi-json",config["pet"]["roi_json_by_period"][args.period],
              "--mask-root",config["periods"][args.period]["mask_root"],
              "--background-root",config["periods"][args.period]["background_root"],
              "--output", str(pet_root.relative_to(ROOT))])
    if not (pet_root / "summary.meta.json").is_file():
        raise RuntimeError("PET stage did not produce summary metadata")
    call([str(PYTHON), str(SUPPLEMENT), "--period",args.period,"--config", str(config_path.relative_to(ROOT)),
          "--output-root", str(pet_root.relative_to(ROOT))])
    heatmap_root=period_root/"heatmaps_final_v3"
    if not (heatmap_root/f"{args.period}_heatmaps_manifest.json").is_file():
        call([str(PYTHON),str(HEATMAPS),"--period",args.period,"--config",str(config_path.relative_to(ROOT)),
              "--pet-root",str(pet_root.relative_to(ROOT)),"--output",str(heatmap_root.relative_to(ROOT))])
    if args.period=="before" and not (ROOT/"outputs/task011/repeated_gate_crossings/report.md").is_file():
        call([str(PYTHON),str(REPEAT_DIAG),"--config",str(config_path.relative_to(ROOT))])

    filter_meta = json.loads((filtered_root / "summary.meta.json").read_text(encoding="utf-8"))
    track_summaries = read_csv(filtered_root / "track_filter_summary.csv")
    clip_count = sum(not row["removal_reason"] for row in track_summaries)
    r5_rider_tracks_removed = sum(row["removal_reason"] == "R5_rider" for row in track_summaries)
    traffic = read_csv(filtered_root / "traffic_volume.csv")
    vehicles = [r for r in traffic if r["side"] == "vehicle"]
    vehicle_entry = sum(int(r["count"]) for r in vehicles if r["line_id"].endswith("_in"))
    vehicle_exit = sum(int(r["count"]) for r in vehicles if r["line_id"].endswith("_out"))
    pedestrians = [r for r in traffic if r["side"] == "pedestrian"]
    pedestrian_total = sum(int(r["count"]) + int(r["reverse_count"]) for r in pedestrians)
    # Apply the already-established cross-class duplicate event rule to the 8 vehicle gates.
    sys.path.insert(0, str(ROOT / "scripts/diagnostics"))
    import task009_vehicle_balance_diagnosis as vehicle_dedup
    vehicle_dedup.DUPLICATE_WINDOW_S = float(config["vehicle_volume"]["same_gate_cross_class_deduplication"]["time_seconds_max"])
    vehicle_dedup.DUPLICATE_DISTANCE_PX = float(config["vehicle_volume"]["same_gate_cross_class_deduplication"]["distance_px_max"])
    gates = json.loads((ROOT / config["periods"][args.period]["vehicle_gates"]).read_text(encoding="utf-8"))["clips"]
    tracks = {}
    for clip in sorted(gates):
        for row in read_csv(filtered_root / clip / "tracks.csv"):
            if row["object_class"] in vehicle_dedup.VEHICLE_CLASSES:
                tracks.setdefault(vehicle_dedup.track_key(clip, row["object_class"], row["track_id"]), []).append(row)
    for rows in tracks.values():
        rows.sort(key=lambda row: (int(row["frame_index"]), float(row["timestamp_seconds"])))
    raw_events = [r for r in read_csv(filtered_root / "gate_crossings.csv") if r["line_side"] == "vehicle"]
    geometric_events = [vehicle_dedup.event_geometry(r, tracks, gates) for r in raw_events]
    deduped_events, excluded_vehicle_events, _ = vehicle_dedup.deduplicate_events(geometric_events)
    excluded_path = period_root / "vehicle_duplicate_crossings_excluded.csv"
    if excluded_vehicle_events:
        fields = list(excluded_vehicle_events[0])
        with excluded_path.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fields); writer.writeheader(); writer.writerows(excluded_vehicle_events)
    entry_after_dedup = sum(r["result"] == "count" and r["lane_direction"] == "in" for r in deduped_events)
    exit_after_dedup = sum(r["result"] == "count" and r["lane_direction"] == "out" for r in deduped_events)
    pet_events = read_csv(pet_root / "pet_interactions_v2.csv")
    excluded_events = read_csv(pet_root / "bicycle_motorcycle_duplicates_excluded.csv")
    excluded_ids_r64 = {r["event_id"] for r in excluded_events if r["radius_px"] == "64"}
    pet_r64_all = [r for r in pet_events if r["radius_px"] == "64"]
    pet_r64 = [r for r in pet_r64_all if r["event_id"] not in excluded_ids_r64]
    conflict_threshold=float(config["pet"]["conflict_threshold_seconds"])
    pet_near_all = sum(float(r["pet_seconds"]) < conflict_threshold for r in pet_r64_all)
    pet_near = sum(float(r["pet_seconds"]) < conflict_threshold for r in pet_r64)
    rate = pet_root / "conflict_rate_by_crosswalk_radius.csv"
    rate_all = next(r for r in read_csv(rate) if r["radius_px"] == "64" and r["crosswalk"] == "ALL")
    duration_seconds=sum(float(v) for v in filter_meta["clip_durations_seconds"].values())
    pcfg=config["periods"][args.period]
    manual_exposure=pcfg.get("manual_pedestrian_exposure")
    manual_jaywalking=pcfg.get("manual_jaywalking_count")
    pet_rates=read_csv(rate)
    approach_names={"northwest":"NW","southwest":"SW","east":"E","northeast":"NE"}
    areas={}
    def make_area(entry,exit_,ped_volume,exposure,jaywalk,conflict):
        return {"vehicle_entry":entry,"vehicle_exit":exit_,"vehicle_entry_count":entry,"vehicle_exit_count":exit_,
                "pedestrian_volume":ped_volume,"pedestrian_volume_count":ped_volume,
                "pedestrian_exposure":exposure,"jaywalking_count":jaywalk,
                "jaywalking_rate":jaywalk/exposure if jaywalk is not None and exposure else None,
                "conflict_rate_count":conflict,"conflict_rate":conflict/exposure if conflict is not None and exposure else None,
                "duration_seconds":duration_seconds}
    per_approach={}
    for approach,short in approach_names.items():
        entry=sum(r["result"]=="count" and r["lane_direction"]=="in" and r["approach"]==approach for r in deduped_events)
        exit_=sum(r["result"]=="count" and r["lane_direction"]=="out" and r["approach"]==approach for r in deduped_events)
        gate_id={"northwest":"crosswalk_northwest","southwest":"crosswalk_southwest","east":"crosswalk_east"}.get(approach)
        ped_volume=sum(int(r["count"])+int(r["reverse_count"]) for r in pedestrians if r["line_id"]==gate_id) if gate_id else None
        exposure=int(manual_exposure[short]) if manual_exposure and short in manual_exposure else None
        jaywalk=int(manual_jaywalking[short]) if manual_jaywalking and short in manual_jaywalking else None
        rate_row=next((r for r in pet_rates if r["radius_px"]=="64" and r["crosswalk"]==short),None)
        conflict=int(rate_row["pet_lt_1_5s_count_after_duplicate_exclusion"]) if rate_row else None
        if approach in {"southwest","east","northeast"} or approach=="northwest":
            per_approach[short]=make_area(entry,exit_,ped_volume,exposure,jaywalk,conflict)
    # Whole-site totals use the four gates; north-west crosswalk and west-side approach are before-only units.
    exposure_all=sum(manual_exposure.values()) if manual_exposure else None
    jaywalk_all=sum(manual_jaywalking.values()) if manual_jaywalking else None
    conflict_all=int(next(r["pet_lt_1_5s_count_after_duplicate_exclusion"] for r in pet_rates if r["radius_px"]=="64" and r["crosswalk"]=="ALL"))
    areas["ALL"]=make_area(entry_after_dedup,exit_after_dedup,pedestrian_total,exposure_all,jaywalk_all,conflict_all)
    areas.update({k:v for k,v in per_approach.items() if k in {"SW","NE","E"}})
    if "NW" in per_approach:
        nw=per_approach["NW"]
        areas["NW_CLOSED"]={**nw,"vehicle_entry":None,"vehicle_exit":None,
                            "vehicle_entry_count":None,"vehicle_exit_count":None}
    areas["W_CLOSED"]={"vehicle_entry":None,"vehicle_exit":None,"pedestrian_volume":None,
                        "pedestrian_exposure":None,"jaywalking_count":None,"conflict_rate_count":None,
                        "duration_seconds":duration_seconds}
    summary = {"retained_tracks": clip_count, "vehicle_entry_before_duplicate_exclusion": vehicle_entry,
               "vehicle_exit_before_duplicate_exclusion": vehicle_exit,
               "vehicle_entry_after_duplicate_exclusion": entry_after_dedup,
               "vehicle_exit_after_duplicate_exclusion": exit_after_dedup,
               "vehicle_cross_class_duplicates_excluded": len(excluded_vehicle_events),
               "pedestrian_automatic_count": pedestrian_total,
               "pet_r64_interactions_before_bicycle_motorcycle_exclusion": len(pet_r64_all),
               "pet_r64_lt_1_5s_before_bicycle_motorcycle_exclusion": pet_near_all,
               "bicycle_motorcycle_duplicates_excluded_r64": len(excluded_ids_r64),
               "r5_rider_enabled": bool(config["filters"].get("r5_rider", {}).get("enabled", False)),
               "r5_rider_tracks_removed": r5_rider_tracks_removed,
               "pet_r64_interactions": len(pet_r64), "pet_r64_lt_1_5s": pet_near,
               "conflict_rate_per_100_pedestrians": rate_all["conflict_rate_percent"],
               "poisson_exact_95_ci": [rate_all["poisson_exact_95_lower_percent"], rate_all["poisson_exact_95_upper_percent"]],
               "duration_seconds":duration_seconds,"vehicle_traffic_reporting_range":[entry_after_dedup,exit_after_dedup],
               "areas":areas}
    (period_root / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    metadata={"schema":"stu_before_after_period_run_v1","period":args.period,"run_id":args.run_id,
        "git_dirty":bool(subprocess.check_output(["git","status","--porcelain"],cwd=ROOT,text=True).strip()),
        "git_status_short":subprocess.check_output(["git","status","--short"],cwd=ROOT,text=True).splitlines(),
        "config_path":str(config_path.relative_to(ROOT)),"config_sha256":digest(config_path),
        "source_track_root":str(track_root.relative_to(ROOT)),"source_track_sha256":input_hashes,
        "filter_metadata_sha256":digest(filtered_root/"summary.meta.json"),
        "pet_metadata_sha256":digest(pet_root/"summary.meta.json"),
        "vehicle_gate_sha256":digest(ROOT/config["periods"][args.period]["vehicle_gates"]),
        "pedestrian_gate_sha256":digest(ROOT/config["periods"][args.period]["pedestrian_gates"]),
        "summary":summary}
    (period_root/"summary.meta.json").write_text(json.dumps(metadata,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    report=[f"# TASK-011 {args.period} pipeline checkpoint","",
        f"- Config: `{config_path.relative_to(ROOT)}` (SHA-256 `{digest(config_path)}`).",
        f"- Retained tracks: {clip_count}.",
        f"- Vehicle events: entry {entry_after_dedup}, exit {exit_after_dedup} after cross-class duplicate exclusion; report the range, not a single official value.",
        f"- Automatic pedestrian volume: {pedestrian_total}.",
        f"- R5 rider filter: {'enabled' if summary['r5_rider_enabled'] else 'disabled'}; removed {r5_rider_tracks_removed} person tracks.",
        f"- PET v2 r64 after bicycle/motorcycle exclusion: {len(pet_r64)} interactions, {pet_near} PET<1.5s.",
        f"- Exposure conflict rate: {summary['conflict_rate_per_100_pedestrians']} per 100 (exact Poisson 95% CI {summary['poisson_exact_95_ci']}).","",
        "Vehicle count stage values: raw entry/exit before the established cross-class duplicate rule are shown in `summary.json`; final entry/exit are retained as a range.","",
        "## Output files","", "- `input_hashes.json`, `summary.meta.json`, `summary.json`.",
        "- `filtered/`: retained/removed tracks, gate counts, clip overlays.","- `pet_dei/`: PET events, histograms, rate table, duplicate exclusion list.",
        "- `heatmaps_final_v3/`: cropped local and combined heatmap comparisons with registration diagnostics.",""]
    (period_root/"report.md").write_text("\n".join(report),encoding="utf-8")
    before_summary=ROOT/"outputs/task011/runs/before/v1/summary.json"
    after_summary=ROOT/"outputs/task011/runs/after/v1/summary.json"
    if before_summary.is_file() and after_summary.is_file():
        compare_root=ROOT/"outputs/task011/comparison"/args.run_id
        if not (compare_root/"before_after_comparison.csv").is_file():
            call([str(PYTHON),str(COMPARE),"--config",str(config_path.relative_to(ROOT)),"--before",str(before_summary.relative_to(ROOT)),
                  "--after",str(after_summary.relative_to(ROOT)),"--output",str(compare_root.relative_to(ROOT))])
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if args.period == "before":
        rider_key = "r5_enabled" if summary["r5_rider_enabled"] else "r5_disabled"
        expected = config["regression_expected"][rider_key]
        direct_keys=tuple(key for key in expected if key not in {"conflict_rate_percent", "poisson_exact_95_ci"})
        mismatches = {key: {"expected": expected[key], "actual": summary[key]}
                      for key in direct_keys if summary.get(key) != expected[key]}
        expected_rate=float(expected["conflict_rate_percent"])
        if abs(float(summary["conflict_rate_per_100_pedestrians"])-expected_rate) >= 0.01:
            mismatches["conflict_rate_per_100_pedestrians"]={"expected_rounded":expected_rate,"actual":summary["conflict_rate_per_100_pedestrians"]}
        if "poisson_exact_95_ci" in expected:
            ci=[float(x) for x in summary["poisson_exact_95_ci"]]
            expected_ci=[float(x) for x in expected["poisson_exact_95_ci"]]
            if any(abs(actual-target)>0.02 for actual,target in zip(ci,expected_ci)):
                mismatches["poisson_exact_95_ci"]={"expected_approx":expected_ci,"actual":ci}
        if mismatches:
            (period_root / "regression_mismatch.json").write_text(json.dumps(mismatches, indent=2) + "\n", encoding="utf-8")
            print("REGRESSION MISMATCH; stopping as instructed", json.dumps(mismatches))
            return 10
        print(f"Regression core counts match (R5 {rider_key}); vehicle official reporting remains a 113-173 range.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
