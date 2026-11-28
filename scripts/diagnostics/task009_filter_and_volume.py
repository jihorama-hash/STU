"""Filter TASK-009 tracking output and count vehicle/pedestrian gate crossings."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import subprocess
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

import cv2
import numpy as np
import yaml


ROOT = Path(__file__).resolve().parents[2]
CLIPS = tuple(f"DJI_{n:04d}" for n in range(481, 489))
PEDESTRIAN_CLASSES = {"person", "bicycle"}
VEHICLE_CLASSES = {"car", "bus", "motorcycle"}
TRACK_COLUMNS = (
    "video_id", "frame_index", "timestamp_seconds", "track_id", "class_id",
    "object_class", "source_class_id", "source_class_name", "confidence",
    "x1", "y1", "x2", "y2", "center_x", "center_y", "foot_x", "foot_y",
    "coordinate_system",
)
FILTERS = {"R1": "R1_observations_or_span", "R2": "R2_displacement",
           "R3": "R3_fixed_grid", "R4": "R4_roadway_fraction",
           "R5": "R5_rider"}
DURATIONS = {
    "DJI_0481": 290.823867, "DJI_0482": 290.990700,
    "DJI_0483": 157.023533, "DJI_0484": 28.795433,
    "DJI_0485": 290.823867, "DJI_0486": 290.990700,
    "DJI_0487": 290.957333, "DJI_0488": 119.185733,
}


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


def point_in_mask(mask: np.ndarray, x: float, y: float) -> bool:
    ix = min(mask.shape[1] - 1, max(0, round(x)))
    iy = min(mask.shape[0] - 1, max(0, round(y)))
    return bool(mask[iy, ix] > 0)


def box_union_coverage_fraction(
    person_box: tuple[float, float, float, float],
    rider_boxes: list[tuple[float, float, float, float]],
) -> float:
    """Return the fraction of a person box covered by the union of rider boxes."""
    px1, py1, px2, py2 = person_box
    person_area = max(0.0, px2 - px1) * max(0.0, py2 - py1)
    if person_area <= 0 or not rider_boxes:
        return 0.0
    clipped = []
    for x1, y1, x2, y2 in rider_boxes:
        rect = (max(px1, x1), max(py1, y1), min(px2, x2), min(py2, y2))
        if rect[2] > rect[0] and rect[3] > rect[1]:
            clipped.append(rect)
    if not clipped:
        return 0.0

    # Integrate the union of clipped rectangles by vertical slabs. This avoids
    # counting overlapping bicycle/motorcycle boxes twice.
    x_edges = sorted({edge for rect in clipped for edge in (rect[0], rect[2])})
    covered_area = 0.0
    for left, right in zip(x_edges, x_edges[1:]):
        if right <= left:
            continue
        intervals = sorted((rect[1], rect[3]) for rect in clipped
                           if rect[0] < right and rect[2] > left)
        if not intervals:
            continue
        covered_height = 0.0
        low, high = intervals[0]
        for next_low, next_high in intervals[1:]:
            if next_low <= high:
                high = max(high, next_high)
            else:
                covered_height += high - low
                low, high = next_low, next_high
        covered_height += high - low
        covered_area += (right - left) * covered_height
    return min(1.0, covered_area / person_area)


def segment_crossing(a: np.ndarray, b: np.ndarray, p: np.ndarray, q: np.ndarray):
    """Return path parameter and movement vector for two intersecting segments."""
    r = b - a
    s = q - p
    cross = float(r[0] * s[1] - r[1] * s[0])
    if abs(cross) < 1e-9:
        return None
    delta = p - a
    t = float((delta[0] * s[1] - delta[1] * s[0]) / cross)
    u = float((delta[0] * r[1] - delta[1] * r[0]) / cross)
    if -1e-9 <= t <= 1 + 1e-9 and -1e-9 <= u <= 1 + 1e-9:
        return t, u, r
    return None


def gate_result(records: list[dict[str, str]], line: dict[str, object]) -> tuple[str, float] | None:
    ordered = sorted(records, key=lambda row: (int(row["frame_index"]), float(row["timestamp_seconds"])))
    p = np.asarray(line["p1"], dtype=float)
    q = np.asarray(line["p2"], dtype=float)
    direction = np.asarray(line["count_direction"], dtype=float)
    for before, after in zip(ordered, ordered[1:]):
        a = np.array([float(before["foot_x"]), float(before["foot_y"])])
        b = np.array([float(after["foot_x"]), float(after["foot_y"])])
        hit = segment_crossing(a, b, p, q)
        if hit is not None:
            dot = float(np.dot(hit[2], direction))
            if dot > 0:
                return "count", hit[1]
            if dot < 0:
                return "reverse", hit[1]
    return None


def read_tracks(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        missing = set(TRACK_COLUMNS) - set(reader.fieldnames or ())
        if missing:
            raise ValueError(f"{path} missing columns: {sorted(missing)}")
        return list(reader)


def resolve_track_attempt(run_root: Path, clip: str, attempt_map: dict) -> Path:
    attempt = (ROOT / attempt_map[clip]).resolve() if clip in attempt_map else (run_root / clip / "attempt_001").resolve()
    if not attempt.is_relative_to(run_root.resolve()):
        raise ValueError(f"Attempt is outside the declared track root: {attempt}")
    return attempt


def run() -> dict[str, object]:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="configs/before_after_v1.yaml")
    parser.add_argument("--period", choices=("before", "after"), default="before")
    parser.add_argument("--clip-manifest")
    parser.add_argument("--mask-root")
    parser.add_argument("--background-root")
    parser.add_argument("--run-root", default="outputs/task009/final_pipeline/before8_tracks_20261112")
    parser.add_argument("--attempt-map", help="JSON clip-to-attempt paths for validated resumed runs")
    parser.add_argument("--gate-json", default=None)
    parser.add_argument("--ped-gate-json", default=None,
                        help="Existing pedestrian 3-line file; schema uses clips.*.lines like vehicle gate JSON")
    parser.add_argument("--output", default="outputs/task009/final_pipeline/filtered_20261113")
    parser.add_argument("--refresh-existing", action="store_true",
                        help="Refresh a prior output from this script after verifying its metadata schema")
    args = parser.parse_args()
    config_path = (ROOT / args.config).resolve()
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    period_config = config["periods"][args.period]
    clip_manifest_path = (ROOT / (args.clip_manifest or period_config["clip_manifest"])).resolve()
    clip_manifest = yaml.safe_load(clip_manifest_path.read_text(encoding="utf-8"))
    clip_entries = [c for c in clip_manifest.get("clips", []) if c.get("status") != "superseded"]
    global CLIPS, DURATIONS
    CLIPS = tuple(c["clip_id"] for c in clip_entries)
    DURATIONS = {c["clip_id"]: float(c.get("usable_duration_s", c.get("duration_s", 0))) for c in clip_entries}
    filter_config = config["filters"]
    r5_config = filter_config.get("r5_rider", {})
    r5_enabled = bool(r5_config.get("enabled", False))
    r5_box_fraction_min = float(r5_config.get("box_coverage_fraction_min", 0.50))
    r5_track_fraction_min = float(r5_config.get("track_observation_fraction_min", 0.30))
    r5_classes = set(r5_config.get("rider_classes", ["motorcycle", "bicycle"]))
    fixed_grid_px = int(filter_config["R3"]["grid_px"])
    global PEDESTRIAN_CLASSES, VEHICLE_CLASSES
    PEDESTRIAN_CLASSES = set(filter_config["classes"]["pedestrian"])
    VEHICLE_CLASSES = set(filter_config["classes"]["vehicle"])
    run_root = (ROOT / args.run_root).resolve()
    attempt_map_path = (ROOT / args.attempt_map).resolve() if args.attempt_map else None
    attempt_map = json.loads(attempt_map_path.read_text()) if attempt_map_path else {}
    gate_path = (ROOT / (args.gate_json or period_config["vehicle_gates"])).resolve()
    ped_gate_path = (ROOT / (args.ped_gate_json or period_config["pedestrian_gates"])).resolve()
    mask_root = (ROOT / (args.mask_root or period_config["mask_root"])).resolve()
    background_root = (ROOT / (args.background_root or period_config["background_root"])).resolve()
    output = (ROOT / args.output).resolve()
    if output.exists():
        meta_path = output / "summary.meta.json"
        if not args.refresh_existing or not meta_path.is_file():
            raise FileExistsError(f"Refusing to overwrite output directory: {output}")
        existing_meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if existing_meta.get("schema") != "stu_task009_filter_volume_v1":
            raise ValueError(f"Output metadata schema mismatch: {meta_path}")
    if not gate_path.is_file():
        raise FileNotFoundError(gate_path)
    gates = json.loads(gate_path.read_text(encoding="utf-8"))["clips"]
    ped_gates = json.loads(ped_gate_path.read_text(encoding="utf-8"))["clips"] if ped_gate_path else None
    output.mkdir(parents=True, exist_ok=True)
    input_hashes: dict[str, str] = {str(gate_path.relative_to(ROOT)): sha256(gate_path)}
    if attempt_map_path:
        input_hashes[str(attempt_map_path.relative_to(ROOT))] = sha256(attempt_map_path)
    if ped_gate_path:
        input_hashes[str(ped_gate_path.relative_to(ROOT))] = sha256(ped_gate_path)
        ped_gate_payload = json.loads(ped_gate_path.read_text(encoding="utf-8"))
        source_roi = ped_gate_payload.get("source_roi")
        if source_roi:
            source_roi_path = (ROOT / source_roi).resolve()
            if source_roi_path.is_file():
                input_hashes[str(source_roi_path.relative_to(ROOT))] = sha256(source_roi_path)
    per_clip: list[dict[str, object]] = []
    removal_rows: list[dict[str, object]] = []
    volumes: list[dict[str, object]] = []
    crossings: list[dict[str, object]] = []
    track_summaries: list[dict[str, object]] = []
    clip_records: dict[str, list[dict[str, str]]] = {}
    clip_counts: dict[str, Counter[str]] = {}
    kept_tracks_by_clip: dict[str, dict[tuple[str, str], list[dict[str, str]]]] = {}

    for clip in CLIPS:
        attempt = resolve_track_attempt(run_root, clip, attempt_map)
        tracks_path = attempt / "tracks.csv"
        meta_path = attempt / "meta.json"
        if not (tracks_path.is_file() and meta_path.is_file() and (attempt / ".complete").is_file()):
            raise FileNotFoundError(f"Incomplete input attempt: {attempt}")
        run_meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if run_meta.get("weights_sha256") != "10773da96cfcd6c87cf4fe61ca324ec866fd7ca2a56e56a8e2f02f8ca5369c91":
            raise ValueError(f"Weights SHA mismatch in {meta_path}")
        mask_id = "DJI_0483_Cut" if args.period == "before" and clip == "DJI_0483" else clip
        mask_path = mask_root / f"{mask_id}_roadway_mask.png"
        mask = cv2.imread(str(mask_path), cv2.IMREAD_GRAYSCALE)
        if mask is None:
            raise FileNotFoundError(mask_path)
        raw = read_tracks(tracks_path)
        input_hashes[str(tracks_path.relative_to(ROOT))] = sha256(tracks_path)
        input_hashes[str(meta_path.relative_to(ROOT))] = sha256(meta_path)
        input_hashes[str(mask_path.relative_to(ROOT))] = sha256(mask_path)
        by_track: dict[tuple[str, str], list[dict[str, str]]] = defaultdict(list)
        cell_frames: dict[tuple[int, int], set[int]] = defaultdict(set)
        rider_boxes_by_frame: dict[int, list[tuple[float, float, float, float]]] = defaultdict(list)
        for row in raw:
            key = (row["object_class"], row["track_id"])
            by_track[key].append(row)
            x, y = float(row["foot_x"]), float(row["foot_y"])
            cell_frames[(math.floor(x / fixed_grid_px), math.floor(y / fixed_grid_px))].add(int(row["frame_index"]))
        processed_frames = int(run_meta["processed_frames"])
        fixed_cells = {cell for cell, frame_set in cell_frames.items()
                       if len(frame_set) / processed_frames >= filter_config["R3"]["clip_frame_detection_fraction_min"]}
        # R5 follows R4, so only bicycle/motorcycle tracks that survived R1-R4
        # may contribute boxes to the same-frame rider-box union.
        for (class_name, _track_id), rider_records in by_track.items():
            if class_name not in r5_classes:
                continue
            rider_records.sort(key=lambda row: (int(row["frame_index"]), float(row["timestamp_seconds"])))
            rider_n = len(rider_records)
            rider_times = [float(row["timestamp_seconds"]) for row in rider_records]
            rider_span = max(rider_times) - min(rider_times)
            rider_xs = np.asarray([float(row["foot_x"]) for row in rider_records])
            rider_ys = np.asarray([float(row["foot_y"]) for row in rider_records])
            rider_displacement = float(np.max(np.hypot(rider_xs - rider_xs[0], rider_ys - rider_ys[0])))
            rider_cells = [(math.floor(float(row["foot_x"]) / fixed_grid_px),
                            math.floor(float(row["foot_y"]) / fixed_grid_px)) for row in rider_records]
            rider_fixed_fraction = sum(cell in fixed_cells for cell in rider_cells) / rider_n
            rider_road_fraction = sum(point_in_mask(mask, float(row["foot_x"]), float(row["foot_y"]))
                                      for row in rider_records) / rider_n
            rider_min_displacement = float(filter_config["R2"]["max_start_displacement_px_min"]["pedestrian"])
            rider_survives_r4 = (
                rider_n >= filter_config["R1"]["observations_min"]
                and rider_span >= filter_config["R1"]["span_seconds_min"]
                and rider_displacement >= rider_min_displacement
                and rider_fixed_fraction < filter_config["R3"]["track_fixed_cell_fraction_min"]
                and (class_name not in VEHICLE_CLASSES
                     or rider_road_fraction >= filter_config["R4"]["vehicle_roadway_fraction_min"])
            )
            if rider_survives_r4:
                for row in rider_records:
                    rider_boxes_by_frame[int(row["frame_index"])].append(
                        (float(row["x1"]), float(row["y1"]), float(row["x2"]), float(row["y2"]))
                    )
        kept_rows: list[dict[str, object]] = []
        removed_track_counts: Counter[tuple[str, str]] = Counter()
        kept_by_track: dict[tuple[str, str], list[dict[str, str]]] = {}
        for (class_name, track_id), records in by_track.items():
            records.sort(key=lambda row: (int(row["frame_index"]), float(row["timestamp_seconds"])))
            n = len(records)
            times = [float(row["timestamp_seconds"]) for row in records]
            xs = np.asarray([float(row["foot_x"]) for row in records])
            ys = np.asarray([float(row["foot_y"]) for row in records])
            span = max(times) - min(times)
            start = np.array([xs[0], ys[0]])
            max_displacement = float(np.max(np.hypot(xs - start[0], ys - start[1])))
            is_ped = class_name in PEDESTRIAN_CLASSES
            threshold = float(filter_config["R2"]["max_start_displacement_px_min"]["pedestrian" if is_ped else "vehicle"])
            cells = [(math.floor(float(r["foot_x"]) / fixed_grid_px), math.floor(float(r["foot_y"]) / fixed_grid_px)) for r in records]
            fixed_fraction = sum(cell in fixed_cells for cell in cells) / n
            road_fraction = sum(point_in_mask(mask, float(r["foot_x"]), float(r["foot_y"])) for r in records) / n
            rider_observation_fraction = 0.0
            if class_name == "person":
                rider_observation_fraction = sum(
                    box_union_coverage_fraction(
                        (float(row["x1"]), float(row["y1"]), float(row["x2"]), float(row["y2"])),
                        rider_boxes_by_frame.get(int(row["frame_index"]), []),
                    ) >= r5_box_fraction_min
                    for row in records
                ) / n
            remove_reason = None
            if n < filter_config["R1"]["observations_min"] or span < filter_config["R1"]["span_seconds_min"]:
                remove_reason = FILTERS["R1"]
            elif max_displacement < threshold:
                remove_reason = FILTERS["R2"]
            elif fixed_fraction >= filter_config["R3"]["track_fixed_cell_fraction_min"]:
                remove_reason = FILTERS["R3"]
            elif class_name in VEHICLE_CLASSES and road_fraction < filter_config["R4"]["vehicle_roadway_fraction_min"]:
                remove_reason = FILTERS["R4"]
            elif (r5_enabled and class_name == "person"
                  and rider_observation_fraction >= r5_track_fraction_min):
                remove_reason = FILTERS["R5"]
            summary = {
                "video_id": clip, "track_id": track_id, "object_class": class_name,
                "observation_count": n, "span_seconds": round(span, 6),
                "max_start_displacement_px": round(max_displacement, 3),
                "fixed_grid_observation_fraction": round(fixed_fraction, 6),
                "roadway_observation_fraction": round(road_fraction, 6),
                "rider_observation_fraction": round(rider_observation_fraction, 6),
                "roadway_entered": road_fraction > 0 if is_ped else "",
                "removal_reason": remove_reason or "",
            }
            track_summaries.append(summary)
            if remove_reason:
                removed_track_counts[(class_name, remove_reason)] += 1
                for row in records:
                    removal_rows.append({**row, "removal_reason": remove_reason})
                continue
            kept_by_track[(class_name, track_id)] = records
            for row in records:
                kept_rows.append({**row, "roadway_entered": int(road_fraction > 0) if is_ped else "",
                                  "roadway_observation_fraction": round(road_fraction, 6)})
        clip_dir = output / clip
        write_csv(clip_dir / "tracks.csv", kept_rows,
                  list(TRACK_COLUMNS) + ["roadway_entered", "roadway_observation_fraction"])
        clip_removals = [r for r in removal_rows if r["video_id"] == clip]
        write_csv(clip_dir / "removed_tracks.csv", clip_removals,
                  list(TRACK_COLUMNS) + ["removal_reason"])
        per_clip.append({"clip_id": clip, "raw_tracks": len(by_track),
                         "retained_tracks": len(kept_by_track), "removed_tracks": len(by_track) - len(kept_by_track),
                         "input_observations": len(raw), "retained_observations": len(kept_rows),
                         "removed_observations": len(clip_removals), "duration_seconds": DURATIONS[clip],
                         "fixed_grid_cell_count": len(fixed_cells), "processed_frame_count": processed_frames})
        clip_records[clip] = [r for rows in kept_by_track.values() for r in rows]
        kept_tracks_by_clip[clip] = kept_by_track
        clip_counts[clip] = Counter()
        for class_name, track_id in kept_by_track:
            records = kept_by_track[(class_name, track_id)]
            gates_for_side = ped_gates if class_name in PEDESTRIAN_CLASSES else gates
            # No gate geometry means no crossing calculation, not no filtering.
            lines = (gates_for_side or {}).get(clip, {}).get("lines", {})
            for line_id, line in lines.items():
                gate_hit = gate_result(records, line)
                if gate_hit is None:
                    continue
                result, gate_position = gate_hit
                crossing = {"clip_id": clip, "track_id": track_id, "class_name": class_name,
                            "line_id": line_id, "line_name": line.get("name", line_id),
                            "line_side": "pedestrian" if class_name in PEDESTRIAN_CLASSES else "vehicle",
                            "result": result, "gate_position_fraction": round(gate_position, 6)}
                crossings.append(crossing)
                clip_counts[clip][(crossing["line_side"], line_id, class_name, result)] += 1
        if clip in gates:
            for line_id, line in gates[clip]["lines"].items():
                for class_name in sorted(VEHICLE_CLASSES):
                    count = clip_counts[clip][("vehicle", line_id, class_name, "count")]
                    reverse = clip_counts[clip][("vehicle", line_id, class_name, "reverse")]
                    volumes.append({"clip_id": clip, "side": "vehicle", "line_id": line_id,
                                    "line_name": line.get("name", line_id), "class_name": class_name,
                                    "count": count, "hourly_rate": round(count / DURATIONS[clip] * 3600, 3),
                                    "reverse_count": reverse, "reverse_hourly_rate": round(reverse / DURATIONS[clip] * 3600, 3),
                                    "volume_count": count + reverse,
                                    "clip_duration_seconds": DURATIONS[clip]})
        if ped_gates and clip in ped_gates:
            for line_id, line in ped_gates[clip]["lines"].items():
                for class_name in sorted(PEDESTRIAN_CLASSES):
                    count = clip_counts[clip][("pedestrian", line_id, class_name, "count")]
                    reverse = clip_counts[clip][("pedestrian", line_id, class_name, "reverse")]
                    volumes.append({"clip_id": clip, "side": "pedestrian", "line_id": line_id,
                                    "line_name": line.get("name", line_id), "class_name": class_name,
                                    "count": count, "hourly_rate": "",
                                    "reverse_count": reverse, "reverse_hourly_rate": "",
                                    "volume_count": count + reverse,
                                    "clip_duration_seconds": DURATIONS[clip]})

    write_csv(output / "track_filter_summary.csv", track_summaries, list(track_summaries[0]))
    removal_summary = []
    removal_counts = Counter((r["video_id"], r["object_class"], r["removal_reason"]) for r in removal_rows)
    removed_ids = {(r["video_id"], r["object_class"], r["track_id"], r["removal_reason"]) for r in removal_rows}
    for clip in CLIPS:
        for class_name in sorted(PEDESTRIAN_CLASSES | VEHICLE_CLASSES):
            for reason in FILTERS.values():
                removal_summary.append({"clip_id": clip, "class_name": class_name, "rule": reason,
                                        "removed_tracks": sum(1 for c, k, t, r in removed_ids if c == clip and k == class_name and r == reason),
                                        "removed_observations": removal_counts[(clip, class_name, reason)]})
    write_csv(output / "removed_by_clip_class_rule.csv", removal_summary, list(removal_summary[0]))
    write_csv(output / "traffic_volume.csv", volumes, list(volumes[0]) if volumes else ["clip_id", "side", "line_id", "line_name", "class_name", "count", "hourly_rate", "reverse_count", "reverse_hourly_rate", "clip_duration_seconds"])
    pedestrian_rows = [row for row in volumes if row["side"] == "pedestrian"]
    if pedestrian_rows:
        write_csv(output / "pedestrian_volume_by_clip_crosswalk_class.csv",
                  pedestrian_rows, list(pedestrian_rows[0]))
        total_by_line_class: dict[tuple[str, str], Counter[str]] = defaultdict(Counter)
        for row in pedestrian_rows:
            totals = total_by_line_class[(str(row["line_id"]), str(row["class_name"]))]
            totals["count"] += int(row["count"])
            totals["reverse_count"] += int(row["reverse_count"])
        aggregate_rows = []
        for line_id, crosswalk in (
            ("crosswalk_northwest", "northwest"),
            ("crosswalk_southwest", "southwest"),
            ("crosswalk_east", "east"),
        ):
            for class_name in sorted(PEDESTRIAN_CLASSES):
                values = total_by_line_class[(line_id, class_name)]
                aggregate_rows.append({
                    "crosswalk": crosswalk,
                    "class_name": class_name,
                    "count_direction_crossings": values["count"],
                    "reverse_crossings": values["reverse_count"],
                    "pedestrian_volume": values["count"] + values["reverse_count"],
                    "clip_count": len(CLIPS),
                    "observation_duration_minutes": round(sum(DURATIONS.values()) / 60, 4),
                })
        write_csv(output / "pedestrian_volume_8clip_summary.csv", aggregate_rows,
                  list(aggregate_rows[0]))
    write_csv(output / "gate_crossings.csv", crossings,
              ["clip_id", "track_id", "class_name", "line_id", "line_name", "line_side", "result", "gate_position_fraction"])

    for clip in CLIPS:
        source = background_root / f"{clip}_mid_source.png"
        image = cv2.imread(str(source))
        if image is None:
            raise FileNotFoundError(source)
        input_hashes[str(source.relative_to(ROOT))] = sha256(source)
        if clip in gates:
            for line_id, line in gates[clip]["lines"].items():
                p1, p2 = tuple(np.rint(line["p1"]).astype(int)), tuple(np.rint(line["p2"]).astype(int))
                cv2.line(image, p1, p2, (255, 255, 0), 5, cv2.LINE_AA)
                cv2.putText(image, line.get("name", line_id), p1, cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 0, 0), 5, cv2.LINE_AA)
                cv2.putText(image, line.get("name", line_id), p1, cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 255), 2, cv2.LINE_AA)
        if ped_gates and clip in ped_gates:
            for line_id, line in ped_gates[clip]["lines"].items():
                p1, p2 = tuple(np.rint(line["p1"]).astype(int)), tuple(np.rint(line["p2"]).astype(int))
                cv2.line(image, p1, p2, (0, 255, 255), 5, cv2.LINE_AA)
                label = line.get("name", line_id)
                cv2.putText(image, label, p1, cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 0, 0), 5, cv2.LINE_AA)
                cv2.putText(image, label, p1, cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 255), 2, cv2.LINE_AA)
        # Draw this clip's retained paths; raw source-pixel tracks are not stabilized.
        for (class_name, track_id), records in kept_tracks_by_clip[clip].items():
            if len(records) < 2:
                continue
            points = np.asarray([[round(float(r["foot_x"])), round(float(r["foot_y"]))] for r in records], dtype=np.int32)
            color = (70, 210, 50) if class_name in PEDESTRIAN_CLASSES else (20, 100, 255)
            cv2.polylines(image, [points.reshape(-1, 1, 2)], False, color, 2, cv2.LINE_AA)
        legend = "Green: person/bicycle | Red: vehicle | Yellow: pedestrian gates | Cyan: vehicle gates"
        cv2.rectangle(image, (15, 15), (2300, 82), (0, 0, 0), -1)
        cv2.putText(image, legend, (35, 60), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (255, 255, 255), 2, cv2.LINE_AA)
        overlay_path = output / "overlays_fixed" / f"{clip}_filtered_trajectories_gates.jpg"
        overlay_path.parent.mkdir(parents=True, exist_ok=True)
        if not cv2.imwrite(str(overlay_path), image, [cv2.IMWRITE_JPEG_QUALITY, 90]):
            raise OSError(f"Could not write {overlay_path}")

    if any(c.get("lines") for c in (ped_gates or {}).values()) and period_config.get("manual_pedestrian_exposure"):
        manual_cfg = period_config["manual_pedestrian_exposure"]
        manual_counts = {"northwest": int(manual_cfg["NW"]), "southwest": int(manual_cfg["SW"]), "east": int(manual_cfg["E"])}
        auto_counts: dict[str, Counter[str]] = defaultdict(Counter)
        for event in crossings:
            if event["line_side"] == "pedestrian":
                auto_counts[str(event["line_id"])][str(event["class_name"])] += 1
        comparison_rows = []
        line_to_direction = {
            "crosswalk_northwest": "northwest",
            "crosswalk_southwest": "southwest",
            "crosswalk_east": "east",
        }
        for line_id, direction in line_to_direction.items():
            person_count = auto_counts[line_id]["person"]
            bicycle_count = auto_counts[line_id]["bicycle"]
            total = person_count + bicycle_count
            manual = manual_counts[direction]
            comparison_rows.append({
                "crosswalk": direction,
                "clip_count": len(CLIPS),
                "observation_duration_minutes": round(sum(DURATIONS.values()) / 60, 4),
                "manual_count": manual,
                "auto_person_count": person_count,
                "auto_bicycle_count": bicycle_count,
                "auto_pedestrian_side_total": total,
                "auto_minus_manual": total - manual,
            })
        comparison_rows.append({
            "crosswalk": "ALL",
            "clip_count": len(CLIPS),
            "observation_duration_minutes": round(sum(DURATIONS.values()) / 60, 4),
            "manual_count": sum(manual_counts.values()),
            "auto_person_count": sum(row["auto_person_count"] for row in comparison_rows),
            "auto_bicycle_count": sum(row["auto_bicycle_count"] for row in comparison_rows),
            "auto_pedestrian_side_total": sum(row["auto_pedestrian_side_total"] for row in comparison_rows),
            "auto_minus_manual": sum(row["auto_minus_manual"] for row in comparison_rows),
        })
        write_csv(output / "pedestrian_manual_comparison.csv", comparison_rows, list(comparison_rows[0]))

    if not any(c.get("lines") for c in gates.values()):
        volume_status = {
            "vehicle_volume_status": "NOT_OBSERVABLE", "vehicle_count": None,
            "reason": period_config.get("vehicle_volume_reason", "gate_geometry_not_provided"),
            "label": ("미산출(수동 집계 없음)"
                      if period_config.get("vehicle_volume_reason") == "manual_count_not_available"
                      else "미산출(차량 기준선 없음)"),
            "trajectory_filters_applied": ["R1", "R2", "R3", "R4", "R5"],
            "R4_roadway_mask_applied": True,
        }
        (output / "vehicle_volume_status.json").write_text(
            json.dumps(volume_status, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    script_path = Path(__file__).resolve()
    meta = {
        "schema": "stu_task009_filter_volume_v1", "created_at": datetime.now(timezone.utc).isoformat(),
        "pipeline_config": {"path": str(config_path.relative_to(ROOT)), "sha256": sha256(config_path)},
        "period": args.period,
        "git_head": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
        "git_dirty": bool(subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT, text=True).strip()),
        "git_status_short": subprocess.check_output(["git", "status", "--short"], cwd=ROOT, text=True).splitlines(),
        "script": str(script_path.relative_to(ROOT)), "script_sha256": sha256(script_path),
        "weights_sha256_user_confirmed": "10773da96cfcd6c87cf4fe61ca324ec866fd7ca2a56e56a8e2f02f8ca5369c91",
        "input_track_root": str(run_root.relative_to(ROOT)), "input_sha256": input_hashes,
        "vehicle_gate_file": str(gate_path.relative_to(ROOT)),
        "pedestrian_gate_file": str(ped_gate_path.relative_to(ROOT)) if ped_gate_path else None,
        "pedestrian_manual_comparison": {"northwest": 92, "southwest": 48, "east": 172, "total": 312} if ped_gates else None,
        "filter_rules": {"R1": "observations >= 15 and span_seconds >= 1.0",
                          "R2": "maximum Euclidean distance from first foot point >= 100 px pedestrian-side / >= 150 px vehicle-side",
                          "R3": "50px foot-point cell appears in >=30% of processed clip frames; remove if >=80% track observations in such cells",
                          "R4_vehicle": "retain if >=50% observations have foot point inside roadway mask",
                          "R4_pedestrian": "flag roadway_entered; never remove by R4",
                          "R5_rider": {"enabled": r5_enabled,
                                       "remove_person_if_observations_meeting_box_coverage_threshold_fraction_ge": r5_track_fraction_min,
                                       "same_frame_rider_box_union_coverage_fraction_min": r5_box_fraction_min,
                                       "rider_classes": sorted(r5_classes),
                                       "reason": "R5_rider"}},
        "traffic_rules": "first foot-path segment crossing each finite gate; positive dot with count_direction=count; negative=reverse; one event per track per line; pedestrian volume is count+reverse; no hourly conversion for pedestrian rows",
        "clip_durations_seconds": DURATIONS,
        "known_limitations": ["Gate and crosswalk lines are based on clip mid-frame source pixels; no per-frame drone stabilization is applied."],
        "files": {},
    }
    for path in sorted(output.rglob("*")):
        if path.is_file() and path != output / "summary.meta.json":
            meta["files"][str(path.relative_to(output))] = sha256(path)
    (output / "summary.meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"output": str(output.relative_to(ROOT)), "clips": per_clip,
            "volume_rows": len(volumes), "crossing_events": len(crossings),
            "pedestrian_gate_file": meta["pedestrian_gate_file"]}


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False, indent=2))
