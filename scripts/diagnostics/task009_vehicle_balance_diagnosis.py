"""Diagnose one-sided vehicle gate crossings in TASK-009 filtered tracks v3."""

from __future__ import annotations

import csv
import hashlib
import json
import math
from collections import defaultdict
from pathlib import Path

import cv2
import numpy as np


ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "outputs/task009/final_pipeline/filtered_20261113_v3"
OUT = BASE / "balance_diagnosis"
GATE_PATH = ROOT / "data/calibration/vehicle_gate_lines_8_2026-11-13.json"
EVENTS_PATH = BASE / "gate_crossings.csv"
CLIPS = tuple(f"DJI_{number:04d}" for number in range(481, 489))
VEHICLE_CLASSES = {"car", "bus", "motorcycle"}
NEIGHBOR_CLASSES = VEHICLE_CLASSES | {"bicycle"}
APPROACHES = ("northwest", "southwest", "east", "northeast")
APPROACH_SHORT = {"northwest": "NW", "southwest": "SW", "east": "E", "northeast": "NE"}
LOCATION_CATEGORIES = ("a_screen_edge", "b_entry_to_roundabout", "c_roundabout", "d_other")
LOCATION_LABELS = {
    "a_screen_edge": "화면 끝 150px",
    "b_entry_to_roundabout": "진입선-회전부 사이",
    "c_roundabout": "회전부 안",
    "d_other": "기타",
}
FRAME_SIZE = (3840, 2160)
EDGE_MARGIN_PX = 150.0
ROUNDABOUT_RADIUS_PX = 500.0
DUPLICATE_WINDOW_S = 0.3
DUPLICATE_DISTANCE_PX = 100.0
CLASS_SWITCH_WINDOW_S = 2.0
CLASS_SWITCH_DISTANCE_PX = 150.0


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def write_csv(path: Path, rows: list[dict[str, object]], fields: list[str]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def segment_hit(a: np.ndarray, b: np.ndarray, p: np.ndarray, q: np.ndarray):
    r, s = b - a, q - p
    denominator = float(r[0] * s[1] - r[1] * s[0])
    if abs(denominator) < 1e-9:
        return None
    delta = p - a
    t = float((delta[0] * s[1] - delta[1] * s[0]) / denominator)
    u = float((delta[0] * r[1] - delta[1] * r[0]) / denominator)
    if -1e-9 <= t <= 1 + 1e-9 and -1e-9 <= u <= 1 + 1e-9:
        return min(1.0, max(0.0, t)), min(1.0, max(0.0, u)), r
    return None


def track_key(clip: str, object_class: str, track_id: str) -> tuple[str, str, str]:
    return clip, object_class, str(track_id)


def load_tracks() -> dict[tuple[str, str, str], list[dict[str, str]]]:
    tracks = {}
    for clip in CLIPS:
        for row in read_csv(BASE / clip / "tracks.csv"):
            if row["object_class"] not in VEHICLE_CLASSES | {"bicycle", "person"}:
                continue
            key = track_key(clip, row["object_class"], row["track_id"])
            tracks.setdefault(key, []).append(row)
    for records in tracks.values():
        records.sort(key=lambda row: (int(row["frame_index"]), float(row["timestamp_seconds"])))
    return tracks


def event_geometry(event: dict[str, str], tracks: dict, gates: dict) -> dict[str, object]:
    clip, cls, tid = event["clip_id"], event["class_name"], str(event["track_id"])
    records = tracks[track_key(clip, cls, tid)]
    line = gates[clip]["lines"][event["line_id"]]
    p, q = np.asarray(line["p1"], dtype=float), np.asarray(line["p2"], dtype=float)
    direction = np.asarray(line["count_direction"], dtype=float)
    recorded_fraction = float(event["gate_position_fraction"])
    crossing = None
    for before, after in zip(records, records[1:]):
        a = np.asarray([float(before["foot_x"]), float(before["foot_y"])])
        b = np.asarray([float(after["foot_x"]), float(after["foot_y"])])
        hit = segment_hit(a, b, p, q)
        if hit is None:
            continue
        t, u, movement = hit
        result = "count" if float(np.dot(movement, direction)) > 0 else "reverse"
        if result != event["result"] or abs(u - recorded_fraction) > 1e-3:
            continue
        t0, t1 = float(before["timestamp_seconds"]), float(after["timestamp_seconds"])
        crossing = {
            "time": t0 + t * (t1 - t0),
            "x": float(p[0] + u * (q[0] - p[0])),
            "y": float(p[1] + u * (q[1] - p[1])),
        }
        break
    if crossing is None:
        raise ValueError(f"Could not reconstruct crossing geometry for {event}")
    line_id = event["line_id"]
    approach, direction_name = line_id.rsplit("_", 1)
    return {
        **event,
        "event_key": f"{clip}|{line_id}|{cls}|{tid}",
        "track_key": track_key(clip, cls, tid),
        "approach": approach,
        "lane_direction": direction_name,
        "crossing_time": crossing["time"],
        "crossing_x": crossing["x"],
        "crossing_y": crossing["y"],
        "observation_count": len(records),
        "mean_confidence": float(np.mean([float(row["confidence"]) for row in records])),
    }


def deduplicate_events(events: list[dict[str, object]]) -> tuple[list[dict[str, object]], list[dict[str, object]], dict]:
    groups: dict[tuple[str, str], list[dict[str, object]]] = defaultdict(list)
    for event in events:
        groups[(str(event["clip_id"]), str(event["line_id"]))].append(event)
    kept, excluded = [], []
    aliases = {}
    for group_key in sorted(groups):
        candidates = sorted(groups[group_key], key=lambda row: (
            -int(row["observation_count"]), -float(row["mean_confidence"]),
            float(row["crossing_time"]), str(row["class_name"]), str(row["track_id"]),
        ))
        line_kept = []
        for event in candidates:
            duplicate_matches = []
            for earlier in line_kept:
                if event["class_name"] == earlier["class_name"]:
                    continue
                dt = abs(float(event["crossing_time"]) - float(earlier["crossing_time"]))
                distance = math.hypot(float(event["crossing_x"]) - float(earlier["crossing_x"]),
                                      float(event["crossing_y"]) - float(earlier["crossing_y"]))
                if dt < DUPLICATE_WINDOW_S and distance < DUPLICATE_DISTANCE_PX:
                    duplicate_matches.append((dt, distance, earlier))
            if duplicate_matches:
                dt, distance, keeper = min(duplicate_matches, key=lambda item: (item[0], item[1]))
                excluded.append({
                    "clip_id": event["clip_id"], "line_id": event["line_id"],
                    "excluded_track_id": event["track_id"], "excluded_class": event["class_name"],
                    "excluded_result": event["result"], "excluded_crossing_seconds": round(float(event["crossing_time"]), 6),
                    "excluded_x_px": round(float(event["crossing_x"]), 3), "excluded_y_px": round(float(event["crossing_y"]), 3),
                    "kept_track_id": keeper["track_id"], "kept_class": keeper["class_name"],
                    "kept_result": keeper["result"], "kept_crossing_seconds": round(float(keeper["crossing_time"]), 6),
                    "time_difference_seconds": round(dt, 6), "crossing_distance_px": round(distance, 3),
                    "reason": "different_class_same_gate_within_0.3s_and_100px",
                })
                aliases[event["track_key"]] = keeper["track_key"]
            else:
                line_kept.append(event)
                kept.append(event)
    return kept, excluded, aliases


def union_aliases(keys: set[tuple[str, str, str]], aliases: dict) -> dict:
    parent = {key: key for key in keys}

    def find(key):
        while parent[key] != key:
            parent[key] = parent[parent[key]]
            key = parent[key]
        return key

    for child, keeper in aliases.items():
        parent.setdefault(child, child)
        parent.setdefault(keeper, keeper)
        a, b = find(child), find(keeper)
        if a != b:
            parent[a] = b
    return {key: find(key) for key in parent}


def inside_triangle(point: np.ndarray, a: np.ndarray, b: np.ndarray, c: np.ndarray) -> bool:
    v0, v1, v2 = c - a, b - a, point - a
    dot00, dot01 = float(np.dot(v0, v0)), float(np.dot(v0, v1))
    dot02, dot11, dot12 = float(np.dot(v0, v2)), float(np.dot(v1, v1)), float(np.dot(v1, v2))
    denominator = dot00 * dot11 - dot01 * dot01
    if abs(denominator) < 1e-9:
        return False
    u = (dot11 * dot02 - dot01 * dot12) / denominator
    v = (dot00 * dot12 - dot01 * dot02) / denominator
    return u >= -1e-9 and v >= -1e-9 and u + v <= 1 + 1e-9


def classify_location(point: np.ndarray, clip: str, gates: dict) -> tuple[str, str, float]:
    x, y = float(point[0]), float(point[1])
    width, height = FRAME_SIZE
    if x <= EDGE_MARGIN_PX or x >= width - EDGE_MARGIN_PX or y <= EDGE_MARGIN_PX or y >= height - EDGE_MARGIN_PX:
        return "a_screen_edge", "", math.hypot(x - gates[clip]["roundabout_center"][0], y - gates[clip]["roundabout_center"][1])
    center = np.asarray(gates[clip]["roundabout_center"], dtype=float)
    radius = float(np.linalg.norm(point - center))
    if radius <= ROUNDABOUT_RADIUS_PX:
        return "c_roundabout", "", radius
    matching_corridors = []
    for line_id, line in gates[clip]["lines"].items():
        if not line_id.endswith("_in"):
            continue
        p, q = np.asarray(line["p1"], dtype=float), np.asarray(line["p2"], dtype=float)
        if inside_triangle(point, center, p, q):
            approach = line_id[:-3]
            midpoint = (p + q) / 2
            matching_corridors.append((float(np.linalg.norm(point - midpoint)), approach))
    if matching_corridors:
        _, approach = min(matching_corridors)
        return "b_entry_to_roundabout", approach, radius
    return "d_other", "", radius


def candidate_class_switch(
    direction: str,
    point: np.ndarray,
    endpoint_time: float,
    own_entity: tuple[str, str, str],
    records_by_key: dict,
    entity_by_key: dict,
) -> list[dict[str, object]]:
    matches = []
    for key, records in records_by_key.items():
        if key[1] not in NEIGHBOR_CLASSES:
            continue
        if entity_by_key.get(key, key) == own_entity:
            continue
        first, last = records[0], records[-1]
        if direction == "exits_only":
            temporal_gap = endpoint_time - float(last["timestamp_seconds"])
            other_point = np.asarray([float(last["foot_x"]), float(last["foot_y"])])
            relation = "previous_track_ended"
        else:
            temporal_gap = float(first["timestamp_seconds"]) - endpoint_time
            other_point = np.asarray([float(first["foot_x"]), float(first["foot_y"])])
            relation = "next_track_started"
        distance = float(np.linalg.norm(point - other_point))
        if 0 <= temporal_gap <= CLASS_SWITCH_WINDOW_S and distance <= CLASS_SWITCH_DISTANCE_PX:
            matches.append({
                "clip_id": key[0], "other_track_id": key[2], "other_class": key[1],
                "relation": relation, "temporal_gap_seconds": temporal_gap,
                "distance_px": distance,
            })
    return sorted(matches, key=lambda row: (row["temporal_gap_seconds"], row["distance_px"]))


def render_overlay(background_path: Path, output_path: Path, one_sided_rows: list[dict[str, object]]) -> None:
    image = cv2.imread(str(background_path))
    if image is None:
        raise FileNotFoundError(background_path)
    colors = {
        "a_screen_edge": (0, 80, 255),
        "b_entry_to_roundabout": (0, 165, 255),
        "c_roundabout": (220, 0, 220),
        "d_other": (200, 200, 200),
    }
    legend = "Exit-only start points: A edge | B entry-roundabout | C roundabout | D other"
    cv2.rectangle(image, (10, 10), (2200, 78), (0, 0, 0), -1)
    cv2.putText(image, legend, (25, 56), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (255, 255, 255), 2, cv2.LINE_AA)
    for row in one_sided_rows:
        x, y = int(round(float(row["endpoint_x_px"]))), int(round(float(row["endpoint_y_px"])))
        color = colors[str(row["location_category"])]
        cv2.circle(image, (x, y), 12, color, -1, cv2.LINE_AA)
        cv2.circle(image, (x, y), 15, (255, 255, 255), 2, cv2.LINE_AA)
        label = f"{row['track_id']} {row['class_name']}"
        cv2.putText(image, label, (x + 12, y - 8), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (0, 0, 0), 4, cv2.LINE_AA)
        cv2.putText(image, label, (x + 12, y - 8), cv2.FONT_HERSHEY_SIMPLEX, 0.65, color, 2, cv2.LINE_AA)
    if not cv2.imwrite(str(output_path), image, [cv2.IMWRITE_JPEG_QUALITY, 93]):
        raise OSError(output_path)


def main() -> None:
    if OUT.exists():
        raise FileExistsError(f"Refusing to overwrite diagnosis output: {OUT}")
    gates = json.loads(GATE_PATH.read_text(encoding="utf-8"))["clips"]
    tracks = load_tracks()
    raw_events = [row for row in read_csv(EVENTS_PATH) if row["line_side"] == "vehicle"]
    events = [event_geometry(row, tracks, gates) for row in raw_events]
    deduped, excluded, aliases = deduplicate_events(events)
    alias_map = union_aliases(set(tracks), aliases)

    count_table = []
    tally: dict[tuple[str, str, str], dict[str, int]] = defaultdict(lambda: {"count": 0, "reverse": 0})
    for event in deduped:
        direction = str(event["line_id"]).rsplit("_", 1)[1]
        measure = "count" if event["result"] == "count" else "reverse"
        tally[(str(event["approach"]), direction, str(event["class_name"]))][measure] += 1
    for approach in APPROACHES:
        for direction in ("in", "out"):
            for object_class in ("car", "bus", "motorcycle"):
                value = tally[(approach, direction, object_class)]
                count_table.append({
                    "approach": APPROACH_SHORT[approach],
                    "direction": "entry" if direction == "in" else "exit",
                    "class_name": object_class,
                    "count_direction_crossings": value["count"],
                    "reverse_crossings": value["reverse"],
                })

    events_by_entity: dict[tuple, list[dict[str, object]]] = defaultdict(list)
    for event in deduped:
        entity = alias_map.get(event["track_key"], event["track_key"])
        events_by_entity[entity].append(event)
    records_by_entity: dict[tuple, list[tuple[tuple, list[dict[str, str]]]]] = defaultdict(list)
    for key, records in tracks.items():
        records_by_entity[alias_map.get(key, key)].append((key, records))

    one_sided = []
    switch_matches_by_entity = {}
    for entity, entity_events in events_by_entity.items():
        has_in = any(event["line_id"].endswith("_in") for event in entity_events)
        has_out = any(event["line_id"].endswith("_out") for event in entity_events)
        if has_in == has_out:
            continue
        direction = "exits_only" if has_out else "entries_only"
        target_events = [event for event in entity_events if event["line_id"].endswith("_out" if has_out else "_in")]
        target_event = min(target_events, key=lambda row: float(row["crossing_time"]))
        candidate_tracks = records_by_entity.get(entity, [])
        if not candidate_tracks:
            continue
        # Longest observed member provides the representative trajectory for position analysis.
        representative_key, representative_records = min(candidate_tracks, key=lambda item: (-len(item[1]), item[0]))
        endpoint = representative_records[0] if has_out else representative_records[-1]
        point = np.asarray([float(endpoint["foot_x"]), float(endpoint["foot_y"])])
        category, corridor, center_distance = classify_location(point, str(target_event["clip_id"]), gates)
        timestamp = float(endpoint["timestamp_seconds"])
        aliases_list = sorted(candidate_tracks, key=lambda item: item[0])
        matches = candidate_class_switch(
            direction, point, timestamp, entity, tracks, alias_map,
        )
        switch_matches_by_entity[entity] = matches
        one_sided.append({
            "clip_id": target_event["clip_id"],
            "one_sided_type": direction,
            "approach": APPROACH_SHORT[str(target_event["approach"])],
            "gate_line_id": target_event["line_id"],
            "track_id": representative_key[2],
            "class_name": representative_key[1],
            "alias_track_count": len(aliases_list),
            "alias_tracks": ";".join(f"{key[1]}:{key[2]}" for key, _ in aliases_list),
            "location_category": category,
            "location_label": LOCATION_LABELS[category],
            "corridor_approach": APPROACH_SHORT.get(corridor, ""),
            "endpoint_x_px": round(float(point[0]), 3),
            "endpoint_y_px": round(float(point[1]), 3),
            "endpoint_seconds": round(timestamp, 6),
            "roundabout_center_distance_px": round(center_distance, 3),
            "class_transition_candidate": bool(matches),
            "class_transition_candidate_count": len(matches),
            "class_transition_tracks": ";".join(f"{m['other_class']}:{m['other_track_id']}" for m in matches),
            "class_transition_details": json.dumps(matches, ensure_ascii=False),
        })

    OUT.mkdir(parents=True)
    duplicate_fields = list(excluded[0]) if excluded else [
        "clip_id", "line_id", "excluded_track_id", "excluded_class", "kept_track_id", "kept_class",
        "time_difference_seconds", "crossing_distance_px", "reason",
    ]
    write_csv(OUT / "duplicate_crossings_excluded.csv", excluded, duplicate_fields)
    write_csv(OUT / "vehicle_volume_after_dedup_by_approach_class.csv", count_table, list(count_table[0]))
    write_csv(OUT / "one_sided_track_details.csv", one_sided, list(one_sided[0]) if one_sided else [
        "clip_id", "one_sided_type", "approach", "track_id", "class_name", "location_category"
    ])

    location_summary = []
    for one_sided_type in ("exits_only", "entries_only"):
        subset = [row for row in one_sided if row["one_sided_type"] == one_sided_type]
        for approach in APPROACHES:
            for object_class in ("car", "bus", "motorcycle"):
                class_subset = [row for row in subset if row["approach"] == APPROACH_SHORT[approach]
                                and row["class_name"] == object_class]
                for category in LOCATION_CATEGORIES:
                    selected = [row for row in class_subset if row["location_category"] == category]
                    location_summary.append({
                        "one_sided_type": one_sided_type,
                        "approach": APPROACH_SHORT[approach],
                        "class_name": object_class,
                        "location_category": category,
                        "location_label": LOCATION_LABELS[category],
                        "track_count": len(selected),
                        "class_transition_candidate_count": sum(bool(row["class_transition_candidate"]) for row in selected),
                    })
    write_csv(OUT / "one_sided_location_summary.csv", location_summary, list(location_summary[0]))

    deduped_in = sum(row["count_direction_crossings"] for row in count_table if row["direction"] == "entry")
    deduped_out = sum(row["count_direction_crossings"] for row in count_table if row["direction"] == "exit")
    difference = abs(deduped_in - deduped_out)
    mean_directional_volume = (deduped_in + deduped_out) / 2 if deduped_in + deduped_out else 0
    difference_percent = 100 * difference / mean_directional_volume if mean_directional_volume else 0.0
    balance_summary = [{
        "entry_count": deduped_in,
        "exit_count": deduped_out,
        "absolute_difference": difference,
        "entry_exit_ratio": round(deduped_in / deduped_out, 6) if deduped_out else "",
        "absolute_difference_percent_of_mean": round(difference_percent, 3),
        "excluded_duplicate_crossings": len(excluded),
    }]
    write_csv(OUT / "entry_exit_balance_after_dedup.csv", balance_summary, list(balance_summary[0]))

    duplicate_track_keys = {tuple(row[k] for k in ("clip_id", "excluded_class", "excluded_track_id")) for row in excluded}
    exit_only_0481 = [row for row in one_sided if row["clip_id"] == "DJI_0481" and row["one_sided_type"] == "exits_only"]
    render_overlay(ROOT / "outputs/task009/roi_preparation_20261111/DJI_0481_mid_source.png",
                   OUT / "DJI_0481_exits_only_start_locations.jpg", exit_only_0481)

    overall_location_counts = {}
    for direction in ("exits_only", "entries_only"):
        selected = [row for row in one_sided if row["one_sided_type"] == direction]
        overall_location_counts[direction] = {
            category: sum(row["location_category"] == category for row in selected)
            for category in LOCATION_CATEGORIES
        }
        overall_location_counts[direction]["class_transition_candidates"] = sum(bool(row["class_transition_candidate"]) for row in selected)
    exits_only_by_approach = {}
    for approach in APPROACHES:
        exits_only_by_approach[APPROACH_SHORT[approach]] = {
            category: sum(row["approach"] == APPROACH_SHORT[approach]
                          and row["location_category"] == category
                          for row in one_sided if row["one_sided_type"] == "exits_only")
            for category in LOCATION_CATEGORIES
        }

    report = [
        "# TASK-009 차량 진입·진출 불균형 진단 (v3)",
        "",
        "## 중복 통과 제거 후 균형",
        "",
        f"- 다른 클래스 차량 트랙이 같은 기준선을 0.3초 미만·100px 미만 간격으로 통과한 {len(excluded)}건을 중복 제외했다.",
        "- 한 이벤트가 여러 후보와 겹치면 관측 수가 가장 많은 트랙을 남기고, 동률은 평균 confidence와 시간·ID 순으로 결정했다.",
        f"- 제거 후 진입 {deduped_in}회, 진출 {deduped_out}회, 절대 차이 {difference}회; 진입/진출 비율 {deduped_in / deduped_out:.3f}:1, 대칭 차이율 {difference_percent:.2f}%.",
        "",
        "## 한쪽 방향만 통과한 트랙 위치",
        "",
        f"회전부 안은 각 클립의 기준선 JSON `roundabout_center` 반경 {ROUNDABOUT_RADIUS_PX:.0f}px 원으로 조작화했다. 진입선-회전부 사이는 중심점과 각 진입선 양 끝점을 이은 삼각형 영역 중 회전부 원 바깥으로 분류했다. 화면 끝 범주가 우선 적용된다.",
        "다른 클래스 전환 후보는 차종 클래스(car/bus/motorcycle/bicycle)가 다른 트랙의 끝점/시작점이 시간 2초 이내, 거리 150px 이내일 때로 정의했다. person 클래스는 제외했다. exits-only의 시작점 전에는 이전 트랙 종료, entries-only의 끝점 후에는 다음 트랙 시작을 확인했다.",
        "",
        "| 유형 | 분류 | 건수 | 클래스 전환 후보 |",
        "|---|---|---:|---:|",
    ]
    for direction in ("exits_only", "entries_only"):
        for category in LOCATION_CATEGORIES:
            selected = [row for row in one_sided if row["one_sided_type"] == direction and row["location_category"] == category]
            report.append(f"| {direction} | {LOCATION_LABELS[category]} | {len(selected)} | {sum(bool(row['class_transition_candidate']) for row in selected)} |")
    report.extend([
        "",
        "### 진출만 있는 트랙: 접근로별 시작 위치",
        "",
        "| 접근로 | 화면 끝 | 진입선-회전부 | 회전부 안 | 기타 |",
        "|---|---:|---:|---:|---:|",
    ])
    for approach, values in exits_only_by_approach.items():
        report.append(f"| {approach} | {values['a_screen_edge']} | {values['b_entry_to_roundabout']} | {values['c_roundabout']} | {values['d_other']} |")
    report.extend([
        "",
        "### 진입만 있는 트랙: 접근로별 종료 위치",
        "",
        "| 접근로 | 화면 끝 | 진입선-회전부 | 회전부 안 | 기타 |",
        "|---|---:|---:|---:|---:|",
    ])
    for approach in APPROACHES:
        short = APPROACH_SHORT[approach]
        values = {category: sum(row["one_sided_type"] == "entries_only" and row["approach"] == short
                                and row["location_category"] == category for row in one_sided)
                  for category in LOCATION_CATEGORIES}
        report.append(f"| {short} | {values['a_screen_edge']} | {values['b_entry_to_roundabout']} | {values['c_roundabout']} | {values['d_other']} |")
    report.extend([
        "",
        f"- 0481 진출만 있는 트랙 시작점 overlay에는 {len(exit_only_0481)}개 트랙을 표시했다.",
        "- 세부 중복 제외 목록과 트랙별 위치·전환 후보는 CSV에서 확인한다. 자동 클래스 전환 후보는 동일 차량임을 확정한 것이 아니다.",
        "",
        "## 산출물",
        "",
        "- `duplicate_crossings_excluded.csv`: 중복 제외 이벤트와 보존 이벤트, 시간·위치 간격.",
        "- `vehicle_volume_after_dedup_by_approach_class.csv`, `entry_exit_balance_after_dedup.csv`.",
        "- `one_sided_track_details.csv`, `one_sided_location_summary.csv`.",
        "- `DJI_0481_exits_only_start_locations.jpg`.",
        "",
    ])
    (OUT / "report.md").write_text("\n".join(report), encoding="utf-8")

    metadata = {
        "schema": "stu_task009_vehicle_balance_diagnosis_v1",
        "inputs_sha256": {
            str(EVENTS_PATH.relative_to(ROOT)): sha256(EVENTS_PATH),
            str(GATE_PATH.relative_to(ROOT)): sha256(GATE_PATH),
            str((BASE / "summary.meta.json").relative_to(ROOT)): sha256(BASE / "summary.meta.json"),
        },
        "thresholds": {
            "duplicate_time_seconds_exclusive": DUPLICATE_WINDOW_S,
            "duplicate_crossing_distance_px_exclusive": DUPLICATE_DISTANCE_PX,
            "screen_edge_margin_px": EDGE_MARGIN_PX,
            "roundabout_center_radius_px": ROUNDABOUT_RADIUS_PX,
            "class_transition_time_seconds_inclusive": CLASS_SWITCH_WINDOW_S,
            "class_transition_distance_px_inclusive": CLASS_SWITCH_DISTANCE_PX,
        },
        "deduplication_keeper_rule": "longest observation count, then highest mean confidence, earliest crossing, class and track ID",
        "excluded_duplicate_crossing_count": len(excluded),
        "counts_after_dedup": {"entry": deduped_in, "exit": deduped_out,
                                "difference": difference, "difference_percent_of_mean": round(difference_percent, 3)},
        "one_sided_track_counts_by_category": overall_location_counts,
        "exits_only_by_approach": exits_only_by_approach,
        "files": {},
    }
    script = Path(__file__).resolve()
    metadata["script"] = str(script.relative_to(ROOT))
    metadata["script_sha256"] = sha256(script)
    for path in sorted(OUT.rglob("*")):
        if path.is_file() and path.name != "summary.meta.json":
            metadata["files"][path.relative_to(OUT).as_posix()] = sha256(path)
    (OUT / "summary.meta.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"output": str(OUT.relative_to(ROOT)), "excluded_duplicates": len(excluded),
                      "balance": balance_summary[0], "one_sided_location_counts": overall_location_counts,
                      "exits_only_by_approach": exits_only_by_approach,
                      "exits_only_0481": len(exit_only_0481)}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
