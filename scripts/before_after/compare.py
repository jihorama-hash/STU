"""Create before/after rates and interval estimates from period summary JSON files."""
from __future__ import annotations

import argparse
import csv
import json
import math
from pathlib import Path

from scipy.stats import beta, norm
import yaml

ROOT=Path(__file__).resolve().parents[2]
Z=1.959963984540054
ALPHA=.05

def wilson(k,n):
    if n<=0:return (None,None)
    p=k/n;z2=Z*Z;den=1+z2/n
    center=(p+z2/(2*n))/den
    half=Z*math.sqrt(p*(1-p)/n+z2/(4*n*n))/den
    return max(0,center-half),min(1,center+half)

def newcombe(k1,n1,k0,n0):
    if n1 <= 0 or n0 <= 0:
        return None, None
    l1,u1=wilson(k1,n1);l0,u0=wilson(k0,n0);d=k1/n1-k0/n0
    return d-math.sqrt((k1/n1-l1)**2+(u0-k0/n0)**2), d+math.sqrt((u1-k1/n1)**2+(k0/n0-l0)**2)

def exact_rate_ratio(k1,e1,k0,e0):
    if e1<=0 or e0<=0:return (None,None,None)
    if k1+k0==0:return (None,0.0,None)
    n=k1+k0
    lo=0 if k1==0 else float(beta.ppf(ALPHA/2,k1,k0+1))
    hi=1 if k1==n else float(beta.ppf(1-ALPHA/2,k1+1,k0))
    def rr(p):return math.inf if p>=1 else (p/(1-p))*(e0/e1)
    point=(k1/e1)/(k0/e0) if k0 else math.inf
    return point,rr(lo),rr(hi)

def has_positive_exposure(summary, count_key):
    return (summary.get(count_key) is not None
            and summary.get('pedestrian_exposure') is not None
            and int(summary['pedestrian_exposure']) > 0)

def write_csv(path,rows):
    fields=list(rows[0]) if rows else []
    with path.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=fields);w.writeheader();w.writerows(rows)

def main():
    ap=argparse.ArgumentParser();ap.add_argument('--before',required=True);ap.add_argument('--after',required=True);ap.add_argument('--output',required=True);ap.add_argument('--config',default='configs/before_after_v1.yaml');a=ap.parse_args()
    config=yaml.safe_load((ROOT/a.config).read_text(encoding='utf-8'))
    global Z,ALPHA
    confidence=float(config['comparison']['confidence_level']);Z=float(norm.ppf(0.5+confidence/2));ALPHA=1-confidence
    before=json.loads((ROOT/a.before).read_text());after=json.loads((ROOT/a.after).read_text())
    out=ROOT/a.output;out.mkdir(parents=True,exist_ok=True);rows=[]
    areas=['ALL',*config['comparison']['common_approaches'],*config['comparison']['before_only']]
    for area in areas:
        b=before.get('areas',{}).get(area,{});f=after.get('areas',{}).get(area,{})
        for metric in ('vehicle_entry','vehicle_exit','pedestrian_volume','conflict_rate','jaywalking_rate'):
            x=b.get(metric);y=f.get(metric);r={'area':area,'metric':metric,'before_n':b.get(metric+'_count'),
              'after_n':f.get(metric+'_count'),'before_value':None,'after_value':None,'difference':None,
              'ci95_lower':None,'ci95_upper':None,'status':'OK'}
            if metric in ('conflict_rate', 'jaywalking_rate'):
                required = ('conflict_rate_count' if metric == 'conflict_rate' else 'jaywalking_count')
                if not has_positive_exposure(b, required) or not has_positive_exposure(f, required):
                    r['status']='INSUFFICIENT_SAMPLE';rows.append(r);continue
            if x is None or y is None:
                r['status']='INSUFFICIENT_SAMPLE';rows.append(r);continue
            if metric in ('vehicle_entry','vehicle_exit','pedestrian_volume'):
                xb=x/(b.get('duration_seconds',0)/60) if b.get('duration_seconds',0)>0 else None
                ya=y/(f.get('duration_seconds',0)/60) if f.get('duration_seconds',0)>0 else None
                r.update(before_value=xb,after_value=ya,difference=ya-xb if xb is not None and ya is not None else None)
            elif metric=='conflict_rate':
                kb=int(b.get('conflict_rate_count',0));kf=int(f.get('conflict_rate_count',0));eb=int(b.get('pedestrian_exposure',0));ef=int(f.get('pedestrian_exposure',0))
                rr,lo,hi=exact_rate_ratio(kf,ef,kb,eb)
                r.update(before_value=100*kb/eb if eb else None,after_value=100*kf/ef if ef else None,
                         difference=rr,ci95_lower=lo,ci95_upper=hi,comparison='rate_ratio')
            else:
                kb=int(b.get('jaywalking_count',0));kf=int(f.get('jaywalking_count',0));nb=int(b.get('pedestrian_exposure',0));nf=int(f.get('pedestrian_exposure',0))
                if nb > 0 and nf > 0:
                    lb,ub=wilson(kb,nb);lf,uf=wilson(kf,nf);lo,hi=newcombe(kf,nf,kb,nb)
                    r.update(before_value=kb/nb,after_value=kf/nf,difference=kf/nf-kb/nb,ci95_lower=lo,ci95_upper=hi,
                             before_ci95=[lb,ub],after_ci95=[lf,uf],comparison='proportion_difference')
                else:r['status']='INSUFFICIENT_SAMPLE'
            rows.append(r)
    write_csv(out/'before_after_comparison.csv',rows)
    lines=['# 개선 전후 비교','', '| 단위 | 지표 | 전 (95% CI) | 후 (95% CI) | 차이/율비 | 차이/율비 95% CI | 상태 |','|---|---|---:|---:|---:|---:|---|']
    for r in rows:
        before_ci=r.get('before_ci95');after_ci=r.get('after_ci95')
        before_text=str(r['before_value'])+(f" ({before_ci[0]:.3f}–{before_ci[1]:.3f})" if before_ci else "")
        after_text=str(r['after_value'])+(f" ({after_ci[0]:.3f}–{after_ci[1]:.3f})" if after_ci else "")
        lines.append(f"| {r['area']} | {r['metric']} | {before_text} | {after_text} | {r['difference']} | {r['ci95_lower']}–{r['ci95_upper']} | {r['status']} |")
    (out/'before_after_comparison.md').write_text('\n'.join(lines)+'\n',encoding='utf-8')
    print(json.dumps({'rows':len(rows),'output':str(out.relative_to(ROOT))}))
if __name__=='__main__':main()
