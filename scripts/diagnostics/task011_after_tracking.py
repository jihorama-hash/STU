"""동결 설정의 개선 후 7클립을 감사하고 검출·추적만 재개 가능하게 실행한다."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
from datetime import datetime, timezone

import yaml


ROOT = Path(__file__).resolve().parents[2]


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def write_new(path: Path, data: dict) -> None:
    with path.open('x', encoding='utf-8') as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)
        stream.write('\n')


def validated(attempt: Path, hashes: dict, settings: dict, expected_frames: int) -> bool:
    if not all((attempt / name).is_file() for name in ('meta.json', 'summary.json', 'tracks.csv')):
        return False
    meta = json.loads((attempt / 'meta.json').read_text())
    if any(meta.get(k) != v for k, v in hashes.items()):
        return False
    actual = meta['settings']
    if any(actual.get(k) != v for k, v in settings.items()):
        return False
    summary = json.loads((attempt / 'summary.json').read_text())
    if meta.get('processed_frames') != expected_frames or summary.get('processed_frames') != expected_frames:
        return False
    with (attempt / 'tracks.csv').open(newline='', encoding='utf-8-sig') as stream:
        rows = list(csv.DictReader(stream))
    return len(rows) == summary['track_rows'] and all(
        int(r['frame_index']) % settings['frame_step'] == 0 for r in rows)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', default='configs/before_after_v1.yaml')
    parser.add_argument('--output', required=True)
    parser.add_argument('--track', action='store_true')
    args = parser.parse_args()
    cfg_path = ROOT / args.config
    cfg_hash = digest(cfg_path)
    cfg = yaml.safe_load(cfg_path.read_text())
    pcfg = cfg['periods']['after']
    clips = [c for c in yaml.safe_load((ROOT / pcfg['clip_manifest']).read_text())['clips']
             if c.get('status') != 'superseded']
    assert clips, "No active clips"
    output = ROOT / args.output
    output.mkdir(parents=True, exist_ok=False)
    model = ROOT / cfg['weights']['path']
    assert digest(model) == cfg['weights']['sha256'], 'Model SHA-256 mismatch'
    print('Model SHA-256 verified', flush=True)
    inputs = {str(model.relative_to(ROOT)): digest(model), args.config: cfg_hash}
    for key in ('clip_manifest', 'video_manifest', 'telemetry_manifest'):
        inputs[pcfg[key]] = digest(ROOT / pcfg[key])
    video_rows = {}
    for key in ('video_manifest', 'telemetry_manifest'):
        with (ROOT / pcfg[key]).open(encoding='utf-8-sig', newline='') as stream:
            rows = list(csv.DictReader(stream))
        assert {r['video_id'] for r in rows} == {c['clip_id'] for c in clips}
        for row in rows:
            path = ROOT / pcfg['video_root'] / row['filename']
            actual = digest(path)
            assert actual == row['sha256'] and path.stat().st_size == int(row['size_bytes']), path
            inputs[str(path.relative_to(ROOT))] = actual
            if key == 'video_manifest':
                video_rows[row['video_id']] = row
            print(f"Verified {row['filename']}", flush=True)
    lineage = {
        'created_at_utc': datetime.now(timezone.utc).isoformat(),
        'code_commit': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
        'config': args.config, 'config_sha256': cfg_hash, 'inputs_sha256': inputs,
        'script_sha256': digest(Path(__file__)),
        'coordinate_system': 'source_px', 'units': {'time': 'seconds', 'position': 'pixels'},
        'review_status': 'automatic_unreviewed', 'tracking_only': True,
    }
    write_new(output / 'input_audit.json', lineage)
    write_new(output / 'input_audit.json.meta.json', lineage)
    if not args.track:
        return
    track_root = ROOT / cfg['outputs']['after_tracks']
    ts = cfg['tracking']
    for clip in clips:
        assert digest(cfg_path) == cfg_hash, 'Frozen configuration changed during execution'
        cid = clip['clip_id']
        duration = float(clip.get('usable_duration_s', clip['duration_s']))
        media = ROOT / pcfg['video_root'] / video_rows[cid]['filename']
        probe = json.loads(subprocess.check_output([
            'ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries',
            'stream=nb_frames,avg_frame_rate,width,height', '-of', 'json', str(media)], text=True))['streams'][0]
        n, d = map(int, probe['avg_frame_rate'].split('/'))
        assert (probe['width'], probe['height']) == (clip['frame_width'], clip['frame_height'])
        assert abs(n / d - float(clip['fps'])) < 1e-8
        expected_frames = math.ceil(min(int(probe['nb_frames']), math.ceil(duration * n / d)) / ts['frame_step'])
        settings = {'start_seconds': 0.0, 'end_seconds': duration, 'frame_step': ts['frame_step'],
                    'slice_width': ts['tile_width'], 'slice_height': ts['tile_height'],
                    'overlap': ts['overlap'], 'image_size': ts['image_size'],
                    'confidence': ts['confidence'], 'nms_iou': ts['nms_iou'],
                    'class_profile': 'coco', 'lost_seconds': ts['lost_seconds'],
                    'matching_threshold': ts['matching_threshold'], 'device': '0', 'require_cuda': True}
        hashes = {'video_sha256': video_rows[cid]['sha256'], 'weights_sha256': cfg['weights']['sha256']}
        clip_root = track_root / cid
        attempts = sorted(clip_root.glob('attempt_*')) if clip_root.exists() else []
        completed = next((a for a in attempts if validated(a, hashes, settings, expected_frames)), None)
        if completed:
            print(f'{cid}: REUSED {completed.relative_to(ROOT)}', flush=True)
            write_new(output / f'{cid}_reused.json', {'attempt': str(completed.relative_to(ROOT)), 'expected_processed_frames': expected_frames})
            continue
        clip_root.mkdir(parents=True, exist_ok=True)
        index = 1
        while (clip_root / f'attempt_{index:03d}').exists():
            index += 1
        attempt = clip_root / f'attempt_{index:03d}'
        attempt.mkdir()
        command = [str(ROOT / '.venv/bin/python'), '-u', '-m', 'roundabout.detect_track',
                   '--video', str(media), '--model', str(model), '--output-dir', str(attempt)]
        for key, value in settings.items():
            command.append('--' + key.replace('_', '-'))
            if not isinstance(value, bool):
                command.append(str(value))
        write_new(attempt / 'launch.json', {**lineage, 'command': command, 'expected_processed_frames': expected_frames})
        print(f'{cid}: START {attempt.relative_to(ROOT)}, expected_frames={expected_frames}', flush=True)
        env = os.environ.copy()
        env['PYTHONPATH'] = str(ROOT / 'src')
        env['CUDA_VISIBLE_DEVICES'] = '0'
        with (attempt / 'console.log').open('x') as log:
            subprocess.run(command, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, check=True)
        assert validated(attempt, hashes, settings, expected_frames), f'Output validation failed: {attempt}'
        write_new(attempt / 'tracks.csv.meta.json', {**lineage, 'artifact_sha256': digest(attempt / 'tracks.csv'),
                  'video_sha256': hashes['video_sha256'], 'expected_processed_frames': expected_frames})
        with (attempt / '.complete').open('x') as marker:
            marker.write(datetime.now(timezone.utc).isoformat() + '\n')
        write_new(output / f'{cid}_complete.json', {'attempt': str(attempt.relative_to(ROOT)),
                  'tracks_sha256': digest(attempt / 'tracks.csv'), 'expected_processed_frames': expected_frames})
        print(f'{cid}: COMPLETE', flush=True)
    print(f'ALL {len(clips)} CLIPS COMPLETE', flush=True)


if __name__ == '__main__':
    main()
