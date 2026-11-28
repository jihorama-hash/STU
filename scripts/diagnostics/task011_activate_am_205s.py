"""사용자 승인 DJI_0599 0–205초를 새 입력·설정 버전에 기록한다."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess

import yaml

ROOT=Path(__file__).resolve().parents[2]
from task011_after_tracking import digest


def main():
    inputs={}
    def read_yaml(name):
        inputs[name]=digest(ROOT/name)
        return yaml.safe_load((ROOT/name).read_text())
    def write_yaml(name,data):
        with (ROOT/name).open('x') as f:yaml.safe_dump(data,f,allow_unicode=True,sort_keys=False)
    manifest=read_yaml('manifests/clips_after_am.yaml')
    clips=manifest['clips']
    clip=next(c for c in clips if c['clip_id']=='DJI_0599')
    clip.update(usable_duration_s=205.0,excluded_tail_s=clip['duration_s']-205.0,
                review_status='user_approved_0_to_205_seconds_20261127',
                usable_interval_reason='camera turns then lands after approved endpoint; original unmodified')
    clip['usable_started_at']=clip['started_at']
    clip['usable_ended_at']=(datetime.fromisoformat(clip['started_at'])+timedelta(seconds=205)).isoformat()
    following=clips[clips.index(clip)+1]
    clip['unobserved_gap_after_usable_end_s']=(datetime.fromisoformat(following['started_at'])-
                                             datetime.fromisoformat(clip['usable_ended_at'])).total_seconds()
    total=sum(c['usable_duration_s'] for c in clips)
    manifest['observation'].update(total_duration_s=total,total_raw_duration_s=sum(c['duration_s'] for c in clips),
                                  excluded_tail_s=clip['excluded_tail_s'])
    manifest['revision']={'version':2,'source':'manifests/clips_after_am.yaml',
                          'user_approved':'DJI_0599 0–205 seconds; other five original full intervals'}
    write_yaml('manifests/clips_after_am_v2.yaml',manifest)
    cfg=read_yaml('configs/before_after_am_v1.yaml')
    cfg['version']=3
    cfg['changelog'].append({'changes':'AM input revision: user approved DJI_0599 0–205s; numerical settings unchanged'})
    cfg['periods']['after']['clip_manifest']='manifests/clips_after_am_v2.yaml'
    write_yaml('configs/before_after_am_v2.yaml',cfg)
    scope=read_yaml('configs/pet_scope_after_am_v1.yaml')
    scope.update(version=2,base_config='configs/before_after_am_v2.yaml',
                 base_config_sha256=digest(ROOT/'configs/before_after_am_v2.yaml'))
    write_yaml('configs/pet_scope_after_am_v2.yaml',scope)
    gate_name='outputs/task011/am_20261127_01/readiness_gate_v2.json'
    gate={'passed':True,'status':'user_approved_usable_intervals',
          'reason':'User explicitly approved DJI_0599 0–205 seconds; other five full clips per original request',
          'created_at_utc':datetime.now(timezone.utc).isoformat(),
          'total_analysis_duration_s':total,'clip_manifest':'manifests/clips_after_am_v2.yaml',
          'clip_manifest_sha256':digest(ROOT/'manifests/clips_after_am_v2.yaml'),
          'input_anomaly_retained_in_raw_manifest':True,'vehicle_volume_status':'NOT_OBSERVABLE'}
    with (ROOT/gate_name).open('x') as f:json.dump(gate,f,ensure_ascii=False,indent=2)
    for name in ['manifests/clips_after_am_v2.yaml','configs/before_after_am_v2.yaml',
                 'configs/pet_scope_after_am_v2.yaml',gate_name]:
        with Path(str(ROOT/name)+'.meta.json').open('x') as f:
            json.dump({'created_at_utc':gate['created_at_utc'],'artifact_sha256':digest(ROOT/name),
                       'inputs_sha256':inputs,'script_sha256':digest(Path(__file__)),
                       'code_commit':subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip(),
                       'coordinate_system':'source_px','units':['seconds','pixels'],
                       'review_status':'user_approved_interval_automatic_geometry_unreviewed'},f,ensure_ascii=False,indent=2)
    print(json.dumps({'total_analysis_duration_s':total,'DJI_0599':clip},ensure_ascii=False))


if __name__=='__main__':main()
