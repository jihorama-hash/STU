"""Crossing-point PET/DEI with interpolated circular-zone occupancy for TASK-009."""

from __future__ import annotations

import argparse
import csv
from fractions import Fraction
import hashlib
import json
import math
import subprocess
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import cv2
import numpy as np
import yaml
import sys


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts/before_after"))
from calibration_io import normalize_polygon
from pet_scope import DEFAULT_SCOPE, load_pet_scope
CLIPS = tuple(f"DJI_{number:04d}" for number in range(481, 489))
_, _DEFAULT_PERIOD_SCOPE = load_pet_scope(DEFAULT_SCOPE, "before")
CROSSWALKS = dict(_DEFAULT_PERIOD_SCOPE["roi_ids"])
PED_CLASSES = {"person", "bicycle"}
VEH_CLASSES = {"car", "bus", "motorcycle"}
RADII_PX = (32, 64, 96)
MAX_PET_S = 5.0
NEAR_PET_S = 1.5
MIN_ACUTE_ANGLE_DEG = 40.0
DEDUPE_WINDOW_S = 1.0
DEDUPE_DISTANCE_PX = 200.0
GRID_PX = 128.0
FPS = 30000 / 1001
FRAME_STEP = 2
PRIMARY_RADIUS_PX = 64
TIME_RESOLUTION_S = FRAME_STEP / FPS
WILSON_Z95 = 1.959963984540054
V1_ROOT = ROOT / "outputs/task009/final_pipeline/pet_dei_20261113"
ROI_DEFAULT = ROOT / "data/calibration/jaywalk_roi_2026-11-11.json"
TRACKS_DEFAULT = ROOT / "outputs/task009/final_pipeline/filtered_20261113_v2"
OUTPUT_DEFAULT = ROOT / "outputs/task009/final_pipeline/pet_dei_20261113_v2"

EVENT_FIELDS = [
    "event_id", "radius_px", "clip_id", "crosswalk_id", "roi_id",
    "first_track_id", "first_class_name", "first_circle_entry_seconds",
    "first_circle_exit_seconds", "second_track_id", "second_class_name",
    "second_circle_entry_seconds", "second_circle_exit_seconds", "pet_seconds",
    "overlap", "acute_cross_angle_degrees", "intersection_x_px", "intersection_y_px",
    "first_path_intersection_seconds", "second_path_intersection_seconds",
    "near_conflict_pet_lt_1_5s", "duplicate_count_before_merge",
]


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def write_csv(path: Path, rows: list[dict[str, object]], fields: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def read_track_groups(path: Path) -> dict[tuple[str, str], list[dict[str, str]]]:
    required = {"frame_index", "timestamp_seconds", "track_id", "object_class", "foot_x", "foot_y", "roadway_entered"}
    grouped: dict[tuple[str, str], list[dict[str, str]]] = defaultdict(list)
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        missing = required - set(reader.fieldnames or ())
        if missing:
            raise ValueError(f"{path} missing fields: {sorted(missing)}")
        for row in reader:
            cls = row["object_class"]
            if cls in PED_CLASSES and row["roadway_entered"] != "1":
                continue
            if cls not in PED_CLASSES | VEH_CLASSES:
                continue
            grouped[(cls, row["track_id"])].append(row)
    for rows in grouped.values():
        rows.sort(key=lambda row: (int(row["frame_index"]), float(row["timestamp_seconds"])))
    return grouped


def point_in_polygon(x: float, y: float, polygon: list[list[float]]) -> bool:
    inside = False
    j = len(polygon) - 1
    for i in range(len(polygon)):
        xi, yi = polygon[i]
        xj, yj = polygon[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-9) + xi:
            inside = not inside
        j = i
    return inside


def intersect_segments(a: np.ndarray, b: np.ndarray, c: np.ndarray, d: np.ndarray):
    """Return fractions on AB/CD and the point; collinear overlaps have no unique crossing."""
    r = b - a
    s = d - c
    denominator = float(r[0] * s[1] - r[1] * s[0])
    if abs(denominator) < 1e-9:
        return None
    delta = c - a
    t = float((delta[0] * s[1] - delta[1] * s[0]) / denominator)
    u = float((delta[0] * r[1] - delta[1] * r[0]) / denominator)
    epsilon = 1e-9
    if -epsilon <= t <= 1 + epsilon and -epsilon <= u <= 1 + epsilon:
        point = a + t * r
        return min(1.0, max(0.0, t)), min(1.0, max(0.0, u)), point
    return None


def folded_cross_angle(v1: np.ndarray, v2: np.ndarray) -> float | None:
    n1 = float(np.linalg.norm(v1))
    n2 = float(np.linalg.norm(v2))
    if n1 == 0 or n2 == 0:
        return None
    cosine = min(1.0, max(-1.0, float(np.dot(v1, v2) / (n1 * n2))))
    theta = math.degrees(math.acos(cosine))
    return min(theta, 180.0 - theta)


def pet_from_occupancy_intervals(ped_interval: tuple[float, float],
                                 veh_interval: tuple[float, float]) -> tuple[float, bool, str]:
    """Return PET, overlap flag, and which road user entered the circle first."""
    ped_start, ped_end = ped_interval
    veh_start, veh_end = veh_interval
    overlap = max(ped_start, veh_start) <= min(ped_end, veh_end) + 1e-9
    if overlap:
        return 0.0, True, "pedestrian" if ped_start <= veh_start else "vehicle"
    if ped_start <= veh_start:
        return veh_start - ped_end, False, "pedestrian"
    return ped_start - veh_end, False, "vehicle"


def segment_circle_interval(a: np.ndarray, b: np.ndarray, center: np.ndarray, radius: float):
    """Return the clipped [0,1] segment fractions inside a circle, or None."""
    delta = b - a
    relative = a - center
    aa = float(np.dot(delta, delta))
    cc = float(np.dot(relative, relative) - radius * radius)
    if aa < 1e-12:
        return (0.0, 1.0) if cc <= 0 else None
    bb = 2.0 * float(np.dot(relative, delta))
    discriminant = bb * bb - 4.0 * aa * cc
    if discriminant < -1e-8:
        return None
    root = math.sqrt(max(0.0, discriminant))
    enter = (-bb - root) / (2.0 * aa)
    exit_ = (-bb + root) / (2.0 * aa)
    lo = max(0.0, enter)
    hi = min(1.0, exit_)
    if lo <= hi + 1e-9:
        return max(0.0, lo), min(1.0, hi)
    return None


def circle_occupancy_intervals(
    rows: list[dict[str, str]], center: np.ndarray, radius: float
) -> list[tuple[float, float]]:
    intervals: list[tuple[float, float]] = []
    for before, after in zip(rows, rows[1:]):
        t0 = float(before["timestamp_seconds"])
        t1 = float(after["timestamp_seconds"])
        if t1 <= t0:
            continue
        a = np.array([float(before["foot_x"]), float(before["foot_y"])])
        b = np.array([float(after["foot_x"]), float(after["foot_y"])])
        fractions = segment_circle_interval(a, b, center, radius)
        if fractions is None:
            continue
        lo, hi = fractions
        intervals.append((t0 + lo * (t1 - t0), t0 + hi * (t1 - t0)))
    if not intervals:
        return []
    intervals.sort()
    merged = [intervals[0]]
    for start, end in intervals[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end + 1e-6:
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return merged


def interval_at_crossing(
    intervals: list[tuple[float, float]], crossing_time: float
) -> tuple[float, float] | None:
    for start, end in intervals:
        if start - 1e-6 <= crossing_time <= end + 1e-6:
            return start, end
    return None


def build_track_segments(
    grouped: dict[tuple[str, str], list[dict[str, str]]],
    polygon: list[list[float]],
) -> tuple[dict[tuple[str, str], list[dict[str, object]]], dict[tuple[int, int], list[tuple[tuple[str, str], int]]]]:
    xs = [float(point[0]) for point in polygon]
    ys = [float(point[1]) for point in polygon]
    roi_bounds = (min(xs), min(ys), max(xs), max(ys))
    segments_by_track: dict[tuple[str, str], list[dict[str, object]]] = {}
    cell_index: dict[tuple[int, int], list[tuple[tuple[str, str], int]]] = defaultdict(list)
    for track_key, rows in grouped.items():
        # Match v1's ROI membership gate: a track must have at least one observed foot point in the ROI.
        if not any(point_in_polygon(float(row["foot_x"]), float(row["foot_y"]), polygon) for row in rows):
            continue
        track_segments: list[dict[str, object]] = []
        for index, (before, after) in enumerate(zip(rows, rows[1:])):
            t0 = float(before["timestamp_seconds"])
            t1 = float(after["timestamp_seconds"])
            if t1 <= t0:
                continue
            a = np.array([float(before["foot_x"]), float(before["foot_y"])])
            b = np.array([float(after["foot_x"]), float(after["foot_y"])])
            min_x, max_x = min(a[0], b[0]), max(a[0], b[0])
            min_y, max_y = min(a[1], b[1]), max(a[1], b[1])
            if max_x < roi_bounds[0] or min_x > roi_bounds[2] or max_y < roi_bounds[1] or min_y > roi_bounds[3]:
                continue
            seg = {"a": a, "b": b, "t0": t0, "t1": t1, "row_index": index}
            seg_index = len(track_segments)
            track_segments.append(seg)
            cell_x0 = math.floor(min_x / GRID_PX)
            cell_x1 = math.floor(max_x / GRID_PX)
            cell_y0 = math.floor(min_y / GRID_PX)
            cell_y1 = math.floor(max_y / GRID_PX)
            for cell_x in range(cell_x0, cell_x1 + 1):
                for cell_y in range(cell_y0, cell_y1 + 1):
                    cell_index[(cell_x, cell_y)].append((track_key, seg_index))
        if track_segments:
            segments_by_track[track_key] = track_segments
    return segments_by_track, cell_index


def intersections_for_roi(
    clip_id: str,
    roi_id: str,
    polygon: list[list[float]],
    grouped: dict[tuple[str, str], list[dict[str, str]]],
) -> list[dict[str, object]]:
    segments_by_track, cell_index = build_track_segments(grouped, polygon)
    ped_segments = [(key, idx, seg) for key, segments in segments_by_track.items()
                    if key[0] in PED_CLASSES for idx, seg in enumerate(segments)]
    veh_segments = [(key, idx, seg) for key, segments in segments_by_track.items()
                    if key[0] in VEH_CLASSES for idx, seg in enumerate(segments)]
    veh_lookup = {(key, idx): seg for key, idx, seg in veh_segments}
    roi_intersections: list[dict[str, object]] = []
    seen_segment_pairs: set[tuple[tuple[str, str], int, tuple[str, str], int]] = set()
    for ped_key, ped_index, ped_segment in ped_segments:
        a = ped_segment["a"]
        b = ped_segment["b"]
        min_x, max_x = min(a[0], b[0]), max(a[0], b[0])
        min_y, max_y = min(a[1], b[1]), max(a[1], b[1])
        candidates: set[tuple[tuple[str, str], int]] = set()
        for cell_x in range(math.floor(min_x / GRID_PX), math.floor(max_x / GRID_PX) + 1):
            for cell_y in range(math.floor(min_y / GRID_PX), math.floor(max_y / GRID_PX) + 1):
                candidates.update(cell_index.get((cell_x, cell_y), ()))
        for veh_key, veh_index in candidates:
            if veh_key[0] not in VEH_CLASSES or veh_key == ped_key:
                continue
            identity = (ped_key, ped_index, veh_key, veh_index)
            if identity in seen_segment_pairs:
                continue
            seen_segment_pairs.add(identity)
            veh_segment = veh_lookup[(veh_key, veh_index)]
            c = veh_segment["a"]
            d = veh_segment["b"]
            # Segment AABB check before exact geometry.
            if max(min_x, min(c[0], d[0])) > min(max_x, max(c[0], d[0])) + 1e-9:
                continue
            if max(min_y, min(c[1], d[1])) > min(max_y, max(c[1], d[1])) + 1e-9:
                continue
            hit = intersect_segments(a, b, c, d)
            if hit is None:
                continue
            ped_fraction, veh_fraction, point = hit
            if not point_in_polygon(float(point[0]), float(point[1]), polygon):
                continue
            angle = folded_cross_angle(b - a, d - c)
            if angle is None or angle + 1e-9 < MIN_ACUTE_ANGLE_DEG:
                continue
            ped_time = float(ped_segment["t0"]) + ped_fraction * (float(ped_segment["t1"]) - float(ped_segment["t0"]))
            veh_time = float(veh_segment["t0"]) + veh_fraction * (float(veh_segment["t1"]) - float(veh_segment["t0"]))
            roi_intersections.append({
                "clip_id": clip_id,
                "roi_id": roi_id,
                "crosswalk_id": CROSSWALKS[roi_id],
                "ped_track_key": ped_key,
                "veh_track_key": veh_key,
                "ped_crossing_time": ped_time,
                "veh_crossing_time": veh_time,
                "cross_angle_degrees": angle,
                "intersection_x_px": float(point[0]),
                "intersection_y_px": float(point[1]),
            })
    return roi_intersections


def event_at_radius(
    crossing: dict[str, object],
    grouped: dict[tuple[str, str], list[dict[str, str]]],
    radius: int,
    occupancy_cache: dict[tuple[tuple[str, str], int, float, float], list[tuple[float, float]]],
) -> dict[str, object] | None:
    center = np.array([float(crossing["intersection_x_px"]), float(crossing["intersection_y_px"])])
    ped_key = crossing["ped_track_key"]
    veh_key = crossing["veh_track_key"]
    ped_cache_key = (ped_key, radius, float(center[0]), float(center[1]))
    veh_cache_key = (veh_key, radius, float(center[0]), float(center[1]))
    if ped_cache_key not in occupancy_cache:
        occupancy_cache[ped_cache_key] = circle_occupancy_intervals(grouped[ped_key], center, radius)
    if veh_cache_key not in occupancy_cache:
        occupancy_cache[veh_cache_key] = circle_occupancy_intervals(grouped[veh_key], center, radius)
    ped_interval = interval_at_crossing(occupancy_cache[ped_cache_key], float(crossing["ped_crossing_time"]))
    veh_interval = interval_at_crossing(occupancy_cache[veh_cache_key], float(crossing["veh_crossing_time"]))
    if ped_interval is None or veh_interval is None:
        return None
    ped_start, ped_end = ped_interval
    veh_start, veh_end = veh_interval
    pet, overlap, first_road_user = pet_from_occupancy_intervals(ped_interval, veh_interval)
    if pet < -1e-8 or pet > MAX_PET_S + 1e-9:
        return None
    if first_road_user == "pedestrian":
        first_key, first_class, first_interval = ped_key, ped_key[0], ped_interval
        second_key, second_class, second_interval = veh_key, veh_key[0], veh_interval
        first_cross, second_cross = crossing["ped_crossing_time"], crossing["veh_crossing_time"]
    else:
        first_key, first_class, first_interval = veh_key, veh_key[0], veh_interval
        second_key, second_class, second_interval = ped_key, ped_key[0], ped_interval
        first_cross, second_cross = crossing["veh_crossing_time"], crossing["ped_crossing_time"]
    return {
        "radius_px": radius,
        "clip_id": crossing["clip_id"],
        "crosswalk_id": crossing["crosswalk_id"],
        "roi_id": crossing["roi_id"],
        "first_track_id": first_key[1],
        "first_class_name": first_class,
        "first_circle_entry_seconds": first_interval[0],
        "first_circle_exit_seconds": first_interval[1],
        "second_track_id": second_key[1],
        "second_class_name": second_class,
        "second_circle_entry_seconds": second_interval[0],
        "second_circle_exit_seconds": second_interval[1],
        "pet_seconds": max(0.0, pet),
        "overlap": overlap,
        "acute_cross_angle_degrees": crossing["cross_angle_degrees"],
        "intersection_x_px": crossing["intersection_x_px"],
        "intersection_y_px": crossing["intersection_y_px"],
        "first_path_intersection_seconds": first_cross,
        "second_path_intersection_seconds": second_cross,
        "duplicate_count_before_merge": 1,
    }


def deduplicate(events: list[dict[str, object]]) -> list[dict[str, object]]:
    clusters: list[list[dict[str, object]]] = []
    for event in sorted(events, key=lambda row: (str(row["clip_id"]), float(row["second_circle_entry_seconds"]))):
        cluster = None
        for candidate_cluster in clusters:
            if event["clip_id"] != candidate_cluster[0]["clip_id"]:
                continue
            if float(event["second_circle_entry_seconds"]) - max(float(item["second_circle_entry_seconds"]) for item in candidate_cluster) > DEDUPE_WINDOW_S:
                continue
            if any(math.hypot(float(event["intersection_x_px"]) - float(item["intersection_x_px"]),
                              float(event["intersection_y_px"]) - float(item["intersection_y_px"])) <= DEDUPE_DISTANCE_PX
                   for item in candidate_cluster):
                cluster = candidate_cluster
                break
        if cluster is None:
            clusters.append([event])
        else:
            cluster.append(event)
    result = []
    for cluster in clusters:
        keeper = dict(min(cluster, key=lambda row: float(row["pet_seconds"])))
        keeper["duplicate_count_before_merge"] = len(cluster)
        result.append(keeper)
    return sorted(result, key=lambda row: (int(row["radius_px"]), str(row["clip_id"]),
                                          str(row["crosswalk_id"]), float(row["second_circle_entry_seconds"])))


def summarize(events: list[dict[str, object]], radius: int) -> list[dict[str, object]]:
    rows = []
    for roi_id, crosswalk in [*[(key, value) for key, value in CROSSWALKS.items()], ("ALL", "ALL")]:
        subset = [event for event in events if int(event["radius_px"]) == radius
                  and (roi_id == "ALL" or event["roi_id"] == roi_id)]
        denominator = len(subset)
        numerator = sum(float(event["pet_seconds"]) < NEAR_PET_S for event in subset)
        lower, upper = wilson(numerator, denominator)
        pets = [float(event["pet_seconds"]) for event in subset]
        rows.append({
            "radius_px": radius,
            "crosswalk": crosswalk,
            "interaction_count_pet_le_5s": denominator,
            "pet_lt_1_5s_count": numerator,
            "dei_percent": round(100 * numerator / denominator, 3) if denominator else "",
            "wilson_95_lower_percent": round(100 * lower, 3) if lower is not None else "",
            "wilson_95_upper_percent": round(100 * upper, 3) if upper is not None else "",
            "overlap_count": sum(bool(event["overlap"]) for event in subset),
            "pet_median_seconds": round(float(np.median(pets)), 3) if pets else "",
            "pet_mean_seconds": round(float(np.mean(pets)), 3) if pets else "",
        })
    return rows


def wilson(successes: int, total: int) -> tuple[float | None, float | None]:
    if total == 0:
        return None, None
    p = successes / total
    z2 = WILSON_Z95 * WILSON_Z95
    denom = 1 + z2 / total
    center = (p + z2 / (2 * total)) / denom
    margin = WILSON_Z95 * math.sqrt(p * (1 - p) / total + z2 / (4 * total * total)) / denom
    return max(0.0, center - margin), min(1.0, center + margin)


def histogram_rows(events: list[dict[str, object]]) -> list[dict[str, object]]:
    edges = np.arange(0, MAX_PET_S + 0.5 + 1e-9, 0.5)
    counts, edges = np.histogram([float(row["pet_seconds"]) for row in events], bins=edges)
    return [{"bin_start_seconds": round(float(edges[i]), 3), "bin_end_seconds": round(float(edges[i + 1]), 3),
             "event_count": int(counts[i]), "bin_label": f"{edges[i]:.1f}-{edges[i+1]:.1f}"}
            for i in range(len(counts))]


def draw_histogram(path: Path, rows: list[dict[str, object]], title: str) -> None:
    width, height = 1400, 760
    image = np.full((height, width, 3), 255, np.uint8)
    left, right, top, bottom = 110, width - 55, 105, height - 120
    cv2.putText(image, title, (left, 55), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (15, 15, 15), 2, cv2.LINE_AA)
    max_count = max([int(row["event_count"]) for row in rows] + [1])
    cv2.line(image, (left, top), (left, bottom), (25, 25, 25), 2)
    cv2.line(image, (left, bottom), (right, bottom), (25, 25, 25), 2)
    slot = (right - left) / max(1, len(rows))
    for index, row in enumerate(rows):
        count = int(row["event_count"])
        bar_h = int((bottom - top - 35) * count / max_count)
        x1 = int(left + index * slot + slot * 0.12)
        x2 = int(left + (index + 1) * slot - slot * 0.12)
        cv2.rectangle(image, (x1, bottom - bar_h), (x2, bottom), (40, 95, 225), -1)
        cv2.putText(image, str(count), (x1, max(top + 20, bottom - bar_h - 10)), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (20, 20, 20), 1, cv2.LINE_AA)
        cv2.putText(image, str(row["bin_label"]), (x1 - 2, bottom + 35), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (20, 20, 20), 1, cv2.LINE_AA)
    cv2.putText(image, "PET (seconds, 0.5 s bins)", (width // 2 - 180, height - 25), cv2.FONT_HERSHEY_SIMPLEX, 0.75, (20, 20, 20), 2, cv2.LINE_AA)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not cv2.imwrite(str(path), image):
        raise OSError(f"Could not write histogram: {path}")


def write_heatmaps(events: list[dict[str, object]], output: Path,
                   background_root: Path | None = None) -> list[str]:
    paths = []
    primary_radius = PRIMARY_RADIUS_PX
    for clip in CLIPS:
        background_path = (background_root or ROOT / "outputs/task009/roi_preparation_20261111") / f"{clip}_mid_source.png"
        background = cv2.imread(str(background_path))
        if background is None:
            raise FileNotFoundError(background_path)
        clip_events = [row for row in events if row["clip_id"] == clip and int(row["radius_px"]) == primary_radius]
        groups = [
            ("pet_lt_1_5s", [row for row in clip_events if float(row["pet_seconds"]) < NEAR_PET_S]),
            ("interactions_pet_le_5s", clip_events),
        ]
        for label, rows in groups:
            density = np.zeros(background.shape[:2], dtype=np.float32)
            for row in rows:
                x = min(density.shape[1] - 1, max(0, round(float(row["intersection_x_px"]))))
                y = min(density.shape[0] - 1, max(0, round(float(row["intersection_y_px"]))))
                cv2.circle(density, (x, y), 1, 1.0, -1)
            density = cv2.GaussianBlur(density, (0, 0), 35)
            if float(density.max()) > 0:
                normalized = np.uint8(np.clip(density / density.max() * 255, 0, 255))
                color = cv2.applyColorMap(normalized, cv2.COLORMAP_JET)
                alpha = (normalized.astype(np.float32) / 255.0 * 0.72)[..., None]
                composite = np.uint8(background * (1 - alpha) + color * alpha)
            else:
                composite = background.copy()
            path = output / "heatmaps_r64" / f"{clip}_{label}.jpg"
            path.parent.mkdir(parents=True, exist_ok=True)
            if not cv2.imwrite(str(path), composite, [cv2.IMWRITE_JPEG_QUALITY, 92]):
                raise OSError(f"Could not write heatmap: {path}")
            paths.append(str(path.relative_to(ROOT)))
    return paths


def run() -> dict[str, object]:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--period", choices=("before", "after"), default="before")
    parser.add_argument("--config", default="configs/before_after_v1.yaml")
    parser.add_argument("--roi-config", default=DEFAULT_SCOPE)
    parser.add_argument("--tracks-root", default=str(TRACKS_DEFAULT.relative_to(ROOT)))
    parser.add_argument("--roi-json", default=None)
    parser.add_argument("--mask-root", default=None)
    parser.add_argument("--background-root", default=None)
    parser.add_argument("--v1-root", default=str(V1_ROOT.relative_to(ROOT)))
    parser.add_argument("--output", default=str(OUTPUT_DEFAULT.relative_to(ROOT)))
    args = parser.parse_args()
    config_path = (ROOT / args.config).resolve()
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    scope_config, period_scope = load_pet_scope(args.roi_config, args.period)
    global CROSSWALKS
    CROSSWALKS = dict(period_scope["roi_ids"])
    pet_config = config["pet"]
    global RADII_PX, PRIMARY_RADIUS_PX, MAX_PET_S, NEAR_PET_S, MIN_ACUTE_ANGLE_DEG, DEDUPE_WINDOW_S, DEDUPE_DISTANCE_PX, PED_CLASSES, VEH_CLASSES, FRAME_STEP, FPS, TIME_RESOLUTION_S
    RADII_PX = tuple(int(v) for v in pet_config["radii_px"])
    PRIMARY_RADIUS_PX = int(pet_config["primary_radius_px"])
    MAX_PET_S = float(pet_config["pet_seconds_max"])
    NEAR_PET_S = float(pet_config["conflict_threshold_seconds"])
    MIN_ACUTE_ANGLE_DEG = float(pet_config["crossing_angle_folded_degrees_min"])
    DEDUPE_WINDOW_S = float(pet_config["merge"]["time_seconds"])
    DEDUPE_DISTANCE_PX = float(pet_config["merge"]["distance_px"])
    FRAME_STEP = int(config["tracking"]["frame_step"])
    fps_text=str(config["tracking"]["fps"])
    FPS=float(Fraction(fps_text))
    TIME_RESOLUTION_S=FRAME_STEP/FPS
    PED_CLASSES = set(config["filters"]["classes"]["pedestrian"])
    VEH_CLASSES = set(config["filters"]["classes"]["vehicle"])
    tracks_root = (ROOT / args.tracks_root).resolve()
    period_config = config["periods"][args.period]
    roi_path = (ROOT / (args.roi_json or pet_config["roi_json_by_period"][args.period])).resolve()
    mask_root = (ROOT / (args.mask_root or period_config["mask_root"])).resolve()
    background_root = (ROOT / (args.background_root or period_config["background_root"])).resolve()
    v1_root = (ROOT / args.v1_root).resolve()
    output = (ROOT / args.output).resolve()
    if output.exists():
        raise FileExistsError(f"Refusing to overwrite v2 output: {output}")
    if args.period == "before" and not v1_root.is_dir():
        raise FileNotFoundError(v1_root)
    roi_data = json.loads(roi_path.read_text(encoding="utf-8"))
    if roi_data.get("schema") != "stu_jaywalk_roi_v1":
        raise ValueError(f"Unsupported ROI schema: {roi_data.get('schema')}")
    if args.period == "after" and roi_data.get("analysis_ready") is False:
        raise ValueError("After ROI is a review draft; scale/boundary/frame alignment require review")
    for clip_data in roi_data["clips"].values():
        for polygon_data in clip_data["polygons"].values():
            if "buffered" in polygon_data and "2.0" in polygon_data["buffered"]:
                polygon_data["buffered"]["2.0"] = normalize_polygon(polygon_data["buffered"]["2.0"])
    global CLIPS
    CLIPS = tuple(clip for clip in roi_data["clips"] if clip in config.get("periods", {}).get(args.period, {}).get("clip_ids", roi_data["clips"]))
    input_hashes = {str(roi_path.relative_to(ROOT)): sha256(roi_path)}
    v1_summary = {}
    if args.period == "before":
        v1_summary_path = v1_root / "pet_dei_by_crosswalk.csv"
        v1_summary = {row["crosswalk"]: row for row in csv.DictReader(v1_summary_path.open(encoding="utf-8-sig", newline=""))}
        v1_meta = v1_root / "summary.meta.json"
        input_hashes[str(v1_summary_path.relative_to(ROOT))] = sha256(v1_summary_path)
        input_hashes[str(v1_meta.relative_to(ROOT))] = sha256(v1_meta)
    filtered_meta_path = tracks_root / "summary.meta.json"
    if filtered_meta_path.is_file():
        input_hashes[str(filtered_meta_path.relative_to(ROOT))] = sha256(filtered_meta_path)

    all_events: list[dict[str, object]] = []
    raw_intersection_counts = {radius: 0 for radius in RADII_PX}
    for clip in CLIPS:
        tracks_path = tracks_root / clip / "tracks.csv"
        if not tracks_path.is_file():
            raise FileNotFoundError(tracks_path)
        input_hashes[str(tracks_path.relative_to(ROOT))] = sha256(tracks_path)
        grouped = read_track_groups(tracks_path)
        clip_roi = roi_data["clips"][clip]["polygons"]
        for roi_id in CROSSWALKS:
            polygon = clip_roi[roi_id]["buffered"]["2.0"]
            intersections = intersections_for_roi(clip, roi_id, polygon, grouped)
            occupancy_cache: dict[tuple[tuple[str, str], int, float, float], list[tuple[float, float]]] = {}
            for intersection in intersections:
                for radius in RADII_PX:
                    event = event_at_radius(intersection, grouped, radius, occupancy_cache)
                    if event is not None:
                        raw_intersection_counts[radius] += 1
                        all_events.append(event)
        mask_id = "DJI_0483_Cut" if args.period == "before" and clip == "DJI_0483" else clip
        mask_path = mask_root / f"{mask_id}_roadway_mask.png"
        input_hashes[str(mask_path.relative_to(ROOT))] = sha256(mask_path)
    events = []
    for radius in RADII_PX:
        events.extend(deduplicate([row for row in all_events if int(row["radius_px"]) == radius]))
    events.sort(key=lambda row: (int(row["radius_px"]), str(row["clip_id"]),
                                 str(row["crosswalk_id"]), float(row["second_circle_entry_seconds"])))
    for event_id, event in enumerate(events, start=1):
        event["event_id"] = f"PETV2{event_id:06d}"
        for key in ("first_circle_entry_seconds", "first_circle_exit_seconds", "second_circle_entry_seconds",
                    "second_circle_exit_seconds", "pet_seconds", "first_path_intersection_seconds",
                    "second_path_intersection_seconds", "intersection_x_px", "intersection_y_px"):
            event[key] = round(float(event[key]), 6)
        event["acute_cross_angle_degrees"] = round(float(event["acute_cross_angle_degrees"]), 3)
        event["overlap"] = str(bool(event["overlap"]))
        event["near_conflict_pet_lt_1_5s"] = float(event["pet_seconds"]) < NEAR_PET_S

    output.mkdir(parents=True)
    write_csv(output / "pet_interactions_v2.csv", events, EVENT_FIELDS)
    v2_summary = []
    for radius in RADII_PX:
        v2_summary.extend(summarize(events, radius))
        dist = histogram_rows([event for event in events if int(event["radius_px"]) == radius])
        write_csv(output / f"pet_distribution_r{radius}px.csv", dist, list(dist[0]))
        draw_histogram(output / f"pet_distribution_r{radius}px.png", dist,
                       f"Crossing-point PET distribution (radius={radius}px, PET <= 5s)")
    write_csv(output / "pet_dei_v2_by_crosswalk_radius.csv", v2_summary, list(v2_summary[0]))
    comparison_rows = build_comparison(v1_summary, v2_summary) if args.period == "before" else []
    if comparison_rows:
        write_csv(output / "v1_v2_comparison_by_crosswalk.csv", comparison_rows, list(comparison_rows[0]))
    heatmaps = write_heatmaps(events, output, background_root)
    report = (build_report(events, v1_summary, v2_summary, comparison_rows, raw_intersection_counts)
              if args.period == "before" else build_after_report(events, v2_summary, raw_intersection_counts))
    (output / "report.md").write_text(report, encoding="utf-8")

    script_path = Path(__file__).resolve()
    for clip in CLIPS:
        bg = background_root / f"{clip}_mid_source.png"
        input_hashes[str(bg.relative_to(ROOT))] = sha256(bg)
    meta = {
        "schema": "stu_task009_crossing_point_pet_dei_v2",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "git_head": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
        "git_dirty": bool(subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT, text=True).strip()),
        "git_status_short": subprocess.check_output(["git", "status", "--short"], cwd=ROOT, text=True).splitlines(),
        "script": str(script_path.relative_to(ROOT)),
        "script_sha256": sha256(script_path),
        "pipeline_config": {"path": str(config_path.relative_to(ROOT)), "sha256": sha256(config_path)},
        "pet_scope_config": {"path": args.roi_config, "sha256": sha256(ROOT / args.roi_config)},
        "comparison_scope": scope_config["comparison"],
        "period": args.period,
        "input_track_root": str(tracks_root.relative_to(ROOT)),
        "v1_result_root": str(v1_root.relative_to(ROOT)),
        "input_sha256": input_hashes,
        "user_confirmed_weights_sha256": "10773da96cfcd6c87cf4fe61ca324ec866fd7ca2a56e56a8e2f02f8ca5369c91",
        "method": {
            "crossing": "intersecting line segments of roadway-entered pedestrian-side and vehicle-side foot-point paths inside the same 2m-expanded crosswalk polygon; no segment intersection means no interaction",
            "circle_radii_px": list(RADII_PX),
            "radius_scale_note": "64px is approximately 1m, tentative scale only",
            "circle_entry_exit": "linear interpolation between consecutive sampled foot positions and timestamps",
            "pet": "later circle-entry minus earlier circle-exit; overlap inside circle becomes PET=0 and overlap=true",
            "acute_angle_filter_degrees": {"folding": "min(theta, 180-theta)", "minimum": MIN_ACUTE_ANGLE_DEG},
            "interaction_window_seconds": [0.0, MAX_PET_S],
            "dei": "PET<1.5s / all retained intersections with PET<=5s; Wilson 95%",
            "deduplication": {"window_seconds": DEDUPE_WINDOW_S, "distance_source_pixels": DEDUPE_DISTANCE_PX},
        },
        "sampling": {"source_fps": FPS, "frame_step": FRAME_STEP,
                      "effective_sampling_fps": FPS / FRAME_STEP,
                      "sample_interval_seconds": TIME_RESOLUTION_S,
                      "circle_boundary_times_interpolated": True},
        "coordinate_system": "clip-specific source_pixel; no cross-clip registration",
        "raw_intersection_candidates_by_radius": raw_intersection_counts,
        "deduplicated_event_counts_by_radius": {radius: sum(int(row["radius_px"]) == radius for row in events) for radius in RADII_PX},
        "heatmaps_primary_radius_px": PRIMARY_RADIUS_PX,
        "heatmaps": heatmaps,
        "files": {},
    }
    for path in sorted(output.rglob("*")):
        if path.is_file() and path != output / "summary.meta.json":
            meta["files"][str(path.relative_to(output))] = sha256(path)
    (output / "summary.meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"output": str(output.relative_to(ROOT)),
            "deduplicated_event_counts_by_radius": meta["deduplicated_event_counts_by_radius"],
            "comparison": comparison_rows}


def build_comparison(v1_summary: dict[str, dict[str, str]], v2_summary: list[dict[str, object]]) -> list[dict[str, object]]:
    v2_by_key = {(str(row["crosswalk"]), int(row["radius_px"])): row for row in v2_summary}
    rows = []
    for crosswalk in (*CROSSWALKS.values(), "ALL"):
        old = v1_summary[crosswalk]
        row: dict[str, object] = {
            "crosswalk": crosswalk,
            "v1_interactions_pet_le_5s": int(old["interaction_count_pet_le_5s"]),
            "v1_pet_lt_1_5s": int(old["pet_lt_1_5s_count"]),
            "v1_dei_percent": float(old["dei_percent"]),
            "v1_wilson_95_lower_percent": float(old["wilson_95_lower_percent"]),
            "v1_wilson_95_upper_percent": float(old["wilson_95_upper_percent"]),
        }
        for radius in RADII_PX:
            current = v2_by_key[(crosswalk, radius)]
            row[f"v2_r{radius}_interactions_pet_le_5s"] = int(current["interaction_count_pet_le_5s"])
            row[f"v2_r{radius}_pet_lt_1_5s"] = int(current["pet_lt_1_5s_count"])
            row[f"v2_r{radius}_dei_percent"] = current["dei_percent"]
            row[f"v2_r{radius}_wilson_95_lower_percent"] = current["wilson_95_lower_percent"]
            row[f"v2_r{radius}_wilson_95_upper_percent"] = current["wilson_95_upper_percent"]
        rows.append(row)
    return rows


def build_after_report(events, summary, raw_candidates):
    lines=["# 개선 후 PET v2 결과","",
        "PET v2는 단일 설정 `configs/before_after_v1.yaml`을 사용했다. 개선 전 Phase B PET 비교는 이 보고서에 섞지 않았다.","",
        "| 반경 | 구역 | PET≤5초 상호작용 | PET<1.5초 |","|---:|---|---:|---:|"]
    for row in summary:
        lines.append(f"| {row['radius_px']}px | {row['crosswalk']} | {row['interaction_count_pet_le_5s']} | {row['pet_lt_1_5s_count']} |")
    lines += ["", "상충률은 supplement가 개선 후 수동 횡단 보행자 분모를 받으면 계산한다. 분모가 등록되지 않은 상태에서는 `INSUFFICIENT_SAMPLE`로 둔다.",
              "",f"반경별 교차점 후보(중복 병합 전): {raw_candidates}.","", "사건 원자료와 히트맵은 좌표·입력 메타데이터와 함께 저장했다.",""]
    return "\n".join(lines)


def build_report(
    events: list[dict[str, object]],
    v1_summary: dict[str, dict[str, str]],
    v2_summary: list[dict[str, object]],
    comparisons: list[dict[str, object]],
    raw_candidates: dict[int, int],
) -> str:
    counts = {radius: sum(int(row["radius_px"]) == radius for row in events) for radius in RADII_PX}
    near = {radius: sum(int(row["radius_px"]) == radius and float(row["pet_seconds"]) < NEAR_PET_S for row in events)
            for radius in RADII_PX}
    summary_idx = {(str(row["crosswalk"]), int(row["radius_px"])): row for row in v2_summary}
    lines = [
        "# TASK-009 PET·DEI v2: 상충 지점 기반 결과",
        "",
        "## 방법 정의",
        "",
        "- **상충영역:** 클립별 횡단보도 폴리곤을 2.0m 확장한 다각형(NW/SW/E). 보행측(person/bicycle, `roadway_entered=1`)과 차량측(car/bus/motorcycle)의 발점 경로를 연속 선분으로 연결한다. 같은 확장 다각형 안에서 두 경로의 선분 교차점이 있어야 상호작용 후보이며, 교차점이 없으면 제외한다.",
        "- **PET 상충원:** 교차점 중심 반경 64px 원(약 1m, 축척 잠정)을 기본으로 하고 32px·96px 민감도를 함께 계산한다. 원 진입·이탈은 표본 사이 위치·시각을 선형 보간해 구한다.",
        "- **PET 및 분모:** 나중에 원에 진입한 객체의 진입시각에서 먼저 진입한 객체의 원 이탈시각을 뺀다. 두 궤적이 원 안에 동시에 있으면 PET=0, `overlap=true`로 기록한다. PET≤5초를 전체 상호작용 분모로 두고, PET<1.5초를 DEI 분자로 삼아 95% Wilson 구간을 계산한다.",
        "- **교차각:** 교차 선분 방향의 각을 `min(θ, 180°−θ)`로 접어 0~90°로 계산하고 40° 이상만 유지한다.",
        f"- **중복 병합·시간 해상도:** 이전 방식과 같은 1초·200 source-px 중복 병합을 적용한다. 입력은 {FPS:.3f} fps 원본의 매 2프레임(유효 {FPS/FRAME_STEP:.3f} fps, 약 {TIME_RESOLUTION_S:.3f}초)이며, 원 진입·이탈 시각은 해당 표본 사이에서 선형 보간한다.",
        "- **축척:** 64px≈1m는 잠정 환산이며 세계좌표(m) 결과가 아니다. 좌표는 클립별 source pixel이고 클립 간 정합은 적용하지 않았다.",
        "",
        "## v1과 v2 비교",
        "",
        "v1은 ROI 안 점유구간을 이용한 Phase B 방식이며, v2는 경로 선분 교차와 교차점 중심 원 점유를 사용한다. 아래 DEI 분모는 두 버전 모두 PET≤5초, 분자는 PET<1.5초다. v2 민감도 반경 32/96px 결과도 같은 표에 병기했다.",
        "",
        "| 횡단보도 | v1 n | v1 PET<1.5 | v1 DEI | v2 64px n | v2 PET<1.5 | v2 DEI | v2 32px DEI | v2 96px DEI |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in comparisons:
        lines.append(
            f"| {row['crosswalk']} | {row['v1_interactions_pet_le_5s']} | {row['v1_pet_lt_1_5s']} | {row['v1_dei_percent']:.1f}% | "
            f"{row['v2_r64_interactions_pet_le_5s']} | {row['v2_r64_pet_lt_1_5s']} | {row['v2_r64_dei_percent']:.1f}% | "
            f"{row['v2_r32_dei_percent']:.1f}% | {row['v2_r96_dei_percent']:.1f}% |"
        )
    lines += [
        "",
        "## v2 결과",
        "",
        f"- 중복 병합 후 상호작용: 반경 32px {counts[32]}건(near-conflict {near[32]}건), 64px {counts[64]}건({near[64]}건), 96px {counts[96]}건({near[96]}건). 반경별 병합 전 교차점 후보는 32px {raw_candidates[32]}건, 64px {raw_candidates[64]}건, 96px {raw_candidates[96]}건이다.",
        "- 반경 64px의 PET 분포와 8개 클립별 PET<1.5초·PET≤5초 heatmap을 생성했다. 이벤트 목록은 세 반경 결과를 `radius_px` 열로 구분한다.",
        "",
        "## 산출물",
        "",
        "- `pet_interactions_v2.csv`: 교차점, 두 트랙의 원 진입·이탈 시각, PET, overlap, 각도, 반경.",
        "- `pet_dei_v2_by_crosswalk_radius.csv`, `v1_v2_comparison_by_crosswalk.csv`.",
        "- `pet_distribution_r32px/r64px/r96px.csv/.png`, `heatmaps_r64/`.",
        "",
        "## 한계",
        "",
        "- 트랙 검출·연결 오류와 프레임 표본 간격은 남는다. 원 경계 통과시각은 위치 선형 보간 추정이다.",
        "- 겹치는 횡단보도 확장 ROI에서 같은 사건 후보가 생길 수 있어 1초·200px 규칙으로 병합하며, 병합 후 선택된 ROI를 횡단보도 배정으로 사용한다.",
        "- 32/64/96px는 source pixel 반경이다. 1m 환산은 잠정이며 공식 거리·세계좌표 기반 PET가 아니다.",
        "- Heatmap은 clip별 source pixel 원본 좌표다. 클립 간 정합이나 시간당 환산은 하지 않았다.",
        "",
    ]
    return "\n".join(lines)


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False, indent=2))
