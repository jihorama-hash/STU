"""확정 시설 대응을 적용한 개선 후 ROI 초안과 원본 프레임 검토 이미지를 만든다."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import cv2
import numpy as np


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/before_after'))
from pet_scope import DEFAULT_SCOPE, buffer_curb_edges, load_pet_scope, merge_a1_a2


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--scope', default=DEFAULT_SCOPE)
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    config, scope = load_pet_scope(args.scope, 'after')
    output = ROOT / args.output
    output.mkdir(parents=True, exist_ok=False)
    roi_path = ROOT / 'data/calibration/jaywalk_roi_after.json'
    if roi_path.exists():
        raise FileExistsError(roi_path)
    geometry = config['draft_geometry']
    scale = float(geometry['scale_m_per_px'])
    buffer_m = float(geometry['buffer_m'])
    draft_root = ROOT / 'outputs/task011/checkpoint4_20261125_gate_and_curb_review_v2'
    review = json.loads((draft_root / 'review_manifest.json').read_text())
    now = datetime.now(timezone.utc).isoformat()
    inputs = {args.scope: digest(ROOT / args.scope), config['base_config']: digest(ROOT / config['base_config'])}
    data = {
        'schema': 'stu_jaywalk_roi_v1', 'created_at': now,
        'status': 'facility_mapping_confirmed_geometry_provisional', 'analysis_ready': False,
        'coordinate_system': 'source pixel of each clip midpoint frame (3840x2160)',
        'scale_m_per_px': {'value': scale, 'status': 'provisional_unverified_after',
                          'scale_verified': False, 'basis': geometry['scale_basis']},
        'buffer_m': {'primary': buffer_m, 'status': 'draft_from_unverified_scale',
                     'provisional_extension_px_each_side': buffer_m / scale},
        'crosswalk_point_order': 'P1->P2 along one curb edge; P4->P3 along opposite curb edge; extend both ends',
        'user_decision': {'date': '2026-11-26', 'A1_plus_A2': 'SW_one_facility',
                          'B': 'EN', 'east_approach': 'no_crosswalk_no_pet_roi'},
        'rules': {'crosswalk_share_threshold': 0.5, 'share_basis': 'path length on roadway mask',
                  'point': 'box center'},
        'comparison': config['comparison'],
        'manual_pedestrian_exposure': scope['manual_pedestrian_exposure'],
        'total_pedestrian_exposure': scope['total_pedestrian_exposure'],
        'frame_alignment_status': 'midframe_only_framewise_registration_pending',
        'clips': {},
    }
    panels = []
    artifacts = []
    for cid in review['clips']:
        source = draft_root / f'{cid}_calibration_draft.json'
        draft = json.loads(source.read_text())
        frame = draft['source_midframe']
        stored_path = ROOT / frame['path']
        assert digest(stored_path) == frame['sha256']
        inputs[str(source.relative_to(ROOT))] = digest(source)
        inputs[frame['path']] = digest(stored_path)
        video = ROOT / 'data/raw/after' / f'{cid}.MP4'
        capture = cv2.VideoCapture(str(video))
        capture.set(cv2.CAP_PROP_POS_FRAMES, frame['frame_index'])
        ok, image = capture.read()
        capture.release()
        if not ok:
            raise ValueError(f'Cannot read original frame: {cid}')
        assert np.array_equal(image, cv2.imread(str(stored_path))), cid
        polygons = {
            'crosswalk_southwest': merge_a1_a2(draft['rois']['A1']['points'], draft['rois']['A2']['points']),
            'crosswalk_northeast': draft['rois']['B']['points'],
        }
        clip = {'image_name': f'{cid}_mid_source.png', 'image_size': [3840, 2160],
                'source_frame': frame, 'original_frame_matches_stored_png': True, 'polygons': {}}
        for roi_id, points in polygons.items():
            short = scope['roi_ids'][roi_id]
            buffered = buffer_curb_edges(points, buffer_m, scale)
            clip['polygons'][roi_id] = {
                'type': 'crosswalk', 'name': f'{short} 횡단보도', 'crosswalk_id': short,
                'points': points, 'buffered': {'2.0': buffered},
                'source_labels': scope['source_label_mapping'][roi_id],
                'facility_mapping_status': 'user_confirmed_20261126',
                'review_status': 'draft_boundary_and_buffer_require_review',
                'scale_verified': False, 'buffer_status': 'provisional_unverified_scale',
            }
            cv2.polylines(image, [np.asarray(buffered, dtype=np.int32)], True, (0, 165, 255), 5)
            cv2.polylines(image, [np.asarray(points, dtype=np.int32)], True, (0, 255, 0), 5)
            x, y = points[0]
            cv2.putText(image, f'{short}: ' + ('A1+A2' if short == 'SW' else 'B'),
                        (int(x), max(50, int(y) - 20)), cv2.FONT_HERSHEY_SIMPLEX, 1.5, (0, 255, 255), 3)
        cv2.putText(image, f'{cid} frame {frame["frame_index"]}: DRAFT - SCALE UNVERIFIED',
                    (40, 65), cv2.FONT_HERSHEY_SIMPLEX, 1.4, (0, 0, 255), 3)
        cv2.putText(image, 'GREEN: merged facility / ORANGE: provisional 2.0m buffer (0.0156m/px)',
                    (40, 120), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 165, 255), 2)
        artifact = output / f'{cid}_pet_roi_review.jpg'
        assert cv2.imwrite(str(artifact), image, [cv2.IMWRITE_JPEG_QUALITY, 94])
        artifacts.append(artifact)
        panels.append(cv2.resize(image, (640, 360)))
        data['clips'][cid] = clip
    panels.append(np.zeros_like(panels[0]))
    contact = output / 'all7_pet_roi_review.jpg'
    cv2.imwrite(str(contact), np.vstack([np.hstack(panels[i:i + 2]) for i in range(0, 8, 2)]))
    artifacts.append(contact)
    with roi_path.open('x', encoding='utf-8') as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)
        stream.write('\n')
    artifacts.append(roi_path)
    for artifact in artifacts:
        meta = {'generated_at_utc': now, 'artifact_sha256': digest(artifact),
                'code_commit': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
                'inputs_sha256': inputs, 'config_file': args.scope, 'config_sha256': digest(ROOT / args.scope),
                'script_sha256': digest(Path(__file__)), 'coordinate_system': 'source_px_at_midframe',
                'units': {'points': 'pixels', 'buffer': 'nominal_meters_unverified_conversion'},
                'review_status': 'draft_not_for_pet_calculation',
                'scale_verified': False, 'pet_executed': False}
        with Path(str(artifact) + '.meta.json').open('x', encoding='utf-8') as stream:
            json.dump(meta, stream, ensure_ascii=False, indent=2)
            stream.write('\n')
    print(f'Created {roi_path.relative_to(ROOT)}; 7 original frames verified; 2 ROIs per clip.')


if __name__ == '__main__':
    main()
