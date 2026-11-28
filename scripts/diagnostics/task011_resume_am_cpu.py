"""빈 기준선 수정의 전/오후 회귀 후 완료 오전 궤적에서 CPU 분석을 재개한다."""
from __future__ import annotations

import csv
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'scripts/diagnostics'))
from task011_after_tracking import digest

OUT=ROOT/'outputs/task011/am_cpu_resume_20261128_01'
PYTHON=str(ROOT/'.venv/bin/python')
BEFORE=ROOT/'outputs/task011/runs/before/v3_r5/r5_on_final'
AFTER=ROOT/'outputs/task011/resume_tmux_20261126_01/pet_candidates'


def write(path,data):
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open('x') as f:json.dump(data,f,ensure_ascii=False,indent=2)


def rows(path):
    with path.open(encoding='utf-8-sig',newline='') as f:return list(csv.DictReader(f))


def run(stage,script,args):
    command=[PYTHON,'-u',f'scripts/diagnostics/{script}',*map(str,args)]
    write(OUT/f'{stage}_command.json',{'command':command,'at_utc':datetime.now(timezone.utc).isoformat()})
    env=os.environ.copy();env['PYTHONPATH']=str(ROOT/'src');env['CUDA_VISIBLE_DEVICES']=''
    print(f'START {stage}',flush=True)
    with (OUT/f'{stage}.log').open('x') as f:subprocess.run(command,cwd=ROOT,env=env,stdout=f,stderr=subprocess.STDOUT,check=True)
    print(f'COMPLETE {stage}',flush=True)


def compare(period,baseline,new,pet_folder,expected):
    checked=[]
    # All filter decisions and retained/removed observations must match byte for byte.
    files=['track_filter_summary.csv','removed_by_clip_class_rule.csv','gate_crossings.csv','traffic_volume.csv']
    files += [str(p.relative_to(baseline/'filtered')) for p in (baseline/'filtered').glob('*/tracks.csv')]
    files += [str(p.relative_to(baseline/'filtered')) for p in (baseline/'filtered').glob('*/removed_tracks.csv')]
    for name in files:
        a,b=baseline/'filtered'/name,new/'filtered'/name
        assert digest(a)==digest(b),f'{period} filter regression mismatch: {name}'
        checked.append({'file':name,'sha256':digest(b)})
    old_pet=baseline/pet_folder;new_pet=new/'pet_v2'
    for name in ['pet_interactions_v2.csv','bicycle_motorcycle_duplicates_excluded.csv']:
        assert rows(old_pet/name)==rows(new_pet/name),f'{period} PET regression mismatch: {name}'
        checked.append({'file':name,'sha256':digest(new_pet/name)})
    excluded={r['event_id'] for r in rows(new_pet/'bicycle_motorcycle_duplicates_excluded.csv')}
    events=[r for r in rows(new_pet/'pet_interactions_v2.csv') if int(r['radius_px'])==64 and r['event_id'] not in excluded]
    retained=sum(not r['removal_reason'] for r in rows(new/'filtered/track_filter_summary.csv'))
    old_retained=sum(not r['removal_reason'] for r in rows(baseline/'filtered/track_filter_summary.csv'))
    counts=(len(events),sum(float(r['pet_seconds'])<1.5 for r in events))
    assert counts==expected and retained==old_retained,(period,counts,retained,old_retained)
    result={'period':period,'retained_tracks':retained,'baseline_retained_tracks':old_retained,
            'interactions_r64':counts[0],'pet_lt_1_5s_r64':counts[1],'expected':list(expected),
            'all_filter_observations_and_decisions_identical':True,'all_radii_pet_events_identical':True,
            'checked_files':checked,'passed':True}
    write(new/'regression_result.json',result)
    print(json.dumps(result,ensure_ascii=False),flush=True)
    return result


def main():
    OUT.mkdir(parents=True,exist_ok=False)
    protected={}
    for base in [BEFORE,AFTER,ROOT/'outputs/task011/am_20261127_01']:
        for path in base.rglob('*'):
            if path.is_file():protected[str(path.relative_to(ROOT))]=digest(path)
    for name in ['configs/before_after_v1.yaml','configs/pet_scope_v1.yaml','configs/before_after_am_v2.yaml',
                 'configs/pet_scope_after_am_v2.yaml','manifests/clips_after.yaml','manifests/clips_after_am.yaml',
                 'manifests/clips_after_am_v2.yaml']:
        protected[name]=digest(ROOT/name)
    write(OUT/'protected_inputs_before.json',protected)
    results=[]
    for period,base,expected in [('before',BEFORE,(38,11)),('after',AFTER,(26,9))]:
        folder=OUT/period;folder.mkdir()
        filter_args=['--period',period,'--config','configs/before_after_v1.yaml','--output',folder/'filtered']
        pet_args=['--period',period,'--config','configs/before_after_v1.yaml','--roi-config','configs/pet_scope_v1.yaml',
                  '--tracks-root',folder/'filtered','--output',folder/'pet_v2']
        if period=='before':
            filter_args += ['--run-root','outputs/task009/final_pipeline/before8_tracks_20261112']
        else:
            context=AFTER/'filter_inputs'
            filter_args += ['--run-root','outputs/task011/runs/after/raw_tracks',
                '--attempt-map',context/'validated_attempt_map.json','--mask-root',context/'masks',
                '--background-root',context/'backgrounds','--gate-json',context/'no_volume_gates.json',
                '--ped-gate-json',context/'no_volume_gates.json']
            pet_args += ['--mask-root',context/'masks','--background-root',context/'backgrounds',
                         '--roi-json','data/calibration/jaywalk_roi_after.json']
        run(period+'_filter','task009_filter_and_volume.py',filter_args)
        run(period+'_pet','task009_pet_dei_v2.py',pet_args)
        run(period+'_supplement','task009_pet_dei_v2_supplement.py',
            ['--period',period,'--config','configs/before_after_v1.yaml','--roi-config','configs/pet_scope_v1.yaml',
             '--output-root',folder/'pet_v2'])
        results.append(compare(period,base,folder,'pet_dei' if period=='before' else 'pet_v2',expected))
    write(OUT/'REGRESSIONS_PASSED.json',{'results':results})
    run('am_cpu','task011_run_after_pet_candidates.py',[
        '--config','configs/before_after_am_v2.yaml','--scope','configs/pet_scope_after_am_v2.yaml',
        '--roi-json','data/calibration/jaywalk_roi_after_am_v1.json',
        '--mask-root','outputs/task011/am_20261127_01/roi_review',
        '--source-audit','outputs/task011/am_20261127_01/pipeline/tracking/input_audit.json',
        '--wait-tracking-pid',os.getpid(),'--output',OUT/'am','--build-review'])
    assert (OUT/'am/COMPLETE.json').is_file()
    for name,expected in protected.items():assert digest(ROOT/name)==expected,f'Protected input changed: {name}'
    write(OUT/'PROTECTED_INPUTS_UNCHANGED.json',{'files_verified':len(protected),'all_sha256_equal':True})
    write(OUT/'COMPLETE.json',{'completed_at_utc':datetime.now(timezone.utc).isoformat(),
                             'gpu_tracking_rerun':False,'regressions_passed':True})


if __name__=='__main__':
    try:main()
    except Exception as error:
        if OUT.exists():write(OUT/'STOPPED.json',{'reason':str(error),'at_utc':datetime.now(timezone.utc).isoformat()})
        raise
