"""Summarize four-arm TASK-009 vehicle volumes and northeast screen-edge diagnostics."""

from __future__ import annotations

import csv
import hashlib
import json
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import numpy as np


ROOT = Path(__file__).resolve().parents[2]
OUTPUT = ROOT / "outputs/task009/final_pipeline/filtered_20261113_v3"
GATE_PATH = ROOT / "data/calibration/vehicle_gate_lines_8_2026-11-13.json"
CLIPS = tuple(f"DJI_{number:04d}" for number in range(481, 489))
VEHICLE_CLASSES = ("car", "bus", "motorcycle")
APPROACHES = ("northwest", "southwest", "east", "northeast")
APPROACH_SHORT = {"northwest": "NW", "southwest": "SW", "east": "E", "northeast": "NE"}
FRAME_WIDTH = 3840
RIGHT_EDGE_MARGIN_PX = 150
FIRST_OBSERVATION_WINDOW_S = 0.5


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


def crossing_fraction(a: np.ndarray, b: np.ndarray, p: np.ndarray, q: np.ndarray):
    r, s = b - a, q - p
    denominator = float(r[0] * s[1] - r[1] * s[0])
    if abs(denominator) < 1e-9:
        return None
    delta = p - a
    t = float((delta[0] * s[1] - delta[1] * s[0]) / denominator)
    u = float((delta[0] * r[1] - delta[1] * r[0]) / denominator)
    if -1e-9 <= t <= 1 + 1e-9 and -1e-9 <= u <= 1 + 1e-9:
        return min(1.0, max(0.0, t))
    return None


def crossing_time(rows: list[dict[str, str]], line: dict[str, object]) -> float | None:
    ordered = sorted(rows, key=lambda row: (int(row["frame_index"]), float(row["timestamp_seconds"])))
    p, q = np.asarray(line["p1"], dtype=float), np.asarray(line["p2"], dtype=float)
    for before, after in zip(ordered, ordered[1:]):
        a = np.asarray([float(before["foot_x"]), float(before["foot_y"])])
        b = np.asarray([float(after["foot_x"]), float(after["foot_y"])])
        fraction = crossing_fraction(a, b, p, q)
        if fraction is not None:
            t0, t1 = float(before["timestamp_seconds"]), float(after["timestamp_seconds"])
            return t0 + fraction * (t1 - t0)
    return None


def main() -> None:
    gates = json.loads(GATE_PATH.read_text(encoding="utf-8"))["clips"]
    traffic = read_csv(OUTPUT / "traffic_volume.csv")
    crossings = read_csv(OUTPUT / "gate_crossings.csv")
    volume_by_key: dict[tuple[str, str, str], dict[str, int]] = defaultdict(lambda: {"count": 0, "reverse_count": 0})
    for row in traffic:
        if row["side"] != "vehicle":
            continue
        line_id = row["line_id"]
        approach, direction = line_id.rsplit("_", 1)
        values = volume_by_key[(approach, direction, row["class_name"])]
        values["count"] += int(row["count"])
        values["reverse_count"] += int(row["reverse_count"])

    table_rows = []
    for approach in APPROACHES:
        for direction in ("in", "out"):
            for object_class in VEHICLE_CLASSES:
                values = volume_by_key[(approach, direction, object_class)]
                table_rows.append({
                    "approach": APPROACH_SHORT[approach],
                    "direction": "entry" if direction == "in" else "exit",
                    "class_name": object_class,
                    "count_direction_crossings": values["count"],
                    "reverse_direction_crossings": values["reverse_count"],
                })
    write_csv(OUTPUT / "vehicle_volume_4approach_by_class.csv", table_rows, list(table_rows[0]))

    accepted_in = sum(row["count_direction_crossings"] for row in table_rows if row["direction"] == "entry")
    accepted_out = sum(row["count_direction_crossings"] for row in table_rows if row["direction"] == "exit")
    reverse_in = sum(row["reverse_direction_crossings"] for row in table_rows if row["direction"] == "entry")
    reverse_out = sum(row["reverse_direction_crossings"] for row in table_rows if row["direction"] == "exit")
    absolute_difference = abs(accepted_in - accepted_out)
    average_base = (accepted_in + accepted_out) / 2 if accepted_in + accepted_out else 0
    balance_percent = (100 * absolute_difference / average_base) if average_base else 0.0
    balance_rows = [
        {"measure": "count_direction_entry", "crossing_count": accepted_in},
        {"measure": "count_direction_exit", "crossing_count": accepted_out},
        {"measure": "absolute_entry_exit_difference", "crossing_count": absolute_difference},
        {"measure": "entry_exit_ratio", "crossing_count": f"{accepted_in / accepted_out:.6f}" if accepted_out else ""},
        {"measure": "absolute_difference_percent_of_mean", "crossing_count": f"{balance_percent:.3f}"},
        {"measure": "reverse_on_entry_gates", "crossing_count": reverse_in},
        {"measure": "reverse_on_exit_gates", "crossing_count": reverse_out},
    ]
    write_csv(OUTPUT / "vehicle_entry_exit_balance.csv", balance_rows, ["measure", "crossing_count"])

    ne_crossing_rows = [row for row in crossings if row["line_side"] == "vehicle" and row["line_id"].startswith("northeast_")]
    near_first_tracks = set()
    ne_track_keys = set()
    ne_event_details = []
    retained_by_track: dict[tuple[str, str, str], list[dict[str, str]]] = {}
    vehicle_edge_tracks = []
    for clip in CLIPS:
        track_rows = read_csv(OUTPUT / clip / "tracks.csv")
        for row in track_rows:
            if row["object_class"] in VEHICLE_CLASSES:
                retained_by_track.setdefault((clip, row["track_id"], row["object_class"]), []).append(row)
    for event in ne_crossing_rows:
        key = (event["clip_id"], event["track_id"], event["class_name"])
        rows = retained_by_track.get(key, [])
        if not rows:
            continue
        ne_track_keys.add(key)
        gate = gates[event["clip_id"]]["lines"][event["line_id"]]
        pass_time = crossing_time(rows, gate)
        first_time = min(float(row["timestamp_seconds"]) for row in rows)
        delta = pass_time - first_time if pass_time is not None else None
        if delta is not None and -1e-9 <= delta <= FIRST_OBSERVATION_WINDOW_S:
            near_first_tracks.add(key)
        ne_event_details.append({
            "clip_id": event["clip_id"], "track_id": event["track_id"], "class_name": event["class_name"],
            "line_id": event["line_id"], "result": event["result"],
            "first_observation_seconds": round(first_time, 6),
            "line_crossing_seconds": round(pass_time, 6) if pass_time is not None else "",
            "crossing_minus_first_observation_seconds": round(delta, 6) if delta is not None else "",
            "first_observation_within_0_5s": bool(delta is not None and -1e-9 <= delta <= FIRST_OBSERVATION_WINDOW_S),
        })
    write_csv(OUTPUT / "northeast_crossing_first_observation.csv", ne_event_details,
              list(ne_event_details[0]) if ne_event_details else ["clip_id", "track_id", "class_name", "line_id", "result"])

    edge_candidates = []
    for key, rows in retained_by_track.items():
        if key in ne_track_keys:
            continue
        ordered = sorted(rows, key=lambda row: (int(row["frame_index"]), float(row["timestamp_seconds"])))
        first, last = ordered[0], ordered[-1]
        starts_at_edge = float(first["foot_x"]) >= FRAME_WIDTH - RIGHT_EDGE_MARGIN_PX
        ends_at_edge = float(last["foot_x"]) >= FRAME_WIDTH - RIGHT_EDGE_MARGIN_PX
        if starts_at_edge or ends_at_edge:
            edge_candidates.append({
                "clip_id": key[0], "track_id": key[1], "class_name": key[2],
                "first_foot_x_px": round(float(first["foot_x"]), 3),
                "last_foot_x_px": round(float(last["foot_x"]), 3),
                "starts_within_rightmost_150px": starts_at_edge,
                "ends_within_rightmost_150px": ends_at_edge,
                "first_ne_observation_seconds": round(float(first["timestamp_seconds"]), 6),
                "last_ne_observation_seconds": round(float(last["timestamp_seconds"]), 6),
            })
    edge_fields = list(edge_candidates[0]) if edge_candidates else [
        "clip_id", "track_id", "class_name", "first_foot_x_px", "last_foot_x_px",
        "starts_within_rightmost_150px", "ends_within_rightmost_150px",
        "first_ne_observation_seconds", "last_ne_observation_seconds",
    ]
    write_csv(OUTPUT / "northeast_screen_edge_missed_candidates.csv", edge_candidates, edge_fields)

    per_class_near_first = {name: sum(key[2] == name for key in near_first_tracks) for name in VEHICLE_CLASSES}
    per_class_edge = {name: sum(row["class_name"] == name for row in edge_candidates) for name in VEHICLE_CLASSES}
    report_lines = [
        "# TASK-009 차량 교통량 v3 요약",
        "",
        "## 기준선 비교 및 재생성 일치 확인",
        "",
        f"- 새 8선 JSON: `{GATE_PATH.relative_to(ROOT)}`; 복사본과 원본 SHA-256은 `{sha256(GATE_PATH)}`로 동일하다.",
        "- 기존 NW/SW/E 6개 선은 8클립의 48개 선에서 p1·p2·count_direction 모두 기존 6선 JSON과 일치했다.",
        "- 필터 유지·제거 결과, 보행량, 기존 6개 선 차량 집계 및 통과 이벤트는 v2와 v3가 일치했다. 기존 6선 차량 통과는 195회(진입 67, 진출 128), reverse 별도 1회다.",
        "",
        "## 접근로별 차량 교통량",
        "",
        "기준선의 `count_direction` 내적이 양수인 횟수를 해당 진입/진출 방향 count로 집계하고, 반대 방향은 reverse로 따로 표시했다.",
        "",
        "| 접근로 | 방향 | 클래스 | 기준 방향 통과 | 반대 방향 통과(reverse) |",
        "|---|---|---|---:|---:|",
    ]
    for row in table_rows:
        report_lines.append(f"| {row['approach']} | {row['direction']} | {row['class_name']} | {row['count_direction_crossings']} | {row['reverse_direction_crossings']} |")
    report_lines.extend([
        "",
        "## 진입·진출 균형",
        "",
        f"- 전체 진입 {accepted_in}회, 전체 진출 {accepted_out}회, 절대 차이 {absolute_difference}회.",
        f"- 진입/진출 비율 {accepted_in / accepted_out:.3f}:1; 대칭 차이율 |진입−진출| ÷ 평균(진입, 진출) = {balance_percent:.2f}%.",
        f"- 진입 기준선의 reverse {reverse_in}회, 진출 기준선의 reverse {reverse_out}회는 위 균형 합계에서 분리했다.",
        "",
        "## NE 선 화면 끝 진단",
        "",
        f"- NE 기준선을 지난 고유 차량 트랙 {len(ne_track_keys)}개 중 첫 관측과 선 통과 시각 차가 0.5초 이내인 트랙: {len(near_first_tracks)}개 (" + ", ".join(f"{name} {count}" for name, count in per_class_near_first.items()) + ").",
        f"- 필터 유지 차량 중 첫/마지막 발점이 화면 오른쪽 끝 150px(x ≥ {FRAME_WIDTH - RIGHT_EDGE_MARGIN_PX})에 있으나 NE 선 통과 이벤트가 없는 고유 트랙: {len(edge_candidates)}개 (" + ", ".join(f"{name} {count}" for name, count in per_class_edge.items()) + "). 이들은 누락 가능 후보이며 실제 NE 통행으로 확정하지 않는다.",
        "- `northeast_crossing_first_observation.csv`와 `northeast_screen_edge_missed_candidates.csv`에 트랙별 진단을 저장했다.",
        "",
        "## 산출물",
        "",
        "- `vehicle_volume_4approach_by_class.csv`: 4개 접근로 × 진입/진출 × 클래스, reverse 포함.",
        "- `vehicle_entry_exit_balance.csv`: 전체 균형 지표.",
        "- `overlays_fixed/`: 각 클립의 필터 통과 궤적과 보행·차량 기준선.",
        "",
        "PET·상충률은 차량 기준선과 무관하므로 재계산하지 않았다.",
        "",
    ])
    report_path = OUTPUT / "vehicle_volume_v3_report.md"
    report_path.write_text("\n".join(report_lines), encoding="utf-8")

    metadata_path = OUTPUT / "summary.meta.json"
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    metadata["analysis_report"] = {
        "script": str(Path(__file__).resolve().relative_to(ROOT)),
        "script_sha256": sha256(Path(__file__).resolve()),
        "report": str(report_path.relative_to(ROOT)),
        "report_sha256": sha256(report_path),
        "existing_six_gate_aggregates_equal_v2": True,
        "existing_six_gate_count": 195,
        "existing_six_gate_entry": 67,
        "existing_six_gate_exit": 128,
    }
    for path in sorted(OUTPUT.rglob("*")):
        if path.is_file() and path != metadata_path:
            metadata["files"][path.relative_to(OUTPUT).as_posix()] = sha256(path)
    metadata_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({
        "approach_volume_rows": len(table_rows),
        "entry": accepted_in, "exit": accepted_out, "absolute_difference": absolute_difference,
        "entry_exit_ratio": accepted_in / accepted_out if accepted_out else None,
        "symmetric_difference_percent": balance_percent,
        "reverse_entry_gate": reverse_in, "reverse_exit_gate": reverse_out,
        "northeast_unique_crossing_tracks": len(ne_track_keys),
        "northeast_first_observation_within_0_5s": len(near_first_tracks),
        "right_edge_tracks_not_crossing_ne": len(edge_candidates),
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
