"""오후 단독을 주 결과로 재배치하고 오전 정밀시간의 표시값 영향을 감사한다."""
from __future__ import annotations

import csv
from datetime import datetime, timezone
from decimal import Decimal
import difflib
import json
from pathlib import Path
import shutil
import sys

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'scripts/diagnostics'))
from task011_after_tracking import digest
from task011_update_integrated_am_report import summarize, compare_to_before, manifest_window

REPORT=ROOT/'docs/validation/TASK011_BEFORE_AFTER_REPORT_20261127.md'
PREVIOUS=ROOT/'outputs/task011/integrated_am_20261128_01'
OUT=ROOT/'outputs/task011/report_pm_primary_20261128_01'
ORDER=['before','after_pm','after_am','after_total']
LABELS={'before':'개선 전','after_pm':'개선 후 오후 (주 결과)',
        'after_am':'개선 후 오전 (보조)','after_total':'개선 후 합계 (보조)'}


def statistics(inputs):
    durations={p:Decimal(v) for p,v in inputs['duration_seconds'].items()}
    durations['after_am']=manifest_window(ROOT/'manifests/clips_after_am_v2.yaml')['duration_s']
    durations['after_total']=durations['after_am']+durations['after_pm']
    result=[]
    for period in ORDER:
        result+=summarize(period,inputs['exposure'][period],inputs['jaywalking'][period],inputs['confirmed'][period],
                          durations[period],inputs['automatic_reference'][period])
    totals={r['period']:r for r in result if r['facility']=='ALL'}
    comps=[compare_to_before(totals[p],totals['before']) for p in ORDER if p!='before']
    return result,comps,durations


def replace_table(body,header,lines):
    start=body.index(header);end=start
    for line in body[start:].splitlines(keepends=True):
        if not line.startswith('|'):break
        end+=len(line)
    return body[:start]+'\n'.join(lines)+'\n'+body[end:]


def save_json(path,data):
    with path.open('x') as f:json.dump(data,f,ensure_ascii=False,indent=2);f.write('\n')


def save_csv(path,rows):
    with path.open('x',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)


def main():
    OUT.mkdir(parents=True,exist_ok=False);before=OUT/'before';before.mkdir()
    meta_path=Path(str(REPORT)+'.meta.json');old_meta=json.loads(meta_path.read_text())
    assert digest(REPORT)==old_meta['artifact_sha256']
    for path in [REPORT,meta_path]:shutil.copyfile(path,before/path.name)
    old=REPORT.read_text();body=old
    inputs=json.loads((PREVIOUS/'inputs.json').read_text())
    rows,comparisons,durations=statistics(inputs)
    oldrows=list(csv.DictReader((PREVIOUS/'period_facility_statistics.csv').open(encoding='utf-8-sig')))
    display=[]
    formats={'pet_rate_per_100':'.3f','poisson_95_lower':'.3f','poisson_95_upper':'.3f',
             'pet_events_per_minute':'.4f','pedestrians_per_minute':'.3f','jaywalking_percent':'.2f',
             'wilson_95_lower_percent':'.2f','wilson_95_upper_percent':'.2f'}
    for row in rows:
        prior=next(r for r in oldrows if (r['period'],r['facility'])==(row['period'],row['facility']))
        for metric,fmt in formats.items():
            a,b=format(float(prior[metric]),fmt),format(float(row[metric]),fmt)
            display.append({'period':row['period'],'facility':row['facility'],'metric':metric,'format':fmt,
                            'old_value':prior[metric],'new_value':row[metric],'old_display':a,'new_display':b,'changed':a!=b})
    assert not any(r['changed'] for r in display)
    totals={r['period']:r for r in rows if r['facility']=='ALL'}
    b,p,a=totals['before'],totals['after_pm'],totals['after_total']
    cp=next(r for r in comparisons if r['period']=='after_pm');ca=next(r for r in comparisons if r['period']=='after_total')
    body=body.replace('主結果','주 결과')
    old_intro=body[body.index('최초 작성일:'):body.index('## 1. 조사 범위')]
    intro=f'''최초 작성일: 2026-11-27. 갱신 기준일: 2026-11-28. **주 결과는 개선 후 오후 단독(개선 전과 같은 정오 무렵 시간대)**이며, 오전 단독과 오전+오후 합계는 보조 결과다. 후침해시간(Post-Encroachment Time, PET)은 사용자 검토 확인 사건만 사용한다.

## 관측된 변화 — 오후 단독 주 결과

- **선정 근거:** 개선 전 촬영은 **11:59–12:33 KST뿐**이다. 오후 단독과 오전+오후 합계의 두 비교 모두 PET 율비의 95% 신뢰구간(Confidence Interval, CI)이 **1**을, 무단횡단율 차이의 CI가 **0**을 포함해 통계적 결론이 같으므로 **시간대가 맞는 오후 단독 비교를 주 결과로 한다**. 시간대 일치를 우선한 결과 제시 순서이며, 유의한 효과를 만드는 선택이 아니다.
- 확인 PET<1.5초: 개선 전 **11건/312명** → 개선 후 오후 **1건/71명**. 상충률 **{b['pet_rate_per_100']:.3f} ({b['poisson_95_lower']:.3f}–{b['poisson_95_upper']:.3f}) → {p['pet_rate_per_100']:.3f} ({p['poisson_95_lower']:.3f}–{p['poisson_95_upper']:.3f})건/100명**, 포아송 정확 95% CI.
- 오후/개선 전 율비(Rate Ratio, RR): **{cp['rate_ratio']:.4f}**, 조건부 정확 95% CI **{cp['conditional_exact_95_lower']:.4f}–{cp['conditional_exact_95_upper']:.4f}**.
- 확인 PET 분당 건수: **{b['pet_events_per_minute']:.4f} → {p['pet_events_per_minute']:.4f}건/분**. 오후 관측시간 **1822.954466초**.
- 무단횡단: **32/312명, {b['jaywalking_percent']:.2f}% ({b['wilson_95_lower_percent']:.2f}–{b['wilson_95_upper_percent']:.2f}) → 11/71명, {p['jaywalking_percent']:.2f}% ({p['wilson_95_lower_percent']:.2f}–{p['wilson_95_upper_percent']:.2f})**, Wilson 95% CI. 후−전 차이 **{cp['jaywalking_difference_pp']:+.2f}%p**, Newcombe 95% CI **{cp['newcombe_95_lower_pp']:+.2f}–{cp['newcombe_95_upper_pp']:+.2f}%p**.
- 분석 시설 내 분당 보행량: **{b['pedestrians_per_minute']:.3f} → {p['pedestrians_per_minute']:.3f}명/분**。\n\n'''.replace('。','.')
    intro+=f'''### 보조 결과 — 오전 단독 및 오전+오후 합계

- 오전 단독: 확인 PET1/14명、상충률7.143/100명、무단1/14명=7.14%、보행0.576명/분。\n- 오전+오후 합계: 확인 PET **2/85명**, 상충률 **{a['pet_rate_per_100']:.3f} ({a['poisson_95_lower']:.3f}–{a['poisson_95_upper']:.3f})/100명**, RR **{ca['rate_ratio']:.4f} ({ca['conditional_exact_95_lower']:.4f}–{ca['conditional_exact_95_upper']:.4f})**。\n- 합계 무단횡단 **12/85명={a['jaywalking_percent']:.2f}% ({a['wilson_95_lower_percent']:.2f}–{a['wilson_95_upper_percent']:.2f})**, 차이 **{ca['jaywalking_difference_pp']:+.2f}%p ({ca['newcombe_95_lower_pp']:+.2f}–{ca['newcombe_95_upper_pp']:+.2f})**。\n- 보조合計의 확인 PET **{a['pet_events_per_minute']:.4f}건/분**, 보행 **{a['pedestrians_per_minute']:.3f}명/분**, 시간 **{durations['after_total']}초**。\n- 오전 고도·작은 표본과 시간대 구성 차이를 함께 고려한다. 오전 차량 및 오전+오후 전체 차량은 **미산출(오전 수동 집계 없음)**이다.
- 주·보조 결과 모두 관측된 변화이며 공사의 인과효과나 유의한 개선으로 단정하지 않는다.

'''.replace('、',', ').replace('。','.').replace('보조合計','보조 합계')
    body=body.replace(old_intro,intro)
    body=body.replace('3281.540466',str(durations['after_total'])).replace('1458.586',str(durations['after_am']))
    body='\n'.join('- 오전 관측시간은 `manifests/clips_after_am_v2.yaml`의 정밀 합계 **1458.585667초**를 사용한다. 기존 보고용 반올림값보다 0.000333초 작다. 오후와 합한 시간은 **3281.540133초**다. 기존 manifest·실행 설정은 변경하지 않았다.'
                    if line.startswith('- 오전 시간은 사용자 지정 보고값') else line for line in body.split('\n'))
    flow=['| 시기·시설 | 수동 보행자(명) | 유효시간(초) | 보행량(명/분) |','|---|---:|---:|---:|']
    jay=['| 시기·시설 | 무단횡단/보행자 | 무단횡단율 % (Wilson 95% CI) |','|---|---:|---|']
    pet=['| 시기·시설 | 확인 PET<1.5초(건) | 수동 보행자(명) | 상충률/100명 (포아송 정확 95% CI) | 건/분 | 자동 상호작용 참고 | 자동 PET<1.5초 참고 |','|---|---:|---:|---|---:|---:|---:|']
    for r in rows:
        label=f"{LABELS[r['period']]} {r['facility']}"
        flow.append(f"| {label} | {r['pedestrian_exposure']} | {r['duration_seconds']} | {r['pedestrians_per_minute']:.3f} |")
        jay.append(f"| {label} | {r['jaywalking_count']}/{r['pedestrian_exposure']} | {r['jaywalking_percent']:.2f} ({r['wilson_95_lower_percent']:.2f}–{r['wilson_95_upper_percent']:.2f}) |")
        pet.append(f"| {label} | {r['confirmed_pet_count']} | {r['pedestrian_exposure']} | {r['pet_rate_per_100']:.3f} ({r['poisson_95_lower']:.3f}–{r['poisson_95_upper']:.3f}) | {r['pet_events_per_minute']:.4f} | {r['automatic_interactions_reference']} | {r['automatic_pet_lt_1_5s_reference']} |")
    for header,lines in [(flow[0],flow),(jay[0],jay),(pet[0],pet)]:body=replace_table(body,header,lines)
    comp=['| 개선 후 구분 | PET 후/전 율비 (조건부 정확 95% CI) | 무단횡단율 후−전 차이 %p (Newcombe 95% CI) |','|---|---|---|']
    for r in comparisons:
        comp.append(f"| {LABELS[r['period']]} | {r['rate_ratio']:.4f} ({r['conditional_exact_95_lower']:.4f}–{r['conditional_exact_95_upper']:.4f}) | {r['jaywalking_difference_pp']:+.2f} ({r['newcombe_95_lower_pp']:+.2f}–{r['newcombe_95_upper_pp']:+.2f}) |")
    body=replace_table(body,comp[0],comp)
    body=body.replace('### 개선 전 대비 비교 — 주 비교는 합계','### 개선 전 대비 비교 — 오후 단독이 주 결과')
    body=body.replace('같은 비교의 두 노출 분모는 85명·312명이며','주 비교의 두 노출 분모는 71명·312명, 보조 합계 비교는 85명·312명이며')
    body=body.replace('## 7. 예비값 대조·출처·변경 이력','## 7. 보조 합계 예비값 대조·출처·변경 이력')
    start=body.index('개선 후 오전+오후 합계에서 확인 PET 상충률은 전보다 낮고,',body.index('## 6. 결론'))
    end=body.index('## 7.',start)
    body=body[:start]+'''시간대가 맞는 **오후 단독 주 결과**에서 확인 PET 상충률은 3.526→1.408건/100명, 무단횡단율은 10.26%→15.49%로 관측됐다. PET 율비 CI는1을, 무단횡단율 차이 CI는0을 포함한다. 오전 단독·오전+오후 합계는 보조 결과로 제시하며 합계 비교도 같은 통계적 결론이다. 시설 구성·계절·넓은 신뢰구간과 미검출 미확인을 고려해 공사 효과나 유의한 개선으로 단정하지 않는다. 오전 차량은 미산출이다.

'''+body[end:]
    body=body.replace('같은 시간대 비교를 위한 오후 단독 결과를 함께 남겼다.','시간대가 맞는 오후 단독 비교를 주 결과로 두고 오전·합계를 보조로 둔다.')
    body+='''
### 2026-11-28 추가 변경 이력 — 오후 주 결과·정밀시간

- 오후 단독을 주 결과로, 오전 단독·오전+오후 합계를 보조 결과로 재배치했다. 개선 전 11:59–12:33 KST 시간대와 CI 결론을 선정 근거로 명시했다.
- 오전1458.585667초·합계3281.540133초로 재계산했다. **시간 표시는 변경되지만 상충률·CI·율비·무단횡단율·차이·분당 건수·보행량은 본문 표시 자릿수에서 모두 동일**하다. 상세: `outputs/task011/report_pm_primary_20261128_01/display_check.csv`.
- 현재본 재현은 `scripts/diagnostics/task011_reframe_report_pm_primary.py`; 직전 오전합계 주 결과본·메타데이터는 `outputs/task011/report_pm_primary_20261128_01/before/`에 보존했다. 기존 판정·자동 결과·추적·설정은 변경하지 않았다.
'''
    REPORT.write_text(body)
    save_csv(OUT/'period_facility_statistics.csv',rows);save_csv(OUT/'comparisons.csv',comparisons)
    save_csv(OUT/'display_check.csv',display)
    inputs['duration_seconds']={p:str(d) for p,d in durations.items()}
    inputs['duration_basis']='AM exact usable duration from frozen manifest; afternoon primary and AM/pooled secondary'
    inputs['primary_comparison']='after_pm';save_json(OUT/'inputs.json',inputs)
    with (OUT/'report.diff').open('x') as f:f.writelines(difflib.unified_diff(old.splitlines(True),body.splitlines(True),fromfile='previous/'+REPORT.name,tofile=REPORT.name))
    stamp=datetime.now(timezone.utc).isoformat()
    md={**old_meta,'updated_at_utc':stamp,'artifact_sha256':digest(REPORT),'schema':'stu_task011_integrated_report_v3',
        'primary_comparison':'after_pm','secondary_comparisons':['after_am','after_total'],
        'inputs_sha256':{**old_meta['inputs_sha256'],
            str((OUT/'inputs.json').relative_to(ROOT)):digest(OUT/'inputs.json'),
            str(Path(__file__).relative_to(ROOT)):digest(Path(__file__)),
            str((before/REPORT.name).relative_to(ROOT)):digest(before/REPORT.name)},
        'revision_history':old_meta['revision_history']+[{'at_utc':stamp,'previous_artifact_sha256':digest(before/REPORT.name),
            'previous_metadata_sha256':digest(before/meta_path.name),'artifact_sha256':digest(REPORT),
            'change':'Afternoon-only primary; AM/pooled secondary; AM exact 1458.585667s; displayed statistics unchanged',
            'previous_snapshot':str((before/REPORT.name).relative_to(ROOT))}]}
    meta_path.write_text(json.dumps(md,ensure_ascii=False,indent=2)+'\n')
    save_json(OUT/'verification.json',{'am_duration_seconds':str(durations['after_am']),
        'pooled_duration_seconds':str(durations['after_total']),'display_fields_compared':len(display),
        'changed_statistic_displays':sum(r['changed'] for r in display),'primary_comparison':'after_pm',
        'report_sha256':digest(REPORT),'prior_revision_history_preserved':md['revision_history'][:-1]==old_meta['revision_history']})
    for path in OUT.iterdir():
        if path.is_file() and not path.name.endswith('.meta.json'):
            save_json(Path(str(path)+'.meta.json'),{**md,'artifact':str(path.relative_to(ROOT)),'artifact_sha256':digest(path)})
    print(json.dumps({'duration':{p:str(d) for p,d in durations.items()},'display_fields_checked':len(display),
                     'display_changes':sum(r['changed'] for r in display)},ensure_ascii=False))


if __name__=='__main__':main()
