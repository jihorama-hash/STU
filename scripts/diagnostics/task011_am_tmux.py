"""오전 전용 tmux: 동결 추적 → 해시 게이트 → PET → 영상 검토 자료."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import shlex
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/'scripts/diagnostics'))
from task011_after_tracking import digest

CFG='configs/before_after_am_v2.yaml'
SCOPE='configs/pet_scope_after_am_v2.yaml'
ROI='data/calibration/jaywalk_roi_after_am_v1.json'
RUN=ROOT/'outputs/task011/am_20261127_01/pipeline'
SESSION='task011_am'
GATE=ROOT/'outputs/task011/am_20261127_01/readiness_gate_v2.json'


def record(name, data):
    with (RUN/name).open('x') as f:
        json.dump({'at_utc':datetime.now(timezone.utc).isoformat(),**data},f,ensure_ascii=False,indent=2)


def supervise():
    launch=json.loads((RUN/'launch.json').read_text())
    for name,expected in launch['inputs_sha256'].items():
        assert digest(ROOT/name)==expected, name
    python=str(ROOT/'.venv/bin/python')
    commands=[('tracking', [python,'-u','scripts/diagnostics/task011_after_tracking.py',
               '--config',CFG,'--output',str((RUN/'tracking').relative_to(ROOT)),'--track']),
              ('pet', [python,'-u','scripts/diagnostics/task011_run_after_pet_candidates.py',
               '--config',CFG,'--scope',SCOPE,'--roi-json',ROI,
               '--mask-root','outputs/task011/am_20261127_01/roi_review',
               '--output',str((RUN/'pet_candidates').relative_to(ROOT)),
               '--source-audit',str((RUN/'tracking/input_audit.json').relative_to(ROOT)),
               '--wait-tracking-pid',str(__import__('os').getpid()),'--build-review'])]
    for stage, command in commands:
        record(stage.upper()+'_STARTED.json',{'command':command})
        with (RUN/f'{stage}.log').open('x') as stream:
            result=subprocess.run(command,cwd=ROOT,stdout=stream,stderr=subprocess.STDOUT)
        if result.returncode:
            record('STOPPED.json',{'stage':stage,'returncode':result.returncode})
            return result.returncode
        record(stage.upper()+'_FINISHED.json',{'returncode':0})
    record('COMPLETE.json',{'status':'automatic_candidates_and_review_materials_only'})
    return 0


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--supervise',action='store_true');args=parser.parse_args()
    gate=json.loads(GATE.read_text())
    assert gate['passed'], gate['reason']
    assert digest(ROOT/gate['clip_manifest']) == gate['clip_manifest_sha256'], 'Approved clip manifest changed'
    if args.supervise:return supervise()
    assert subprocess.run(['tmux','has-session','-t','='+SESSION],capture_output=True).returncode != 0, 'Session already exists'
    RUN.mkdir(parents=True,exist_ok=False)
    files=[CFG,SCOPE,ROI,'configs/before_after_v1.yaml','configs/pet_scope_v1.yaml','manifests/clips_after.yaml',str(GATE.relative_to(ROOT))]
    record('launch.json',{'session':SESSION,'inputs_sha256':{p:digest(ROOT/p) for p in files},
           'script_sha256':digest(Path(__file__)),'numerical_settings':'frozen_base_unchanged',
           'vehicle_volume':'NOT_OBSERVABLE: manual_count_not_available'})
    command=shlex.join([str(ROOT/'.venv/bin/python'),'-u',str(Path(__file__).resolve()),'--supervise'])
    shell='exec '+command+' >> '+shlex.quote(str(RUN/'pipeline.log'))+' 2>&1'
    subprocess.run(['tmux','new-session','-d','-s',SESSION,'-c',str(ROOT),shell],check=True)
    subprocess.run(['tmux','set-option','-t',SESSION,'remain-on-exit','on'],check=True)
    print(json.dumps({'session':SESSION,'log':str(RUN/'tracking.log')},ensure_ascii=False))
    return 0


if __name__=='__main__':raise SystemExit(main())
