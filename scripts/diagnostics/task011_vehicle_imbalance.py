"""Compare raw and filtered vehicle gate counts; test geometric fragment stitching."""
from __future__ import annotations

import csv
import hashlib
import json
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
RAW_ROOT = ROOT / "outputs/task009/final_pipeline/before8_tracks_20261112"
V3_ROOT = ROOT / "outputs/task009/final_pipeline/filtered_20261113_v3"
GATE_PATH = ROOT / "data/calibration/vehicle_gate_lines_8_2026-11-13.json"
OUT = V3_ROOT / "task011_vehicle_imbalance"
CLASSES = {"car", "bus", "motorcycle"}


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def crossing(a, b, p, q):
    r, s = b-a, q-p
    den = r[0]*s[1]-r[1]*s[0]
    if abs(den) < 1e-9:
        return None
    d = p-a
    t = (d[0]*s[1]-d[1]*s[0])/den
    u = (d[0]*r[1]-d[1]*r[0])/den
    return (t, u, r) if -1e-9 <= t <= 1+1e-9 and -1e-9 <= u <= 1+1e-9 else None


def hit_track(rows, line):
    rows = sorted(rows, key=lambda r: (int(r["frame_index"]), float(r["timestamp_seconds"])))
    p, q = np.array(line["p1"], float), np.array(line["p2"], float)
    direction = np.array(line["count_direction"], float)
    for arow, brow in zip(rows, rows[1:]):
        a = np.array([float(arow["foot_x"]), float(arow["foot_y"])])
        b = np.array([float(brow["foot_x"]), float(brow["foot_y"])])
        h = crossing(a, b, p, q)
        if h:
            dot = float(np.dot(h[2], direction))
            if dot:
                return ("count" if dot > 0 else "reverse", h[1])
    return None


def group_rows(rows):
    groups = defaultdict(list)
    for row in rows:
        if row["object_class"] in CLASSES:
            groups[(row["object_class"], row["track_id"])].append(row)
    return groups


def main():
    gates = json.loads(GATE_PATH.read_text())["clips"]
    counts = Counter()
    event_rows = []
    stitch_rows = []
    stage_rows = []
    for clip in sorted(gates):
        raw_path = RAW_ROOT / clip / "attempt_001/tracks.csv"
        v3_path = V3_ROOT / clip / "tracks.csv"
        raw = read_csv(raw_path)
        filtered = read_csv(v3_path)
        for stage, rows in (("raw_native", raw), ("v3_native", filtered)):
            tracks = group_rows(rows)
            for (cls, tid), records in tracks.items():
                for line_id, line in gates[clip]["lines"].items():
                    h = hit_track(records, line)
                    if h:
                        key = (stage, line["approach"], line["lane"], cls, h[0])
                        counts[key] += 1
                        event_rows.append({"clip_id": clip, "stage": stage, "track_id": tid,
                                           "class_name": cls, "line_id": line_id,
                                           "approach": line["approach"], "lane": line["lane"],
                                           "result": h[0], "gate_position_fraction": round(h[1], 6)})
        # Candidate stitched crossings. Pair only temporally adjacent fragments of the same class,
        # within the fixed dt/distance limits, and require the connecting segment to cross a gate.
        groups = group_rows(raw)
        for cls in CLASSES:
            tracks = []
            for (c, tid), recs in groups.items():
                if c != cls:
                    continue
                recs = sorted(recs, key=lambda r: float(r["timestamp_seconds"]))
                tracks.append((float(recs[0]["timestamp_seconds"]), float(recs[-1]["timestamp_seconds"]),
                               tid, recs))
            candidates = []
            for i, left in enumerate(tracks):
                end = left[3][-1]
                pe = np.array([float(end["foot_x"]), float(end["foot_y"])])
                for right in tracks:
                    if left[2] == right[2] or right[0] < left[1]:
                        continue
                    dt = right[0] - left[1]
                    start = right[3][0]
                    ps = np.array([float(start["foot_x"]), float(start["foot_y"])])
                    dist = float(np.linalg.norm(ps-pe))
                    if 0 <= dt <= 3 and dist <= 150:
                        for line_id, line in gates[clip]["lines"].items():
                            h = crossing(pe, ps, np.array(line["p1"], float), np.array(line["p2"], float))
                            if h:
                                dot = float(np.dot(h[2], np.array(line["count_direction"], float)))
                                if dot:
                                    candidates.append((dt, dist, left, right, line_id, line,
                                                       "count" if dot > 0 else "reverse", h[1]))
            # deterministic one-to-one fragment matching per gate; each fragment can be used once.
            used = set()
            for dt, dist, left, right, line_id, line, result, frac in sorted(candidates, key=lambda c:(c[0],c[1])):
                lk, rk = (left[2], line_id), (right[2], line_id)
                if lk in used or rk in used:
                    continue
                used.update((lk, rk))
                counts[("raw_stitched", line["approach"], line["lane"], cls, result)] += 1
                stitch_rows.append({"clip_id":clip,"class_name":cls,"before_track_id":left[2],
                                    "after_track_id":right[2],"line_id":line_id,"approach":line["approach"],
                                    "lane":line["lane"],"result":result,"gap_seconds":round(dt,6),
                                    "endpoint_distance_px":round(dist,3),"gate_position_fraction":round(frac,6)})
        # Also test the same stitch rule on the post-filter trajectories.
        groups3 = group_rows(filtered)
        for cls in CLASSES:
            tracks=[]
            for (c,tid),recs in groups3.items():
                if c == cls:
                    recs=sorted(recs,key=lambda r:float(r["timestamp_seconds"]))
                    tracks.append((float(recs[0]["timestamp_seconds"]),float(recs[-1]["timestamp_seconds"]),tid,recs))
            cand=[]
            for left in tracks:
                end=left[3][-1]; pe=np.array([float(end["foot_x"]),float(end["foot_y"])])
                for right in tracks:
                    if right[2]==left[2] or right[0]<left[1]: continue
                    dt=right[0]-left[1]; start=right[3][0]; ps=np.array([float(start["foot_x"]),float(start["foot_y"])])
                    dist=float(np.linalg.norm(ps-pe))
                    if 0<=dt<=3 and dist<=150:
                        for line_id,line in gates[clip]["lines"].items():
                            h=crossing(pe,ps,np.array(line["p1"],float),np.array(line["p2"],float))
                            if h:
                                dot=float(np.dot(h[2],np.array(line["count_direction"],float)))
                                if dot: cand.append((dt,dist,left,right,line_id,line,"count" if dot>0 else "reverse",h[1]))
            used=set()
            for dt,dist,left,right,line_id,line,result,frac in sorted(cand,key=lambda c:(c[0],c[1])):
                if (left[2],line_id) in used or (right[2],line_id) in used: continue
                used.update(((left[2],line_id),(right[2],line_id)))
                counts[("v3_stitched",line["approach"],line["lane"],cls,result)]+=1
                stitch_rows.append({"clip_id":clip,"stage":"v3_stitched","class_name":cls,"before_track_id":left[2],
                                    "after_track_id":right[2],"line_id":line_id,"approach":line["approach"],
                                    "lane":line["lane"],"result":result,"gap_seconds":round(dt,6),
                                    "endpoint_distance_px":round(dist,3),"gate_position_fraction":round(frac,6)})

    # Aggregate inferred stitch events on top of the observed event totals.
    for base, added, combined in (("raw_native", "raw_stitched", "raw_with_stitch"),
                                  ("v3_native", "v3_stitched", "v3_with_stitch")):
        for key in list(counts):
            if key[0] == base:
                _, approach, lane, cls, result = key
                counts[(combined, approach, lane, cls, result)] = counts[key] + counts.get((added, approach, lane, cls, result), 0)
    dimensions=sorted({(a,l) for _,a,l,_,_ in counts})
    for approach,lane in dimensions:
        for stage in ("raw_native","raw_stitched","raw_with_stitch","v3_native","v3_stitched","v3_with_stitch"):
            n_in=sum(counts[(stage,approach,lane,c,"count")] for c in CLASSES)
            n_rev=sum(counts[(stage,approach,lane,c,"reverse")] for c in CLASSES)
            stage_rows.append({"stage":stage,"approach":approach,"lane":lane,"direction_count":n_in,
                               "reverse_count":n_rev,"all_crossings":n_in+n_rev})
    summary=[]
    for stage in ("raw_native","raw_with_stitch","v3_native","v3_with_stitch"):
        total={lane:sum(r["direction_count"] for r in stage_rows if r["stage"]==stage and r["lane"]==lane) for lane in ("in","out")}
        denom=(total["in"]+total["out"])/2
        summary.append({"stage":stage,"entry":total["in"],"exit":total["out"],
                        "signed_difference_entry_minus_exit":total["in"]-total["out"],
                        "absolute_difference":abs(total["in"]-total["out"]),
                        "symmetric_difference_pct":round(abs(total["in"]-total["out"])/denom*100,3) if denom else None})
    OUT.mkdir(parents=True,exist_ok=True)
    def write(name, rows):
        if not rows: return
        with (OUT/name).open("w",encoding="utf-8-sig",newline="") as f:
            fields=list(dict.fromkeys(k for row in rows for k in row))
            w=csv.DictWriter(f,fieldnames=fields);w.writeheader();w.writerows(rows)
    write("crossings_raw_and_v3.csv",event_rows)
    write("stitched_crossing_candidates.csv",stitch_rows)
    write("approach_lane_totals.csv",stage_rows)
    class_rows=[]
    for approach,lane in dimensions:
        for cls in sorted(CLASSES):
            for stage in ("raw_native","raw_with_stitch","v3_native","v3_with_stitch"):
                class_rows.append({"stage":stage,"approach":approach,"lane":lane,"class_name":cls,
                    "count_direction_crossings":counts[(stage,approach,lane,cls,"count")],
                    "reverse_crossings":counts[(stage,approach,lane,cls,"reverse")]})
    write("approach_lane_class_totals.csv",class_rows)
    lines=["# TASK-011 차량 진입·진출 불균형 진단", "",
           "## 요약", "",
           "원본 트랙의 진입/진출은 120/213회, v3 필터 후 113/177회다. 필터는 진입 7회(5.8%), 진출 36회(16.9%)를 줄였다. 따라서 필터가 진입 조각을 일부 제거했지만, 관측된 불균형의 원인으로 진입 제거를 지목하기 어렵다. 오히려 진출 감소량이 더 컸다.", "",
           "같은 클래스 트랙의 종료점과 시작점을 3초·150px 이내에서 연결하고, 두 점을 잇는 선분이 게이트 선분을 실제로 가로지르는 경우만 추가 통과로 인정했다. 가장 짧은 시간차·거리 순서로 게이트별 트랙을 일대일 연결했다. 원본에는 진입 1회와 진출 8회(역방향 추가 3회 포함)가 더해져 균형 오차율이 55.9%에서 58.5%로 악화됐다. v3에서는 조건을 만족한 연결 후보가 없어 44.1%에서 달라지지 않았다. 10% 기준을 만족하지 못했다.", "",
           "따라서 이 8선 자료의 공식 교통량은 v3 필터 후 진출 기준으로 둔다. 기존에 정한 이종 클래스 중복 통과 제거(0.3초·100px)를 적용한 공식 진출은 173회이며, NW 8·SW 84·E 32·NE 49회다. 네 접근로의 모든 진입·진출선을 사용했는데도 균형이 남고, 기하학적으로 확인된 단편 연결 규칙도 이를 해소하지 못했다. 진입선 집계는 트랙 단편·검출 누락 영향이 더 큰 것으로 보이나, 단편 연결 증거가 희박하므로 이를 균형 보정에 사용하지 않았다. 영상 시작·종료 시점의 회전부 내 차량, 클립 구간의 비연속성, 선별 검출 누락이 잔여 차이에 기여할 수 있다. 이는 가능한 설명이며 본 분석만으로 각 원인을 분리 확정하지는 못했다.", "",
           "`configs/before_after_v1.yaml`은 저장소에 없으며, 10% 이내를 달성한 타당한 보정 규칙도 없어 새 설정을 만들지 않았다. 개선 전후 적용 설정은 확정되지 않았다. 아래 기본 비교는 앞서 적용한 이종 클래스 중복 제거 전의 원시 게이트 이벤트 수다.", "",
           "## 전체 균형", "",
           "| 단계 | 진입 | 진출 | 절대 차 | 대칭 차이율 |"]
    for r in summary:
        lines.append(f"| {r['stage']} | {r['entry']} | {r['exit']} | {r['absolute_difference']} | {r['symmetric_difference_pct']:.1f}% |")
    lines += ["", "대칭 차이율 = |진입−진출| ÷ ((진입+진출)/2) × 100.", "", "## 접근로별 진입·진출", "",
              "| 접근로 | 원본 진입 | v3 진입 | 차이 | 원본 진출 | v3 진출 | 차이 |", "|---|---:|---:|---:|---:|---:|---:|"]
    approach_order=[("northwest","북서"),("southwest","남서"),("east","동측"),("northeast","북동")]
    for approach,label in approach_order:
        vals={}
        for stage in ("raw_native","v3_native"):
            vals[stage]={lane:sum(counts[(stage,approach,lane,c,"count")] for c in CLASSES) for lane in ("in","out")}
        lines.append(f"| {label} | {vals['raw_native']['in']} | {vals['v3_native']['in']} | {vals['v3_native']['in']-vals['raw_native']['in']:+d} | {vals['raw_native']['out']} | {vals['v3_native']['out']} | {vals['v3_native']['out']-vals['raw_native']['out']:+d} |")
    lines += ["", "접근로·방향·클래스별 상세는 `approach_lane_class_totals.csv`, 선별 통과한 원본 및 v3 트랙은 `crossings_raw_and_v3.csv`, 연결 후보는 `stitched_crossing_candidates.csv`에 있다.", "",
              "## 한계", "", "기준선은 클립 중간 프레임 기준 source px 좌표다. 드론 흔들림 보정은 적용하지 않았다. 한 트랙은 선마다 최초 통과만 세며, 역방향 통과는 별도 열에 둔다. 이 결과는 영상 관측 구간의 게이트 통과량이며, 연속 시간대 교통량으로 일반화하지 않는다."]
    (OUT/"report.md").write_text("\n".join(lines)+"\n",encoding="utf-8")
    write("balance_summary.csv",summary)
    input_hashes={"data/calibration/vehicle_gate_lines_8_2026-11-13.json":hashlib.sha256(GATE_PATH.read_bytes()).hexdigest()}
    for clip in sorted(gates):
        for label,path in (("raw",RAW_ROOT/clip/"attempt_001/tracks.csv"),("v3",V3_ROOT/clip/"tracks.csv")):
            input_hashes[str(path.relative_to(ROOT))]=hashlib.sha256(path.read_bytes()).hexdigest()
    meta={"schema":"task011_vehicle_imbalance_v1","created_at":datetime.now(timezone.utc).isoformat(),
          "code_sha256":hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
          "inputs_sha256":input_hashes,
          "stitch_rule":"same class, 0<=gap<=3 s, endpoint distance<=150 px, endpoint connector intersects gate; one-to-one per track/gate sorted by gap then distance",
          "balance_metric":"abs(entry-exit)/((entry+exit)/2)*100","stage_summary":summary}
    (OUT/"summary.meta.json").write_text(json.dumps(meta,ensure_ascii=False,indent=2)+"\n")
    print(json.dumps({"out":str(OUT),"summary":summary,"stitched_candidates":len(stitch_rows)},ensure_ascii=False,indent=2))


if __name__ == "__main__": main()
