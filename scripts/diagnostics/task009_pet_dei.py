"""Compute TASK-009 pedestrian-vehicle PET interactions and DEI by clip ROI."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import subprocess
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import cv2
import numpy as np


ROOT = Path(__file__).resolve().parents[2]
CLIPS = tuple(f"DJI_{n:04d}" for n in range(481, 489))
CROSSWALKS = {
    "crosswalk_northwest": "NW",
    "crosswalk_southwest": "SW",
    "crosswalk_east": "E",
}
PED_CLASSES = {"person", "bicycle"}
VEH_CLASSES = {"car", "bus", "motorcycle"}
MAX_PET_S = 5.0
FINAL_PET_S = 1.5
MIN_CROSS_ANGLE_DEG = 40.0
DEDUPE_WINDOW_S = 1.0
DEDUPE_DISTANCE_PX = 200.0
FPS = 30000 / 1001
SAMPLE_STEP = 2
TIME_RESOLUTION_S = SAMPLE_STEP / FPS
Z95 = 1.959963984540054

EVENT_FIELDS = [
    "event_id", "clip_id", "crosswalk_id", "roi_id", "first_track_id",
    "first_class_name", "first_entry_seconds", "first_exit_seconds",
    "second_track_id", "second_class_name", "second_entry_seconds",
    "second_exit_seconds", "pet_seconds", "overlap", "cross_angle_degrees",
    "event_x_px", "event_y_px", "within_pet_maximum_5s", "near_conflict_pet_lt_1_5s",
    "duplicate_count_before_merge",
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


def read_tracks(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        required = {"frame_index", "timestamp_seconds", "track_id", "object_class", "foot_x", "foot_y", "roadway_entered"}
        missing = required - set(reader.fieldnames or ())
        if missing:
            raise ValueError(f"{path} missing fields: {sorted(missing)}")
        return list(reader)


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


def direction_degrees(rows: list[dict[str, str]]) -> float | None:
    dx = float(rows[-1]["foot_x"]) - float(rows[0]["foot_x"])
    dy = float(rows[-1]["foot_y"]) - float(rows[0]["foot_y"])
    if math.hypot(dx, dy) < 15:
        return None
    return math.degrees(math.atan2(dy, dx)) % 360


def cross_angle(a: float | None, b: float | None) -> float | None:
    if a is None or b is None:
        return None
    delta = abs(a - b) % 360
    return min(delta, 360 - delta)


def make_intervals(
    clip_id: str,
    track_groups: dict[tuple[str, str], list[dict[str, str]]],
    polygons: dict[str, list[list[float]]],
) -> list[dict[str, object]]:
    intervals: list[dict[str, object]] = []
    for roi_id, polygon in polygons.items():
        for (class_name, track_id), records in track_groups.items():
            if class_name in PED_CLASSES and not any(row["roadway_entered"] == "1" for row in records):
                continue
            if class_name not in PED_CLASSES | VEH_CLASSES:
                continue
            inside = [row for row in records if point_in_polygon(float(row["foot_x"]), float(row["foot_y"]), polygon)]
            if not inside:
                continue
            entry = float(inside[0]["timestamp_seconds"])
            exit_time = float(inside[-1]["timestamp_seconds"])
            if exit_time - entry < 0.3:
                continue
            angles = direction_degrees(inside)
            intervals.append({
                "clip_id": clip_id,
                "roi_id": roi_id,
                "crosswalk_id": CROSSWALKS[roi_id],
                "track_id": track_id,
                "class_name": class_name,
                "kind": "pedestrian" if class_name in PED_CLASSES else "vehicle",
                "entry": entry,
                "exit": exit_time,
                "direction": angles,
                "x": float(np.mean([float(row["foot_x"]) for row in inside])),
                "y": float(np.mean([float(row["foot_y"]) for row in inside])),
            })
    return intervals


def point_in_mask(mask: np.ndarray, x: float, y: float) -> bool:
    ix = min(mask.shape[1] - 1, max(0, round(x)))
    iy = min(mask.shape[0] - 1, max(0, round(y)))
    return bool(mask[iy, ix] > 0)


def candidate_events(intervals: list[dict[str, object]], road_mask: np.ndarray) -> list[dict[str, object]]:
    by_roi: dict[str, list[dict[str, object]]] = defaultdict(list)
    for interval in intervals:
        by_roi[str(interval["roi_id"])].append(interval)
    candidates: list[dict[str, object]] = []
    for roi_id, rows in by_roi.items():
        rows.sort(key=lambda item: (float(item["entry"]), float(item["exit"])))
        for index, current in enumerate(rows):
            for previous in rows[:index]:
                if previous["track_id"] == current["track_id"] or previous["kind"] == current["kind"]:
                    continue
                pet_raw = float(current["entry"]) - float(previous["exit"])
                overlap = pet_raw < 0
                pet = 0.0 if overlap else pet_raw
                if pet > MAX_PET_S:
                    continue
                angle = cross_angle(previous["direction"], current["direction"])
                if angle is None or angle < MIN_CROSS_ANGLE_DEG:
                    continue
                event_x = (float(previous["x"]) + float(current["x"])) / 2
                event_y = (float(previous["y"]) + float(current["y"])) / 2
                if not point_in_mask(road_mask, event_x, event_y):
                    continue
                candidates.append({
                    "clip_id": str(current["clip_id"]),
                    "crosswalk_id": str(current["crosswalk_id"]),
                    "roi_id": roi_id,
                    "first_track_id": str(previous["track_id"]),
                    "first_class_name": str(previous["class_name"]),
                    "first_entry_seconds": float(previous["entry"]),
                    "first_exit_seconds": float(previous["exit"]),
                    "second_track_id": str(current["track_id"]),
                    "second_class_name": str(current["class_name"]),
                    "second_entry_seconds": float(current["entry"]),
                    "second_exit_seconds": float(current["exit"]),
                    "pet_seconds": pet,
                    "overlap": overlap,
                    "cross_angle_degrees": angle,
                    "event_x_px": event_x,
                    "event_y_px": event_y,
                    "duplicate_count_before_merge": 1,
                })
    return candidates


def deduplicate(events: list[dict[str, object]]) -> list[dict[str, object]]:
    """Apply the previous Phase B 1s/200px duplicate-event merge."""
    clusters: list[list[dict[str, object]]] = []
    for event in sorted(events, key=lambda row: float(row["second_entry_seconds"])):
        cluster = None
        for candidate_cluster in clusters:
            if event["clip_id"] != candidate_cluster[0]["clip_id"]:
                continue
            if float(event["second_entry_seconds"]) - max(float(item["second_entry_seconds"]) for item in candidate_cluster) > DEDUPE_WINDOW_S:
                continue
            if any(math.hypot(float(event["event_x_px"]) - float(item["event_x_px"]),
                              float(event["event_y_px"]) - float(item["event_y_px"])) <= DEDUPE_DISTANCE_PX
                   for item in candidate_cluster):
                cluster = candidate_cluster
                break
        if cluster is None:
            clusters.append([event])
        else:
            cluster.append(event)
    merged = []
    for cluster in clusters:
        keeper = dict(min(cluster, key=lambda row: float(row["pet_seconds"])))
        keeper["duplicate_count_before_merge"] = len(cluster)
        merged.append(keeper)
    return sorted(merged, key=lambda row: (str(row["clip_id"]), str(row["crosswalk_id"]), float(row["second_entry_seconds"])))


def wilson(successes: int, total: int) -> tuple[float | None, float | None]:
    if total == 0:
        return None, None
    p = successes / total
    z2 = Z95 * Z95
    denom = 1 + z2 / total
    center = (p + z2 / (2 * total)) / denom
    margin = Z95 * math.sqrt((p * (1 - p) / total) + z2 / (4 * total * total)) / denom
    return max(0.0, center - margin), min(1.0, center + margin)


def distribution_rows(events: list[dict[str, object]]) -> list[dict[str, object]]:
    bins = np.arange(0, MAX_PET_S + 0.5 + 1e-6, 0.5)
    counts, edges = np.histogram([float(event["pet_seconds"]) for event in events], bins=bins)
    return [{"bin_start_seconds": round(float(edges[i]), 3), "bin_end_seconds": round(float(edges[i + 1]), 3),
             "event_count": int(counts[i]), "bin_label": f"{edges[i]:.1f}-{edges[i+1]:.1f}"}
            for i in range(len(counts))]


def draw_histogram(path: Path, rows: list[dict[str, object]], title: str, x_label: str) -> None:
    width, height = 1400, 760
    image = np.full((height, width, 3), 255, np.uint8)
    left, right, top, bottom = 110, width - 55, 105, height - 120
    cv2.putText(image, title, (left, 55), cv2.FONT_HERSHEY_SIMPLEX, 1.15, (15, 15, 15), 2, cv2.LINE_AA)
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
    cv2.putText(image, x_label, (width // 2 - 180, height - 25), cv2.FONT_HERSHEY_SIMPLEX, 0.75, (20, 20, 20), 2, cv2.LINE_AA)
    path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(path), image)


def write_heatmaps(events: list[dict[str, object]], selected: list[dict[str, object]], output: Path) -> list[str]:
    paths: list[str] = []
    for clip in CLIPS:
        background_path = ROOT / "outputs/task009/roi_preparation_20261111" / f"{clip}_mid_source.png"
        background = cv2.imread(str(background_path))
        if background is None:
            raise FileNotFoundError(background_path)
        groups = [
            ("pet_lt_1_5s", [row for row in selected if row["clip_id"] == clip]),
            ("interactions_pet_le_5s", [row for row in events if row["clip_id"] == clip]),
        ]
        for label, rows in groups:
            density = np.zeros(background.shape[:2], dtype=np.float32)
            for row in rows:
                x = min(density.shape[1] - 1, max(0, round(float(row["event_x_px"]))))
                y = min(density.shape[0] - 1, max(0, round(float(row["event_y_px"]))))
                cv2.circle(density, (x, y), 1, 1.0, -1)
            density = cv2.GaussianBlur(density, (0, 0), 35)
            if float(density.max()) > 0:
                normalized = np.uint8(np.clip(density / density.max() * 255, 0, 255))
                color = cv2.applyColorMap(normalized, cv2.COLORMAP_JET)
                alpha = (normalized.astype(np.float32) / 255.0 * 0.72)[..., None]
                composite = np.uint8(background * (1 - alpha) + color * alpha)
            else:
                composite = background.copy()
            path = output / "heatmaps" / f"{clip}_{label}.jpg"
            path.parent.mkdir(parents=True, exist_ok=True)
            cv2.imwrite(str(path), composite, [cv2.IMWRITE_JPEG_QUALITY, 92])
            paths.append(str(path.relative_to(ROOT)))
    return paths


def summarize(events: list[dict[str, object]]) -> list[dict[str, object]]:
    rows = []
    for roi_id, crosswalk in [*[(key, value) for key, value in CROSSWALKS.items()], ("ALL", "ALL")]:
        subset = events if roi_id == "ALL" else [event for event in events if event["roi_id"] == roi_id]
        denominator = len(subset)
        numerator = sum(float(event["pet_seconds"]) < FINAL_PET_S for event in subset)
        low, high = wilson(numerator, denominator)
        pets = [float(event["pet_seconds"]) for event in subset]
        rows.append({
            "crosswalk": crosswalk,
            "interaction_count_pet_le_5s": denominator,
            "pet_lt_1_5s_count": numerator,
            "dei_percent": round(100 * numerator / denominator, 3) if denominator else "",
            "wilson_95_lower_percent": round(100 * low, 3) if low is not None else "",
            "wilson_95_upper_percent": round(100 * high, 3) if high is not None else "",
            "overlap_pet_zero_count": sum(bool(event["overlap"]) for event in subset),
            "pet_median_seconds": round(float(np.median(pets)), 3) if pets else "",
            "pet_mean_seconds": round(float(np.mean(pets)), 3) if pets else "",
        })
    return rows


def run() -> dict[str, object]:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tracks-root", default="outputs/task009/final_pipeline/filtered_20261113_v2")
    parser.add_argument("--roi-json", default="data/calibration/jaywalk_roi_2026-11-11.json")
    parser.add_argument("--output", default="outputs/task009/final_pipeline/pet_dei_20261113")
    parser.add_argument("--refresh-existing", action="store_true",
                        help="Refresh a prior output from this script after verifying its metadata schema")
    args = parser.parse_args()
    tracks_root = (ROOT / args.tracks_root).resolve()
    roi_path = (ROOT / args.roi_json).resolve()
    output = (ROOT / args.output).resolve()
    if output.exists():
        meta_path = output / "summary.meta.json"
        if not args.refresh_existing or not meta_path.is_file():
            raise FileExistsError(f"Refusing to overwrite PET/DEI output: {output}")
        if json.loads(meta_path.read_text(encoding="utf-8")).get("schema") != "stu_task009_pet_dei_v1":
            raise ValueError(f"Output metadata schema mismatch: {meta_path}")
    roi_data = json.loads(roi_path.read_text(encoding="utf-8"))
    input_hashes = {str(roi_path.relative_to(ROOT)): sha256(roi_path)}
    filtered_meta = tracks_root / "summary.meta.json"
    if filtered_meta.exists():
        input_hashes[str(filtered_meta.relative_to(ROOT))] = sha256(filtered_meta)
    all_candidates: list[dict[str, object]] = []
    for clip in CLIPS:
        tracks_path = tracks_root / clip / "tracks.csv"
        if not tracks_path.is_file():
            raise FileNotFoundError(tracks_path)
        input_hashes[str(tracks_path.relative_to(ROOT))] = sha256(tracks_path)
        rows = read_tracks(tracks_path)
        grouped: dict[tuple[str, str], list[dict[str, str]]] = defaultdict(list)
        for row in rows:
            grouped[(row["object_class"], row["track_id"])].append(row)
        for records in grouped.values():
            records.sort(key=lambda row: (int(row["frame_index"]), float(row["timestamp_seconds"])))
        polygons = {}
        clip_roi = roi_data["clips"][clip]["polygons"]
        for polygon_key in CROSSWALKS:
            polygons[polygon_key] = clip_roi[polygon_key]["buffered"]["2.0"]
        intervals = make_intervals(clip, grouped, polygons)
        mask_id = "DJI_0483_Cut" if clip == "DJI_0483" else clip
        mask_path = ROOT / "data/calibration/by_video" / f"{mask_id}_roadway_mask.png"
        roadway_mask = cv2.imread(str(mask_path), cv2.IMREAD_GRAYSCALE)
        if roadway_mask is None:
            raise FileNotFoundError(mask_path)
        input_hashes[str(mask_path.relative_to(ROOT))] = sha256(mask_path)
        all_candidates.extend(candidate_events(intervals, roadway_mask))
    events = deduplicate(all_candidates)
    for index, event in enumerate(events, start=1):
        event["event_id"] = f"PET{index:06d}"
        event["first_entry_seconds"] = round(float(event["first_entry_seconds"]), 6)
        event["first_exit_seconds"] = round(float(event["first_exit_seconds"]), 6)
        event["second_entry_seconds"] = round(float(event["second_entry_seconds"]), 6)
        event["second_exit_seconds"] = round(float(event["second_exit_seconds"]), 6)
        event["pet_seconds"] = round(float(event["pet_seconds"]), 6)
        event["cross_angle_degrees"] = round(float(event["cross_angle_degrees"]), 3)
        event["event_x_px"] = round(float(event["event_x_px"]), 3)
        event["event_y_px"] = round(float(event["event_y_px"]), 3)
        event["within_pet_maximum_5s"] = True
        event["near_conflict_pet_lt_1_5s"] = float(event["pet_seconds"]) < FINAL_PET_S
    output.mkdir(parents=True, exist_ok=True)
    event_rows = [{**event, "overlap": str(bool(event["overlap"]))} for event in events]
    write_csv(output / "pet_interactions.csv", event_rows, EVENT_FIELDS)
    summary_rows = summarize(events)
    write_csv(output / "pet_dei_by_crosswalk.csv", summary_rows, list(summary_rows[0]))
    bins = distribution_rows(events)
    write_csv(output / "pet_distribution_histogram.csv", bins, list(bins[0]))
    draw_histogram(output / "pet_distribution_histogram.png", bins,
                   "Pedestrian-vehicle PET distribution (candidate PET <= 5 s)", "PET (seconds, 0.5 s bins)")

    # Gate-position diagnostic: segment u coordinate, where 0=p1 and 1=p2.
    gate_path = tracks_root / "gate_crossings.csv"
    if not gate_path.is_file():
        raise FileNotFoundError(gate_path)
    input_hashes[str(gate_path.relative_to(ROOT))] = sha256(gate_path)
    gate_rows = list(csv.DictReader(gate_path.open(encoding="utf-8-sig", newline="")))
    east = [row for row in gate_rows if row["line_side"] == "pedestrian"
            and row["line_id"] == "crosswalk_east"]
    edge_bins = np.linspace(0, 1, 11)
    positions = [float(row["gate_position_fraction"]) for row in east]
    counts, edges = np.histogram(positions, bins=edge_bins)
    gate_hist_rows = [{"bin_start": round(float(edges[i]), 2), "bin_end": round(float(edges[i + 1]), 2),
                       "event_count": int(counts[i]), "fraction_of_east_crossings": round(int(counts[i]) / len(east), 6) if east else ""}
                      for i in range(len(counts))]
    write_csv(output / "east_pedestrian_gate_position_histogram.csv", gate_hist_rows, list(gate_hist_rows[0]))
    edge_count = sum(float(row["gate_position_fraction"]) <= 0.15 or float(row["gate_position_fraction"]) >= 0.85 for row in east)
    gate_diag = {
        "line_id": "crosswalk_east",
        "event_count": len(east),
        "position_coordinate": "u along p1->p2, [0,1]",
        "endpoint_ranges": {"p1_0_to_0_15": sum(float(row["gate_position_fraction"]) <= 0.15 for row in east),
                            "p2_0_85_to_1": sum(float(row["gate_position_fraction"]) >= 0.85 for row in east)},
        "endpoint_combined_count": edge_count,
        "endpoint_combined_share": edge_count / len(east) if east else None,
    }
    (output / "east_pedestrian_gate_position_summary.json").write_text(json.dumps(gate_diag, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    draw_histogram(output / "east_pedestrian_gate_position_histogram.png",
                   [{"event_count": int(count), "bin_label": f"{edges[i]:.1f}-{edges[i+1]:.1f}"} for i, count in enumerate(counts)],
                   "East pedestrian gate crossing position", "u along gate segment (0=p1, 1=p2)")

    low_events = [event for event in events if float(event["pet_seconds"]) < FINAL_PET_S]
    for clip in CLIPS:
        background_path = ROOT / "outputs/task009/roi_preparation_20261111" / f"{clip}_mid_source.png"
        input_hashes[str(background_path.relative_to(ROOT))] = sha256(background_path)
    heatmap_paths = write_heatmaps(events, low_events, output)
    report = build_report(summary_rows, gate_diag, len(all_candidates), len(events), len(low_events))
    (output / "report.md").write_text(report, encoding="utf-8")
    script_path = Path(__file__).resolve()
    meta = {
        "schema": "stu_task009_pet_dei_v1",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "git_head": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
        "script": str(script_path.relative_to(ROOT)), "script_sha256": sha256(script_path),
        "input_track_root": str(tracks_root.relative_to(ROOT)), "input_sha256": input_hashes,
        "user_confirmed_weights_sha256": "10773da96cfcd6c87cf4fe61ca324ec866fd7ca2a56e56a8e2f02f8ca5369c91",
        "method": {
            "conflict_area": "per-clip crosswalk polygon buffered 2.0m in the provided ROI JSON",
            "pairing": "distinct roadway-entered person/bicycle and car/bus/motorcycle tracks with occupancy intervals in the same crosswalk polygon; event midpoint must be inside that clip's by_video roadway mask",
            "pet": "later entry minus earlier exit; negative overlap becomes PET=0 with overlap flag",
            "interaction_window_seconds": [0.0, MAX_PET_S],
            "minimum_cross_angle_degrees": MIN_CROSS_ANGLE_DEG,
            "deduplication": {"window_seconds": DEDUPE_WINDOW_S, "distance_source_pixels": DEDUPE_DISTANCE_PX},
            "dei": "PET < 1.5s interactions / all retained pedestrian-vehicle interactions (PET <= 5s), Wilson 95%",
        },
        "sampling": {"source_fps": FPS, "frame_step": SAMPLE_STEP,
                      "effective_sampling_fps": FPS / SAMPLE_STEP,
                      "time_resolution_seconds": TIME_RESOLUTION_S},
        "coordinate_system": "clip-specific source_pixel; no cross-clip image registration",
        "heatmaps": heatmap_paths,
        "east_gate_position_diagnostic": gate_diag,
        "counts": {"pre_dedupe_candidates": len(all_candidates), "unique_interactions": len(events),
                   "pet_lt_1_5s": len(low_events)},
        "files": {},
    }
    for path in sorted(output.rglob("*")):
        if path.is_file() and path != output / "summary.meta.json":
            meta["files"][str(path.relative_to(output))] = sha256(path)
    (output / "summary.meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"output": str(output.relative_to(ROOT)), "counts": meta["counts"], "summary": summary_rows,
            "east_gate_position": gate_diag, "time_resolution_seconds": TIME_RESOLUTION_S}


def build_report(summary: list[dict[str, object]], gate_diag: dict[str, object], raw_count: int,
                 interaction_count: int, near_count: int) -> str:
    lines = [
        "# TASK-009 PET·DEI 결과",
        "",
        "## 방법 정의",
        "",
        "- **상충 영역:** 클립별 `jaywalk_roi_2026-11-11.json`의 횡단보도 다각형을 2.0 m 확장한 폴리곤(NW/SW/E). 각 클립의 원본 픽셀 좌표에서 판정하며 클립 간 정합은 하지 않았다.",
        "- **보행자-차량 짝짓기:** 차도에 진입한 `person`·`bicycle` 트랙과 `car`·`bus`·`motorcycle` 트랙이 같은 확장 폴리곤에서 점유 구간을 가진 경우 서로 다른 ID 쌍을 후보로 만든다. 각 트랙의 진입·이탈은 폴리곤 안 최초·최후 관측 시각이며, 두 점유 위치 평균이 해당 클립 by_video 차도 마스크 안인 이벤트만 유지한다.",
        "- **PET 및 시간창:** 진입 순서가 늦은 객체의 진입시각에서 먼저 진입한 객체의 이탈시각을 뺀다. 겹침(PET<0)은 PET=0 및 overlap 플래그로 기록한다. PET 0~5초, 교차각 40° 이상을 상호작용 후보로 유지한다. 같은 위치 200 source-px 안에서 1초 이내 후보는 중복 병합하고 최소 PET 이벤트를 남긴다.",
        "- **DEI:** PET < 1.5초 이벤트 수 / PET ≤ 5초로 남은 전체 보행자-차량 상호작용 수. 비율에는 95% Wilson 구간을 붙였다. 이때 5초 분모창은 2026-11-12 승인 결정에 따른다.",
        f"- **시간 해상도:** 원본 {FPS:.3f} fps에서 프레임 간격 {SAMPLE_STEP}로 표본화해 유효 {FPS/SAMPLE_STEP:.3f} fps; 관측 시간 격자 {TIME_RESOLUTION_S:.6f}초(약 0.067초). 진입·이탈 시각은 표본 프레임 시각이며 보간하지 않았다.",
        "",
        "방법은 저장소의 이전 Phase B 구현 `archive/legacy/claude_src/25_compute_pet_directional.py`(ROI별 점유구간, 순차 PET, overlap=0, 교차각 필터, 1초·200px 중복 병합) 및 `docs/validation/DECISION_LOG.md`의 2026-11-12 승인 DEI 기준을 따랐다. 활성 TASK-009 DEI 기준이 이전 Phase B의 보행자-차량 PET 1.5초 상한보다 최신이므로 상호작용 분모는 5초로 잡았다.",
        "",
        "## 결과 요약",
        "",
        f"- 중복 병합 전 후보 {raw_count}건, 고유 상호작용 {interaction_count}건, PET <1.5초 {near_count}건.",
        "- DEI 표는 `pet_dei_by_crosswalk.csv`, 전체 상호작용 목록은 `pet_interactions.csv`에 있다.",
        "- PET 분포는 0.5초 bin으로 저장했다. Heatmap은 등록/정합 없이 클립별 원본 픽셀로 PET <1.5초와 PET ≤5초 상호작용을 각각 생성했다.",
        f"- 동측 보행 게이트 통과 {gate_diag['event_count']}건 중 선분 양 끝 15% 안의 통과는 {gate_diag['endpoint_combined_count']}건 ({100*gate_diag['endpoint_combined_share']:.1f}%)이다.",
        "",
        "| 횡단보도 | 상호작용 n (PET≤5s) | PET<1.5s | DEI | Wilson 95% CI | 중첩 PET=0 |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for row in summary:
        ci = "—" if row["dei_percent"] == "" else f"{row['wilson_95_lower_percent']:.1f}–{row['wilson_95_upper_percent']:.1f}%"
        dei = "—" if row["dei_percent"] == "" else f"{row['dei_percent']:.1f}%"
        lines.append(f"| {row['crosswalk']} | {row['interaction_count_pet_le_5s']} | {row['pet_lt_1_5s_count']} | {dei} | {ci} | {row['overlap_pet_zero_count']} |")
    lines += [
        "",
        "## 산출물",
        "",
        "- `pet_interactions.csv`: PET 이벤트별 ID, ROI, 객체 ID/클래스, 점유시각, PET, overlap, 교차각, 위치.",
        "- `pet_dei_by_crosswalk.csv`, `pet_distribution_histogram.csv/.png`.",
        "- `heatmaps/`: 각 클립에서 PET <1.5초와 PET≤5초 상호작용 heatmap.",
        "- `east_pedestrian_gate_position_histogram.csv/.png` 및 끝단 집중 진단 JSON.",
        "",
        "## 한계",
        "",
        "- 이 결과는 자동 후보이며 사람 검토로 확정한 PET 사건이 아니다. 필터링된 추적 결과에서 누락·ID 분절·클래스 오류가 남을 수 있다.",
        "- ROI 2m 확장은 좌표상 완충 영역이다. Homography를 적용하지 않았으며 서로 다른 클립의 heatmap 좌표를 합치지 않았다.",
        "- 약 0.067초 표본 간격과 폴리곤 점유의 최초/최후 표본시각 때문에 실제 경계 통과 시각에는 양자화 오차가 있다.",
        "- 시간당 환산, TTC, 승인되지 않은 추가 점수는 산출하지 않았다.",
        "",
    ]
    return "\n".join(lines)


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False, indent=2))
