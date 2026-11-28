"""무단횡단율만 새로 계산하고 기존 차량·PET 표를 전사해 통합 보고서를 만든다."""
from __future__ import annotations

import argparse
import csv
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/before_after'))
from compare import newcombe, wilson

VEHICLE = Path('docs/validation/TASK011_MANUAL_BEFORE_AFTER_RESULT_20261126.md')
PET = Path('docs/validation/TASK011_REVIEWED_PET_RESULT_20261127.md')
REPORT = Path('docs/validation/TASK011_BEFORE_AFTER_REPORT_20261127.md')


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def table(text, start):
    lines = text[text.index(start):].splitlines()
    result = []
    for line in lines:
        if not line.startswith('|'):
            break
        result.append(line)
    return '\n'.join(result)


def write_csv(path, rows):
    with path.open('x', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    output = ROOT / args.output
    assert not output.exists() and not (ROOT / REPORT).exists()
    sources = [VEHICLE, PET, Path('docs/validation/DECISION_LOG.md'),
               Path('configs/before_after_v1.yaml'), Path('configs/pet_scope_v1.yaml'),
               Path('scripts/before_after/compare.py'), Path(__file__).relative_to(ROOT)]
    for path in (VEHICLE, PET):
        metadata_path = Path(str(path) + '.meta.json')
        metadata = json.loads((ROOT / metadata_path).read_text())
        assert digest(ROOT / path) == metadata['artifact_sha256'], path
        sources.append(metadata_path)
        committed = subprocess.check_output(['git', 'show', 'HEAD:' + str(path)], cwd=ROOT)
        assert committed == (ROOT / path).read_bytes(), path
    inputs = {str(p): digest(ROOT / p) for p in sources}
    cfg = yaml.safe_load((ROOT / 'configs/before_after_v1.yaml').read_text())
    scope = yaml.safe_load((ROOT / 'configs/pet_scope_v1.yaml').read_text())
    assert cfg['comparison']['confidence_level'] == .95
    before_n = cfg['periods']['before']['manual_pedestrian_exposure']
    before_k = cfg['periods']['before']['manual_jaywalking_count']
    assert before_n == {'NW': 92, 'SW': 48, 'E': 172}
    assert before_k == {'NW': 7, 'SW': 16, 'E': 9}
    after_n = scope['periods']['after']['manual_pedestrian_exposure']
    after_k = {'SW': 10, 'EN': 1}  # 사용자 지시 및 커밋된 수동 집계 문서
    assert after_n == {'SW': 66, 'EN': 5}
    vtext, ptext = [(ROOT / p).read_text() for p in (VEHICLE, PET)]
    assert '보행자 66명 중 무단횡단 10명' in vtext
    assert '보행자 5명 중 무단횡단 1명' in vtext
    assert '32/312 = 10.3%' in (ROOT / 'docs/validation/DECISION_LOG.md').read_text()
    vehicle_table = table(vtext, '| 접근로 |')
    pet_table = table(ptext, '| 시기·시설 |')
    rr_line = next(line for line in ptext.splitlines() if line.startswith('교차로 전체 후/전 율비'))
    duration_line = next(line for line in ptext.splitlines() if line.startswith('유효 관측시간:'))
    output.mkdir(parents=True)
    input_spec = {'authority': '사용자 지시 및 저장소 승인 기록',
                  'before': {'exposure': before_n, 'jaywalking': before_k,
                             'source': 'DECISION_LOG 2026-11-13 및 before_after_v1.yaml'},
                  'after': {'exposure': after_n, 'jaywalking': after_k,
                            'source': str(VEHICLE)},
                  'excluded_after_east_pedestrians': 35, 'difference_direction': 'after_minus_before',
                  'confidence_level': .95, 'scope': 'before NW/SW/E; after SW/EN; no facility pairing'}
    input_path = output / 'jaywalking_inputs.json'
    input_path.write_text(json.dumps(input_spec, ensure_ascii=False, indent=2) + '\n')
    inputs[str(input_path.relative_to(ROOT))] = digest(input_path)
    rows = []
    for period, counts, exposures in (('before', before_k, before_n), ('after', after_k, after_n)):
        for facility in (*exposures, 'ALL'):
            k = sum(counts.values()) if facility == 'ALL' else counts[facility]
            n = sum(exposures.values()) if facility == 'ALL' else exposures[facility]
            lo, hi = wilson(k, n)
            rows.append(dict(period=period, facility=facility, jaywalking_count=k,
                             pedestrian_exposure=n, proportion=k/n, percent=100*k/n,
                             wilson_95_lower_percent=100*lo, wilson_95_upper_percent=100*hi,
                             role='period_total' if facility == 'ALL' else 'breakdown_only'))
    before, after = [next(r for r in rows if r['period'] == period and r['facility'] == 'ALL')
                     for period in ('before', 'after')]
    assert (before['jaywalking_count'], before['pedestrian_exposure']) == (32, 312)
    assert (after['jaywalking_count'], after['pedestrian_exposure']) == (11, 71)
    lower, upper = newcombe(11, 71, 32, 312)
    difference = (after['proportion'] - before['proportion']) * 100
    comparisons = [dict(comparison='after_minus_before', difference_percentage_points=difference,
                        newcombe_95_lower_percentage_points=100*lower,
                        newcombe_95_upper_percentage_points=100*upper,
                        scope='period_facility_totals_not_paired_facilities')]
    write_csv(output / 'jaywalking_rates.csv', rows)
    write_csv(output / 'jaywalking_difference.csv', comparisons)
    jaywalk_lines = ['| 시기·시설 | 무단횡단 / 수동 횡단 보행자 | 무단횡단율 %(Wilson 95% CI) |',
                     '|---|---:|---:|']
    for r in rows:
        label = ('개선 전' if r['period'] == 'before' else '개선 후') + ' ' + r['facility']
        jaywalk_lines.append(f"| {label} | {r['jaywalking_count']}/{r['pedestrian_exposure']} | {r['percent']:.2f} ({r['wilson_95_lower_percent']:.2f}–{r['wilson_95_upper_percent']:.2f}) |")
    difference_line = f'후−전 무단횡단율 차이: **{difference:+.2f}%p**, Newcombe 95% CI **{100*lower:+.2f}–{100*upper:+.2f}%p**。'.replace('。', '.')
    jaywalk_section = '\n'.join(jaywalk_lines) + '\n\n' + difference_line
    local_report = '# TASK-011 무단횡단율 전후 비교\n\n' + jaywalk_section + '\n\n- 개선 후 동측 별도 35명은 분자·분모 모두 제외. 시설별 값은 내역이며 일대일 비교하지 않는다.\n- 시기별 Wilson 구간과 두 독립 비율 차이의 Newcombe 구간(연속성 보정 없음)을 기존 compare.py로 계산했다.\n- 차이 단위는 퍼센트포인트(%p)이며 상대 증감률이 아니다. CI는 0을 포함한다. 반복 횡단의 독립성·집계오차는 검증하지 않았으며 시설 범위 차이를 보정한 구간이 아니다.\n'
    (output / 'report.md').write_text(local_report)
    body = f'''# TASK-011 개선 전후 통합 결과 보고서

작성 기준일: 2026-11-27. 차량 수동 집계, 보행·무단횡단, 사람 검토 확인 후침해시간(Post-Encroachment Time, PET)을 종합한 관측 결과다.

## 관측된 변화

- 공통 3접근로의 수동 차량 통과량은 분당 진입 5.933→5.398대(−9.02%), 진출 5.729→5.661대(−1.18%)로 관측됐다. 기존 결과를 전사했으며 재계산하지 않았다.
- 분석 범위 내 수동 횡단 보행자는 개선 전 312명, 개선 후 71명이다. 무단횡단율은 {before['percent']:.2f}%→{after['percent']:.2f}%로 관측됐다. {difference_line}
- 사람 검토 확인 PET<1.5초 사건은 11건→1건, 상충률은 3.526→1.408건/100명으로 관측됐다. PET 후/전 율비의 정확 95% CI는 1을 포함한다.
- 이 결과는 조사 구간·시설 범위에서 관측된 변화다. 무단횡단율 차이와 PET 율비만으로 공사의 인과효과나 유의한 안전성 개선을 단정하지 않는다.

## 1. 조사 범위와 비교 단위

- 개선 전: 2026-06-11, 8개 영상. 개선 후: 2026-11-24, 7개 영상.
- {duration_line}
- 차량: 공통 남서(SW)·북동(NE)·동측(E) 접근로의 수동 기준선 통과량을 비교한다. 진입·진출은 별개 집계이며 합산해 고유 차량 수로 해석하지 않는다.
- 보행·무단횡단 및 PET: 개선 전 NW·SW·E, 개선 후 SW·EN의 시기별 전체 합계다. 개선 후 SW는 A1+A2 단일 시설, EN은 B다. 시설별 값은 내역이며 시설 간 일대일 대응은 하지 않는다. 차량의 NE와 보행의 EN은 각 출처 표기를 유지한다.
- 개선 후 동측(E)에는 횡단보도가 없다. 별도 35명 횡단은 무단횡단율 분자·분모와 PET 집계 범위·노출 분모에서 모두 제외한다. 따라서 71명은 개선 후 동측을 포함한 모든 횡단 보행자의 총수가 아니다. 오전 무단횡단 집계는 포함하지 않는다.
- 기존 수동 집계 문서는 보행 시트의 영상별·시간별 포괄 범위가 미확정이라고 기록했다. 이 보고서가 그 대응 관계를 새로 검증한 것은 아니다.

## 2. 차량 — 수동 집계 분당 통과량

{vehicle_table}

출처: [TASK-011 수동 집계 전후 비교 결과]({VEHICLE.name})의 차량 표를 그대로 전사했다. 반올림 전 값으로 산출된 기존 증감률을 유지하며 자동 차량값은 혼합하지 않는다.

## 3. 보행·무단횡단

{jaywalk_section}

- 개선 전 전체 32/312명은 [2026-11-13 결정 기록](DECISION_LOG.md)의 승인값이며, 시설별 NW 7/92·SW 16/48·E 9/172는 동결 설정과 사용자 지시를 대조했다.
- 개선 후 SW 10/66·EN 1/5는 [수동 집계 결과]({VEHICLE.name})와 대조했다. 동측 별도 35명은 제외했다.
- 이 절만 새로 계산했다. 시기별 Wilson 95% CI와 두 독립 비율 차이의 Newcombe 95% CI(연속성 보정 없음)를 사용했다. 차이는 후−전이며 단위는 퍼센트포인트(%p)다.
- 신뢰구간은 표본 불확실성을 나타내며 조사 시기·시설 구성 차이, 집계오차, 동일인의 반복 횡단 의존성을 보정하지 않는다. 개선 후 EN은 5명으로 불확실성이 크다.

## 4. PET — 사람 검토 확인 사건

{pet_table}

{rr_line}

출처: [TASK-011 사람 검토 확인 PET 결과]({PET.name})의 표·율비를 그대로 전사했다. PET는 사람 검토 확인 사건으로 보고 자동 후보는 참고값이다. 기존 PET 수치·상충률·율비·신뢰구간을 재계산하지 않았다. 상충률은 보행자 노출 대비 사건 수이며 사고확률이나 고유 보행자의 위험 경험 비율이 아니다.

## 5. 해석 한계

- **동측 시설 제거와 집계 범위 변경:** 개선 후 E에는 횡단보도가 없어 별도 35명의 횡단이 무단횡단율과 PET 양쪽에서 빠진다. 개선 전 확인 상충 11건 중 8건은 E에서 관측됐다. 전후 차이 일부는 E 시설 제거 및 비교 범위 변경 영향일 수 있다. E 횡단이 사라졌거나 위험이 해소됐다는 뜻은 아니며, 그 기여도는 분리 추정하지 않았다. 같은 시설 집합에서의 순수한 안전 변화로 해석할 수 없다.
- **조사 시기 차이:** 개선 전 6월, 개선 후 11월의 서로 다른 단일 촬영 세션이다. 계절·이용자 구성·교통 조건 차이를 분리하지 못했다.
- **대조 지점 없음:** 다른 시기 요인과 공사 효과를 분리할 대조 지점이 없어 인과효과를 식별할 수 없다.
- **작은 표본:** 개선 후 확인 PET 사건은 1건, EN 보행자는 5명이다. 신뢰구간이 넓고 두 시기의 보행 노출과 시설 구성이 다르다.
- **미검출 미확인:** 자동으로 생성된 PET 후보를 사람이 검토했다. 누락 사건과 개선 후 블라인드 정답자료(Ground Truth, GT) 기반 검출·추적 재현율은 확인하지 않았다.
- **PET 경계·가림:** 개선 전 PETV2000044·049는 1.5초 경계 근접, PETV2000071은 나무 가림·궤적 일부 보간으로 값이 불확실하다. 개선 후 PETV2000028의 PET 1.27초 경계 근접 메모도 유지한다. 사건 확인과 PET 값의 정밀 검증은 구분한다.
- **고정 관심영역(Region of Interest, ROI) 이동:** 클립 중간 프레임 고정 ROI와 원본 화소 궤적을 사용해 프레임별 드론 이동에 따른 포함·제외 오차가 남는다.
- **축척 미검증:** 0.0156m/px와 2.0m 확장은 잠정 가정이다. 검증된 미터 환산·실측 경계로 해석하지 않는다.

## 6. 결론과 다음 검토

관측된 변화는 수동 차량 분당 통과량 감소, 분석 시설 범위 내 무단횡단율 증가, 사람 검토 확인 PET 사건 수·노출 대비 상충률 감소다. 지표 방향은 서로 다르며 종합점수로 합치지 않는다. 시설 범위 변경, 시기 차이와 넓은 신뢰구간을 고려해 공사의 인과효과나 유의한 개선으로 단정하지 않는다.

향후 동측 35명 횡단의 별도 행태·안전 검토, PET 경계 사건의 시각 재검토, 미검출 검증 및 축척 검증이 필요하다. 이는 이번 보고서에서 추가 분석하지 않은 검토사항이다.

## 7. 출처·재현성

- 차량: `{VEHICLE}` 및 동반 메타데이터. 기존 표시값 전사·대조만 수행했다.
- PET: `{PET}` 및 동반 메타데이터. 기존 표시값 전사·대조만 수행했다.
- 무단횡단 계산 입력·결과: `{args.output}/jaywalking_inputs.json`, `jaywalking_rates.csv`, `jaywalking_difference.csv`, `report.md` 및 각 `.meta.json`.
- 계산·문서 생성 코드: `scripts/diagnostics/task011_build_before_after_report.py`. Wilson/Newcombe는 기존 `scripts/before_after/compare.py`를 사용했다. 설정·임계값은 변경하지 않았다.
- 모든 문서 경로는 저장소 상대경로다. 원본 영상·엑셀·생성 결과는 Git에 포함하지 않는다. 출처 해시는 동반 메타데이터에 기록한다.
'''
    assert vehicle_table in body and pet_table in body and rr_line in body
    assert not any(x in body for x in ('/home/', '/mnt/'))
    (ROOT / REPORT).write_text(body)
    assert all(digest(ROOT / p) == expected for p, expected in inputs.items())
    metadata = dict(created_at_utc=datetime.now(timezone.utc).isoformat(),
        schema='stu_task011_integrated_report_v1',
        code_commit=subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
        git_dirty=True, config_file='configs/before_after_v1.yaml',
        config_sha256=inputs['configs/before_after_v1.yaml'], inputs_sha256=inputs,
        coordinate_system='not_applicable_to_aggregate_statistics; PET source geometry source_px',
        units=['pedestrians', 'percent', 'percentage_points', 'vehicles_per_minute', 'events_per_100_pedestrians', 'events_per_minute', 'seconds'],
        review_status='source_results_user_reviewed; integrated_document_pending_review',
        new_calculation='jaywalking Wilson 95% CI and after-minus-before Newcombe 95% CI only',
        vehicle_pet_action='copy and compare committed results; no recalculation', gpu_used=False,
        verification={'vehicle_table_exact_copy': True, 'pet_table_exact_copy': True, 'pet_rate_ratio_exact_copy': True, 'source_hashes_verified': True})
    for artifact in [*(p for p in output.iterdir() if p.is_file()), ROOT / REPORT]:
        Path(str(artifact) + '.meta.json').write_text(json.dumps({**metadata, 'artifact': str(artifact.relative_to(ROOT)), 'artifact_sha256': digest(artifact)}, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({'before': before, 'after': after, 'difference': comparisons,
                      'report': str(REPORT), 'output': args.output}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
