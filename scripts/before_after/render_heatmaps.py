"""Render cropped per-clip and registered all-period PET heatmaps."""
from __future__ import annotations
import argparse,csv,json
from pathlib import Path
import cv2
import matplotlib
import matplotlib.pyplot as plt
import numpy as np
import yaml
from matplotlib import font_manager
from matplotlib.colors import Normalize
from matplotlib.patches import Patch
from scipy.ndimage import gaussian_filter
from calibration_io import normalize_polygon

ROOT=Path(__file__).resolve().parents[2]
CLIPS=[f'DJI_{n:04d}' for n in range(481,489)]
XW={'NW':'crosswalk_northwest','SW':'crosswalk_southwest','E':'crosswalk_east'}

def read(path):
    with Path(path).open(encoding='utf-8-sig',newline='') as f:return list(csv.DictReader(f))

def main():
    ap=argparse.ArgumentParser();ap.add_argument('--period',choices=('before','after'),required=True);ap.add_argument('--config',default='configs/before_after_v1.yaml');ap.add_argument('--pet-root',required=True);ap.add_argument('--output',required=True);a=ap.parse_args()
    cfg=yaml.safe_load((ROOT/a.config).read_text(encoding='utf-8'));pet=ROOT/a.pet_root;out=ROOT/a.output
    radius=str(cfg['pet']['primary_radius_px']);threshold=float(cfg['pet']['conflict_threshold_seconds'])
    margin=int(cfg['heatmaps']['crop_margin_px']);sigma=float(cfg['heatmaps']['kernel_sigma_px'])
    lut_min,lut_max=(float(v) for v in cfg['heatmaps']['density_normalization'])
    alpha_max=float(cfg['heatmaps']['alpha']['maximum'])
    alpha_power=float(cfg['heatmaps']['alpha']['density_power'])
    alpha_scale=float(cfg['heatmaps']['alpha']['density_scale'])
    alpha_cutoff=float(cfg['heatmaps']['alpha']['transparent_below'])
    background_factor=float(cfg['heatmaps']['background_brightness_factor'])
    roi=json.loads((ROOT/cfg['pet']['roi_json_by_period'][a.period]).read_text(encoding='utf-8'))
    events=read(pet/'pet_interactions_v2.csv');excluded=read(pet/'bicycle_motorcycle_duplicates_excluded.csv')
    excluded_ids={r['event_id'] for r in excluded if r['radius_px']==radius}
    events=[r for r in events if r['radius_px']==radius and r['event_id'] not in excluded_ids]
    events=[r for r in events if r['clip_id'] in roi['clips']]
    if a.period=='before':
        backgrounds=ROOT/'outputs/task009/roi_preparation_20261111'
    else: backgrounds=ROOT/'outputs/task011/roi_preparation'
    image_by_clip={};poly_by_clip={}
    for clip in CLIPS:
        frame=cv2.imread(str(backgrounds/f'{clip}_mid_source.png'))
        if frame is None: raise FileNotFoundError(backgrounds/f'{clip}_mid_source.png')
        image_by_clip[clip]=cv2.cvtColor(frame,cv2.COLOR_BGR2RGB)
        poly_by_clip[clip]={short:np.asarray(normalize_polygon(roi['clips'][clip]['polygons'][name]['points']),float)
                            for short,name in XW.items()}
    # Register every clip to the period's DJI_0481 frame; source coordinates are retained for per-clip panels.
    import sys;sys.path.insert(0,str(ROOT/'scripts/diagnostics'))
    import task009_combined_pet_heatmaps_v2 as reg
    matrices,residual_rows,selected_rows=reg.estimate_homographies(roi)
    registered_polys={clip:{k:cv2.perspectiveTransform(v.reshape(1,-1,2),matrices[clip])[0]
                            for k,v in poly_by_clip[clip].items()} for clip in CLIPS}
    registered_points={}
    local_points={}
    for r in events:
        p=np.array([[[float(r['intersection_x_px']),float(r['intersection_y_px'])]]])
        local_points[r['event_id']]=p[0,0]
        registered_points[r['event_id']]=cv2.perspectiveTransform(p,matrices[r['clip_id']])[0,0]
    # Normalize event density across PET classes and all nine views using one shared scale.
    views=CLIPS+['combined'];density_cache={};global_max=0.0
    for view in views:
        polys=registered_polys['DJI_0481'] if view=='combined' else poly_by_clip[view]
        for level in ('near','all'):
            selected=[r for r in events if (view=='combined' or r['clip_id']==view)
                      and (level=='all' or float(r['pet_seconds'])<threshold)]
            coords=registered_points if view=='combined' else local_points
            pts=[coords[r['event_id']] for r in selected]
            allp=np.concatenate(list(polys.values()));x0=max(0,int(allp[:,0].min()-margin));x1=min(3840,int(allp[:,0].max()+margin));y0=max(0,int(allp[:,1].min()-margin));y1=min(2160,int(allp[:,1].max()+margin))
            imp=np.zeros((y1-y0,x1-x0),np.float32)
            for x,y in pts:
                ix,iy=int(round(x))-x0,int(round(y))-y0
                if 0<=ix<imp.shape[1] and 0<=iy<imp.shape[0]:imp[iy,ix]+=1
            den=gaussian_filter(imp,sigma=sigma,mode='constant');density_cache[(view,level)]=(den,x0,x1,y0,y1,selected,polys)
            global_max=max(global_max,float(den.max()))
    global_max=max(global_max,1e-12)
    available={f.name for f in font_manager.fontManager.ttflist};font=next((n for n in ('NanumGothic','Noto Sans CJK KR','Noto Sans KR','Malgun Gothic') if n in available),'DejaVu Sans')
    matplotlib.rcParams['font.family']=font;matplotlib.rcParams['axes.unicode_minus']=False
    out.mkdir(parents=True,exist_ok=True);per_clip_counts=[];rendered=[]
    for filename,rows in (("homography_reprojection_residuals.csv",residual_rows),("selected_vertex_correspondence.csv",selected_rows)):
        if rows:
            with (out/filename).open('w',encoding='utf-8-sig',newline='') as f:
                w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
    def draw(ax,key,view,level):
        den,x0,x1,y0,y1,selected,polys=density_cache[key]
        bg=image_by_clip['DJI_0481'] if view=='combined' else image_by_clip[view]
        crop=bg[y0:y1,x0:x1]
        density=np.clip(den/global_max,0,1)
        lut_value=lut_min+density*(lut_max-lut_min)
        jet=cv2.applyColorMap(np.uint8(np.round(lut_value*255)),cv2.COLORMAP_JET)
        jet=cv2.cvtColor(jet,cv2.COLOR_BGR2RGB).astype(np.float32)
        alpha=np.where(density<alpha_cutoff,0.0,
                       np.where(density<alpha_scale,alpha_max*(density/alpha_scale)**alpha_power,alpha_max))
        background=np.clip(crop.astype(np.float32)*background_factor,0,255)
        blended=np.clip(background*(1-alpha[...,None])+jet*alpha[...,None],0,255).astype(np.uint8)
        ax.imshow(blended,extent=(x0,x1,y1,y0),zorder=1)
        ax.set_xlim(x0,x1);ax.set_ylim(y1,y0);ax.set_aspect('equal');ax.axis('off')
    for view in views:
        kinds=('near','all');fig,axes=plt.subplots(1,2,figsize=(18,8),constrained_layout=True)
        for ax,level in zip(axes,kinds):
            draw(ax,(view,level),view,level)
            n=sum(float(r['pet_seconds'])<threshold for r in density_cache[(view,level)][5]) if level=='near' else len(density_cache[(view,level)][5])
            view_name='8 clips combined' if view=='combined' else view
            title=(f'{view_name}: PET < {threshold:g} s conflict locations (n={n})' if level=='near' else f'{view_name}: PET ≤ {cfg["pet"]["pet_seconds_max"]:g} s interactions (n={n})')
            if font!='DejaVu Sans':title=(f'{view_name}: PET < {threshold:g} s 상충 지점' if level=='near' else f'{view_name}: PET ≤ {cfg["pet"]["pet_seconds_max"]:g} s 상호작용 지점')+f' (n={n})'
            if cfg['heatmaps'].get('show_text',False): ax.set_title(title,fontsize=13)
            if cfg['heatmaps'].get('show_colorbar',False):
                sm=plt.cm.ScalarMappable(norm=Normalize(vmin=0,vmax=1),cmap='jet');sm.set_array([]);fig.colorbar(sm,ax=ax,fraction=.035,pad=.02,label='event density')
        if cfg['heatmaps'].get('show_text',False):
            fig.legend(handles=[Patch(color='#ed1c24',label='PET < 1.5 s'),Patch(color='#ff9418',label='1.5–5 s')],loc='lower center',ncol=2)
        target=out/f'{a.period}_{view}_heatmaps_comparison.png';fig.savefig(target,dpi=300,bbox_inches='tight');plt.close(fig);rendered.append(str(target.relative_to(ROOT)))
        if view!='combined':per_clip_counts.append({'clip_id':view,'pet_lt_1_5s':sum(float(r['pet_seconds'])<threshold for r in events if r['clip_id']==view),'pet_le_5s':sum(r['clip_id']==view for r in events)})
    (out/f'{a.period}_heatmaps_manifest.json').write_text(json.dumps({'config':a.config,'primary_radius_px':int(radius),'excluded_bicycle_motorcycle_event_ids':sorted(excluded_ids),'counts':per_clip_counts,'images':rendered,'homography_reprojection_residuals':residual_rows,'selected_vertex_correspondence':selected_rows},ensure_ascii=False,indent=2)+'\n')
    print(json.dumps({'output':str(out.relative_to(ROOT)),'images':rendered,'event_counts':per_clip_counts},ensure_ascii=False))
if __name__=='__main__':main()
