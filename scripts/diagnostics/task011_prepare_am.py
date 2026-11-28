"""오전 원본 보존 등록 및 DJI_0602 기준 중간 프레임 정합."""
from __future__ import annotations

import argparse
import copy
import csv
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

import cv2
import numpy as np
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/diagnostics'))
from task011_after_tracking import digest
sys.path.insert(0, str(ROOT / "scripts/before_after"))
from inspect_after_inputs import probe, srt_stats

OUT = ROOT / 'outputs/task011/am_20261127_01'
CFG = 'configs/before_after_am_v1.yaml'
SCOPE = 'configs/pet_scope_after_am_v1.yaml'


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write('\n')


def meta(path, inputs, status='automatic_unreviewed'):
    save(Path(str(path) + '.meta.json'), {
        'created_at_utc': datetime.now(timezone.utc).isoformat(),
        'code_commit': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
        'script_sha256': digest(Path(__file__)), 'inputs_sha256': inputs,
        'artifact_sha256': digest(path), 'coordinate_system': 'source_px',
        'units': ['pixels', 'seconds', 'SRT_relative_altitude_m'], 'review_status': status})


def ingest():
    source = Path('/mnt/d/Record/AM')
    files = sorted(p for p in source.iterdir() if p.suffix.lower() in ('.mp4', '.srt'))
    videos = [p for p in files if p.suffix.lower() == '.mp4']
    assert len(videos) == 6 and len(files) == 12
    assert all(p.with_suffix('.SRT').exists() for p in videos)
    total = sum(p.stat().st_size for p in files)
    free = shutil.disk_usage(ROOT).free
    assert free > total + 20 * 1024**3, 'Insufficient disk space'
    OUT.mkdir(parents=True, exist_ok=False)
    dest = ROOT / 'data/raw/after/am'
    dest.mkdir(parents=True, exist_ok=False)
    inputs, rows, manifests = {}, [], {'MP4': [], 'SRT': []}
    for src in files:
        target = dest / src.name
        before = src.stat()
        expected = digest(src)
        with src.open('rb') as fi, target.open('xb') as fo:
            shutil.copyfileobj(fi, fo, 8 * 1024**2)
        assert digest(target) == expected
        after = src.stat()
        assert (before.st_size, before.st_mtime_ns) == (after.st_size, after.st_mtime_ns)
        inputs[str(src)] = expected
        manifests[src.suffix[1:]].append({'video_id': src.stem, 'filename': src.name,
                                         'size_bytes': before.st_size, 'sha256': expected})
        print(f'COPIED SHA256 VERIFIED {src.name}', flush=True)
    clips = []
    for video in videos:
        cid = video.stem
        media = dest / video.name
        srt = dest / f'{cid}.SRT'
        info, stats = probe(media), srt_stats(srt)
        text = srt.read_text(encoding='utf-8-sig')
        stamps = re.findall(r'(2026-\d\d-\d\d \d\d:\d\d:\d\d),(\d{3}),(\d{3})', text)
        start, end = [datetime.fromisoformat(a.replace(' ', 'T') + '.' + b + c + '+09:00')
                      for a,b,c in (stamps[0], stamps[-1])]
        assert start.date().isoformat() == '2026-11-24' and start.hour < 12
        assert (info['width'], info['height']) == (3840,2160)
        assert abs(info['fps'] - 30000/1001) < 1e-8
        alt = stats['altitude']
        warning = alt['min'] < 45.7 or alt['max'] > 48.2
        clip = {'clip_id': cid, 'started_at': start.isoformat(),
                'duration_s': info['duration_s'], 'usable_duration_s': info['duration_s'],
                'fps': info['fps'], 'frame_width': info['width'], 'frame_height': info['height'],
                'srt_path': str(srt.relative_to(ROOT)), 'srt_stats': stats,
                'altitude_warning_over_1m': warning, 'gap_to_next_s': 0.0,
                'review_status': 'full_duration_requested_midframe_sample_only'}
        clips.append(clip)
        rows.append({'clip_id': cid, **info, 'srt_stats': stats, 'srt_first_at': start.isoformat(),
                     'srt_last_at': end.isoformat(), 'altitude_warning_over_1m': warning})
        capture = cv2.VideoCapture(str(media))
        index = int(int(info['nb_frames']) // 2)
        capture.set(cv2.CAP_PROP_POS_FRAMES, index)
        ok, image = capture.read()
        capture.release()
        assert ok
        frame = OUT / 'roi_review' / f'{cid}_mid_source.png'
        frame.parent.mkdir(exist_ok=True)
        assert cv2.imwrite(str(frame), image)
        clip['mid_frame'] = {'path': str(frame.relative_to(ROOT)), 'frame_index': index, 'sha256': digest(frame)}
        meta(frame, inputs)
    for i, clip in enumerate(clips[:-1]):
        # DJI SRT packet end -> next packet start, same definition as afternoon.
        clip['gap_to_next_s'] = (datetime.fromisoformat(clips[i+1]['started_at']) -
                                datetime.fromisoformat(rows[i]['srt_last_at'])).total_seconds()
    duration = sum(c['duration_s'] for c in clips)
    manifest = ROOT / 'manifests/clips_after_am.yaml'
    with manifest.open('x') as f:
        yaml.safe_dump({'site': {'hover_group': 'AFTER_AM', 'scale_verified': False}, 'clips': clips,
                        'observation': {'total_duration_s': duration, 'gaps_excluded': True},
                        'telemetry': {'source_manifest': 'raw_telemetry_after_am.csv'}}, f, allow_unicode=True, sort_keys=False)
    meta(manifest, inputs)
    for ext, name in [('MP4','raw_videos_after_am.csv'), ('SRT','raw_telemetry_after_am.csv')]:
        path = ROOT / 'manifests' / name
        with path.open('x', newline='') as f:
            writer = csv.DictWriter(f, fieldnames=['video_id','filename','size_bytes','sha256'])
            writer.writeheader(); writer.writerows(manifests[ext])
        meta(path, inputs)
    base = yaml.safe_load((ROOT / 'configs/before_after_v1.yaml').read_text())
    cfg = copy.deepcopy(base)
    cfg['derived_from'] = {'path': 'configs/before_after_v1.yaml', 'sha256': digest(ROOT/'configs/before_after_v1.yaml'),
                           'changes': 'AM paths and manual exposure only; numerical pipeline frozen'}
    period = cfg['periods']['after']
    period.update(clip_manifest='manifests/clips_after_am.yaml', video_manifest='manifests/raw_videos_after_am.csv',
                  telemetry_manifest='manifests/raw_telemetry_after_am.csv', video_root='data/raw/after/am',
                  mask_root=str((OUT/'roi_review').relative_to(ROOT)), background_root=str((OUT/'roi_review').relative_to(ROOT)),
                  manual_pedestrian_exposure={'SW':11,'EN':3}, manual_jaywalking_count={'SW':1,'EN':0},
                  vehicle_volume_status='NOT_OBSERVABLE', vehicle_volume_reason='manual_count_not_available')
    cfg['outputs']['after_tracks'] = str((OUT/'raw_tracks').relative_to(ROOT))
    cfg['pet']['roi_json_by_period']['after'] = 'data/calibration/jaywalk_roi_after_am_v1.json'
    with (ROOT/CFG).open('x') as f: yaml.safe_dump(cfg, f, allow_unicode=True, sort_keys=False)
    scope = yaml.safe_load((ROOT/'configs/pet_scope_v1.yaml').read_text())
    scope.update(base_config=CFG, base_config_sha256=digest(ROOT/CFG), decision_date='2026-11-27')
    scope['periods']['after'].update(manual_pedestrian_exposure={'SW':11,'EN':3},total_pedestrian_exposure=14,
        manual_jaywalking_count={'SW':1,'EN':0},excluded_pedestrians={'east_separate_count':5},
        vehicle_volume_status='NOT_OBSERVABLE', vehicle_volume_reason='manual_count_not_available')
    with (ROOT/SCOPE).open('x') as f: yaml.safe_dump(scope,f,allow_unicode=True,sort_keys=False)
    for path in [ROOT/CFG,ROOT/SCOPE]: meta(path, inputs)
    save(OUT/'ingest_audit.json', {'source_read_only':True, 'required_bytes':total, 'free_bytes_before':free,
        'inputs_sha256':inputs,'clips':rows,'total_duration_s':duration,'warnings':[r['clip_id'] for r in rows if r['altitude_warning_over_1m']]})
    meta(OUT/'ingest_audit.json',inputs)
    print(json.dumps({'duration_s':duration,'clips':rows},ensure_ascii=False),flush=True)


def align():
    manifest = yaml.safe_load((ROOT/'manifests/clips_after_am.yaml').read_text())
    reference_path = ROOT/'data/calibration/jaywalk_roi_after.json'
    data = json.loads(reference_path.read_text())
    ref = data['clips']['DJI_0602']
    reference = cv2.imread(str(ROOT/ref['source_frame']['path']))
    mask_path = ROOT/'outputs/task011/checkpoint4_20261125_gate_and_curb_review_v2/DJI_0602_roadway_mask_draft.png'
    mask = cv2.imread(str(mask_path),0)
    scale = 0.5
    detector = cv2.SIFT_create(nfeatures=12000)
    gray = lambda im: cv2.resize(cv2.cvtColor(im,cv2.COLOR_BGR2GRAY),None,fx=scale,fy=scale)
    key_ref, des_ref = detector.detectAndCompute(gray(reference),None)
    roi = copy.deepcopy(data)
    roi.update(clips={},status='AM_registered_candidate_geometry_unreviewed',analysis_ready=True,
               review_status='automatic_candidates_only_not_confirmed_pet',
               manual_pedestrian_exposure={'SW':11,'EN':3},total_pedestrian_exposure=14,
               frame_alignment_status='fixed_clip_midframe_registered_to_DJI_0602_not_framewise')
    inputs = {str(reference_path.relative_to(ROOT)):digest(reference_path),str(mask_path.relative_to(ROOT)):digest(mask_path),
              ref['source_frame']['path']:digest(ROOT/ref['source_frame']['path']),SCOPE:digest(ROOT/SCOPE)}
    panels, audits = [], []
    for clip in manifest['clips']:
        cid=clip['clip_id']; frame=clip['mid_frame']; target=cv2.imread(str(ROOT/frame['path']))
        kt,dt=detector.detectAndCompute(gray(target),None)
        pairs=cv2.BFMatcher().knnMatch(des_ref,dt,k=2)
        good=[m for m,n in pairs if m.distance < 0.7*n.distance]
        src=np.float32([key_ref[m.queryIdx].pt for m in good])/scale
        dst=np.float32([kt[m.trainIdx].pt for m in good])/scale
        h,inliers=cv2.findHomography(src,dst,cv2.RANSAC,4.0)
        assert h is not None and int(inliers.sum())>=50 and inliers.mean()>.3, f'Alignment gate failed: {cid}'
        errors=np.linalg.norm(cv2.perspectiveTransform(src[None],h)[0]-dst,axis=1)[inliers.ravel().astype(bool)]
        assert np.median(errors)<3, cid
        # Reject flips/collapse and ensure both crosswalks remain inside image.
        corners=cv2.perspectiveTransform(np.float32([[[0,0],[3840,0],[3840,2160],[0,2160]]]),h)[0]
        assert cv2.isContourConvex(corners) and cv2.contourArea(corners,oriented=True)>0
        assert .6 < cv2.contourArea(corners)/(3840*2160) < 1.6
        transferred=copy.deepcopy(ref)
        transferred['source_frame']=frame
        transferred['image_name']=Path(frame['path']).name
        transferred['motion_limitation']={'max_sampled_displacement_px':None,'full_frame_maximum_measured':False,
                                          'source':'AM midframe only; start/end motion unmeasured'}
        overlay=target.copy()
        for poly in transferred['polygons'].values():
            for field in ['points','buffered']:
                if field=='points':
                    poly[field]=cv2.perspectiveTransform(np.float32([poly[field]]),h)[0].astype(float).tolist()
                else:
                    poly[field]={k:cv2.perspectiveTransform(np.float32([v]),h)[0].astype(float).tolist() for k,v in poly[field].items()}
            points=np.asarray(poly['points'])
            assert ((points[:,0]>=0)&(points[:,0]<3840)&(points[:,1]>=0)&(points[:,1]<2160)).all()
            poly['review_status']='registered_draft_requires_human_review'
            cv2.polylines(overlay,[np.int32(poly['points'])],True,(0,255,0),5)
            cv2.polylines(overlay,[np.int32(poly['buffered']['2.0'])],True,(0,165,255),4)
            cv2.putText(overlay,poly['crosswalk_id'],tuple(np.int32(points[0])),cv2.FONT_HERSHEY_SIMPLEX,1.5,(0,255,255),3)
        warped=cv2.warpPerspective(mask,h,(3840,2160),flags=cv2.INTER_NEAREST)
        path=OUT/'roi_review'/f'{cid}_roadway_mask.png'
        assert cv2.imwrite(str(path),warped)
        contours,_=cv2.findContours(warped,cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE)
        cv2.drawContours(overlay,contours,-1,(255,100,0),3)
        cv2.putText(overlay,f'{cid}: REGISTERED DRAFT / SCALE UNVERIFIED / FIXED MIDFRAME',(30,60),cv2.FONT_HERSHEY_SIMPLEX,1.1,(0,0,255),3)
        review=OUT/'roi_review'/f'{cid}_roi_review.jpg'; assert cv2.imwrite(str(review),overlay)
        # Blend reference warped into target to expose registration mismatch.
        blend=cv2.addWeighted(target,.5,cv2.warpPerspective(reference,h,(3840,2160)),.5,0)
        blend_path=OUT/'roi_review'/f'{cid}_alignment_blend.jpg'; assert cv2.imwrite(str(blend_path),blend)
        inputs[frame['path']]=frame['sha256']
        audit={'clip_id':cid,'reference_to_am_homography':h.tolist(),'matches':len(good),'inliers':int(inliers.sum()),
               'inlier_fraction':float(inliers.mean()),'median_reprojection_error_px':float(np.median(errors)),
               'p95_reprojection_error_px':float(np.percentile(errors,95)),'status':'numerical_gate_passed_visual_review_pending'}
        transferred['registration']=audit; roi['clips'][cid]=transferred; audits.append(audit)
        for artifact in [path,review,blend_path]:meta(artifact,inputs,'registered_draft_scale_unverified')
        panels.append(cv2.resize(overlay,(960,540)))
        print(json.dumps(audit),flush=True)
    contact=OUT/'roi_review/all6_roi_review.jpg';cv2.imwrite(str(contact),np.vstack([np.hstack(panels[i:i+2]) for i in range(0,6,2)]));meta(contact,inputs)
    roi_path=ROOT/'data/calibration/jaywalk_roi_after_am_v1.json';save(roi_path,roi);meta(roi_path,inputs)
    save(OUT/'roi_review/registration_audit.json',{'clips':audits,'scale_verified':False,'framewise_registration':False});meta(OUT/'roi_review/registration_audit.json',inputs)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--align',action='store_true');args=parser.parse_args()
    align() if args.align else ingest()
