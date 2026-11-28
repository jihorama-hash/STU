"""사용자 오전 PET 판정을 기록하고 오전+오후 통합 보고서를 이력 보존 갱신한다."""
from __future__ import annotations

from collections import Counter
import csv
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import difflib
import json
from pathlib import Path
import shutil
import subprocess
import sys

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/'scripts/before_after'))
sys.path.insert(0, str(ROOT/'scripts/diagnostics'))
from compare import exact_rate_ratio, newcombe, wilson
from task009_pet_dei_v2_supplement import poisson_exact_interval
from task011_after_tracking import digest

REPORT = ROOT/'docs/validation/TASK011_BEFORE_AFTER_REPORT_20261127.md'
AM_REVIEW = ROOT/'outputs/task011/am_cpu_resume_20261128_01/am/video_review/review_table.csv'
PM_REVIEW = ROOT/'outputs/task011/pet_video_review_20261126_01/review_table.csv'
B_REVIEW = ROOT/'outputs/task011/pet_video_review_before_20261127_01/review_table.csv'
OUT = ROOT/'outputs/task011/integrated_am_20261128_01'
NOTES = 'PET 1.26초, 1.5초 경계 근접'


def read_csv(path):
    with path.open(encoding='utf-8-sig', newline='') as f:
        return list(csv.DictReader(f))


def write_json(path, data):
    with path.open('x', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write('\n')


def write_csv(path, rows):
    with path.open('x', encoding='utf-8-sig', newline='') as f:
        w=csv.DictWriter(f, fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)


def summarize(period, exposure, jaywalking, confirmed, duration_s, automatic):
    """시설 합계를 먼저 합산하고 공통 관측시간으로 율·유량을 계산한다."""
    duration=float(duration_s)
    result=[]
    for facility in [*exposure, 'ALL']:
        total=facility=='ALL'
        get=lambda values: sum(values.values()) if total else values.get(facility, 0)
        n,k,j=get(exposure),get(confirmed),get(jaywalking)
        lo,hi=poisson_exact_interval(k,n);jl,ju=wilson(j,n)
        auto_interactions=sum(r['interactions'] for r in automatic.values()) if total else automatic[facility]['interactions']
        auto_near=sum(r['near'] for r in automatic.values()) if total else automatic[facility]['near']
        result.append({'period':period,'facility':facility,'pedestrian_exposure':n,'jaywalking_count':j,
            'confirmed_pet_count':k,'duration_seconds':str(duration_s),'pet_rate_per_100':100*k/n,
            'poisson_95_lower':lo,'poisson_95_upper':hi,'pet_events_per_minute':k*60/duration,
            'pedestrians_per_minute':n*60/duration,'jaywalking_percent':100*j/n,
            'wilson_95_lower_percent':100*jl,'wilson_95_upper_percent':100*ju,
            'automatic_interactions_reference':auto_interactions,'automatic_pet_lt_1_5s_reference':auto_near,
            'role':'period_total' if total else 'breakdown_only'})
    return result


def compare_to_before(after, before):
    rr,lo,hi=exact_rate_ratio(after['confirmed_pet_count'],after['pedestrian_exposure'],
                             before['confirmed_pet_count'],before['pedestrian_exposure'])
    jl,ju=newcombe(after['jaywalking_count'],after['pedestrian_exposure'],
                   before['jaywalking_count'],before['pedestrian_exposure'])
    return {'period':after['period'],'rate_ratio':rr,'conditional_exact_95_lower':lo,
        'conditional_exact_95_upper':hi,
        'jaywalking_difference_pp':after['jaywalking_percent']-before['jaywalking_percent'],
        'newcombe_95_lower_pp':100*jl,'newcombe_95_upper_pp':100*ju}


def manifest_window(path):
    manifest=yaml.safe_load(path.read_text())
    clips=[c for c in manifest['clips'] if c.get('status')!='superseded']
    return {'clips':len(clips),'first_started_at':min(c['started_at'] for c in clips),
        'last_usable_end_at':max((datetime.fromisoformat(c['started_at'])+
            timedelta(seconds=float(c.get('usable_duration_s',c['duration_s'])))).isoformat() for c in clips),
        'duration_s':sum(Decimal(str(c.get('usable_duration_s',c['duration_s']))) for c in clips)}


def table_block(text, start):
    lines=text[text.index(start):].splitlines();out=[]
    for line in lines:
        if not line.startswith('|'):break
        out.append(line)
    return '\n'.join(out)


def main():
    OUT.mkdir(parents=True, exist_ok=False)
    original=OUT/'before';original.mkdir()
    # Only the report and requested judgment/notes are mutable; all other analysis files are protected.
    protected={}
    for folder in [ROOT/'outputs/task011/reviewed_pet_20261127_01',
                   ROOT/'outputs/task011/am_cpu_resume_20261128_01',
                   ROOT/'outputs/task011/resume_tmux_20261126_01/pet_candidates']:
        for p in folder.rglob('*'):
            if p.is_file() and p not in [AM_REVIEW,Path(str(AM_REVIEW)+'.meta.json')]:
                protected[str(p.relative_to(ROOT))]=digest(p)
    for p in [REPORT,Path(str(REPORT)+'.meta.json'),AM_REVIEW,Path(str(AM_REVIEW)+'.meta.json')]:
        assert digest(p)==json.loads(Path(str(p)+'.meta.json').read_text())['artifact_sha256'] if not p.name.endswith('.meta.json') else True
        target=original/p.relative_to(ROOT);target.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(p,target)
    old_report=REPORT.read_text();old_meta=json.loads(Path(str(REPORT)+'.meta.json').read_text())
    old_review=read_csv(AM_REVIEW);assert len(old_review)==1
    updated=[dict(r) for r in old_review]
    r=updated[0];assert (r['event_id'],r['clip_id'],r['facility'])==('PETV2000015','DJI_0600','SW')
    assert r['judgment']=='' and r['notes']==''
    r.update(judgment='true_event',notes=NOTES)
    assert all(a[k]==b[k] for a,b in zip(old_review,updated) for k in a if k not in ['judgment','notes'])
    with AM_REVIEW.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(r));w.writeheader();w.writerows(updated)
    stamp=datetime.now(timezone.utc).isoformat()
    mpath=Path(str(AM_REVIEW)+'.meta.json');rm=json.loads(mpath.read_text())
    rm.update(artifact_sha256=digest(AM_REVIEW),reviewed_at_utc=stamp,review_authority='사용자 확정',
        review_status='user_confirmed_event_pet_value_not_remeasured')
    rm.setdefault('revision_history',[]).append({'at_utc':stamp,'event_id':r['event_id'],
        'judgment':'true_event','notes':NOTES,'previous_artifact_sha256':digest(original/AM_REVIEW.relative_to(ROOT)),
        'previous_artifact_snapshot':str((original/AM_REVIEW.relative_to(ROOT)).relative_to(ROOT))})
    mpath.write_text(json.dumps(rm,ensure_ascii=False,indent=2)+'\n')
    write_json(OUT/'user_decision.json',{'authority':'2026-11-28 사용자 명시 확정','event_id':r['event_id'],
        'clip_id':r['clip_id'],'facility':'SW','judgment':'true_event','notes':NOTES,
        'columns_changed':['judgment','notes'],'reviewer_column_preserved':True})
    cfg=yaml.safe_load((ROOT/'configs/before_after_v1.yaml').read_text())
    scope=yaml.safe_load((ROOT/'configs/pet_scope_v1.yaml').read_text())
    am_scope=yaml.safe_load((ROOT/'configs/pet_scope_after_am_v2.yaml').read_text())['periods']['after']
    exposures={'before':cfg['periods']['before']['manual_pedestrian_exposure'],
        'after_am':am_scope['manual_pedestrian_exposure'],
        'after_pm':scope['periods']['after']['manual_pedestrian_exposure']}
    jaywalking={'before':cfg['periods']['before']['manual_jaywalking_count'],
                'after_am':am_scope['manual_jaywalking_count'],'after_pm':{'SW':10,'EN':1}}
    review_sources={'before':B_REVIEW,'after_am':AM_REVIEW,'after_pm':PM_REVIEW}
    confirmed={}
    for period,path in review_sources.items():
        metadata=json.loads(Path(str(path)+'.meta.json').read_text());assert digest(path)==metadata['artifact_sha256']
        confirmed[period]=dict(Counter(x['facility'] for x in read_csv(path) if x['judgment']=='true_event'))
    assert sum(confirmed['before'].values())==11 and confirmed['after_am']=={'SW':1} and confirmed['after_pm']=={'SW':1}
    auto={}
    for period,path,pkey in [
        ('before',ROOT/'outputs/task011/resume_tmux_20261126_01/pet_candidates/period_facility_summary.csv','before'),
        ('after_pm',ROOT/'outputs/task011/resume_tmux_20261126_01/pet_candidates/period_facility_summary.csv','after'),
        ('after_am',ROOT/'outputs/task011/am_cpu_resume_20261128_01/am/period_facility_summary.csv','after')]:
        auto[period]={row['facility']:{'interactions':int(row['interactions']),'near':int(row['pet_lt_1_5s'])}
            for row in read_csv(path) if row['period']==pkey and row['radius_px']=='64' and row['facility']!='ALL'}
    for destination,source in [(exposures,exposures),(jaywalking,jaywalking),(confirmed,confirmed)]:
        destination['after_total']={f:source['after_am'].get(f,0)+source['after_pm'].get(f,0) for f in ['SW','EN']}
    auto['after_total']={f:{k:auto['after_am'][f][k]+auto['after_pm'][f][k] for k in ['interactions','near']} for f in ['SW','EN']}
    windows={key:manifest_window(ROOT/path) for key,path in [
        ('before','manifests/clips.yaml'),('after_am','manifests/clips_after_am_v2.yaml'),('after_pm','manifests/clips_after.yaml')]}
    durations={'before':Decimal('1759.591166'),'after_am':Decimal('1458.586'),'after_pm':Decimal('1822.954466')}
    durations['after_total']=durations['after_am']+durations['after_pm']
    assert windows['before']['duration_s']==durations['before']
    assert windows['after_pm']['duration_s']==durations['after_pm']
    assert abs(windows['after_am']['duration_s']-durations['after_am'])<Decimal('.0005')
    data=[]
    for period in ['before','after_am','after_pm','after_total']:
        data.extend(summarize(period,exposures[period],jaywalking[period],confirmed[period],durations[period],auto[period]))
    totals={row['period']:row for row in data if row['facility']=='ALL'}
    b,a=totals['before'],totals['after_total']
    assert (a['confirmed_pet_count'],a['pedestrian_exposure'],a['jaywalking_count'])==(2,85,12)
    comparisons=[compare_to_before(totals[p],b) for p in ['after_am','after_pm','after_total']]
    c=next(x for x in comparisons if x['period']=='after_total')
    preliminary=[{'metric':metric,'calculated':value,'user_preliminary':prelim,'match_after_rounding':round(value,digits)==prelim}
        for metric,value,prelim,digits in [
            ('pet_rate_per_100',a['pet_rate_per_100'],2.35,2),('rate_ratio',c['rate_ratio'],.67,2),
            ('jaywalking_percent',a['jaywalking_percent'],14.1,1),('jaywalking_difference_pp',c['jaywalking_difference_pp'],3.9,1)]]
    assert all(x['match_after_rounding'] for x in preliminary)
    input_spec={'exposure':exposures,'jaywalking':jaywalking,'confirmed':confirmed,'automatic_reference':auto,
        'duration_seconds':{k:str(v) for k,v in durations.items()},
        'manifest_windows':{k:{**v,'duration_s':str(v['duration_s'])} for k,v in windows.items()},
        'duration_basis':'User specified AM rounded 1458.586s for this report; frozen AM manifest 1458.585667s retained unchanged',
        'excluded_east':{'after_am':5,'after_pm':35,'after_total':40},'facility_pairing_between_periods':False}
    write_json(OUT/'inputs.json',input_spec);write_csv(OUT/'period_facility_statistics.csv',data)
    write_csv(OUT/'comparisons.csv',comparisons);write_csv(OUT/'preliminary_check.csv',preliminary)
    labels={'before':'개선 전','after_am':'개선 후 오전','after_pm':'개선 후 오후','after_total':'개선 후 합계'}
    pet_lines=['| 시기·시설 | 확인 PET<1.5초(건) | 수동 보행자(명) | 상충률/100명 (포아송 정확 95% CI) | 건/분 | 자동 상호작용 참고 | 자동 PET<1.5초 참고 |',
               '|---|---:|---:|---|---:|---:|---:|']
    jay_lines=['| 시기·시설 | 무단횡단/보행자 | 무단횡단율 % (Wilson 95% CI) |','|---|---:|---|']
    flow_lines=['| 시기·시설 | 수동 보행자(명) | 유효시간(초) | 보행량(명/분) |','|---|---:|---:|---:|']
    for row in data:
        label=f"{labels[row['period']]} {row['facility']}"
        pet_lines.append(f"| {label} | {row['confirmed_pet_count']} | {row['pedestrian_exposure']} | {row['pet_rate_per_100']:.3f} ({row['poisson_95_lower']:.3f}–{row['poisson_95_upper']:.3f}) | {row['pet_events_per_minute']:.4f} | {row['automatic_interactions_reference']} | {row['automatic_pet_lt_1_5s_reference']} |")
        jay_lines.append(f"| {label} | {row['jaywalking_count']}/{row['pedestrian_exposure']} | {row['jaywalking_percent']:.2f} ({row['wilson_95_lower_percent']:.2f}–{row['wilson_95_upper_percent']:.2f}) |")
        flow_lines.append(f"| {label} | {row['pedestrian_exposure']} | {row['duration_seconds']} | {row['pedestrians_per_minute']:.3f} |")
    comparison_lines=['| 改善後'.replace('改善後','개선 후 구분')+' | PET 후/전 율비 (조건부 정확 95% CI) | 무단횡단율 후−전 차이 %p (Newcombe 95% CI) |',
                      '|---|---|---|']
    for row in comparisons:
        comparison_lines.append(f"| {labels[row['period']]} | {row['rate_ratio']:.4f} ({row['conditional_exact_95_lower']:.4f}–{row['conditional_exact_95_upper']:.4f}) | {row['jaywalking_difference_pp']:+.2f} ({row['newcombe_95_lower_pp']:+.2f}–{row['newcombe_95_upper_pp']:+.2f}) |")
    vehicle=table_block(old_report,'| 접근로 |')
    timeline=['| 구분 | 날짜 | manifest 첫 시작(KST) | 마지막 유효 종료(KST) | 유효시간(초) | 클립 |','|---|---|---|---|---:|---:|']
    for period,window in windows.items():
        start=datetime.fromisoformat(window['first_started_at']);end=datetime.fromisoformat(window['last_usable_end_at'])
        timeline.append(f"| {labels[period]} | {start.date()} | {start.strftime('%H:%M:%S.%f').rstrip('0').rstrip('.')} | {end.strftime('%H:%M:%S.%f').rstrip('0').rstrip('.')} | {durations[period]} | {window['clips']} |")
    body=f'''# TASK-011 개선 전후 통합 결과 보고서

최초 작성일: 2026-11-27. 갱신 기준일: 2026-11-28. 주 결과는 **개선 후 오전+오후 합계**이며, 기존 오후 단독 결과는 내역으로 보존한다. 후침해시간(Post-Encroachment Time, PET)은 사용자 검토 확인 사건만 주 결과에 사용한다.

## 관측된 변화 — 개선 후 합계

- 확인 PET<1.5초: 개선 전 **11건/312명** → 개선 후 **2건/85명**. 상충률 **{b['pet_rate_per_100']:.3f} ({b['poisson_95_lower']:.3f}–{b['poisson_95_upper']:.3f}) → {a['pet_rate_per_100']:.3f} ({a['poisson_95_lower']:.3f}–{a['poisson_95_upper']:.3f})건/100명**, 포아송 정확 95% 신뢰구간(Confidence Interval, CI).
- PET 후/전 율비(Rate Ratio, RR): **{c['rate_ratio']:.4f}**, 조건부 정확 95% CI **{c['conditional_exact_95_lower']:.4f}–{c['conditional_exact_95_upper']:.4f}**. 1을 포함한다.
- 확인 PET 분당 건수: **{b['pet_events_per_minute']:.4f} → {a['pet_events_per_minute']:.4f}건/분**. 개선 후 관측시간은 오전 1458.586초+오후 1822.954466초=**3281.540466초**다.
- 무단횡단: **32/312명, {b['jaywalking_percent']:.2f}% ({b['wilson_95_lower_percent']:.2f}–{b['wilson_95_upper_percent']:.2f}) → 12/85명, {a['jaywalking_percent']:.2f}% ({a['wilson_95_lower_percent']:.2f}–{a['wilson_95_upper_percent']:.2f})**, Wilson 95% CI. 후−전 차이 **{c['jaywalking_difference_pp']:+.2f}%p**, Newcombe 95% CI **{c['newcombe_95_lower_pp']:+.2f}–{c['newcombe_95_upper_pp']:+.2f}%p**. 0을 포함한다.
- 분석 시설 내 분당 횡단 보행량: **{b['pedestrians_per_minute']:.3f} → {a['pedestrians_per_minute']:.3f}명/분**.
- 차량 수동 비교는 기존 **오후 단독** 비교를 유지한다. 오전 및 개선 후 오전+오후 전체 차량 교통량은 **미산출(오전 수동 집계 없음)**이다.
- 위 수치는 관측된 변화다. 시설 범위·촬영 시간대·계절 차이와 넓은 신뢰구간을 고려해 공사의 인과효과 또는 유의한 안전성 개선으로 단정하지 않는다.

## 1. 조사 범위와 촬영 시간대

{chr(10).join(timeline)}

- 개선 전 첫 시작·마지막 유효 종료는 `manifests/clips.yaml`의 활성 8클립(`superseded` 편집본 제외)에서 `started_at + usable_duration_s(없으면 duration_s)`로 확인했다. 공백·제외 구간이 있어 첫 시작~마지막 종료의 벽시계 길이와 유효시간 합계는 다르다.
- 개선 후는 2026-11-24 같은 날 오전 6편과 기존 오후 명칭의 정오 무렵 7편, 총 13편이다. 오후라는 기존 구분명은 유지하되 실제 시각은 위 표로 제시한다.
- 오전 시간은 사용자 지정 보고값 1458.586초를 사용했다. 동결 manifest의 정밀 합계 1458.585667초와 0.000333초 차이며, 기존 manifest·분석 설정은 변경하지 않았다.
- 오전 DJI_0599는 **0–205초**만 사용했다. 205–210초 사이 카메라 방향 전환 및 이후 착륙으로 **205초 이후 66.1709초 제외**. 유효 종료~다음 클립 사이 167.787569초는 관측시간에 포함하지 않는다.
- 비교 범위는 개선 전 NW·SW·E, 개선 후 SW·EN의 **교차로 전체 합계**다. 개선 후 SW는 A1+A2 단일 시설, EN은 B다. 시설별 행은 내역이며 전후 시설 간 일대일 대응을 하지 않는다. 차량 NE·보행 EN은 기존 표기를 유지한다.
- 개선 후 동측(E)에는 횡단보도가 없다. **오전 별도 5명·오후 별도 35명, 합계 40명**은 무단횡단 분자·분모와 PET 범위·분모에서 모두 제외한다. 85명은 동측을 포함한 모든 횡단 보행자의 총수가 아니다.
- 수동 보행 집계의 개별 시설·영상별 실제 포괄 범위를 추가로 검증한 것은 아니다. 각 시설의 분당 값에는 해당 시기 전체 유효 관측시간을 사용했다.

## 2. 차량 — 기존 오후 수동 비교 보존

{vehicle}

- 위 표의 '후'는 **개선 후 오후만** 뜻한다. [기존 수동 집계 결과](TASK011_MANUAL_BEFORE_AFTER_RESULT_20261126.md)의 값·증감률을 전사·대조했으며 재계산하지 않았다. 진입·진출을 합쳐 고유 차량 수로 해석하지 않는다.
- **오전 차량 교통량: 미산출(수동 집계 없음)**. 오전의 자동 궤적 수를 교통량으로 대체하지 않는다. 오전이 빠진 오후값을 오전+오후 전체 차량값으로 보고하지 않는다.

## 3. 보행·무단횡단

### 분당 횡단 보행량

{chr(10).join(flow_lines)}

- 계산식: 수동 보행자×60÷유효시간. 합계 유량은 **85×60÷3281.540466**으로 계산했으며 오전·오후 유량의 단순 평균을 사용하지 않았다. 동측 별도 5·35명은 위 표에서 제외했다.

### 무단횡단율

{chr(10).join(jay_lines)}

- 합계 입력: SW **11/77명**(오전1/11+오후10/66), EN **1/8명**(오전0/3+오후1/5), 전체 **12/85명**.
- Wilson 점수구간과 후−전 독립 비율 차이의 Newcombe 구간(연속성 보정 없음)을 계산했다. 차이 단위는 상대 증감률이 아닌 퍼센트포인트(%p)다.

## 4. PET — 사용자 검토 확인 사건과 자동 후보 참고값

{chr(10).join(pet_lines)}

- 오전 **PETV2000015, DJI_0600, SW=true_event(사용자 확정)**. notes 원문: **"PET 1.26초, 1.5초 경계 근접"**. 저장 자동 PET 1.259637초는 재측정·수정하지 않았다.
- 오후 확인 사건은 PETV2000028(SW) 1건이다. 개선 후 합계 확인 사건은 SW2·EN0=2건, 수동 분모는 SW77·EN8=85명이다. 자동 참고는 상호작용36건·PET<1.5초10건이며 확인 결과와 구분한다.
- 사건 ID는 시기 간 재사용될 수 있으므로 오전/오후 경로·clip_id와 함께 식별한다.
- 상충률은 사건 수÷수동 보행자×100, 포아송 정확 95% CI는 Garwood 양측 구간이다. 분당 사건은 확인 사건×60÷해당 시기 유효시간이다. 상충률은 사고확률이나 고유 보행자의 위험 경험 비율이 아니다.

### 개선 전 대비 비교 — 주 비교는 합계

{chr(10).join(comparison_lines)}

- 율비는 (후 확인 사건/후 보행자)/(전 확인 사건/전 보행자). 사건 수 합계에 조건화한 이항분포의 Clopper–Pearson 구간을 포아송 율비로 변환했다. 같은 비교의 두 노출 분모는 85명·312명이며 시간 노출로 바꾸지 않았다.
- 시설별 전후 율비는 계산하지 않는다. 시설 구성·시간대가 다른 전체 합계의 기술적 비교다.

## 5. 해석 한계

- **시설 제거·집계 범위 변경:** 개선 후 동측 별도 40명은 PET·무단횡단 집계에서 제외된다. 개선 전 확인11건 중8건은 E에서 관측됐다. 전후 차이 일부는 E 횡단보도 제거와 범위 변경 영향일 수 있으며 기여도를 분리하지 못했다. E의 횡단·위험이 사라졌다는 뜻은 아니다.
- **촬영 시간대 구성 차이:** 개선 전은 **2026-06-11 11:59:47–12:33:47.185733 KST**의 정오 무렵 관측이다. 개선 후 합계는 **09:08:51.953413–09:35:58.255781 KST 오전**과 **12:01:20.998692–12:35:19.474038 KST 정오 무렵(기존 오후)**을 합친 값이다. 개선 전에는 오전 관측이 없으므로 출퇴근·수업 시간대별 이용자 구성·교통 수요 차이를 시설 효과와 분리할 수 없다. 같은 시간대 비교를 위한 오후 단독 결과를 함께 남겼다.
- **조사 시기·대조 지점:** 6월/11월의 계절 차이와 단일 조사일, 대조 지점 부재로 인과효과를 식별할 수 없다. 같은 날 오전·오후를 합쳐도 독립적인 조사일 반복이 늘어난 것은 아니다.
- **오전 촬영 구간 제외:** DJI_0599의 205초 이후는 분석·관측시간에서 제외했다. 그 구간의 사건 유무를 0으로 간주하지 않는다. 205–210초 사이 전환의 정확한 프레임은 미확정이다.
- **오전 고도 차이:** SRT 고도 중앙값46.1–46.3m는 기준46.7–47.2m보다 약 **0.5–1m 낮다**(끝값 조합0.4–1.1m). SRT 고도는 이륙 기준의 상대값이며 실제 노면 축척을 검증한 값이 아니다. 같은 화소 반경의 물리적 범위가 완전히 같음을 보장하지 못한다. 반경·필터 수치를 임의 보정하지 않았다.
- **작은 오전 표본:** 오전 보행자14명·확인PET1건, 오전EN3명으로 불확실성이 크다. 개선 후 합계도85명·2건이다. 합산한 CI는 시간대 이질성·집계오차·같은 사람 반복 횡단의 의존성을 보정하지 않는다.
- **PET 경계·가림:** 오전 PETV2000015의 사용자 메모, 오후 PETV2000028의1.27초 경계 근접을 유지한다. 개선 전 PETV2000044·049도1.5초 경계 근접, PETV2000071은 나무 가림·일부 보간·PET값 불확실이다. 사건 확인과 PET 수치 정밀 검증은 별개다.
- **미검출·정확도:** 검출되지 않은 사건과 개선 후 블라인드 정답자료(Ground Truth, GT) 기반 재현율은 미확인이다.
- **고정 ROI·축척:** 클립 중간 프레임 고정 관심영역(Region of Interest, ROI)과 원본 화소 궤적을 사용했다. 오전 ROI·차도 마스크는 DJI_0602 기준 전이 초안이며 프레임별 정합·오전 시작/끝 최대 이동은 미검증이다. 0.0156m/px·2m 확장은 잠정 가정이다.

## 6. 결론과 다음 검토

개선 후 오전+오후 합계에서 확인 PET 상충률은 전보다 낮고, 무단횡단율은 높게 관측됐다. PET 율비 CI는1을, 무단횡단율 차이 CI는0을 포함한다. 시설 구성·시간대·계절 차이를 보정한 인과효과나 유의한 개선으로 해석하지 않는다. 오전 차량은 미산출이므로 기존 오후 차량 비교를 전체 합계로 확장하지 않는다. 향후 미검출·PET 경계 시각·축척과 같은 시간대 반복 조사가 필요하다.

## 7. 예비값 대조·출처·변경 이력

| 항목 | 계산값 | 사용자 예비값 | 반올림 대조 |
|---|---:|---:|---|
| 합계 PET/100명 | {a['pet_rate_per_100']:.6f} | 2.35 | 일치 |
| 후/전 율비 | {c['rate_ratio']:.6f} | 약0.67 | 일치 |
| 합계 무단횡단율 | {a['jaywalking_percent']:.6f}% | 14.1% | 일치 |
| 후−전 차이 | {c['jaywalking_difference_pp']:+.6f}%p | +3.9%p | 일치 |

- 계산 근거: `outputs/task011/integrated_am_20261128_01/inputs.json`, `period_facility_statistics.csv`, `comparisons.csv`, `preliminary_check.csv`와 각 메타데이터.
- 재현 코드: `scripts/diagnostics/task011_update_integrated_am_report.py`. 기존 `compare.py` Wilson/Newcombe·조건부 정확 율비, `task009_pet_dei_v2_supplement.py` 포아송 정확 구간을 재사용했다. 구 `task011_build_before_after_report.py`는 오후 단독 최초본 생성용으로 남기며 현재본 재현에는 사용하지 않는다.
- 사용자 오전 검토표: `outputs/task011/am_cpu_resume_20261128_01/am/video_review/review_table.csv`. 변경 열은 judgment·notes뿐이며 reviewer·사건시각·PET·궤적·프레임은 보존했다.
- 개선 전/오후 확인 기록은 기존 검토표 및 `reviewed_pet_20261127_01`와 대조했다. 자동 결과·영상·모델·설정·과거 오후 전용 결과 문서는 변경하지 않았다.
- **변경 이력:** 2026-11-27 최초 오후 단독본 및 분당 보행량 추가 이력 유지. 2026-11-28 오전 사용자 판정·오전+오후 주 결과·시설별 내역·시각/고도/제외구간 한계 반영. 변경 전 보고서·메타데이터·오전 검토표는 `outputs/task011/integrated_am_20261128_01/before/`에 원경로 구조로 보존했다. 변경 전후 해시와 diff는 동반 메타데이터 및 새 출력 폴더에 저장한다.
'''
    assert vehicle in body
    REPORT.write_text(body)
    # Preserve full previous metadata in before/ and carry prior revision history forward.
    sources=[B_REVIEW,PM_REVIEW,AM_REVIEW,Path(str(AM_REVIEW)+'.meta.json'),
        ROOT/'configs/before_after_v1.yaml',ROOT/'configs/pet_scope_v1.yaml',ROOT/'configs/pet_scope_after_am_v2.yaml',
        ROOT/'manifests/clips.yaml',ROOT/'manifests/clips_after.yaml',ROOT/'manifests/clips_after_am_v2.yaml',
        ROOT/'outputs/task011/reviewed_pet_20261127_01/reviewed_summary.csv',
        ROOT/'outputs/task011/am_cpu_resume_20261128_01/am/period_facility_summary.csv',
        ROOT/'outputs/task011/resume_tmux_20261126_01/pet_candidates/period_facility_summary.csv',
        ROOT/'scripts/before_after/compare.py',ROOT/'scripts/diagnostics/task009_pet_dei_v2_supplement.py',Path(__file__),
        OUT/'inputs.json',OUT/'user_decision.json']
    inputs={str(p.relative_to(ROOT)):digest(p) for p in sources}
    metadata={'schema':'stu_task011_integrated_report_v2','created_at_utc':old_meta['created_at_utc'],
        'updated_at_utc':stamp,'code_commit':subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip(),
        'git_dirty':True,'inputs_sha256':inputs,'config_file':'configs/before_after_v1.yaml',
        'config_sha256':digest(ROOT/'configs/before_after_v1.yaml'),
        'coordinate_system':'aggregate_statistics; underlying PET source_px',
        'units':['seconds','pedestrians','percent','percentage_points','events_per_100_pedestrians','events_per_minute','pedestrians_per_minute'],
        'review_status':'PET_events_user_confirmed_values_not_remeasured; updated_integrated_report_pending_review',
        'new_calculation':'confirmed PET Poisson exact CI, rate ratios conditional exact CI, jaywalking Wilson/Newcombe, time-standardized pedestrian/PET rates',
        'vehicle_action':'preserve afternoon-only table; AM and combined vehicle volume NOT_OBSERVABLE',
        'gpu_used':False,'artifact':str(REPORT.relative_to(ROOT)),'artifact_sha256':digest(REPORT),
        'revision_history':old_meta.get('revision_history',[])+[{'at_utc':stamp,
            'previous_artifact_sha256':digest(original/REPORT.relative_to(ROOT)),
            'artifact_sha256':digest(REPORT),'previous_metadata_sha256':digest(original/Path(str(REPORT)+'.meta.json').relative_to(ROOT)),
            'previous_snapshot':str((original/REPORT.relative_to(ROOT)).relative_to(ROOT)),
            'change':'AM true_event, pooled 2/85 and 12/85 primary; stratified results and observation limitations'}]}
    Path(str(REPORT)+'.meta.json').write_text(json.dumps(metadata,ensure_ascii=False,indent=2)+'\n')
    for path,old in [(REPORT,old_report),(AM_REVIEW,(original/AM_REVIEW.relative_to(ROOT)).read_text(encoding='utf-8-sig'))]:
        name='report.diff' if path==REPORT else 'review_table.diff'
        with (OUT/name).open('x') as f:f.writelines(difflib.unified_diff(old.splitlines(True),path.read_text(encoding='utf-8-sig').splitlines(True),fromfile='before/'+str(path.relative_to(ROOT)),tofile=str(path.relative_to(ROOT))))
    for name,expected in protected.items():assert digest(ROOT/name)==expected,name
    write_json(OUT/'verification.json',{'review_columns_changed':['judgment','notes'],'other_review_fields_unchanged':True,
        'vehicle_table_unchanged':True,'protected_analysis_files_verified':len(protected),'all_sha256_equal':True,
        'preliminary_values_match':True,'report_sha256':digest(REPORT),'review_table_sha256':digest(AM_REVIEW),
        'pooled':a,'comparison':c,'gpu_used':False})
    for path in sorted(OUT.rglob('*')):
        if not path.is_file() or path.is_relative_to(original) or path.name.endswith('.meta.json'):continue
        write_json(Path(str(path)+'.meta.json'),{**metadata,'artifact':str(path.relative_to(ROOT)),'artifact_sha256':digest(path)})
    print(json.dumps({'pooled':a,'comparison':c,'preliminary':preliminary,'report':str(REPORT.relative_to(ROOT))},ensure_ascii=False,indent=2))


if __name__=='__main__':main()
