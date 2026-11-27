"""사용자 확정 판정만 검토 CSV에 기록하고 기존 내용과 해시를 보존한다."""
from __future__ import annotations

import csv
from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REVIEW = ROOT / 'outputs/task011/pet_video_review_20261126_01'
AUDIT = ROOT / 'outputs/task011/pet_review_decisions_20261127_01'


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def main() -> None:
    AUDIT.mkdir(exist_ok=False)
    decisions = {
        'PETV2000028': ('true_event', 'SW, 보행자 횡단 직후 승용차 통과, PET 1.27초 경계 근접'),
        **{f'PETV2000{n:03d}': ('false_positive', '횡단보도 줄무늬를 bus로 오검출')
           for n in (26, 29, 30, 31, 49)},
        **{f'PETV2000{n:03d}': ('false_positive', '줄무늬 bus 오검출, 같은 쌍 중복')
           for n in (42, 43)},
        'PETV2000045': ('false_positive', '실제 버스, 상대 #4477은 보도 보행자 그림자 위치'),
    }
    stamp = datetime.now(timezone.utc).isoformat()
    audit = {'reviewed_at_utc': stamp, 'authority': '사용자 확정',
             'event_decisions': decisions, 'changes': {},
             'statistics_recomputed': False, 'gpu_used': False}
    for filename in ('review_table.csv', 'bus_track_summary.csv'):
        path = REVIEW / filename
        meta_path = Path(str(path) + '.meta.json')
        original = path.read_bytes()
        old_meta = json.loads(meta_path.read_text())
        assert old_meta['artifact_sha256'] == digest(original)
        reader = csv.DictReader(io.StringIO(original.decode('utf-8-sig'), newline=''))
        fields = reader.fieldnames
        rows = list(reader)
        before = [dict(row) for row in rows]
        if filename == 'review_table.csv':
            assert {r['event_id'] for r in rows} == set(decisions)
            for row in rows:
                assert not row['judgment'] and not row['notes']
                row['judgment'], row['notes'] = decisions[row['event_id']]
        else:
            assert {r['track_id'] for r in rows} == {'1699', '267', '3163', '1956', '4370'}
            for row in rows:
                assert not row['judgment'] and not row['notes']
                row['judgment'] = 'true_bus' if row['track_id'] == '4370' else 'false_positive'
                row['notes'] = '실제 버스' if row['track_id'] == '4370' else '줄무늬 오검출'
        for old, new in zip(before, rows):
            assert all(old[k] == new[k] for k in fields if k not in ('judgment', 'notes'))
        (AUDIT / filename).write_bytes(original)
        (AUDIT / (filename + '.meta.json')).write_bytes(meta_path.read_bytes())
        with path.open('w', encoding='utf-8-sig', newline='') as stream:
            writer = csv.DictWriter(stream, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)
        old_meta.update(artifact_sha256=digest(path.read_bytes()),
                        review_status='user_confirmed_review',
                        reviewed_at_utc=stamp, review_authority='사용자 확정',
                        previous_artifact_sha256=digest(original),
                        previous_artifact_snapshot=str((AUDIT / filename).relative_to(ROOT)),
                        review_recording_script=str(Path(__file__).relative_to(ROOT)),
                        review_recording_script_sha256=digest(Path(__file__).read_bytes()))
        meta_path.write_text(json.dumps(old_meta, ensure_ascii=False, indent=2) + '\n')
        audit['changes'][str(path.relative_to(ROOT))] = {
            'before_sha256': digest(original), 'after_sha256': digest(path.read_bytes()),
            'changed_columns': ['judgment', 'notes'], 'rows': len(rows)}
    path = AUDIT / 'decisions.json'
    path.write_text(json.dumps(audit, ensure_ascii=False, indent=2) + '\n')
    Path(str(path) + '.meta.json').write_text(json.dumps({
        'artifact_sha256': digest(path.read_bytes()), 'created_at_utc': stamp,
        'review_status': 'user_confirmed_review', 'coordinate_system': 'not_applicable',
        'units': 'judgment_labels', 'script_sha256': digest(Path(__file__).read_bytes())},
        ensure_ascii=False, indent=2) + '\n')
    print('Recorded: true_event=1, false_positive=8; bus=1, stripe_false_positive=4')


if __name__ == '__main__':
    main()
