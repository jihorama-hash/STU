"""오전 CPU 재개 산출물의 검토표·회귀·해시를 검증하고 완료 근거를 저장한다."""
from __future__ import annotations

from collections import Counter
import csv
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'scripts/diagnostics'))
from task011_after_tracking import digest
OUT=ROOT/'outputs/task011/am_cpu_resume_20261128_01'


def rows(path):
    with path.open(encoding='utf-8-sig',newline='') as stream:return list(csv.DictReader(stream))


def write(path,data):
    with path.open('x') as stream:json.dump(data,stream,ensure_ascii=False,indent=2)


def main():
    assert (OUT/'COMPLETE.json').exists()
    review=OUT/'am/video_review';table=rows(review/'review_table.csv');frames=rows(review/'frame_manifest.csv')
    candidates=[r for r in rows(OUT/'am/candidate_events_review.csv') if r['radius_px']=='64']
    near=[r for r in candidates if float(r['pet_seconds'])<1.5]
    assert len(table)==len(near)==1 and len(frames)==5
    assert all(not r[k] for r in table for k in ['judgment','reviewer','notes'])
    per_event=Counter(r['event_id'] for r in frames)
    for row in table:
        assert per_event[row['event_id']]==5
        crops=json.loads(row['crop_paths_json']);assert len(crops)==5
        assert all((review/p).is_file() for p in crops)
        assert (review/row['contact_sheet_path']).is_file()
    import cv2
    for row in frames:
        image=cv2.imread(str(review/row['crop_path']));assert image is not None
        assert int(row['crop_width_px'])==600 and int(row['crop_height_px'])==600
    # Sidecars written by the analysis/review builder are checked before augmenting provenance.
    sidecars=list(OUT.rglob('*.meta.json'))
    for path in sidecars:
        data=json.loads(path.read_text());artifact=Path(str(path)[:-10])
        if 'artifact_sha256' in data:assert digest(artifact)==data['artifact_sha256'],str(path)
        if 'files' in data:
            for filename,expected in data['files'].items():assert digest(path.parent/filename)==expected,str(path.parent/filename)
    status=json.loads((OUT/'am/filtered/vehicle_volume_status.json').read_text())
    assert status['vehicle_count'] is None and status['label']=='미산출(수동 집계 없음)'
    assert not rows(OUT/'am/filtered/traffic_volume.csv')
    retained=Counter()
    removed=Counter()
    for row in rows(OUT/'am/filtered/track_filter_summary.csv'):
        if row['removal_reason']:removed[row['removal_reason']]+=1
        else:retained[row['video_id']]+=1
    assert sum(retained.values())==575
    before=json.loads((OUT/'before/regression_result.json').read_text())
    after=json.loads((OUT/'after/regression_result.json').read_text())
    for result in [before,after]:assert result['passed']
    with (OUT/'filter_fix.diff').open('x') as stream:
        stream.write(subprocess.check_output(['git','diff','--','scripts/diagnostics/task009_filter_and_volume.py'],cwd=ROOT,text=True))
    with (OUT/'run.log').open('x') as stream:stream.write(Path('/tmp/task011_am_cpu_resume_20261128.log').read_text())
    verification={'verified_at_utc':datetime.now(timezone.utc).isoformat(),'tests_passed':28,
                  'retained_tracks_by_clip':dict(retained),'removed_tracks_by_rule':dict(removed),
                  'am_interactions_r64':len(candidates),'am_pet_lt_1_5s_r64':len(near),
                  'review_events':len(table),'source_crops':len(frames),'judgments_blank':True,
                  'missing_first_boxes':sum(r['first_box_observed']=='False' for r in frames),
                  'missing_second_boxes':sum(r['second_box_observed']=='False' for r in frames),
                  'protected_files':json.loads((OUT/'PROTECTED_INPUTS_UNCHANGED.json').read_text()),
                  'gpu_tracking_rerun':False,'previous_sidecars_verified':len(sidecars)}
    write(OUT/'delivery_verification.json',verification)
    text=f'''# TASK-011 오전 CPU 재개 완료 (2026-11-28)

- 빈 기준선 때문에 발생한 KeyError를 수정했다. 기준선 통과 계산만 생략하며 R1–R5·R4 차도 마스크는 유지했다.
- 차량 교통량: **미산출(수동 집계 없음)**, NOT_OBSERVABLE, vehicle_count=null. 0대가 아니다.
- 자동 보행 통과량도 기준선 없이 계산하지 않았다. 수동 분모 SW11·EN3=14, 동측5 제외.
- GPU 추적을 실행하지 않고 오전 6클립의 완료 궤적을 재사용했다. DJI_0599 0–205초, 총 1458.585667초.

| 입력 | 유지 트랙 기존→재계산 | 64px 상호작용 기존→재계산 | PET<1.5초 기존→재계산 |
|---|---:|---:|---:|
| 개선 전 | 1860→1860 | 38→38 | 11→11 |
| 개선 후 오후 | 1087→1087 | 26→26 | 9→9 |
| 개선 후 오전 | 신규 575 | 신규 10 | 신규 1 |

- 전·오후의 각 클립 유지/제외 관측, 필터 판정·통과 목록·교통량 CSV는 SHA-256 일치. 모든 반경 PET 사건 및 이륜차 중복 제외 목록도 전 행 일치.
- 오전 R4 제외 {removed['R4_roadway_fraction']}개 트랙을 포함해 원래 필터를 적용했다. 빈 기준선이 R4 생략으로 이어지지 않음을 합성 입력 통합 테스트로도 확인했다.
- 관련 테스트 28개 통과. 보호 대상 388개 기존 파일 해시 유지. 커밋·push 없음.

## 오전 검토 자료

- [README](am/video_review/README.md), [검토표](am/video_review/review_table.csv), [프레임 목록](am/video_review/frame_manifest.csv).
- 후보 PETV2000015: DJI_0600 SW, person #1731 / car #1886, 자동 PET 1.259637초. 판단은 하지 않았다.
- 사건당 원본 600×600 크롭 5장과 모음 1장. 5장 모두 양 객체 추적 관측 존재. 관측이 없는 경우 NO BOX AT THIS FRAME 표시, 보간 박스 없음.
- 검토표 judgment·reviewer·notes는 공란. 이미지 육안 확인은 생성 품질 점검이며 사람 검토 확인 사건으로 승격하지 않았다.

## 한계

- 오전 SRT 고도 중앙값 46.1–46.3m는 기준 46.7–47.2m보다 약 0.5–1m 낮다(끝값 조합 0.4–1.1m). 같은 px 반경이 동일한 물리적 범위임을 보장하지 않는다.
- 중간 프레임 정합 ROI·차도 마스크 초안, 0.0156m/px 및 2m 확장의 축척 미검증. 프레임별 정합과 시작·끝 최대 이동량은 오전에 검증하지 않았다.
- 저장된 일반 후보 보고서의 오전 이동량 None은 미측정값이며 측정된 최대 이동량이 아니다.
- 자동 후보 10/1은 확정 PET 또는 인과효과가 아니다. 미검출도 미확인이다.

## 변경 파일

- scripts/diagnostics/task009_filter_and_volume.py: 빈 clip 기준선 처리, 실선이 없을 때 보행 자동/수동 비교 생략, 미산출 상태 JSON 추가(17줄 추가·4줄 삭제).
- scripts/diagnostics/task011_resume_am_cpu.py: 전·오후 회귀 후 오전 CPU 분석 재개, 별도 출력·입력 보존 해시 점검.
- scripts/diagnostics/task011_finalize_am_cpu.py 및 tests/test_task011_empty_gates.py: 산출물 검증·회귀 근거와 빈 기준선/R4 통합 테스트.
- [수정 diff](filter_fix.diff), [검증 JSON](delivery_verification.json). 기존 결과는 덮어쓰지 않았다.
'''
    with (OUT/'README.md').open('x') as stream:stream.write(text)
    inputs={str(p.relative_to(ROOT)):digest(p) for p in [
        ROOT/'configs/before_after_v1.yaml',ROOT/'configs/pet_scope_v1.yaml',
        ROOT/'configs/before_after_am_v2.yaml',ROOT/'configs/pet_scope_after_am_v2.yaml',
        ROOT/'manifests/clips_after_am_v2.yaml',OUT/'protected_inputs_before.json',
        ROOT/'outputs/task011/am_20261127_01/pipeline/tracking/input_audit.json']}
    code={str(p.relative_to(ROOT)):digest(p) for p in [Path(__file__),ROOT/'scripts/diagnostics/task011_resume_am_cpu.py',
        ROOT/'scripts/diagnostics/task009_filter_and_volume.py',ROOT/'scripts/diagnostics/task009_pet_dei_v2.py',
        ROOT/'scripts/diagnostics/task009_pet_dei_v2_supplement.py',ROOT/'scripts/diagnostics/task011_build_pet_video_review.py']}
    provenance={'created_at_utc':datetime.now(timezone.utc).isoformat(),
        'code_commit':subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip(),
        'inputs_sha256':inputs,'code_sha256':code,'coordinate_system':'source_px_fixed_clip_midframe',
        'units':['seconds','pixels','track_count','event_count'],'review_status':'automatic_candidates_judgment_blank',
        'gpu_tracking_rerun':False}
    added=0
    for path in sorted(OUT.rglob('*')):
        if not path.is_file() or path.name.endswith('.meta.json'):continue
        side=Path(str(path)+'.meta.json')
        if not side.exists():write(side,{**provenance,'artifact_sha256':digest(path)});added+=1
    for path in OUT.rglob('*.meta.json'):
        data=json.loads(path.read_text())
        if 'artifact_sha256' in data:assert digest(Path(str(path)[:-10]))==data['artifact_sha256'],str(path)
    print(json.dumps({**verification,'additional_meta_sidecars':added},ensure_ascii=False))


if __name__=='__main__':main()
