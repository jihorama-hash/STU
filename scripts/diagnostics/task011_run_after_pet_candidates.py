"""7클립 완료·해시 검증 뒤 CPU에서 개선 후 자동 PET 후보를 산출한다."""

from __future__ import annotations

import argparse
import csv
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

import numpy as np
import yaml


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/diagnostics'))
sys.path.insert(0, str(ROOT / 'scripts/before_after'))
from task011_after_tracking import digest, validated
import task009_pet_dei_v2 as pet
from task009_pet_dei_v2_supplement import poisson_exact_interval
from compare import exact_rate_ratio
from pet_scope import load_pet_scope


def read_csv(path):
    with path.open(encoding='utf-8-sig', newline='') as stream:
        return list(csv.DictReader(stream))


def write_json(path, data):
    with path.open('x', encoding='utf-8') as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)
        stream.write('\n')


def write_csv(path, rows, fields=None):
    with path.open('x', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=fields or list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def process_alive(pid):
    try:
        os.kill(pid, 0)
        stat = Path(f'/proc/{pid}/stat')
        return not stat.exists() or stat.read_text().rsplit(')', 1)[1].strip().split()[0] != 'Z'
    except ProcessLookupError:
        return False


def tracking_state(clip_root):
    attempts = sorted(clip_root.glob('attempt_*'))
    for attempt in attempts:
        if (attempt / 'interrupted.json').is_file():
            continue
        if (attempt / '.complete').is_file():
            return 'complete', attempt
        log = attempt / 'console.log'
        if log.exists() and 'Traceback (most recent call last)' in log.read_text(errors='replace'):
            raise RuntimeError(f'Tracking failure in {attempt}')
    return ('running' if attempts else 'queued'), None


def run_child(command, log_path):
    with log_path.open('x') as stream:
        env = os.environ.copy()
        env['PYTHONPATH'] = str(ROOT / 'src')
        subprocess.run(command, cwd=ROOT, stdout=stream, stderr=subprocess.STDOUT, check=True, env=env)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True)
    parser.add_argument('--wait-tracking-pid', type=int, required=True)
    parser.add_argument('--source-audit', default='outputs/task011/after_pet_20261126_01/input_audit.json')
    parser.add_argument('--config', default='configs/before_after_v1.yaml')
    parser.add_argument('--scope', default='configs/pet_scope_v1.yaml')
    parser.add_argument('--roi-json', default='data/calibration/jaywalk_roi_after.json')
    parser.add_argument('--mask-root')
    parser.add_argument('--build-review', action='store_true')
    args = parser.parse_args()
    output = ROOT / args.output
    output.mkdir(parents=True, exist_ok=True)
    assert not (output / 'job_inputs.json').exists(), 'Job already launched; refusing overwrite'
    config_path = ROOT / args.config
    scope_path = ROOT / args.scope
    roi_path = ROOT / args.roi_json
    cfg = yaml.safe_load(config_path.read_text())
    before_config = yaml.safe_load((ROOT / 'outputs/task011/checkpoint_configs/before_after_r5_on.yaml').read_text())
    for key in ('weights', 'tracking', 'filters', 'pet'):
        current, baseline = dict(cfg[key]), dict(before_config[key])
        if key == 'pet':
            current.pop('roi_json_by_period', None); baseline.pop('roi_json_by_period', None)
        if current != baseline:
            raise ValueError(f'Before numerical baseline differs before PET: {key}')
    _, scope = load_pet_scope(scope_path, 'after')
    roi = json.loads(roi_path.read_text())
    assert roi['analysis_ready'] and roi['review_status'] == 'automatic_candidates_only_not_confirmed_pet'
    audit_path = ROOT / args.source_audit
    source_audit = json.loads(audit_path.read_text())
    assert digest(config_path) == source_audit['config_sha256']
    files = {str(path.relative_to(ROOT)): digest(path) for path in (config_path, scope_path, roi_path)}
    if args.mask_root:
        for path in (ROOT / args.mask_root).glob('*_roadway_mask.png'):
            files[str(path.relative_to(ROOT))] = digest(path)
    snapshot = {'created_at_utc': datetime.now(timezone.utc).isoformat(), 'inputs_sha256': files,
                'source_audit': str(audit_path.relative_to(ROOT)), 'tracking_pid': args.wait_tracking_pid,
                'review_status': 'automatic_candidates_require_human_review'}
    write_json(output / 'job_inputs.json', snapshot)
    pcfg = cfg['periods']['after']
    clips = yaml.safe_load((ROOT / pcfg['clip_manifest']).read_text())['clips']
    raw_root = ROOT / cfg['outputs']['after_tracks']
    try:
        # 전체 입력을 먼저 감사하고 7클립 완료 후 재감사한다.
        for name, expected in source_audit['inputs_sha256'].items():
            if digest(ROOT / name) != expected:
                raise ValueError(f'Source hash mismatch: {name}')
        while True:
            for name, expected in files.items():
                if digest(ROOT / name) != expected:
                    raise ValueError(f'PET/config hash changed while waiting: {name}')
            state = {c['clip_id']: tracking_state(raw_root / c['clip_id']) for c in clips}
            stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
            write_json(output / f'tracking_gate_{stamp}.json', {k: v[0] for k, v in state.items()})
            complete = sum(v[0] == 'complete' for v in state.values())
            print(f'{stamp} tracking_complete={complete}/{len(clips)}', flush=True)
            if complete == len(clips):
                break
            if not process_alive(args.wait_tracking_pid):
                raise RuntimeError('Tracking supervisor ended before all clips completed')
            time.sleep(30)
        for name, expected in source_audit['inputs_sha256'].items():
            if digest(ROOT / name) != expected:
                raise ValueError(f'Source hash mismatch after tracking: {name}')
        ts = cfg['tracking']
        for clip in clips:
            cid = clip['clip_id']
            attempt = state[cid][1]
            launch = json.loads((attempt / 'launch.json').read_text())
            meta = json.loads((attempt / 'meta.json').read_text())
            settings = {k: meta['settings'][k] for k in ['start_seconds', 'end_seconds', 'frame_step',
                        'slice_width', 'slice_height', 'overlap', 'image_size', 'confidence', 'nms_iou',
                        'class_profile', 'lost_seconds', 'matching_threshold', 'device', 'require_cuda']}
            expected = {'start_seconds': 0.0, 'end_seconds': float(clip['usable_duration_s']),
                        'frame_step': ts['frame_step'], 'slice_width': ts['tile_width'],
                        'slice_height': ts['tile_height'], 'overlap': ts['overlap'],
                        'image_size': ts['image_size'], 'confidence': ts['confidence'],
                        'nms_iou': ts['nms_iou'], 'class_profile': 'coco',
                        'lost_seconds': ts['lost_seconds'], 'matching_threshold': ts['matching_threshold'],
                        'device': '0', 'require_cuda': True}
            if settings != expected or launch['config_sha256'] != files[args.config]:
                raise ValueError(f'Tracking settings mismatch: {cid}')
            video_key = f'{pcfg["video_root"]}/{cid}.MP4'
            hashes = {'weights_sha256': cfg['weights']['sha256'],
                      'video_sha256': source_audit['inputs_sha256'][video_key]}
            if not validated(attempt, hashes, expected, launch['expected_processed_frames']):
                raise ValueError(f'Tracking output validation failed: {cid}')
            provenance = json.loads((attempt / 'tracks.csv.meta.json').read_text())
            if digest(attempt / 'tracks.csv') != provenance['artifact_sha256']:
                raise ValueError(f'Tracks hash mismatch: {cid}')
        write_json(output / 'ALL_TRACKING_VERIFIED.json', {'verified_at_utc': datetime.now(timezone.utc).isoformat(),
                   'clips': {cid: str(s[1].relative_to(ROOT)) for cid, s in state.items()}})
        inputs = output / 'filter_inputs'
        inputs.mkdir()
        masks = inputs / 'masks'
        masks.mkdir()
        backgrounds = inputs / 'backgrounds'
        backgrounds.mkdir()
        mask_hashes = {}
        for cid, clip_roi in roi['clips'].items():
            source = (ROOT / args.mask_root / f'{cid}_roadway_mask.png' if args.mask_root else
                      ROOT / f'outputs/task011/checkpoint4_20261125_gate_and_curb_review_v2/{cid}_roadway_mask_draft.png')
            dest = masks / f'{cid}_roadway_mask.png'
            shutil.copyfile(source, dest)
            mask_hashes[str(source.relative_to(ROOT))] = digest(source)
            shutil.copyfile(ROOT / clip_roi['source_frame']['path'], backgrounds / f'{cid}_mid_source.png')
        write_json(inputs / 'mask_provenance.json', {'status': 'existing_midframe_mask_drafts_for_automatic_candidates',
                   'framewise_registration': False, 'inputs_sha256': mask_hashes})
        context = inputs / 'no_volume_gates.json'
        write_json(context, {'purpose': 'PET filtering only; vehicle/pedestrian volumes not computed',
                             'clips': {}})
        python = str(ROOT / '.venv/bin/python')
        attempt_map = inputs / 'validated_attempt_map.json'
        write_json(attempt_map, {cid: str(item[1].relative_to(ROOT)) for cid, item in state.items()})
        filtered = output / 'filtered'
        run_child([python, 'scripts/diagnostics/task009_filter_and_volume.py', '--period', 'after',
                   '--config', str(config_path), '--run-root', str(raw_root), '--attempt-map', str(attempt_map),
                   '--mask-root', str(masks), '--background-root', str(backgrounds),
                   '--gate-json', str(context), '--ped-gate-json', str(context), '--output', str(filtered)],
                  output / 'filter.log')
        pet_output = output / 'pet_v2'
        run_child([python, 'scripts/diagnostics/task009_pet_dei_v2.py', '--period', 'after',
                   '--config', str(config_path), '--roi-config', str(scope_path), '--roi-json', str(roi_path),
                   '--tracks-root', str(filtered), '--mask-root', str(masks), '--background-root', str(backgrounds),
                   '--output', str(pet_output)], output / 'pet.log')
        run_child([python, 'scripts/diagnostics/task009_pet_dei_v2_supplement.py', '--period', 'after',
                   '--config', str(config_path), '--roi-config', str(scope_path), '--output-root', str(pet_output)],
                  output / 'supplement.log')
        build_results(output, cfg, scope, roi, state, filtered, pet_output, args.config, args.scope, args.roi_json)
        if args.build_review:
            run_child([python, 'scripts/diagnostics/task011_build_pet_video_review.py',
                       '--output', str((output / 'video_review').relative_to(ROOT)),
                       '--config', args.config, '--source', str(output.relative_to(ROOT)),
                       '--source-audit', args.source_audit], output / 'video_review.log')
        write_json(output / 'volume_status.json', {
            'vehicle_volume': 'NOT_OBSERVABLE', 'vehicle_count': None,
            'reason': 'manual_count_not_available' if args.build_review else 'volume_not_requested',
            'manual_pedestrian_exposure': scope['manual_pedestrian_exposure'],
            'excluded_pedestrians': scope.get('excluded_pedestrians', {})})
        write_json(output / 'COMPLETE.json', {'completed_at_utc': datetime.now(timezone.utc).isoformat(),
                                             'status': 'automatic_candidates_require_human_review'})
        print('PET CANDIDATES COMPLETE', flush=True)
    except Exception as error:
        write_json(output / 'STOPPED.json', {'stopped_at_utc': datetime.now(timezone.utc).isoformat(),
                   'reason': str(error), 'pet_started': (output / 'pet_v2').exists()})
        raise


def eligible_events(folder):
    events = read_csv(folder / 'pet_interactions_v2.csv')
    excluded = {r['event_id'] for r in read_csv(folder / 'bicycle_motorcycle_duplicates_excluded.csv')}
    return [r for r in events if r['event_id'] not in excluded]


def build_results(output, cfg, scope, roi, state, filtered, pet_output,
                  config_name='configs/before_after_v1.yaml', scope_name='configs/pet_scope_v1.yaml',
                  roi_name='data/calibration/jaywalk_roi_after.json'):
    before_root = ROOT / 'outputs/task011/runs/before/v3_r5/r5_on_final'
    original_cfg = yaml.safe_load((ROOT / 'outputs/task011/checkpoint_configs/before_after_r5_on.yaml').read_text())
    for key in ('weights', 'tracking', 'filters', 'pet'):
        current, baseline = dict(cfg[key]), dict(original_cfg[key])
        if key == 'pet':
            current.pop('roi_json_by_period', None); baseline.pop('roi_json_by_period', None)
        if current != baseline:
            raise ValueError(f'Before numerical baseline differs: {key}')
    before = eligible_events(before_root / 'pet_dei')
    primary_before = [r for r in before if int(r['radius_px']) == cfg['pet']['primary_radius_px']]
    if (len(primary_before), sum(float(r['pet_seconds']) < cfg['pet']['conflict_threshold_seconds'] for r in primary_before)) != (38, 11):
        raise ValueError('Cached frozen R5-on baseline no longer matches 38/11')
    after = eligible_events(pet_output)
    threshold = cfg['pet']['conflict_threshold_seconds']
    enriched = []
    filtered_hashes = {cid: digest(filtered / cid / 'tracks.csv') for cid in state}
    raw_hashes = {cid: digest(item[1] / 'tracks.csv') for cid, item in state.items()}
    for row in after:
        cid = row['clip_id']
        enriched.append({**row, 'review_status': 'automatic_candidate_not_human_reviewed',
                         'first_source_frame_at_path_crossing': float(row['first_path_intersection_seconds']) * 30000 / 1001,
                         'second_source_frame_at_path_crossing': float(row['second_path_intersection_seconds']) * 30000 / 1001,
                         'raw_track_path': str((state[cid][1] / 'tracks.csv').relative_to(ROOT)),
                         'raw_tracks_sha256': raw_hashes[cid],
                         'filtered_track_path': str((filtered / cid / 'tracks.csv').relative_to(ROOT)),
                         'filtered_tracks_sha256': filtered_hashes[cid]})
    fields = list(enriched[0]) if enriched else pet.EVENT_FIELDS + ['review_status']
    write_csv(output / 'candidate_events_review.csv', enriched, fields)
    durations = {}
    for period in ('before', 'after'):
        manifest = yaml.safe_load((ROOT / cfg['periods'][period]['clip_manifest']).read_text())
        durations[period] = sum(c.get('usable_duration_s', c['duration_s']) for c in manifest['clips'] if c.get('status') != 'superseded')
    _, before_scope = load_pet_scope('configs/pet_scope_v1.yaml', 'before')
    summaries = []
    histograms = []
    for period, events, period_scope in [('before', before, before_scope), ('after', after, scope)]:
        for radius in cfg['pet']['radii_px']:
            for facility in [*period_scope['roi_ids'].values(), 'ALL']:
                selected = [e for e in events if int(e['radius_px']) == radius and (facility == 'ALL' or e['crosswalk_id'] == facility)]
                near = sum(float(e['pet_seconds']) < threshold for e in selected)
                exposure = period_scope['total_pedestrian_exposure'] if facility == 'ALL' else period_scope['manual_pedestrian_exposure'][facility]
                lo, hi = poisson_exact_interval(near, exposure)
                values = [float(e['pet_seconds']) for e in selected]
                summaries.append({'period': period, 'radius_px': radius, 'facility': facility,
                     'role': 'comparison_total' if facility == 'ALL' else 'breakdown_only',
                     'interactions': len(selected), 'pet_lt_1_5s': near, 'pedestrian_exposure': exposure,
                     'conflict_rate_per_100': 100 * near / exposure, 'poisson_95_lower': lo, 'poisson_95_upper': hi,
                     'duration_seconds': durations[period], 'interactions_per_minute': len(selected) * 60 / durations[period],
                     'pet_lt_1_5s_per_minute': near * 60 / durations[period],
                     'pet_median_seconds': float(np.median(values)) if values else 'INSUFFICIENT_SAMPLE',
                     'pet_min_seconds': min(values) if values else 'INSUFFICIENT_SAMPLE',
                     'review_status': 'automatic_candidates_not_confirmed_pet'})
                for row in pet.histogram_rows(selected):
                    histograms.append({'period': period, 'radius_px': radius, 'facility': facility, **row})
    write_csv(output / 'period_facility_summary.csv', summaries)
    write_csv(output / 'pet_distribution.csv', histograms)
    ratios = []
    for radius in cfg['pet']['radii_px']:
        b = next(r for r in summaries if r['period'] == 'before' and r['radius_px'] == radius and r['facility'] == 'ALL')
        a = next(r for r in summaries if r['period'] == 'after' and r['radius_px'] == radius and r['facility'] == 'ALL')
        rr, lo, hi = exact_rate_ratio(a['pet_lt_1_5s'], a['pedestrian_exposure'], b['pet_lt_1_5s'], b['pedestrian_exposure'])
        ratios.append({'radius_px': radius, 'comparison_unit': 'intersection_total_only',
                       'after_vs_before_conflict_rate_ratio': rr, 'exact_95_lower': lo, 'exact_95_upper': hi,
                       'before_exposure': b['pedestrian_exposure'], 'after_exposure': a['pedestrian_exposure']})
    write_csv(output / 'whole_intersection_rate_ratio.csv', ratios)
    primary = cfg['pet']['primary_radius_px']
    main_rows = [r for r in summaries if r['radius_px'] == primary]
    lines = ['# TASK-011 개선 후 PET 자동 후보', '',
             '**사람 검토 전 자동 후보이며 확정 PET나 개선공사의 인과효과가 아니다.**', '',
             '- 양 시기 모두 클립별 중간 프레임 고정 ROI, 원본 화소 궤적을 사용한다. 프레임별 정합은 적용하지 않았다.',
             '- 축척 0.0156m/px 및 2.0m 확장은 미검증 가정이다. 기존 차도 마스크 초안을 R4 후보 필터에 사용했으며 정본으로 승격하지 않았다.',
             '- 전체 합계는 전 SW/E/NW, 후 SW/EN이다. 시설 간 일대일 비교하지 않는다.',
             '- 이륜차 중복 제외 후 분포·건수를 사용했다. 제외 전 사건과 분포는 pet_v2에 별도 보존한다.', '',
             '| 시기 | 시설 | 64px 상호작용 | PET<1.5초 | 상충률/100명 (정확95%CI) | 상충/분 | PET 중앙값(초) |',
             '|---|---|---:|---:|---|---:|---|']
    for r in main_rows:
        lines.append(f"| {r['period']} | {r['facility']} | {r['interactions']} | {r['pet_lt_1_5s']} | {r['conflict_rate_per_100']:.3f} ({r['poisson_95_lower']:.3f}–{r['poisson_95_upper']:.3f}) | {r['pet_lt_1_5s_per_minute']:.4f} | {r['pet_median_seconds']} |")
    rr = next(r for r in ratios if r['radius_px'] == primary)
    lines += ['', f"교차로 전체의 개선 후/전 상충률 율비: {rr['after_vs_before_conflict_rate_ratio']} (정확 95% CI {rr['exact_95_lower']}–{rr['exact_95_upper']}).", '',
              '## 고정 ROI 이동 한계', '', '| 클립 | 시작·끝 표본 최대 이동(px) |', '|---|---:|']
    for cid, clip in roi['clips'].items():
        lines.append(f"| {cid} | {clip['motion_limitation']['max_sampled_displacement_px']} |")
    lines += ['', '위 값은 시작·끝 표본 최대이며 전체 프레임의 절대 최대는 미측정이다. 고정 ROI에 따른 사건 포함·제외 오차가 남는다.',
              '사건별 클립·영상 내 시각·궤적 ID·원자료/필터 궤적 경로와 SHA-256은 candidate_events_review.csv에 기록했다.', '']
    with (output / 'report.md').open('x', encoding='utf-8') as stream:
        stream.write('\n'.join(lines))
    provenance = {'created_at_utc': datetime.now(timezone.utc).isoformat(),
                  'config_file': config_name, 'config_sha256': digest(ROOT / config_name),
                  'scope_config_sha256': digest(ROOT / scope_name), 'roi_sha256': digest(ROOT / roi_name),
                  'before_event_sha256': digest(before_root / 'pet_dei/pet_interactions_v2.csv'),
                  'after_event_sha256': digest(pet_output / 'pet_interactions_v2.csv'),
                  'code_commit': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
                  'coordinate_system': 'source_px_fixed_midframe_roi', 'units': ['seconds', 'pixels', 'events_per_minute', 'events_per_100_pedestrians'],
                  'review_status': 'automatic_candidates_not_human_reviewed'}
    for path in output.rglob('*'):
        if path.is_file() and path.suffix in ('.csv', '.md', '.png', '.jpg') and not Path(str(path) + '.meta.json').exists():
            write_json(Path(str(path) + '.meta.json'), {**provenance, 'artifact_sha256': digest(path)})


if __name__ == '__main__':
    main()
