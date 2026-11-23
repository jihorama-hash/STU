"""Create a fixed-rule visual audit of unmatched R01 person detections."""
from __future__ import annotations

import csv
import hashlib
import json
import math
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

import cv2
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
from roundabout.evaluate_detection import (  # noqa: E402
    build_ignore_ground_truth,
    complete_detection_frames,
    load_validated_detection_artifact,
    normalized_box_row,
)
from roundabout.evaluate_object_track import (  # noqa: E402
    box_iou,
    class_compatible,
    match_frame,
)

VIDEO = ROOT / "data/raw/before/DJI_0482.MP4"
GT_DIR = ROOT / "data/ground_truth/object_track_v2/canonical"
BASE_CONFIG = ROOT / "configs/evaluation_detection_v2.yaml"
BEST_CONFIG = ROOT / "configs/evaluation_detection_v2_site_finetuned.yaml"
BASE_DETECTIONS = ROOT / "outputs/evaluation/task009_r01_baseline_20261112/A/detections.csv"
BEST_DETECTIONS = ROOT / "outputs/evaluation/task009_r01_best_20261112/A/detections.csv"
OUTPUT_ROOT = ROOT / "outputs/task009/d4_unmatched_audit_20261112"
CONFIDENCE = 0.15
MATCH_IOU = 0.5
NEAR_MISS_IOU = 0.3
DUPLICATE_SMALL_BOX_COVERAGE = 0.7
IGNORE_DETECTION_AREA_OVERLAP = 0.5
EXPECTED_D4_FP = {"baseline": 84, "best": 266}
EXPECTED_IGNORED = {"baseline": 4, "best": 38}

AUDIT_FIELDS = [
    "detection_id", "model", "frame_index", "timestamp_seconds", "confidence",
    "x1", "y1", "x2", "y2", "category", "included_in_d4_precision_fp",
    "crop_path", "review_person_gt_missing", "review_not_person",
    "review_uncertain", "review_notes",
]


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def intersection_area(first: list[float], second: list[float]) -> float:
    return max(0.0, min(first[2], second[2]) - max(first[0], second[0])) * max(
        0.0, min(first[3], second[3]) - max(first[1], second[1])
    )


def detection_area(box: list[float]) -> float:
    return max(0.0, box[2] - box[0]) * max(0.0, box[3] - box[1])


def overlaps_ignored_area(
    detection: dict[str, object], ignore_rows: list[dict[str, object]],
) -> bool:
    box = [float(value) for value in detection["box"]]
    area = detection_area(box)
    if area <= 0:
        return False
    frame = int(detection["frame_index"])
    for ignore in ignore_rows:
        if frame != int(ignore["frame_index"]):
            continue
        if not class_compatible(str(ignore["object_class"]), str(detection["object_class"])):
            continue
        ignore_box = [float(value) for value in ignore["box"]]
        if intersection_area(box, ignore_box) / area >= IGNORE_DETECTION_AREA_OVERLAP:
            return True
    return False


def is_duplicate_of_matched_detection(
    detection: dict[str, object], matched_detections: list[dict[str, object]],
) -> bool:
    box = [float(value) for value in detection["box"]]
    area = detection_area(box)
    for matched in matched_detections:
        other = [float(value) for value in matched["box"]]
        other_area = detection_area(other)
        if box_iou(box, other) >= MATCH_IOU:
            return True
        smaller_area = min(area, other_area)
        if smaller_area > 0 and intersection_area(box, other) / smaller_area >= DUPLICATE_SMALL_BOX_COVERAGE:
            return True
    return False


def classify_unmatched(
    detection: dict[str, object],
    matched_detections: list[dict[str, object]],
    person_gt: list[dict[str, object]],
    ignore_rows: list[dict[str, object]],
) -> str:
    """Apply ordered classes: duplicate, near miss, ignored/out-of-scope, other."""
    if is_duplicate_of_matched_detection(detection, matched_detections):
        return "a_tile_duplicate"
    max_person_iou = max(
        (box_iou(detection["box"], row["box"]) for row in person_gt), default=0.0
    )
    if NEAR_MISS_IOU <= max_person_iou < MATCH_IOU:
        return "b_localization_error"
    if overlaps_ignored_area(detection, ignore_rows):
        return "c_ignore_or_out_of_scope_overlap"
    return "d_visual_review"


def load_model_run(
    model_name: str, config_path: Path, detections_path: Path,
    complete_frames: list[int], ignore_rows: list[dict[str, object]],
) -> dict[str, object]:
    _, meta, raw_detections = load_validated_detection_artifact(
        config_path, detections_path, Path(f"{detections_path}.meta.json")
    )
    allowed_frames = set(complete_frames)
    detections = [
        normalized_box_row(row) for row in raw_detections
        if int(row["frame_index"]) in allowed_frames
        and float(row["confidence"]) >= CONFIDENCE
        and class_compatible("person", str(row["object_class"]))
    ]
    observations_all = [
        normalized_box_row(row) for row in read_csv(GT_DIR / "gt_observations.csv")
    ]
    observations = [row for row in observations_all if str(row["ignore"]).lower() != "true"]
    person_gt_by_frame: dict[int, list[dict[str, object]]] = defaultdict(list)
    detections_by_frame: dict[int, list[dict[str, object]]] = defaultdict(list)
    for row in observations:
        if int(row["frame_index"]) in allowed_frames and str(row["object_class"]) == "person":
            person_gt_by_frame[int(row["frame_index"])].append(row)
    for row in detections:
        detections_by_frame[int(row["frame_index"])].append(row)

    audit_rows: list[dict[str, object]] = []
    for frame in sorted(allowed_frames):
        gt_rows = person_gt_by_frame.get(frame, [])
        det_rows = detections_by_frame.get(frame, [])
        pairs = match_frame(gt_rows, det_rows, MATCH_IOU)
        matched_gt = {gt_index for gt_index, _, _ in pairs}
        matched_det = {det_index for _, det_index, _ in pairs}
        matched_detections = [det_rows[index] for index in sorted(matched_det)]
        for detection_index, detection in enumerate(det_rows):
            if detection_index in matched_det:
                continue
            ignored = overlaps_ignored_area(detection, ignore_rows)
            category = classify_unmatched(
                detection, matched_detections, gt_rows, ignore_rows
            )
            audit_rows.append({
                "model": model_name,
                "frame_index": frame,
                "timestamp_seconds": float(detection.get("timestamp_seconds", 0.0)),
                "confidence": float(detection["confidence"]),
                "box": [float(value) for value in detection["box"]],
                "category": category,
                "included_in_d4_precision_fp": not ignored,
                "ignored_by_evaluator": ignored,
            })

    fp_count = sum(bool(row["included_in_d4_precision_fp"]) for row in audit_rows)
    ignored_count = len(audit_rows) - fp_count
    if fp_count != EXPECTED_D4_FP[model_name] or ignored_count != EXPECTED_IGNORED[model_name]:
        raise RuntimeError(
            f"{model_name}: unmatched accounting changed; D4 FP={fp_count}, ignored={ignored_count}"
        )
    return {
        "model": model_name, "metadata": meta, "rows": audit_rows,
        "fp_count": fp_count, "ignored_count": ignored_count,
    }


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def crop_detection(cap: cv2.VideoCapture, row: dict[str, object], target: Path) -> None:
    frame_index = int(row["frame_index"])
    cap.set(cv2.CAP_PROP_POS_FRAMES, frame_index)
    ok, frame = cap.read()
    decoded = int(round(cap.get(cv2.CAP_PROP_POS_FRAMES))) - 1
    if not ok or decoded != frame_index:
        raise RuntimeError(f"Frame seek mismatch at {frame_index}: decoded {decoded}")
    x1, y1, x2, y2 = [float(value) for value in row["box"]]
    box_w, box_h = max(1.0, x2 - x1), max(1.0, y2 - y1)
    margin_x, margin_y = max(32, math.ceil(box_w * 0.5)), max(32, math.ceil(box_h * 0.5))
    left = max(0, math.floor(x1 - margin_x)); top = max(0, math.floor(y1 - margin_y))
    right = min(frame.shape[1], math.ceil(x2 + margin_x)); bottom = min(frame.shape[0], math.ceil(y2 + margin_y))
    crop = frame[top:bottom, left:right].copy()
    cv2.rectangle(crop, (max(0, round(x1) - left), max(0, round(y1) - top)),
                  (min(crop.shape[1] - 1, round(x2) - left),
                   min(crop.shape[0] - 1, round(y2) - top)), (0, 255, 255), 2)
    label = f"{row['detection_id']} conf={float(row['confidence']):.3f} frame={frame_index}"
    cv2.putText(crop, label, (4, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.55,
                (0, 0, 0), 3, cv2.LINE_AA)
    cv2.putText(crop, label, (4, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.55,
                (255, 255, 255), 1, cv2.LINE_AA)
    target.parent.mkdir(parents=True, exist_ok=True)
    if not cv2.imwrite(str(target), crop):
        raise OSError(f"Could not write audit crop: {target}")


def main() -> None:
    if OUTPUT_ROOT.exists() and any(OUTPUT_ROOT.iterdir()):
        raise FileExistsError(f"Refusing to overwrite audit output: {OUTPUT_ROOT}")
    config = yaml.safe_load(BASE_CONFIG.read_text(encoding="utf-8"))
    observations_all = [normalized_box_row(row) for row in read_csv(GT_DIR / "gt_observations.csv")]
    observations = [row for row in observations_all if str(row["ignore"]).lower() != "true"]
    objects = read_csv(GT_DIR / "gt_objects.csv")
    visibility = read_csv(GT_DIR / "gt_visibility_intervals.csv")
    skips = read_csv(GT_DIR / "gt_observation_skips.csv")
    grid_cfg = config["ground_truth"]
    grid = list(range(int(grid_cfg["start_frame_index"]),
                      int(grid_cfg["end_frame_index"]) + 1,
                      int(grid_cfg["frame_step"])))
    complete_frames = complete_detection_frames(grid, visibility, observations_all)
    baseline_meta = json.loads(Path(f"{BASE_DETECTIONS}.meta.json").read_text(encoding="utf-8"))
    detector_frames = {int(frame) for frame in baseline_meta["frames"]["indices"]}
    generated_ignore, unresolved_ignore = build_ignore_ground_truth(
        observations_all, objects, visibility, skips, detector_frames
    )
    explicit_ignore = [
        {**row, "iscrowd": 1, "ignore_reason": "reviewed_ignore_box"}
        for row in observations_all if str(row.get("ignore", "false")).lower() == "true"
    ]
    ignore_rows = [*explicit_ignore, *generated_ignore]

    runs = [
        load_model_run("baseline", BASE_CONFIG, BASE_DETECTIONS, complete_frames, ignore_rows),
        load_model_run("best", BEST_CONFIG, BEST_DETECTIONS, complete_frames, ignore_rows),
    ]
    baseline_frames = set(runs[0]["metadata"]["frames"]["indices"])
    best_frames = set(runs[1]["metadata"]["frames"]["indices"])
    if baseline_frames != best_frames:
        raise RuntimeError("Baseline and best inference frame sets differ")

    if not VIDEO.is_file():
        raise FileNotFoundError(VIDEO)
    OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)
    cap = cv2.VideoCapture(str(VIDEO))
    if not cap.isOpened():
        raise OSError(f"Cannot open video: {VIDEO}")
    summaries = {}
    try:
        for run in runs:
            model = str(run["model"])
            model_dir = OUTPUT_ROOT / model
            crops_dir = model_dir / "crops"
            model_dir.mkdir(parents=True, exist_ok=True)
            category_counts = Counter(str(row["category"]) for row in run["rows"])
            d4_category_counts = Counter(
                str(row["category"]) for row in run["rows"]
                if bool(row["included_in_d4_precision_fp"])
            )
            csv_rows = []
            for index, row in enumerate(run["rows"], start=1):
                detection_id = f"{model}_{index:04d}"
                x1, y1, x2, y2 = row["box"]
                crop_rel = ""
                if row["category"] == "d_visual_review":
                    filename = f"{detection_id}_f{row['frame_index']}_c{row['confidence']:.3f}.jpg"
                    crop_path = crops_dir / filename
                    crop_detection(cap, {**row, "detection_id": detection_id}, crop_path)
                    crop_rel = crop_path.relative_to(OUTPUT_ROOT).as_posix()
                csv_rows.append({
                    "detection_id": detection_id, "model": model,
                    "frame_index": row["frame_index"],
                    "timestamp_seconds": f"{row['timestamp_seconds']:.6f}",
                    "confidence": f"{row['confidence']:.6f}",
                    "x1": f"{x1:.2f}", "y1": f"{y1:.2f}",
                    "x2": f"{x2:.2f}", "y2": f"{y2:.2f}",
                    "category": row["category"],
                    "included_in_d4_precision_fp": row["included_in_d4_precision_fp"],
                    "crop_path": crop_rel,
                    "review_person_gt_missing": "", "review_not_person": "",
                    "review_uncertain": "", "review_notes": "",
                })
            with (model_dir / "audit.csv").open("w", encoding="utf-8", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=AUDIT_FIELDS)
                writer.writeheader(); writer.writerows(csv_rows)
            summaries[model] = {
                "complete_frame_count": len(complete_frames),
                "confidence_floor": CONFIDENCE,
                "geometric_unmatched_count": len(run["rows"]),
                "included_in_d4_precision_fp": run["fp_count"],
                "ignored_by_evaluator": run["ignored_count"],
                "categories_all_unmatched": dict(category_counts),
                "categories_d4_fp_only": dict(d4_category_counts),
                "d_visual_review_crop_count": category_counts.get("d_visual_review", 0),
                "unresolved_ignore_ground_truth_count": len(unresolved_ignore),
            }
    finally:
        cap.release()

    inputs = [VIDEO, BASE_CONFIG, BEST_CONFIG,
              BASE_DETECTIONS, Path(f"{BASE_DETECTIONS}.meta.json"),
              BEST_DETECTIONS, Path(f"{BEST_DETECTIONS}.meta.json"),
              GT_DIR / "ground_truth_manifest.json", GT_DIR / "gt_observations.csv",
              GT_DIR / "gt_objects.csv", GT_DIR / "gt_visibility_intervals.csv",
              GT_DIR / "gt_observation_skips.csv"]
    summary = {
        "schema_version": "task009_r01_d4_unmatched_audit_v1",
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "git_head": __import__("subprocess").check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
        ).strip(),
        "evaluation_scope": {
            "complete_frame_count": len(complete_frames),
            "complete_frames": complete_frames,
            "confidence": CONFIDENCE,
            "gt_match_iou": MATCH_IOU,
            "near_miss_iou_range": [NEAR_MISS_IOU, MATCH_IOU],
            "duplicate_rule": "same-frame matched detection IoU >= 0.5 OR intersection / smaller box area >= 0.70",
            "ignore_rule": "intersection / detection area >= 0.50, matching evaluation v2 ignore semantics",
            "category_priority": ["a_tile_duplicate", "b_localization_error", "c_ignore_or_out_of_scope_overlap", "d_visual_review"],
            "crop_padding": "50% of detection width/height, minimum 32 px each side, clipped to frame",
        },
        "models": summaries,
        "input_sha256": {path.relative_to(ROOT).as_posix(): sha256(path) for path in inputs},
    }
    (OUTPUT_ROOT / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps({"output_root": str(OUTPUT_ROOT), "models": summaries}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
