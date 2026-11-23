"""Probe after videos/SRTs, compare site telemetry, and extract midpoint frames."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import subprocess
from pathlib import Path

import cv2
import yaml

ROOT=Path(__file__).resolve().parents[2]

def sha(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for b in iter(lambda:f.read(1<<20),b''):h.update(b)
    return h.hexdigest()

def probe(video):
    raw=subprocess.check_output(['ffprobe','-v','error','-show_streams','-show_format','-of','json',str(video)],text=True)
    data=json.loads(raw); stream=next(s for s in data['streams'] if s.get('codec_type')=='video')
    fps=stream.get('avg_frame_rate','0/1'); n,d=map(int,fps.split('/')); fps_value=n/d if d else 0
    return {'codec':stream.get('codec_name'),'profile':stream.get('profile'),'pix_fmt':stream.get('pix_fmt'),
        'width':stream.get('width'),'height':stream.get('height'),'fps':fps_value,
        'duration_s':float(data['format'].get('duration',stream.get('duration',0)) or 0),
        'nb_frames':stream.get('nb_frames',''),'size_bytes':int(data['format'].get('size',video.stat().st_size)),
        'bit_rate':data['format'].get('bit_rate','')}

def srt_stats(path):
    text=path.read_text(encoding='utf-8-sig',errors='replace')
    fields={name:[float(x) for x in re.findall(rf'\[{name}:\s*([-+\d.]+)\]',text)] for name in ('latitude','longitude','altitude')}
    return {k:{'min':min(v) if v else None,'median':sorted(v)[len(v)//2] if v else None,'max':max(v) if v else None}
            for k,v in fields.items()}

def main():
    ap=argparse.ArgumentParser();ap.add_argument('--manifest',default='manifests/clips_after.yaml');ap.add_argument('--source',default='data/raw/after');ap.add_argument('--output',default='outputs/task011/roi_preparation');args=ap.parse_args()
    manifest_path=ROOT/args.manifest;manifest=yaml.safe_load(manifest_path.read_text(encoding='utf-8'))
    cfg=yaml.safe_load((ROOT/'configs/before_after_v1.yaml').read_text(encoding='utf-8'))
    ref=cfg['after_reference'];REFERENCE=(ref['latitude'],ref['longitude'],ref['altitude_min_m'],ref['altitude_max_m'])
    clips=manifest.get('clips') or []
    if not clips:
        print(json.dumps({'status':'template_only','message':'Add after clip entries before auditing','reference':{'lat':REFERENCE[0],'lon':REFERENCE[1],'altitude_m':[REFERENCE[2],REFERENCE[3]]}}));return
    source=ROOT/args.source; out=ROOT/args.output; out.mkdir(parents=True,exist_ok=True)
    base=REFERENCE
    rows=[];video_manifest_rows=[];telemetry_manifest_rows=[]
    for clip in clips:
        cid=clip['clip_id']; video=source/clip.get('filename',f'{cid}.MP4'); srt=source/clip.get('srt_filename',f'{cid}.SRT')
        item={'clip_id':cid,'video':str(video.relative_to(ROOT)),'video_sha256':sha(video),'srt':str(srt.relative_to(ROOT)) if srt.exists() else None}
        item.update(probe(video)); item['srt_stats']=srt_stats(srt) if srt.exists() else None
        video_manifest_rows.append({'video_id':cid,'filename':video.name,'size_bytes':video.stat().st_size,'sha256':item['video_sha256']})
        if srt.exists():telemetry_manifest_rows.append({'video_id':cid,'filename':srt.name,'size_bytes':srt.stat().st_size,'sha256':sha(srt)})
        if srt.exists():
            lat=item['srt_stats']['latitude']['median'];lon=item['srt_stats']['longitude']['median'];alt=item['srt_stats']['altitude']
            item['delta_latitude_degrees']=lat-base[0] if lat is not None else None
            item['delta_longitude_degrees']=lon-base[1] if lon is not None else None
            item['altitude_range_delta_m']=[alt['min']-base[3],alt['max']-base[2]] if alt['min'] is not None else None
            item['altitude_warning_over_1m']=bool(alt['median'] is not None and (alt['median']<base[2]-1 or alt['median']>base[3]+1))
        capture=cv2.VideoCapture(str(video)); frame_no=int((item['duration_s']/2)*item['fps']);capture.set(cv2.CAP_PROP_POS_FRAMES,frame_no);ok,frame=capture.read();capture.release()
        if not ok:raise RuntimeError(f'Cannot read midpoint frame for {cid}')
        target=out/f'{cid}_mid_source.png';cv2.imwrite(str(target),frame);item['mid_frame_path']=str(target.relative_to(ROOT));item['mid_frame_sha256']=sha(target)
        rows.append(item)
    (out/'after_input_audit.json').write_text(json.dumps({'before_reference':{'latitude':base[0],'longitude':base[1],'altitude_min_m':base[2],'altitude_max_m':base[3]},'clips':rows},ensure_ascii=False,indent=2)+'\n')
    for filename,records in (('raw_videos_after.csv',video_manifest_rows),('raw_telemetry_after.csv',telemetry_manifest_rows)):
        target=ROOT/'manifests'/filename
        with target.open('w',encoding='utf-8',newline='') as f:
            writer=csv.DictWriter(f,fieldnames=['video_id','filename','size_bytes','sha256']);writer.writeheader();writer.writerows(records)
    print(json.dumps({'clips':len(rows),'audit':str((out/'after_input_audit.json').relative_to(ROOT))},ensure_ascii=False))
if __name__=='__main__':main()
