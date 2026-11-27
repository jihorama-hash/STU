"""기존 개선 후 보정 초안을 중립 ID로 정리하고 PET 미산출 사유를 기록한다."""

from __future__ import annotations

import argparse
import csv
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess

import cv2
import numpy as np
import yaml


ROOT = Path(__file__).resolve().parents[2]


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    output = ROOT / args.output
    output.mkdir(parents=True, exist_ok=False)
    config_path = ROOT / 'configs/before_after_v1.yaml'
    cfg = yaml.safe_load(config_path.read_text())
    draft_root = ROOT / 'outputs/task011/checkpoint4_20261125_gate_and_curb_review_v2'
    review_path = draft_root / 'review_manifest.json'
    review = json.loads(review_path.read_text())
    input_hashes = {str(p.relative_to(ROOT)): digest(p) for p in (config_path, review_path)}
    regions = {}
    status_rows = []
    panels = []
    # 旧コードのNW/SW/Eを割り当てない。原資料のA1/A2/Bを中立IDとして保持する。
    for cid, item in review['clips'].items():
        draft_path = draft_root / f'{cid}_calibration_draft.json'
        draft = json.loads(draft_path.read_text())
        frame_path = ROOT / draft['source_midframe']['path']
        input_hashes[str(draft_path.relative_to(ROOT))] = digest(draft_path)
        input_hashes[str(frame_path.relative_to(ROOT))] = digest(frame_path)
        assert digest(frame_path) == draft['source_midframe']['sha256']
        image = cv2.imread(str(frame_path))
        assert image is not None
        regions[cid] = {'source_midframe': draft['source_midframe'], 'regions': {}}
        for rid in ('A1', 'A2', 'B'):
            source = draft['rois'][rid]
            neutral_id = f'after_{rid}'
            points = source['points']
            regions[cid]['regions'][neutral_id] = {
                'source_label': rid, 'source_points': points, 'geometry_status': source['status'],
                'coordinate_system': 'source_px_at_midframe_only',
                'crosswalk_id': None, 'before_crosswalk_id': None,
                'aggregation_unit': None, 'scale_m_per_px': None,
                'buffered_2m_points': None, 'pet_usable': False,
                'status': 'PENDING_VERIFICATION',
                'blockers': ['draft_boundary', 'crosswalk_identity', 'unverified_meter_scale',
                             'missing_2m_buffer', 'per_frame_alignment_required'],
            }
            status_rows.append([cid, neutral_id, rid, 'PENDING_VERIFICATION', '', '',
                                'UNCOMPUTED_NOT_ZERO', 'draft_boundary;crosswalk_identity;scale;2m_buffer;frame_alignment'])
            array = np.asarray(points, dtype=np.int32)
            cv2.polylines(image, [array], True, (0, 255, 255), 5)
            x, y = array[0]
            cv2.putText(image, neutral_id, (int(x), max(40, int(y) - 15)),
                        cv2.FONT_HERSHEY_SIMPLEX, 1.4, (0, 255, 255), 3)
        panel = cv2.resize(image, (640, 360))
        cv2.putText(panel, cid + ' DRAFT / NOT PET ROI', (10, 25),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.65, (0, 0, 255), 2)
        panels.append(panel)
    panels.append(np.zeros_like(panels[0]))
    sheet = np.vstack([np.hstack(panels[i:i + 2]) for i in range(0, 8, 2)])
    sheet_path = output / 'neutral_region_contact_sheet.jpg'
    assert cv2.imwrite(str(sheet_path), sheet)
    # 元動画から0602の基準フレームを再読出しして既存PNGと照合する。
    cid = 'DJI_0602'
    source_frame = regions[cid]['source_midframe']
    cap = cv2.VideoCapture(str(ROOT / cfg['periods']['after']['video_root'] / f'{cid}.MP4'))
    cap.set(cv2.CAP_PROP_POS_FRAMES, source_frame['frame_index'])
    ok, raw_frame = cap.read()
    cap.release()
    assert ok
    stored_frame = cv2.imread(str(ROOT / source_frame['path']))
    difference = np.abs(raw_frame.astype(np.int16) - stored_frame.astype(np.int16))
    reread = {'clip_id': cid, 'frame_index': source_frame['frame_index'],
              'mean_absolute_pixel_difference': float(difference.mean()),
              'max_absolute_pixel_difference': int(difference.max())}
    data = {'schema': 'task011_after_pet_roi_preparation_v1',
            'status': 'preparation_only_not_analysis_inputs',
            'config_sha256': digest(config_path), 'clips': regions,
            'original_frame_reread': reread,
            'source_alignment_review': {cid: item['edge_checks'] for cid, item in review['clips'].items()},
            'source_region_labels_are_not_crosswalk_ids': True,
            'pet_candidates': None, 'pet_lt_1_5s_candidates': None,
            'no_candidates_reason': 'PENDING_VERIFICATION; not a measured zero'}
    json_path = output / 'neutral_roi_preparation.json'
    with json_path.open('x', encoding='utf-8') as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)
    csv_path = output / 'pet_candidate_status.csv'
    with csv_path.open('x', newline='', encoding='utf-8-sig') as stream:
        writer = csv.writer(stream)
        writer.writerow(['clip_id', 'neutral_region_id', 'source_label', 'pet_status',
                         'interaction_candidate_count', 'pet_lt_1_5s_candidate_count',
                         'value_status', 'blockers'])
        writer.writerows(status_rows)
    now = datetime.now(timezone.utc).isoformat()
    for path in (sheet_path, json_path, csv_path):
        meta = {'created_at_utc': now, 'artifact_sha256': digest(path),
                'code_commit': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
                'config': 'configs/before_after_v1.yaml', 'config_sha256': digest(config_path),
                'inputs_sha256': input_hashes, 'script_sha256': digest(Path(__file__)),
                'coordinate_system': 'source_px_at_midframe_only',
                'units': {'coordinates': 'pixels', 'time': 'seconds'},
                'review_status': 'draft_not_for_analysis'}
        with Path(str(path) + '.meta.json').open('x', encoding='utf-8') as stream:
            json.dump(meta, stream, ensure_ascii=False, indent=2)
    print(json.dumps({'regions': len(status_rows), 'original_frame_reread': reread,
                      'pet_status': 'PENDING_VERIFICATION'}, ensure_ascii=False))


if __name__ == '__main__':
    main()
