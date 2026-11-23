"""GPU-free TASK-009 crossing-person baseline supplementary subsets."""
from __future__ import annotations

import csv
import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import cv2

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
from roundabout.evaluate_detection import (  # noqa: E402
    detection_metrics,
    load_validated_detection_artifact,
)

GT_PATH = ROOT / "data/ground_truth/object_track_v2/canonical/gt_observations.csv"
MASK_PATH = ROOT / "data/calibration/by_video/DJI_0482_roadway_mask.png"
CONFIG_PATH = ROOT / "configs/evaluation_detection_v2.yaml"
DET_PATH = ROOT / "outputs/evaluation/r01_detection_only_20261104_02/A/detections.csv"
DET_META = Path(str(DET_PATH) + ".meta.json")
OUT_PATH = ROOT / "outputs/task009/crossing_baseline_supplement.json"
BOUNDARY_IDS = {"P006", "P033", "P007", "P004"}


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def input_file_hashes(paths: list[Path]) -> dict[str, str]:
    """Return project-relative hashes, rejecting a shadowed meta payload."""
    if any(not isinstance(path, Path) for path in paths):
        raise TypeError("input hash entries must be pathlib.Path objects")
    return {str(path.relative_to(ROOT)): sha256(path) for path in paths}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=CONFIG_PATH)
    parser.add_argument("--detections", type=Path, default=DET_PATH)
    parser.add_argument("--output", type=Path, default=OUT_PATH)
    parser.add_argument("--confidences", type=float, nargs="+", default=[0.15, 0.25])
    frame_group = parser.add_mutually_exclusive_group()
    frame_group.add_argument("--frame-list-from", type=Path,
                             help="Restrict scoring to frame indices in a detection meta.json.")
    frame_group.add_argument("--frames", type=int, nargs="+",
                             help="Restrict scoring to these explicit frame indices.")
    args = parser.parse_args()
    config_path = args.config.resolve()
    det_path = args.detections.resolve()
    det_meta_path = Path(f"{det_path}.meta.json")
    out_path = args.output.resolve()
    mask = cv2.imread(str(MASK_PATH), cv2.IMREAD_GRAYSCALE)
    if mask is None:
        raise FileNotFoundError(MASK_PATH)
    gt_all: list[dict[str, str]]
    with GT_PATH.open(encoding="utf-8-sig", newline="") as stream:
        gt_all = list(csv.DictReader(stream))
    gt = [row for row in gt_all if row["object_class"] == "person"
          and row["ignore"].lower() != "true" and row["in_scope"].lower() == "true"]
    in_mask: list[dict[str, str]] = []
    by_object: dict[str, list[dict[str, str]]] = {}
    for row in gt:
        x = min(mask.shape[1] - 1, max(0, round(float(row["foot_x"]))) )
        y = min(mask.shape[0] - 1, max(0, round(float(row["foot_y"]))) )
        if mask[y, x] > 0:
            in_mask.append(row)
            by_object.setdefault(row["gt_object_id"], []).append(row)
    cohort_ids = set(by_object)
    d1 = [row for row in gt if row["gt_object_id"] in cohort_ids]
    d1_without_boundary = [
        row for row in d1 if row["gt_object_id"] not in BOUNDARY_IDS
    ]
    config, detection_metadata, detections = load_validated_detection_artifact(
        config_path, det_path, det_meta_path
    )
    if args.frame_list_from is not None:
        frame_meta = json.loads(args.frame_list_from.read_text(encoding="utf-8"))
        frame_filter = {int(frame) for frame in frame_meta["frames"]["indices"]}
    elif args.frames is not None:
        frame_filter = {int(frame) for frame in args.frames}
    else:
        frame_filter = None
    if frame_filter is not None:
        detections = [row for row in detections if int(row["frame_index"]) in frame_filter]
    rows = []
    subsets = [
        ("foot_in_mask_anchor", in_mask),
        ("D1_any_mask_hit_object_all_anchors", d1),
        ("D1_without_four_boundary_objects", d1_without_boundary),
    ]
    for subset_name, subset in subsets:
        active_subset = [row for row in subset if frame_filter is None
                         or int(row["frame_index"]) in frame_filter]
        frames = {int(row["frame_index"]) for row in active_subset}
        counts = {
            "object_count": len({row["gt_object_id"] for row in active_subset}),
            "anchor_count": len(active_subset),
        }
        for confidence in args.confidences:
            for iou in (0.5, 0.3):
                result = detection_metrics(
                    subset, detections, frames, confidence, iou, classes=("person",)
                )["person"]
                rows.append({
                    "subset": subset_name, **counts,
                    "confidence": confidence, "iou": iou,
                    "tp": result["tp"], "fn": result["fn"],
                    "recall": result["recall"],
                })
    output = {
        "schema_version": "task009_crossing_baseline_supplement_v1",
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "selection": {
            "mask": str(MASK_PATH.relative_to(ROOT)),
            "mask_pixel_rule": "clip(round(foot_x/y), bounds); mask > 0",
            "eligible_gt": "person; ignore=false; in_scope=true",
            "D1_object_count": len(cohort_ids),
            "D1_anchor_count": len(d1),
            "anchor_inside_mask_count": len(in_mask),
            "boundary_excluded_object_ids": sorted(BOUNDARY_IDS),
            "frame_filter": sorted(frame_filter) if frame_filter is not None else None,
            "D1_without_boundary_object_count": len({r['gt_object_id'] for r in d1_without_boundary}),
            "D1_without_boundary_anchor_count": len(d1_without_boundary),
        },
        "metrics": rows,
        "inputs_sha256": input_file_hashes(
            [GT_PATH, MASK_PATH, det_path, det_meta_path, config_path]
        ),
        "detection_run_id": detection_metadata.get("evaluation_run_id"),
        "matching": config["matching"],
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.exists() or Path(str(out_path) + ".meta.json").exists():
        raise FileExistsError(f"Refusing to overwrite crossing score output: {out_path}")
    out_path.write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    meta = {
        "generated_utc": output["created_utc"],
        "code_commit": __import__("subprocess").run(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, check=True,
            capture_output=True, text=True
        ).stdout.strip(),
        "script": str(Path(__file__).relative_to(ROOT)),
        "output_sha256": sha256(out_path),
        "inputs_sha256": output["inputs_sha256"],
        "coordinate_system": "source_pixel",
        "unit": "anchors, recall proportion",
        "review_status": "computed, not manually audited",
    }
    Path(str(out_path) + ".meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps({"selection": output["selection"], "metrics": rows}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
