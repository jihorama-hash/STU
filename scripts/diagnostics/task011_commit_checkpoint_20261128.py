"""a46e561 이후 상태를 분류하고 스테이징 없이 후보 diff와 원본 제외를 검사한다."""
from __future__ import annotations

from datetime import datetime,timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'scripts/diagnostics'))
from task011_after_tracking import digest

OUT=ROOT/'outputs/task011/commit_checkpoint_20261128_01'
BASE='a46e56160c3fce4c90c22018ce46ef32593b361b'
CANONICAL=['manifests/clips_after_am.yaml','manifests/raw_videos_after_am.csv','manifests/raw_telemetry_after_am.csv']
EXCLUDED=[r['path'] for r in json.loads((ROOT/'outputs/task011/pet_documentation_checkpoint_20261127_01/classification.json').read_text())['exclude_candidates']]


def git(*args,**kwargs):
    return subprocess.run(['git',*args],cwd=ROOT,capture_output=True,check=False,**kwargs)


def save(name,data):
    with (OUT/name).open('x') as f:json.dump(data,f,ensure_ascii=False,indent=2);f.write('\n')


def main():
    OUT.mkdir(parents=True,exist_ok=False)
    head=git('rev-parse','HEAD',text=True).stdout.strip();assert head==BASE
    initial_index=git('diff','--cached','--raw').stdout;assert not initial_index
    status=git('status','--porcelain=v1','-z','--untracked-files=all').stdout.decode()
    entries=[]
    for item in status.split('\0'):
        if not item:continue
        entries.append({'status':item[:2],'path':item[3:]})
    needs={p for name in CANONICAL for p in [name,name+'.meta.json']}
    categories={'commit_candidates':[],'needs_judgment':[],'exclude_candidates':[]}
    for entry in entries:
        path=ROOT/entry['path'];entry.update(bytes=path.stat().st_size,sha256=digest(path))
        if entry['path'] in EXCLUDED:
            key='exclude_candidates';entry['reason']='기존 제외 6개 유지; 스테이징 대상 아님'
        elif entry['path'] in needs:
            key='needs_judgment';entry['reason']='오전 정본 manifest/메타데이터; 영상 아닌 재현용 명세이므로 포함 권고하되 사용자 판단 보류'
        else:
            key='commit_candidates';entry['reason']='TASK-011 보고서·오전 실행 재현 코드/설정/보정/검증/기록'
        categories[key].append(entry)
    assert {x['path'] for x in categories['exclude_candidates']}==set(EXCLUDED)
    # Snapshot complete candidate trees: no temporary Git index and no staging.
    trees=OUT/'trees';before=trees/'before';after=trees/'after';before.mkdir(parents=True);after.mkdir()
    for entry in categories['commit_candidates']:
        name=entry['path'];dest=after/name;dest.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(ROOT/name,dest)
        source=git('show',BASE+':'+name)
        if source.returncode==0:
            old=before/name;old.parent.mkdir(parents=True,exist_ok=True);old.write_bytes(source.stdout)
    diffs={}
    for key,options in [('stat',['--stat=120']),('check',['--check']),('patch',['--binary'])]:
        result=subprocess.run(['git','diff','--no-index',*options,'--','before','after'],cwd=trees,capture_output=True)
        assert result.returncode in [0,1,2],(key,result.stderr.decode())
        (OUT/f'candidate_diff_{key}.txt').write_bytes(result.stdout+result.stderr)
        diffs[key]={'returncode':result.returncode,'output_bytes':len(result.stdout)+len(result.stderr)}
    assert not (OUT/'candidate_diff_check.txt').read_text(),'Whitespace error in candidate tree diff'
    raw_tracked=git('ls-files','-z','--','data/raw').stdout.decode().split('\0');raw_tracked=[x for x in raw_tracked if x]
    all_tracked=[x for x in git('ls-files','-z').stdout.decode().split('\0') if x]
    extensions={'.mp4','.avi','.mov','.mkv','.pt','.onnx'}
    prohibited_tracked=[p for p in all_tracked if Path(p).suffix.lower() in extensions]
    ignored=git('check-ignore','-v','--','data/raw/after/am/DJI_0596.MP4','data/raw/after/am/DJI_0596.SRT',text=True)
    assert not raw_tracked and not prohibited_tracked
    manifests=[]
    for name in CANONICAL:
        p=ROOT/name
        assert p.stat().st_size<100000
        manifests.append({'path':name,'bytes':p.stat().st_size,'sha256':digest(p),
            'kind':'YAML clip metadata' if p.suffix=='.yaml' else 'CSV filename,size,SHA-256 only',
            'tracked':bool(git('ls-files','--',name,text=True).stdout.strip()),'contains_video_bytes':False})
    secret=re.compile(rb'(?<![A-Za-z0-9])(?:sk-(?:proj-)?[A-Za-z0-9_-]{24,}|gh[pousr]_[A-Za-z0-9]{30,}|-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----)')
    secret_files=[];large=[]
    for entry in categories['commit_candidates']:
        p=ROOT/entry['path']
        if p.stat().st_size>5*1024**2:large.append(entry['path'])
        if secret.search(p.read_bytes()):secret_files.append(entry['path'])
        assert p.suffix.lower() not in extensions and not entry['path'].startswith('data/raw/')
    assert not secret_files and not large
    # Verify paired metadata artifacts before recommending them as a commit unit.
    metadata_checked=[]
    for entry in categories['commit_candidates']+categories['needs_judgment']:
        p=ROOT/entry['path']
        if p.name.endswith('.meta.json'):
            md=json.loads(p.read_text());artifact=Path(str(p)[:-10])
            assert digest(artifact)==md['artifact_sha256'],str(p)
            metadata_checked.append(str(p.relative_to(ROOT)))
    assert git('diff','--cached','--raw').stdout==initial_index
    assert git('rev-parse','HEAD',text=True).stdout.strip()==head
    for entry in entries:assert digest(ROOT/entry['path'])==entry['sha256']
    save('classification.json',categories)
    (OUT/'git_status.txt').write_text(git('status','--short','--untracked-files=all',text=True).stdout)
    (OUT/'raw_ignore_check.txt').write_text(ignored.stdout+ignored.stderr)
    result={'base_commit':BASE,'head':head,'commits_after_base':git('rev-list','--count',BASE+'..HEAD',text=True).stdout.strip(),
        'counts':{k:len(v) for k,v in categories.items()},'candidate_diff':diffs,'diff_check_no_errors':True,
        'original_raw_tracked':raw_tracked,'tracked_videos_or_model_weights':prohibited_tracked,
        'am_manifests':manifests,'raw_ignored':ignored.returncode==0,'metadata_artifacts_verified':metadata_checked,
        'candidate_files_over_5MiB':large,'obvious_secret_pattern_matches':secret_files,
        'secret_scan_scope':'literal credential signatures only; not a guarantee against all secrets',
        'staged_changes_before':False,'staged_changes_after':False,'index_unchanged':True,'head_unchanged':True,
        'staging_commit_push_performed':False}
    save('verification.json',result)
    lines=['# TASK-011 커밋 전 체크포인트 (2026-11-28)','',
        '- 기준·HEAD: `a46e56160c3fce4c90c22018ce46ef32593b361b`, 이후 커밋0개. 아래는 작업트리 전체 변경이다.',
        '- 상태 ` M`=추적 파일 수정, `??`=미추적 신규. 분류는 제안이며 스테이징하지 않았다.',
        '- 원본 data/raw와 영상·가중치는 추적0개, raw MP4/SRT ignore 확인. 오전 manifest는 메타데이터만이며 원본 영상이 아니다.',
        '- 후보 diff는 전체 후보의 기준/현재 사본을 `git diff --no-index`로 비교했다. 신규 파일 포함, 사용자 인덱스 미사용.',
        '- 후보 diff --check 출력 없음. 5MiB 초과 후보·명시적 키 패턴 없음. 보안 검사는 패턴 범위에 한정한다.','']
    for key,label in [('commit_candidates','커밋 후보'),('needs_judgment','판단 필요'),('exclude_candidates','제외 후보 — 기존 6개 유지')]:
        lines += [f'## {label} ({len(categories[key])}개)','', '| Git 상태 | 경로 | 바이트 | 분류 근거 |','|---|---|---:|---|']
        for entry in categories[key]:lines.append(f"| `{entry['status']}` | `{entry['path']}` | {entry['bytes']} | {entry['reason']} |")
        lines.append('')
    lines+=['## 후보 diff --stat','', '```text',(OUT/'candidate_diff_stat.txt').read_text().rstrip(),'```','',
            '## 판단 필요: 오전 manifest','',
            '- 정본 3개(+각 .meta.json)는 재현에 필요해 포함을 권고하지만 이전 manifest 분류 관례를 따라 판단 필요로 남겼다.',
            '- 활성 실행 스냅샷 clips_after_am_v2.yaml(+meta)은 동결 설정의 직접 입력이므로 커밋 후보에 포함했다.',
            '- 미포함/포함 여부와 관계없이 data/raw 원본은 Git 대상이 아니다.','']
    (OUT/'README.md').write_text('\n'.join(lines))
    stamp=datetime.now(timezone.utc).isoformat()
    for p in OUT.iterdir():
        if p.is_file() and not p.name.endswith('.meta.json'):
            save(p.name+'.meta.json',{'created_at_utc':stamp,'artifact_sha256':digest(p),'code_commit':head,
                'script_sha256':digest(Path(__file__)),'coordinate_system':'not_applicable','units':['file','bytes','diff_lines'],
                'review_status':'commit_candidates_pending_user_review','staging_commit_push_performed':False})
    print(json.dumps({k:result[k] for k in ['counts','diff_check_no_errors','original_raw_tracked','raw_ignored','index_unchanged']},ensure_ascii=False))
    print((OUT/'candidate_diff_stat.txt').read_text())


if __name__=='__main__':main()
