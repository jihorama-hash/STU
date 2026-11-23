"""Post-hoc D-4 precision inside roadway masks, with rider exclusions."""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from roundabout.evaluate_detection import (  # noqa: E402
    build_ignore_ground_truth,
    complete_detection_frames,
    load_validated_detection_artifact,
    normalized_box_row,
)
from roundabout.roadway_precision import spatial_person_precision  # noqa: E402
from roundabout.site_finetune_labels import polygon_from_mask  # noqa: E402

GT_DIR = ROOT / "data/ground_truth/object_track_v2/canonical"
DEFAULT_MASK = ROOT / "data/calibration/by_video/DJI_0482_roadway_mask.png"


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def read_csv(path: Path) -> list[dict[str, str]]:
    import csv

    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--detections", type=Path, required=True)
    parser.add_argument("--mask", type=Path, default=DEFAULT_MASK)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--dilations", type=int, nargs="+", default=[0, 200])
    args = parser.parse_args()
    config_path = args.config.resolve()
    detection_path = args.detections.resolve()
    detection_meta_path = Path(f"{detection_path}.meta.json")
    mask_path = args.mask.resolve()
    output_dir = args.output_dir.resolve()
    if output_dir.exists() and any(output_dir.iterdir()):
        raise FileExistsError(f"Refusing to overwrite roadway D-4 output: {output_dir}")
    if any(radius < 0 for radius in args.dilations):
        parser.error("dilation radii must be non-negative")

    config, detection_meta, raw_detections = load_validated_detection_artifact(
        config_path, detection_path, detection_meta_path
    )
    observations_all = [
        normalized_box_row(row) for row in read_csv(GT_DIR / "gt_observations.csv")
    ]
    observations = [row for row in observations_all if str(row["ignore"]).lower() != "true"]
    ignore_annotations = [
        {**row, "iscrowd": 1, "ignore_reason": "reviewed_ignore_box"}
        for row in observations_all if str(row["ignore"]).lower() == "true"
    ]
    objects = read_csv(GT_DIR / "gt_objects.csv")
    visibility = read_csv(GT_DIR / "gt_visibility_intervals.csv")
    skips = read_csv(GT_DIR / "gt_observation_skips.csv")
    manifest_path = GT_DIR / "ground_truth_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    for name in ("objects", "visibility_intervals", "observations", "observation_skips"):
        rel = manifest["frozen_files"][name]["path"].split("/", 1)[-1]
        frozen_path = GT_DIR / rel
        if sha256(frozen_path) != manifest["frozen_files"][name]["sha256"]:
            raise RuntimeError(f"GT v2 SHA-256 mismatch for {name}: {frozen_path}")

    gt_config = config["ground_truth"]
    grid = list(range(
        int(gt_config["start_frame_index"]),
        int(gt_config["end_frame_index"]) + 1,
        int(gt_config["frame_step"]),
    ))
    expected_frames = sorted(set(grid) | {int(row["frame_index"]) for row in observations})
    detection_frames = {int(frame) for frame in detection_meta["frames"]["indices"]}
    missing = sorted(set(expected_frames) - detection_frames)
    if missing:
        raise RuntimeError(f"Detection artifact omits eligible/grid frames: {missing}")
    generated_ignore, unresolved = build_ignore_ground_truth(
        observations_all, objects, visibility, skips, detection_frames
    )
    ignore_rows = [*ignore_annotations, *generated_ignore]
    complete_frames = set(complete_detection_frames(grid, visibility, observations_all))
    confidence = 0.15
    iou = float(config["matching"]["iou_thresholds"]["official"])
    rider_threshold = float(config["matching"]["rider_inside_vehicle"]["containment_threshold"])
    detections = [normalized_box_row(row) for row in raw_detections]
    results = []
    for radius in args.dilations:
        mask = polygon_from_mask(mask_path, radius) > 0
        results.append({
            "mask_dilation_px": radius,
            **spatial_person_precision(
                observations, detections, complete_frames, confidence, iou,
                mask, ignore_rows, rider_containment=rider_threshold,
            ),
        })

    summary = {
        "schema_version": "task009_roadway_d4_posthoc_v1",
        "evaluation_run_id": config.get("evaluation_run_id", "task009_roadway_d4"),
        "model_weights": detection_meta.get("weights"),
        "source_detection_run": detection_path.parent.relative_to(ROOT).as_posix(),
        "frames": {
            "detection_frames": len(detection_frames),
            "complete_frames": len(complete_frames),
            "complete_frame_indices": sorted(complete_frames),
        },
        "parameters": {
            "confidence": confidence,
            "iou_threshold": iou,
            "person_match": "original per-frame one-to-one matching before spatial filtering",
            "matched_pair_scope": "include TP when matched GT footpoint is inside scope; exclude matched out-of-scope GT pairs",
            "unmatched_fp_scope": "include unmatched prediction when predicted box bottom-center is inside scope",
            "footpoint_pixel_rule": "round coordinates, clip to mask bounds, mask pixel > 0",
            "rider_containment_threshold": rider_threshold,
            "ignore_rule": config["matching"]["ignore_area_overlap"],
            "results_are_posthoc_limitations_only": True,
            "original_D4_decision_is_unchanged": True,
        },
        "results": results,
        "unresolved_ignore_ground_truth_count": len(unresolved),
        "review_status": "computed post-hoc; not a model acceptance gate",
    }
    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / "roadway_d4_summary.json"
    output_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    inputs = [config_path, detection_path, detection_meta_path, mask_path, manifest_path,
              GT_DIR / "gt_objects.csv", GT_DIR / "gt_visibility_intervals.csv",
              GT_DIR / "gt_observations.csv", GT_DIR / "gt_observation_skips.csv"]
    meta = {
        "generated_at_utc": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "git_head": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
        "script": Path(__file__).relative_to(ROOT).as_posix(),
        "script_sha256": sha256(Path(__file__)),
        "input_sha256": {path.relative_to(ROOT).as_posix(): sha256(path) for path in inputs},
        "output_sha256": sha256(output_path),
        "coordinate_system": "source_pixel",
        "unit": "person precision and counts",
        "review_status": summary["review_status"],
    }
    Path(f"{output_path}.meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"output_dir": str(output_dir), "results": results,
                      "complete_frames": len(complete_frames),
                      "unresolved_ignore_ground_truth": len(unresolved)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
