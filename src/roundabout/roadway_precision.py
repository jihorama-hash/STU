"""Spatially scoped person precision for roadway-only diagnostics."""
from __future__ import annotations

from collections import defaultdict
from typing import Any

import numpy as np

from .evaluate_object_track import class_compatible, match_frame


def _point_inside(mask: np.ndarray, x: float, y: float) -> bool:
    ix = min(mask.shape[1] - 1, max(0, round(float(x))))
    iy = min(mask.shape[0] - 1, max(0, round(float(y))))
    return bool(mask[iy, ix])


def _footpoint(row: dict[str, Any], *, ground_truth: bool) -> tuple[float, float]:
    if ground_truth and "foot_x" in row and "foot_y" in row:
        return float(row["foot_x"]), float(row["foot_y"])
    box = row.get("box")
    if box is None:
        box = [row[key] for key in ("x1", "y1", "x2", "y2")]
    return (float(box[0]) + float(box[2])) / 2, float(box[3])


def _ioa(detection: dict[str, Any], ignore: dict[str, Any]) -> float:
    det = detection.get("box") or [detection[key] for key in ("x1", "y1", "x2", "y2")]
    ign = ignore.get("box") or [ignore[key] for key in ("x1", "y1", "x2", "y2")]
    area = max(0.0, float(det[2]) - float(det[0])) * max(0.0, float(det[3]) - float(det[1]))
    if not area:
        return 0.0
    intersection = max(0.0, min(float(det[2]), float(ign[2])) - max(float(det[0]), float(ign[0])))
    intersection *= max(0.0, min(float(det[3]), float(ign[3])) - max(float(det[1]), float(ign[1])))
    return intersection / area


def _ignored_by_region(
    detection: dict[str, Any], ignores: list[dict[str, Any]], frame: int, threshold: float,
) -> bool:
    return any(
        int(row["frame_index"]) == frame
        and class_compatible(str(row["object_class"]), str(detection["object_class"]))
        and _ioa(detection, row) >= threshold
        for row in ignores
    )


def _rider_ratio(
    detection: dict[str, Any], vehicles_by_frame: dict[int, list[dict[str, Any]]], frame: int,
) -> float:
    vehicles = vehicles_by_frame.get(frame, [])
    return max((_ioa(detection, row) for row in vehicles), default=0.0)


def spatial_person_precision(
    ground_truth: list[dict[str, Any]],
    detections: list[dict[str, Any]],
    frames: set[int],
    confidence: float,
    iou_threshold: float,
    scope_mask: np.ndarray,
    ignore_ground_truth: list[dict[str, Any]] | None = None,
    rider_containment: float = 0.5,
) -> dict[str, int | float]:
    """Score person precision after global matching and spatial scope filtering.

    Matched pairs are included or excluded by the matched GT footpoint. Unmatched
    detections are included in the FP scope by their predicted bottom-center.
    Ignore regions are removed before rider exclusions; rider detections are
    excluded only when unmatched and contained by a same-frame two-wheeler GT.
    """
    if scope_mask.ndim != 2:
        raise ValueError("scope_mask must be a two-dimensional binary mask")
    gt_by_frame: dict[int, list[dict[str, Any]]] = defaultdict(list)
    det_by_frame: dict[int, list[dict[str, Any]]] = defaultdict(list)
    vehicle_by_frame: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for row in ground_truth:
        frame = int(row["frame_index"])
        if frame not in frames:
            continue
        obj_class = str(row["object_class"])
        if obj_class == "person":
            gt_by_frame[frame].append(row)
        elif obj_class in {"bicycle", "motorcycle"}:
            vehicle_by_frame[frame].append(row)
    for row in detections:
        frame = int(row["frame_index"])
        if (frame in frames and str(row["object_class"]) == "person"
                and float(row["confidence"]) >= confidence):
            det_by_frame[frame].append(row)

    ignores = ignore_ground_truth or []
    tp = fn = fp_before_rider = rider_excluded = ignored = 0
    out_of_scope_matched_pairs = 0
    for frame in frames:
        gt_rows = gt_by_frame.get(frame, [])
        det_rows = det_by_frame.get(frame, [])
        pairs = match_frame(gt_rows, det_rows, iou_threshold)
        valid_pairs = [
            (gi, di) for gi, di, _ in pairs
            if class_compatible(str(gt_rows[gi]["object_class"]), str(det_rows[di]["object_class"]))
        ]
        matched_gt = {gi for gi, _ in valid_pairs}
        matched_det = {di for _, di in valid_pairs}
        for gi, _ in valid_pairs:
            x, y = _footpoint(gt_rows[gi], ground_truth=True)
            if _point_inside(scope_mask, x, y):
                tp += 1
            else:
                out_of_scope_matched_pairs += 1
        for gi, row in enumerate(gt_rows):
            if gi in matched_gt:
                continue
            x, y = _footpoint(row, ground_truth=True)
            if _point_inside(scope_mask, x, y):
                fn += 1
        for di, row in enumerate(det_rows):
            if di in matched_det:
                continue
            x, y = _footpoint(row, ground_truth=False)
            if not _point_inside(scope_mask, x, y):
                continue
            if _ignored_by_region(row, ignores, frame, iou_threshold):
                ignored += 1
                continue
            fp_before_rider += 1
            if _rider_ratio(row, vehicle_by_frame, frame) >= rider_containment:
                rider_excluded += 1

    fp_after_rider = fp_before_rider - rider_excluded
    precision_before = tp / (tp + fp_before_rider) if tp + fp_before_rider else 0.0
    precision_after = tp / (tp + fp_after_rider) if tp + fp_after_rider else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    return {
        "tp_in_scope": tp,
        "fn_in_scope": fn,
        "fp_in_scope_before_rider": fp_before_rider,
        "rider_fp_excluded": rider_excluded,
        "fp_in_scope_after_rider": fp_after_rider,
        "ignored_fp_in_scope": ignored,
        "out_of_scope_matched_pairs_excluded": out_of_scope_matched_pairs,
        "eligible_gt_in_scope": tp + fn,
        "precision_before_rider": precision_before,
        "precision_after_rider": precision_after,
        "recall_in_scope": recall,
    }
