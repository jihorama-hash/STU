"""EN 오른쪽 경계를 기준 프레임에서 수정하고 후보 산출용 ROI로 표시한다."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys

import cv2
import numpy as np


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/before_after'))
from pet_scope import buffer_curb_edges


def refine_right_edge(reference, target, right_x=3035.0):
    source = np.asarray(reference, dtype=np.float32)
    revised = source.copy()
    revised[1, 0] = right_x
    revised[2, 0] = right_x
    transform = cv2.getPerspectiveTransform(source, np.asarray(target, dtype=np.float32))
    return cv2.perspectiveTransform(revised[None], transform)[0].astype(float).tolist()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    output = ROOT / args.output
    output.mkdir(parents=True, exist_ok=False)
    roi_path = ROOT / 'data/calibration/jaywalk_roi_after.json'
    meta_path = Path(str(roi_path) + '.meta.json')
    original_bytes = roi_path.read_bytes()
    data = json.loads(original_bytes)
    previous = hashlib.sha256(original_bytes).hexdigest()
    reference = data['clips']['DJI_0602']['polygons']['crosswalk_northeast']['points']
    now = datetime.now(timezone.utc).isoformat()
    movements = []
    panels = []
    images = []
    for cid, clip in data['clips'].items():
        en = clip['polygons']['crosswalk_northeast']
        en['points'] = refine_right_edge(reference, en['points'])
        en['buffered']['2.0'] = buffer_curb_edges(en['points'], data['buffer_m']['primary'], data['scale_m_per_px']['value'])
        en['boundary_revision'] = {'reference_clip': 'DJI_0602', 'reference_right_x_px': 3035.0,
                                   'transfer': 'existing_EN_quad_reference_to_clip_midframe_homography',
                                   'decided_by': 'user_20261126'}
        draft = ROOT / f'outputs/task011/checkpoint4_20261125_gate_and_curb_review_v2/{cid}_calibration_draft.json'
        checks = json.loads(draft.read_text())['edge_checks']
        maximum = max(float(c['max_displacement_px']) for c in checks.values())
        clip['roi_application'] = 'fixed_at_clip_midframe_no_framewise_registration'
        clip['motion_limitation'] = {'max_sampled_displacement_px': maximum,
                                     'samples': ['start', 'end'], 'full_frame_maximum_measured': False,
                                     'source': str(draft.relative_to(ROOT))}
        movements.append({'clip_id': cid, **clip['motion_limitation']})
        image = cv2.imread(str(ROOT / clip['source_frame']['path']))
        for polygon in clip['polygons'].values():
            cv2.polylines(image, [np.asarray(polygon['buffered']['2.0'], dtype=np.int32)], True, (0, 165, 255), 5)
            cv2.polylines(image, [np.asarray(polygon['points'], dtype=np.int32)], True, (0, 255, 0), 5)
            x, y = polygon['points'][0]
            cv2.putText(image, polygon['crosswalk_id'], (int(x), max(45, int(y) - 15)),
                        cv2.FONT_HERSHEY_SIMPLEX, 1.5, (0, 255, 255), 3)
        cv2.putText(image, f'{cid}: AUTO CANDIDATE ROI / SCALE UNVERIFIED', (35, 65),
                    cv2.FONT_HERSHEY_SIMPLEX, 1.4, (0, 0, 255), 3)
        cv2.putText(image, f'Fixed midframe ROI; start/end sampled displacement max {maximum:.1f}px (not full-frame max)',
                    (35, 120), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 165, 255), 2)
        artifact = output / f'{cid}_pet_roi_revised.jpg'
        cv2.imwrite(str(artifact), image, [cv2.IMWRITE_JPEG_QUALITY, 94])
        images.append(artifact)
        panels.append(cv2.resize(image, (640, 360)))
    data['status'] = 'user_reviewed_boundary_automatic_candidate_input_only'
    data['analysis_ready'] = True
    data['review_status'] = 'automatic_candidates_only_not_confirmed_pet'
    data['frame_alignment_status'] = 'fixed_clip_midframe_roi_same_as_before'
    data['updated_at_utc'] = now
    data['usage_limit'] = 'unverified scale; fixed ROI motion error; automatic candidates require human event review'
    roi_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n')
    new_hash = hashlib.sha256(roi_path.read_bytes()).hexdigest()
    meta = json.loads(meta_path.read_text())
    meta['artifact_sha256'] = new_hash
    meta['updated_at_utc'] = now
    meta['review_status'] = data['review_status']
    meta.setdefault('revisions', []).append({'previous_sha256': previous, 'current_sha256': new_hash,
                                            'reason': 'user-reviewed EN boundary, fixed ROI candidate use approved',
                                            'updated_at_utc': now})
    meta['refinement_script_sha256'] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + '\n')
    panels.append(np.zeros_like(panels[0]))
    contact = output / 'all7_pet_roi_revised.jpg'
    cv2.imwrite(str(contact), np.vstack([np.hstack(panels[i:i + 2]) for i in range(0, 8, 2)]))
    images.append(contact)
    for image in images:
        with Path(str(image) + '.meta.json').open('x', encoding='utf-8') as stream:
            json.dump({**meta, 'artifact_sha256': hashlib.sha256(image.read_bytes()).hexdigest(),
                       'source_roi_sha256': new_hash}, stream, ensure_ascii=False, indent=2)
    with (output / 'motion_limitations.json').open('x', encoding='utf-8') as stream:
        json.dump(movements, stream, ensure_ascii=False, indent=2)
    print(json.dumps(movements, ensure_ascii=False))


if __name__ == '__main__':
    main()
