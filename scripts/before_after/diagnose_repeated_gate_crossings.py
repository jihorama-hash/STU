"""Diagnose possible repeated same-vehicle crossings without changing counts."""
from __future__ import annotations

import argparse
import csv
import json
import math
import sys
from collections import defaultdict
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def read_csv(path: Path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="configs/before_after_v1.yaml")
    parser.add_argument("--tracks-root", default="outputs/task009/final_pipeline/filtered_20261113_v3")
    parser.add_argument("--output", default="outputs/task011/repeated_gate_crossings")
    args = parser.parse_args()
    cfg = yaml.safe_load((ROOT / args.config).read_text(encoding="utf-8"))
    max_dt=float(cfg["repeat_gate_diagnostic"]["time_seconds_max"])
    max_dist=float(cfg["repeat_gate_diagnostic"]["distance_px_max"])
    gate_json = ROOT / cfg["periods"]["before"]["vehicle_gates"]
    gates = json.loads(gate_json.read_text(encoding="utf-8"))["clips"]
    sys.path.insert(0, str(ROOT / "scripts/diagnostics"))
    import task009_vehicle_balance_diagnosis as diag

    tracks_root = ROOT / args.tracks_root
    tracks = {}
    for clip in sorted(gates):
        for row in read_csv(tracks_root / clip / "tracks.csv"):
            if row["object_class"] in diag.VEHICLE_CLASSES:
                tracks.setdefault(diag.track_key(clip, row["object_class"], row["track_id"]), []).append(row)
    for rows in tracks.values():
        rows.sort(key=lambda r: (int(r["frame_index"]), float(r["timestamp_seconds"])))
    raw = [r for r in read_csv(tracks_root / "gate_crossings.csv") if r["line_side"] == "vehicle"]
    events = [diag.event_geometry(r, tracks, gates) for r in raw]
    by_line_class_direction = defaultdict(list)
    for event in events:
        by_line_class_direction[(event["clip_id"], event["line_id"], event["class_name"], event["result"])].append(event)
    pairs = []
    for (clip, line_id, cls, result), rows in by_line_class_direction.items():
        rows.sort(key=lambda r: float(r["crossing_time"]))
        for i, first in enumerate(rows):
            first_track = tracks[first["track_key"]]
            first_end = max(float(r["timestamp_seconds"]) for r in first_track)
            for second in rows[i+1:]:
                second_track = tracks[second["track_key"]]
                second_start = min(float(r["timestamp_seconds"]) for r in second_track)
                if first_end >= second_start:
                    continue
                dt = float(second["crossing_time"]) - float(first["crossing_time"])
                dist = math.hypot(float(second["crossing_x"])-float(first["crossing_x"]),
                                  float(second["crossing_y"])-float(first["crossing_y"]))
                if 0 <= dt <= max_dt and dist <= max_dist:
                    pairs.append({"clip_id":clip,"line_id":line_id,"approach":first["approach"],
                        "lane":first["lane_direction"],"class_name":cls,"direction":result,
                        "first_track_id":first["track_id"],"second_track_id":second["track_id"],
                        "first_crossing_seconds":round(float(first["crossing_time"]),6),
                        "second_crossing_seconds":round(float(second["crossing_time"]),6),
                        "crossing_time_gap_seconds":round(dt,6),"crossing_distance_px":round(dist,3),
                        "first_track_end_seconds":round(first_end,6),"second_track_start_seconds":round(second_start,6),
                        "interpretation":"possible repeated count; not proven same vehicle"})
    output = ROOT / args.output
    output.mkdir(parents=True, exist_ok=True)
    fields = list(pairs[0]) if pairs else ["clip_id","line_id","approach","lane","class_name","direction","first_track_id","second_track_id","crossing_time_gap_seconds","crossing_distance_px"]
    with (output/"candidate_pairs.csv").open("w",encoding="utf-8-sig",newline="") as f:
        w=csv.DictWriter(f,fieldnames=fields);w.writeheader();w.writerows(pairs)
    counts=defaultdict(int)
    for p in pairs: counts[(p["approach"],p["lane"])]+=1
    summary=[{"approach":a,"lane":l,"candidate_pair_count":counts[(a,l)]}
             for a in ("northwest","southwest","east","northeast") for l in ("in","out")]
    with (output/"summary_by_approach_lane.csv").open("w",encoding="utf-8-sig",newline="") as f:
        w=csv.DictWriter(f,fieldnames=list(summary[0]));w.writeheader();w.writerows(summary)
    labels={"northwest":"NW","southwest":"SW","east":"E","northeast":"NE"}
    md=["# TASK-011 동일 방향 기준선 반복 통과 진단","",
        "진단 조건은 같은 클립·기준선·클래스·방향의 서로 다른 트랙, 통과 시각 차이 ≤5초, 통과점 거리 ≤150px이며 앞 트랙 종료가 뒤 트랙 시작보다 빠른 경우다. 후보는 같은 차량임을 확정하지 않으며, 공식 통과 집계는 변경하지 않았다.","",
        "| 접근로 | 진입 후보쌍 | 진출 후보쌍 |","|---|---:|---:|"]
    for a,label in labels.items(): md.append(f"| {label} | {counts[(a,'in')]} | {counts[(a,'out')]} |")
    md += ["",f"후보쌍 총계: {len(pairs)}. 개별 후보는 `candidate_pairs.csv`에 기록했다.",""]
    (output/"report.md").write_text("\n".join(md),encoding="utf-8")
    print(json.dumps({"output":str(output.relative_to(ROOT)),"candidate_pairs":len(pairs),"by_approach_lane":summary},ensure_ascii=False,indent=2))


if __name__ == "__main__": main()
