"""사용자 판정을 기록하고 별도 경로에 사람 검토 확인 PET 통계를 산출한다."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import difflib
import json
from pathlib import Path
import subprocess
import sys

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/diagnostics'))
sys.path.insert(0, str(ROOT / 'scripts/before_after'))
from task011_build_pet_video_review import digest, read_csv, write_csv
from task009_pet_dei_v2_supplement import poisson_exact_interval
from compare import exact_rate_ratio

BEFORE = ROOT / 'outputs/task011/pet_video_review_before_20261127_01/review_table.csv'
AFTER = ROOT / 'outputs/task011/pet_video_review_20261126_01/review_table.csv'
AUTO = ROOT / 'outputs/task011/resume_tmux_20261126_01/pet_candidates/period_facility_summary.csv'
DECISION = ROOT / 'docs/validation/DECISION_LOG.md'
NOTES = {'PETV2000071': '보행자 나무 가림, 궤적 일부 보간, PET 값 불확실',
         'PETV2000044': 'PET 1.5초 경계 근접', 'PETV2000049': 'PET 1.5초 경계 근접'}
DECISION_TEXT = '''
## 2026-11-27 — TASK-011 PET는 사람 검토 확인 사건으로 보고, 자동 후보는 참고값

- 사용자 확정: 개선 전 R5 on·64px PET<1.5초 후보 11건 모두 true_event. PETV2000071은 "보행자 나무 가림, 궤적 일부 보간, PET 값 불확실", PETV2000044·049는 "PET 1.5초 경계 근접"으로 기록한다.
- PET는 사람 검토 확인 사건으로 보고, 자동 후보는 참고값으로 병기한다. 개선 전 11건/312명, 개선 후 1건/71명이며 시설별 값은 내역이다(전 SW·E·NW, 후 SW·EN). 시설 간 일대일 대응은 하지 않는다.
- 상충률은 보행자 100명당 사건 수와 포아송 정확 95% CI, 분당 건수, 후/전 율비와 조건부 정확 95% CI로 보고한다. 자동 후보 전 11건·후 9건은 기존 결과를 보존한 참고값이다.
- 사건 확인은 PET 수치의 정밀 검증과 구분한다. 경계 근접 사건 및 PETV2000071의 가림·보간 불확실성을 유지한다. 미검출은 미확인이며 고정 ROI 이동·축척 미검증·시기 차이와 대조 지점 부재를 고려해 인과효과를 확정하지 않는다.
- 새 출력: outputs/task011/reviewed_pet_20261127_01/. 명시 요청한 개선 전 검토표 judgment·notes와 그 메타데이터만 갱신하고 기존 자동 분석 결과·영상·설정은 보존한다. GPU·커밋·push는 하지 않는다.
'''


def protected_hashes():
    folders = [ROOT / 'outputs/task011/runs/before/v3_r5/r5_on_final',
               ROOT / 'outputs/task011/resume_tmux_20261126_01/pet_candidates']
    return {str(p.relative_to(ROOT)): digest(p)
            for folder in folders for p in sorted(folder.rglob('*')) if p.is_file()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    output = ROOT / args.output
    assert str(output.relative_to(ROOT)) == 'outputs/task011/reviewed_pet_20261127_01'
    assert not output.exists()
    inputs = {}
    for path in (BEFORE, AFTER, AUTO):
        meta = json.loads(Path(str(path) + '.meta.json').read_text())
        assert digest(path) == meta['artifact_sha256'], path
    before, after = read_csv(BEFORE), read_csv(AFTER)
    assert len(before) == 11 and len(after) == 9
    assert len({r['event_id'] for r in before}) == 11
    assert all(not r['judgment'] and not r['notes'] for r in before)
    assert set(NOTES) <= {r['event_id'] for r in before}
    assert Counter(r['judgment'] for r in after) == {'true_event': 1, 'false_positive': 8}
    assert [r['event_id'] for r in after if r['judgment'] == 'true_event'] == ['PETV2000028']
    scope_path = ROOT / 'configs/pet_scope_v1.yaml'
    base_path = ROOT / 'configs/before_after_v1.yaml'
    scope = yaml.safe_load(scope_path.read_text())
    cfg = yaml.safe_load(base_path.read_text())
    assert digest(base_path) == scope['base_config_sha256']
    assert cfg['comparison']['confidence_level'] == .95
    assert cfg['pet']['primary_radius_px'] == 64
    assert cfg['pet']['conflict_threshold_seconds'] == 1.5
    for p in (AFTER, Path(str(AFTER) + '.meta.json'), AUTO, Path(str(AUTO) + '.meta.json'),
              scope_path, base_path, Path(__file__),
              ROOT / 'scripts/before_after/compare.py',
              ROOT / 'scripts/diagnostics/task009_pet_dei_v2_supplement.py'):
        inputs[str(p.relative_to(ROOT))] = digest(p)
    protected = protected_hashes()
    output.mkdir(parents=True)
    originals = output / 'before_review_original'
    originals.mkdir()
    for path in (BEFORE, Path(str(BEFORE) + '.meta.json'), DECISION):
        (originals / path.name).write_bytes(path.read_bytes())
    for row in before:
        row['judgment'] = 'true_event'
        row['notes'] = NOTES.get(row['event_id'], '')
    # 사용자가 지정한 판정 열만 변경한다.
    with BEFORE.open('w', encoding='utf-8-sig', newline='') as stream:
        import csv
        writer = csv.DictWriter(stream, fieldnames=list(before[0]))
        writer.writeheader()
        writer.writerows(before)
    old = read_csv(originals / BEFORE.name)
    assert all(a[k] == b[k] for a, b in zip(old, before)
               for k in a if k not in ('judgment', 'notes'))
    stamp = datetime.now(timezone.utc).isoformat()
    meta_path = Path(str(BEFORE) + '.meta.json')
    meta = json.loads(meta_path.read_text())
    meta.update(artifact_sha256=digest(BEFORE), reviewed_at_utc=stamp,
                review_authority='사용자 확정',
                review_status='user_confirmed_events_pet_values_not_remeasured',
                previous_artifact_snapshot=str((originals / BEFORE.name).relative_to(ROOT)),
                previous_artifact_sha256=digest(originals / BEFORE.name))
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + '\n')
    for p in (BEFORE, meta_path):
        inputs[str(p.relative_to(ROOT))] = digest(p)
    auto = [r for r in read_csv(AUTO) if r['radius_px'] == '64']
    summaries, event_rows = [], []
    for period, reviewed, facilities, expected in (
            ('before', before, ('SW', 'E', 'NW'), 11),
            ('after', after, ('SW', 'EN'), 1)):
        assert sum(r['judgment'] == 'true_event' for r in reviewed) == expected
        assert all(float(r['pet_seconds_auto_candidate']) < 1.5 for r in reviewed)
        exposure = scope['periods'][period]['manual_pedestrian_exposure']
        assert sum(exposure.values()) == scope['periods'][period]['total_pedestrian_exposure']
        for facility in (*facilities, 'ALL'):
            subset = [r for r in reviewed if facility == 'ALL' or r['facility'] == facility]
            n = sum(r['judgment'] == 'true_event' for r in subset)
            ref = next(r for r in auto if r['period'] == period and r['facility'] == facility)
            denom = sum(exposure.values()) if facility == 'ALL' else exposure[facility]
            assert denom == int(ref['pedestrian_exposure'])
            assert len(subset) == int(ref['pet_lt_1_5s'])
            duration = float(ref['duration_seconds'])
            lo, hi = poisson_exact_interval(n, denom)
            summaries.append(dict(period=period, facility=facility,
                reviewed_confirmed_events=n, pedestrian_exposure=denom,
                rate_per_100=100*n/denom, poisson_exact_95_lower=lo,
                poisson_exact_95_upper=hi, duration_seconds=duration,
                confirmed_events_per_minute=n/(duration/60),
                automatic_interactions_reference=int(ref['interactions']),
                automatic_pet_lt_1_5s_reference=int(ref['pet_lt_1_5s']),
                false_positive_events=len(subset)-n,
                role='intersection_total' if facility == 'ALL' else 'breakdown_only'))
        for row in reviewed:
            event_rows.append({'period': period, **row, 'review_authority': '사용자 확정',
                               'pet_value_status': 'stored_automatic_value_not_remeasured'})
    b, a = [next(r for r in summaries if r['period'] == p and r['facility'] == 'ALL')
            for p in ('before', 'after')]
    rr, lo, hi = exact_rate_ratio(a['reviewed_confirmed_events'], a['pedestrian_exposure'],
                                 b['reviewed_confirmed_events'], b['pedestrian_exposure'])
    ratios = [dict(numerator_period='after', denominator_period='before',
                   before_events=11, before_exposure=312, after_events=1, after_exposure=71,
                   rate_ratio=rr, conditional_exact_95_lower=lo, conditional_exact_95_upper=hi)]
    write_csv(output / 'reviewed_summary.csv', summaries)
    write_csv(output / 'reviewed_events.csv', event_rows)
    write_csv(output / 'reviewed_rate_ratio.csv', ratios)
    lines = ['# TASK-011 사람 검토 확인 PET 결과', '', '기준일: 2026-11-27. PET는 사람 검토 확인 사건으로 보고, 자동 후보는 참고값으로 병기한다.', '',
        '- 대상: R5 on·64px PET<1.5초 자동 후보를 사용자 검토한 사건. 개선 전 11/11건, 개선 후 1/9건을 확인했다.',
        '- 비교 단위는 교차로 전체이며 전 SW·E·NW와 후 SW·EN은 시설별 내역이다. 시설 간 일대일 비교하지 않는다.',
        '- 사건 확인 판정과 PET 수치 정밀 검증은 구분한다. 저장된 PET 수치를 재측정하지 않았다.', '',
        '| 시기·시설 | 검토 확인 사건 | 수동 보행자(명) | 상충률/100명(정확 95% CI) | 건/분 | 자동 상호작용 참고 | 자동 PET<1.5초 참고 |',
        '|---|---:|---:|---|---:|---:|---:|']
    for r in summaries:
        label = ('개선 전' if r['period'] == 'before' else '개선 후') + ' ' + r['facility']
        lines.append(f"| {label} | {r['reviewed_confirmed_events']} | {r['pedestrian_exposure']} | {r['rate_per_100']:.3f} ({r['poisson_exact_95_lower']:.3f}–{r['poisson_exact_95_upper']:.3f}) | {r['confirmed_events_per_minute']:.4f} | {r['automatic_interactions_reference']} | {r['automatic_pet_lt_1_5s_reference']} |")
    lines += ['', f'교차로 전체 후/전 율비(Rate Ratio, RR): **{rr:.4f}**, 조건부 정확 95% CI **{lo:.4f}–{hi:.4f}**.',
        f"유효 관측시간: 개선 전 {b['duration_seconds']:.6f}초, 개선 후 {a['duration_seconds']:.6f}초. 분당 건수는 각 시기 전체 유효 관측시간으로 나눈다.", '',
        '## 계산 방법', '',
        '- 상충률 = 검토 확인 사건 수 ÷ 수동 횡단 보행자 수 ×100. 사고확률 또는 고유 보행자의 경험 비율이 아니다.',
        '- 포아송 정확 구간은 카이제곱 분위수(Garwood), 후/전 율비 구간은 사건 수 합에 조건화한 이항분포 Clopper–Pearson 구간을 노출비로 변환했다. 기존 계산 함수를 사용했다.',
        '- 95% CI는 고정 노출과 독립 포아송 사건을 가정한 표본 불확실성이다. 측정오차·누락·반복 사건의 의존성은 포함하지 않는다.',
        '- 율비 신뢰구간은 1을 포함한다. 이 결과만으로 안전성 개선이나 악화, 공사의 인과효과를 확정하지 않는다.', '',
        '## 한계', '',
        '- PET 경계 근접: 개선 전 PETV2000044·049는 PET 1.5초 경계 근접. 개선 후 PETV2000028은 PET 1.27초 경계 근접으로 사용자 기록을 유지했다.',
        '- 개선 전 PETV2000071: 보행자 나무 가림, 궤적 일부 보간, PET 값 불확실. 사용자 판정에 따라 11건에 포함하며 값의 불확실성을 표시한다.',
        '- 미검출 미확인: 선택된 자동 후보만 검토했다. 누락 사건과 검출·추적 재현율은 검증하지 않았다.',
        '- 고정 ROI 이동: 클립별 중간 프레임 ROI와 원본 화소 궤적 사용. 프레임별 정합을 적용하지 않아 포함·제외 오차가 남는다.',
        '- 축척 미검증: 0.0156m/px와 2.0m 확장은 잠정 가정이며 실측 확정 영역이 아니다.',
        '- 조사 시기 차이·대조 지점 부재, 개선 후 작은 표본을 고려해야 한다.', '',
        '## 산출물', '', '- reviewed_summary.csv: 전체·시설별 확인 사건 통계와 자동 참고값.',
        '- reviewed_rate_ratio.csv: 교차로 전체 후/전 율비.',
        '- reviewed_events.csv: 시기별 20건의 판정·메모·저장 PET 값. event_id는 시기별로 중복되므로 period/clip_id와 함께 식별한다.',
        '- DECISION_LOG_added.diff: 이번 결정 기록 추가분. before_review_original/: 변경 전 검토 CSV·메타데이터·결정 기록 보존.', '']
    (output / 'report.md').write_text('\n'.join(lines))
    original_decision = DECISION.read_text()
    with DECISION.open('a') as stream:
        stream.write(DECISION_TEXT)
    diff = ''.join(difflib.unified_diff(original_decision.splitlines(True), DECISION.read_text().splitlines(True),
                                       fromfile='a/docs/validation/DECISION_LOG.md',
                                       tofile='b/docs/validation/DECISION_LOG.md'))
    (output / 'DECISION_LOG_added.diff').write_text(diff)
    assert protected_hashes() == protected
    assert all(digest(ROOT / name) == value for name, value in inputs.items())
    (output / 'verification.json').write_text(json.dumps({
        'protected_files_verified': len(protected), 'protected_sha256': protected,
        'inputs_sha256': inputs, 'reviewed_counts': {'before': 11, 'after': 1},
        'before_changed_columns': ['judgment', 'notes'], 'gpu_used': False,
        'existing_statistics_modified': False}, ensure_ascii=False, indent=2))
    common = dict(created_at_utc=stamp, schema='stu_reviewed_pet_result_v1',
        code_commit=subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
        git_dirty=True, config_file=str(base_path.relative_to(ROOT)), config_sha256=digest(base_path),
        inputs_sha256=inputs, review_status='user_confirmed_events_pet_values_not_remeasured',
        coordinate_system='source_px_for_saved_geometry', units=['events', 'pedestrians', 'seconds', 'events_per_100_pedestrians', 'events_per_minute'], gpu_used=False)
    artifacts = [p for p in output.rglob('*') if p.is_file() and not p.name.endswith('.meta.json')]
    for path in artifacts:
        # 원래 snapshot의 메타데이터는 이미 보존됐으므로 덮어쓰지 않는다.
        sidecar = Path(str(path) + '.meta.json')
        if not sidecar.exists():
            sidecar.write_text(json.dumps({**common, 'artifact_sha256': digest(path)}, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({'output': str(output.relative_to(ROOT)), 'totals': [b, a],
                      'rate_ratio': ratios, 'protected_files': len(protected)}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
