"""저장된 개선 전후 PET 후보의 CPU 영상 검토 자료를 만들고 판정은 비워 둔다."""

from __future__ import annotations

import argparse
from collections import defaultdict
import csv
from datetime import datetime, timezone
from fractions import Fraction
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import cv2
import numpy as np
import yaml


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/diagnostics'))
from task009_pet_dei_v2 import circle_occupancy_intervals

BUS_IDS = {'DJI_0602': ['1699'], 'DJI_0603': ['267'],
           'DJI_0608': ['3163', '4370'], 'DJI_0609': ['1956']}
COLORS = [(255, 220, 0), (255, 0, 255)]
DUPLICATES = {'PETV2000042', 'PETV2000043'}


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def read_csv(path):
    with path.open(encoding='utf-8-sig', newline='') as stream:
        return list(csv.DictReader(stream))


def write_csv(path, rows):
    with path.open('x', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def crop_bounds(center, size, width, height):
    w, h = min(size, width), min(size, height)
    x = min(max(0, round(center[0] - w / 2)), width - w)
    y = min(max(0, round(center[1] - h / 2)), height - h)
    return x, y, x + w, y + h


def trace(image, rows, color, origin=(0, 0)):
    for a, b in zip(rows, rows[1:]):
        if int(b['frame_index']) - int(a['frame_index']) != 2:
            continue
        pa = (round(float(a['foot_x']) - origin[0]), round(float(a['foot_y']) - origin[1]))
        pb = (round(float(b['foot_x']) - origin[0]), round(float(b['foot_y']) - origin[1]))
        cv2.line(image, pa, pb, color, 2, cv2.LINE_AA)


def draw_box(image, row, color, origin=(0, 0)):
    p1 = (round(float(row['x1']) - origin[0]), round(float(row['y1']) - origin[1]))
    p2 = (round(float(row['x2']) - origin[0]), round(float(row['y2']) - origin[1]))
    cv2.rectangle(image, p1, p2, color, 2)
    label = f"#{row['track_id']} {row['object_class']}"
    anchor = (max(2, min(image.shape[1] - 180, p1[0])), max(20, min(image.shape[0] - 5, p1[1] - 7)))
    cv2.putText(image, label, anchor, cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 0), 3)
    cv2.putText(image, label, anchor, cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 1)


def caption(image, lines):
    header = np.full((28 * len(lines) + 10, image.shape[1], 3), 25, np.uint8)
    for i, line in enumerate(lines):
        cv2.putText(header, line, (8, 24 + 28 * i), cv2.FONT_HERSHEY_SIMPLEX, 0.48,
                    (240, 240, 240), 1, cv2.LINE_AA)
    return np.vstack([header, image])


def before_events():
    """동결 R5 on 결과와 저장된 해시로 검토 입력을 구성한다."""
    source = ROOT / 'outputs/task011/runs/before/v3_r5/r5_on_final'
    pet_root = source / 'pet_dei'
    meta_path = pet_root / 'summary.meta.json'
    meta = json.loads(meta_path.read_text())
    event_path = pet_root / 'pet_interactions_v2.csv'
    excluded_path = pet_root / 'bicycle_motorcycle_duplicates_excluded.csv'
    inputs = {str(meta_path.relative_to(ROOT)): digest(meta_path)}
    for path in (event_path, excluded_path):
        assert digest(path) == meta['files'][path.name]
        inputs[str(path.relative_to(ROOT))] = digest(path)
    excluded = {r['event_id'] for r in read_csv(excluded_path)}
    primary = [r for r in read_csv(event_path)
               if r['radius_px'] == '64' and r['event_id'] not in excluded]
    events = [r for r in primary if float(r['pet_seconds']) < 1.5]
    assert (len(primary), len(events)) == (38, 11)
    filter_meta = json.loads((source / 'filtered/summary.meta.json').read_text())
    for event in events:
        cid = event['clip_id']
        filtered = source / f'filtered/{cid}/tracks.csv'
        raw = ROOT / filter_meta['input_track_root'] / cid / 'attempt_001/tracks.csv'
        event.update(filtered_track_path=str(filtered.relative_to(ROOT)),
                     filtered_tracks_sha256=meta['input_sha256'][str(filtered.relative_to(ROOT))],
                     raw_track_path=str(raw.relative_to(ROOT)),
                     raw_tracks_sha256=filter_meta['input_sha256'][str(raw.relative_to(ROOT))])
    return event_path, events, inputs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True)
    parser.add_argument('--period', choices=('before', 'after'), default='after')
    parser.add_argument('--config', default='configs/before_after_v1.yaml')
    parser.add_argument('--source', help='Alternate candidate directory; disables afternoon-specific annotations')
    parser.add_argument('--source-audit')
    args = parser.parse_args()
    output = ROOT / args.output
    output.mkdir(parents=True, exist_ok=False)
    bus_ids = BUS_IDS if args.period == 'after' and not args.source else {}
    duplicates = DUPLICATES if args.period == 'after' and not args.source else set()
    if args.period == 'before':
        event_path, events, source_inputs = before_events()
    else:
        source = ROOT / (args.source or 'outputs/task011/resume_tmux_20261126_01/pet_candidates')
        event_path = source / 'candidate_events_review.csv'
        metadata = json.loads(Path(str(event_path) + '.meta.json').read_text())
        assert digest(event_path) == metadata['artifact_sha256']
        events = [r for r in read_csv(event_path) if r['radius_px'] == '64' and float(r['pet_seconds']) < 1.5]
        if not args.source:
            assert len(events) == 9
        source_inputs = {}
    config_path = ROOT / args.config
    config = yaml.safe_load(config_path.read_text())
    fps = float(Fraction(str(config['tracking']['fps'])))
    step = int(config['tracking']['frame_step'])
    assert step == 2
    inputs = {str(event_path.relative_to(ROOT)): digest(event_path),
              str(config_path.relative_to(ROOT)): digest(config_path)}
    inputs.update(source_inputs)
    groups = {}
    raw_groups = {}
    video_paths = {}
    if args.period == 'after':
        audit = json.loads((ROOT / (args.source_audit or 'outputs/task011/resume_tmux_20261126_01/tracking/input_audit.json')).read_text())
    else:
        audit = {'inputs_sha256': {f"data/raw/before/{r['filename']}": r['sha256'] for r in read_csv(ROOT / 'manifests/raw_videos.csv')}}
        inputs['manifests/raw_videos.csv'] = digest(ROOT / 'manifests/raw_videos.csv')
    for cid in sorted({r['clip_id'] for r in events}):
        example = next(r for r in events if r['clip_id'] == cid)
        wanted = {(r[f'{p}_class_name'], r[f'{p}_track_id']) for r in events if r['clip_id'] == cid for p in ('first', 'second')}
        for path_field, hash_field, destination in [
            ('filtered_track_path', 'filtered_tracks_sha256', groups),
            ('raw_track_path', 'raw_tracks_sha256', raw_groups),
        ]:
            path = ROOT / example[path_field]
            assert digest(path) == example[hash_field]
            inputs[example[path_field]] = example[hash_field]
            destination[cid] = defaultdict(list)
            with path.open(encoding='utf-8-sig', newline='') as stream:
                for row in csv.DictReader(stream):
                    key = (row['object_class'], row['track_id'])
                    if key in wanted:
                        destination[cid][key].append(row)
            for rows in destination[cid].values():
                rows.sort(key=lambda row: int(row['frame_index']))
        video = ROOT / config['periods'][args.period]['video_root'] / f'{cid}.MP4'
        expected = audit['inputs_sha256'][str(video.relative_to(ROOT))]
        assert digest(video) == expected
        inputs[str(video.relative_to(ROOT))] = expected
        video_paths[cid] = video
        print(f'{cid}: source hashes verified', flush=True)
    (output / 'images/events').mkdir(parents=True)
    (output / 'images/bus_tracks').mkdir()
    review_rows, frame_rows, bus_rows, dwell_rows = [], [], [], []
    artifacts = []
    pending_frames = defaultdict(list)
    # 교차 시각 두 개와 바깥 ±1초, 중간 시각으로 사건당 5장을 고른다.
    for event in events:
        times = sorted([float(event['first_path_intersection_seconds']), float(event['second_path_intersection_seconds'])])
        samples = [times[0] - 1, times[0], sum(times) / 2, times[1], times[1] + 1]
        for index, requested in enumerate(samples, 1):
            frame_index = max(0, round(requested * fps / step) * step)
            pending_frames[event['clip_id']].append(('event', frame_index, event, index, requested))
    for cid, ids in bus_ids.items():
        for tid in ids:
            rows = raw_groups[cid][('bus', tid)]
            assert rows
            representative = max(rows, key=lambda r: float(r['confidence']) * (float(r['x2']) - float(r['x1'])) * (float(r['y2']) - float(r['y1'])))
            pending_frames[cid].append(('bus', int(representative['frame_index']), {'track_id': tid}, 0, representative))
    event_images = defaultdict(list)
    for cid in sorted(pending_frames):
        capture = cv2.VideoCapture(str(video_paths[cid]), cv2.CAP_FFMPEG,
                                  [cv2.CAP_PROP_HW_ACCELERATION, cv2.VIDEO_ACCELERATION_NONE])
        assert capture.isOpened()
        assert abs(capture.get(cv2.CAP_PROP_FPS) - fps) < 1e-8
        count = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
        cache_index, frame = None, None
        for kind, index, payload, slot, requested in sorted(pending_frames[cid], key=lambda item: item[1]):
            index = min(index, count - 1)
            if index != cache_index:
                capture.set(cv2.CAP_PROP_POS_FRAMES, index)
                ok, frame = capture.read()
                assert ok, (cid, index)
                assert abs(capture.get(cv2.CAP_PROP_POS_FRAMES) - index - 1) < 0.1
                cache_index = index
            if kind == 'event':
                event = payload
                center = (float(event['intersection_x_px']), float(event['intersection_y_px']))
                x0, y0, x1, y1 = crop_bounds(center, 600, frame.shape[1], frame.shape[0])
                image = frame[y0:y1, x0:x1].copy()
                cv2.circle(image, (round(center[0] - x0), round(center[1] - y0)), 64, (0, 255, 255), 1)
                cv2.drawMarker(image, (round(center[0] - x0), round(center[1] - y0)), (0, 255, 255), cv2.MARKER_CROSS, 14, 1)
                labels, flags = [], []
                for p, color in zip(('first', 'second'), COLORS):
                    key = (event[f'{p}_class_name'], event[f'{p}_track_id'])
                    rows = groups[cid][key]
                    observed = next((r for r in rows if int(r['frame_index']) == index), None)
                    near = [r for r in rows if min(float(event['first_path_intersection_seconds']), float(event['second_path_intersection_seconds'])) - 1 <= float(r['timestamp_seconds']) <= max(float(event['first_path_intersection_seconds']), float(event['second_path_intersection_seconds'])) + 1]
                    trace(image, near, color, (x0, y0))
                    if observed is not None:
                        draw_box(image, observed, color, (x0, y0))
                    labels.append(f'{p}: #{key[1]} {key[0]} - ' + ('observed' if observed else 'NO BOX AT THIS FRAME'))
                    flags.append(observed is not None)
                lines = [f"{event['event_id']} {cid} {event['crosswalk_id']} f={index} t={index/fps:.3f}s",
                         *labels, 'R=64px; native 600px crop; model classes; verdict UNSET']
                if event['event_id'] in duplicates:
                    lines.append('USER FLAG: 042/043 same bus-bicycle pair; UNDECIDED')
                image = caption(image, lines)
                path = output / f"images/events/{event['event_id']}_{slot:02d}_f{index:06d}.png"
                assert cv2.imwrite(str(path), image)
                event_images[event['event_id']].append((slot, path))
                artifacts.append(path)
                frame_rows.append({'event_id': event['event_id'], 'clip_id': cid, 'sample_number': slot,
                    'requested_seconds': requested, 'source_frame_index': index, 'actual_seconds': index/fps,
                    'crop_x0_source_px': x0, 'crop_y0_source_px': y0, 'crop_width_px': x1-x0, 'crop_height_px': y1-y0,
                    'first_box_observed': flags[0], 'second_box_observed': flags[1], 'crop_path': str(path.relative_to(output))})
            else:
                tid = payload['track_id']
                rows = raw_groups[cid][('bus', tid)]
                rep = requested
                center = ((float(rep['x1'])+float(rep['x2']))/2, (float(rep['y1'])+float(rep['y2']))/2)
                size = max(600, int(max(float(rep['x2'])-float(rep['x1']), float(rep['y2'])-float(rep['y1'])) + 100))
                x0,y0,x1,y1 = crop_bounds(center, size, frame.shape[1], frame.shape[0])
                image = frame[y0:y1,x0:x1].copy()
                draw_box(image, rep, (0,255,0), (x0,y0))
                image = caption(image, [f'{cid} #{tid} model class=bus f={index} t={index/fps:.3f}s',
                    'Representative observed box: max confidence * area; verdict UNSET'])
                path = output / f'images/bus_tracks/{cid}_bus_{tid}_appearance.png'
                cv2.imwrite(str(path), image)
                artifacts.append(path)
                overview = frame.copy()
                trace(overview, rows, (0,255,0))
                related = [e for e in events if e['clip_id']==cid and any(e[f'{p}_track_id']==tid and e[f'{p}_class_name']=='bus' for p in ('first','second'))]
                for event in related:
                    c = (round(float(event['intersection_x_px'])), round(float(event['intersection_y_px'])))
                    cv2.circle(overview,c,64,(0,165,255),3)
                    cv2.putText(overview,event['event_id'],c,cv2.FONT_HERSHEY_SIMPLEX,0.8,(0,165,255),2)
                overview = cv2.resize(overview,(1280,720))
                overview = caption(overview,[f'{cid} #{tid} complete raw foot-point trace; sampled gaps not connected; frame {index} background'])
                overview_path = output / f'images/bus_tracks/{cid}_bus_{tid}_full_trace.jpg'
                cv2.imwrite(str(overview_path),overview)
                artifacts.append(overview_path)
                times=np.array([float(r['timestamp_seconds']) for r in rows])
                xy=np.array([[float(r['foot_x']),float(r['foot_y'])] for r in rows])
                totals={}
                for event in related:
                    intervals=circle_occupancy_intervals(rows,np.array([float(event['intersection_x_px']),float(event['intersection_y_px'])]),64)
                    total=sum(b-a for a,b in intervals)
                    totals[event['event_id']]=total
                    prefix=next(p for p in ('first','second') if event[f'{p}_track_id']==tid and event[f'{p}_class_name']=='bus')
                    a,b=float(event[f'{prefix}_circle_entry_seconds']),float(event[f'{prefix}_circle_exit_seconds'])
                    dwell_rows.append({'clip_id':cid,'track_id':tid,'event_id':event['event_id'],
                        'radius_px':64,'intersection_x_px':event['intersection_x_px'],'intersection_y_px':event['intersection_y_px'],
                        'full_track_circle_intervals_json':json.dumps(intervals), 'full_track_total_circle_residence_s':total,
                        'saved_event_selected_entry_s':a,'saved_event_selected_exit_s':b,'saved_event_selected_residence_s':b-a,
                        'basis':'existing piecewise-linear foot path; missing intervals bridged as PET source method; not observed continuous dwell'})
                bus_rows.append({'clip_id':cid,'track_id':tid,'model_class':'bus','observations':len(rows),
                    'start_s':times[0],'end_s':times[-1],'duration_span_s':times[-1]-times[0],
                    'foot_path_length_source_px':float(np.linalg.norm(np.diff(xy,axis=0),axis=1).sum()),
                    'net_foot_displacement_source_px':float(np.linalg.norm(xy[-1]-xy[0])),
                    'max_observation_gap_s':float(np.max(np.diff(times))),
                    'circle_residence_s_by_event_json':json.dumps(totals),
                    'representative_frame':index,'representative_time_s':index/fps,
                    'appearance_crop_path':str(path.relative_to(output)), 'full_trace_path':str(overview_path.relative_to(output)),
                    'judgment':'','reviewer':'','notes':''})
        capture.release()
        print(f'{cid}: crops generated',flush=True)
    for event in events:
        paths=[p for _,p in sorted(event_images[event['event_id']])]
        assert len(paths)==5
        images=[cv2.imread(str(p)) for p in paths]
        sheet=np.hstack(images)
        path=output/f"images/events/{event['event_id']}_contact_sheet.jpg"
        cv2.imwrite(str(path),sheet,[cv2.IMWRITE_JPEG_QUALITY,94])
        artifacts.append(path)
        review_rows.append({'event_id':event['event_id'],'clip_id':event['clip_id'],'facility':event['crosswalk_id'],
            'pet_seconds_auto_candidate':event['pet_seconds'],
            'first_track_id':event['first_track_id'],'first_model_class':event['first_class_name'],
            'second_track_id':event['second_track_id'],'second_model_class':event['second_class_name'],
            'first_path_crossing_s':event['first_path_intersection_seconds'],'second_path_crossing_s':event['second_path_intersection_seconds'],
            'crop_paths_json':json.dumps([str(p.relative_to(output)) for p in paths]),
            'contact_sheet_path':str(path.relative_to(output)),
            'user_flagged_possible_duplicate':'PETV2000042|PETV2000043' if event['event_id'] in duplicates else '',
            'judgment':'','reviewer':'','notes':''})
    for name,rows in [('review_table.csv',review_rows),('frame_manifest.csv',frame_rows),
                      ('bus_track_summary.csv',bus_rows),('bus_circle_dwell_by_event.csv',dwell_rows)]:
        if rows:
            path=output/name;write_csv(path,rows);artifacts.append(path)
    lines=['# 改善後 PET 自動候補の動画確認資料'.replace('改善後 PET 自動候補の動画確認資料','개선 후 PET 자동 후보 영상 검토 자료'),'',
        '- 대상: 64px PET<1.5초 자동 후보 9건. 판정은 하지 않았고 CSV의 judgment/reviewer/notes는 비워 두었다.',
        '- 사건당 5장: 두 경로 교차 시각 중 이른 시각−1초, 이른 시각, 두 시각의 중간, 늦은 시각, 늦은 시각+1초. 가장 가까운 2프레임 처리 격자의 원본 프레임을 사용했다.',
        '- 사건 이미지는 교차점 중심 원본 화소 600×600 크롭에 설명 여백을 추가했다. 화소 확대·축소는 하지 않았다. 박스는 해당 프레임에서 실제 관측된 추적 박스만 표시한다. 관측이 없으면 NO BOX AT THIS FRAME으로 표시하며 보간 박스는 만들지 않았다.',
        '- 두 궤적은 청록·자홍, 교차점과 64px 원은 노랑이다. 표시 클래스는 모델 출력이며 실제 객체 종류를 확정하지 않는다. 선은 관측점 사이만 연결하고 표본 누락 구간은 끊었다.',
        '- PETV2000042·PETV2000043은 사용자 지정에 따라 같은 버스–자전거 쌍의 중복 집계 의심 후보로 표시했다. 제외·병합·확정 판정은 하지 않았으며 기존 9건을 유지했다.',
        '- bus 요약은 지정한 5개 raw 궤적 전체의 시작·끝·기간, 발점 경로 길이와 순변위(px), 최대 관측 공백을 기록했다. 기간은 처음~마지막 관측 시각 차이이며 공백도 포함한다. 이동거리는 세계좌표(m)나 주행거리로 해석하지 않는다.',
        '- bus 원 체류시간은 사건별 원 중심이 달라 bus_circle_dwell_by_event.csv에 구분했다. 전체 궤적의 선형 경로로 구한 총 원 점유시간과 저장 사건에서 선택된 단일 원 점유구간을 각각 기록했다. 누락 관측 사이의 선형 연결은 기존 PET 방법과 같으며, 연속 실관측 체류시간으로 확정하지 않는다.',
        '- bus 형상 크롭은 관측 박스의 confidence×area가 가장 큰 원본 프레임을 선택했다. 선택 기준은 형태 확인을 돕기 위한 것이며 bus 판정이 아니다.',
        '- 원본 영상은 CPU 소프트웨어 디코딩으로 읽었다. 모델·GPU·기존 PET 재산출·기존 결과 수정·커밋·push는 수행하지 않았다.','',
        '## 사건별 검토표','', '| 사건 | 클립·시설 | 궤적 | 원본 크롭 모음 |', '|---|---|---|---|']
    for r in review_rows:
        lines.append(f"| {r['event_id']} | {r['clip_id']} {r['facility']} | {r['first_model_class']} #{r['first_track_id']} / {r['second_model_class']} #{r['second_track_id']} | [5장]({r['contact_sheet_path']}) |")
    lines+=['','## bus 전체 궤적 요약','', '| 클립·ID | 지속시간(초) | 경로 길이(px) | 순변위(px) | 형상 크롭 | 전체 궤적 |','|---|---:|---:|---:|---|---|']
    for r in bus_rows:
        lines.append(f"| {r['clip_id']} #{r['track_id']} | {r['duration_span_s']:.3f} | {r['foot_path_length_source_px']:.2f} | {r['net_foot_displacement_source_px']:.2f} | [원본]({r['appearance_crop_path']}) | [궤적]({r['full_trace_path']}) |")
    lines+=['','- review_table.csv: 9건 검토표와 크롭 경로, 빈 판정 칸.','- frame_manifest.csv: 45개 원본 프레임 번호·실제 시각·크롭 원점·박스 관측 여부.',
            '- bus_track_summary.csv: 5개 전체 궤적 요약과 빈 판정 칸.','- bus_circle_dwell_by_event.csv: 8개 bus–사건 조합의 원 체류시간 내역.','']
    if args.period == 'before':
        # 개선 후 전용 bus/중복 안내 대신 개선 전 사건 목록만 작성한다.
        lines = ['# 개선 전 PET 자동 후보 영상 검토 자료', '',
            '- 대상: R5 on, 64px, 이륜차 중복 제외 후 PET<1.5초 11건. 판단은 비워 두었다.',
            '- 사건당 5장: 이른 경로 교차 시각−1초, 이른 시각, 중간 시각, 늦은 시각, 늦은 시각+1초.',
            '- 원본 600×600px 크롭에 설명 여백을 추가했다. 2프레임 처리 격자에서 가장 가까운 프레임을 사용했다.',
            '- 실제 관측 박스만 표시한다. 관측 없음은 NO BOX AT THIS FRAME으로 표시하며 보간하지 않는다.',
            '- 청록·자홍은 두 궤적, 노랑은 교차점·64px 원이다. 클래스는 모델 출력이며 실제 객체 종류는 미확정이다.',
            '- source_px 좌표이며 프레임별 정합을 새로 적용하지 않았다. 누락 표본 사이 궤적 선은 끊었다.',
            '- CPU 소프트웨어 디코딩만 사용했다. 기존 분석 결과·원본·후보 통계는 보존했다.',
            '- review_table.csv의 judgment/reviewer/notes는 공란이다. frame_manifest.csv는 55장 프레임·관측 여부 목록이다.',
            '- input_manifest.json에 입력 SHA-256과 사건 ID를 기록했다. 모든 산출물에 .meta.json을 제공한다.', '',
            '| 사건 | 클립·시설 | 궤적 | 자동 PET(초) | 원본 크롭 모음 |',
            '|---|---|---|---:|---|']
        for r in review_rows:
            lines.append(f"| {r['event_id']} | {r['clip_id']} {r['facility']} | {r['first_model_class']} #{r['first_track_id']} / {r['second_model_class']} #{r['second_track_id']} | {r['pet_seconds_auto_candidate']} | [5장]({r['contact_sheet_path']}) |")
        lines.append('')
    if args.source:
        lines = ['# 오전 PET 자동 후보 검토 자료', '',
                 f'- 반경 64px, PET<1.5초, 이륜차 중복 제외 후 후보 {len(events)}건.',
                 '- 사건당 5장: 이른 시각−1초 / 이른 시각 / 중간 / 늦은 시각 / 늦은 시각+1초.',
                 '- 실제 관측 박스만 표시. 관측 없음: NO BOX AT THIS FRAME. 판단 칸은 공란.',
                 '- 등록된 중간 프레임 고정 ROI·미검증 축척 사용. 확정 PET가 아니다.',
                 '- 차량 교통량: NOT_OBSERVABLE (수동 집계 없음).', '']
        if not review_rows:
            for name, fields in [('review_table.csv', ['event_id','clip_id','facility','pet_seconds_auto_candidate','judgment','reviewer','notes']),
                                 ('frame_manifest.csv',['event_id','clip_id','frame_index','observed'])]:
                path=output/name
                with path.open('x', encoding='utf-8-sig', newline='') as stream:
                    csv.DictWriter(stream, fieldnames=fields).writeheader()
                artifacts.append(path)
            lines.append('자동 후보 없음. 미검출 부재를 의미하지 않는다.')
    readme=output/'README.md';readme.write_text('\n'.join(lines));artifacts.append(readme)
    manifest=output/'input_manifest.json'
    manifest.write_text(json.dumps({'inputs_sha256':inputs,'source_event_ids':[e['event_id'] for e in events],
        'fps':str(config['tracking']['fps']),'frame_step':step,'period':args.period,'gpu_used':False,'judgments_made':False},ensure_ascii=False,indent=2))
    artifacts.append(manifest)
    meta={'created_at_utc':datetime.now(timezone.utc).isoformat(),
          'code_commit':subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip(),
          'script_sha256':digest(Path(__file__)),'inputs_sha256':inputs,'coordinate_system':'source_px_native_crop',
          'units':['source_pixels','seconds'],'review_status':'review_materials_only_judgment_blank','gpu_used':False}
    for artifact in artifacts:
        with Path(str(artifact)+'.meta.json').open('x',encoding='utf-8') as stream:
            json.dump({**meta,'artifact_sha256':digest(artifact)},stream,ensure_ascii=False,indent=2)
    assert all(digest(ROOT/name)==value for name,value in inputs.items())
    print(f'COMPLETE: events={len(review_rows)}, frames={len(frame_rows)}, bus_tracks={len(bus_rows)}, dwell_rows={len(dwell_rows)}',flush=True)


if __name__=='__main__':
    main()
