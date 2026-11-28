from __future__ import annotations

import csv
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import cv2
import numpy as np
import yaml

ROOT=Path(__file__).resolve().parents[1]


class EmptyGateFilteringTests(unittest.TestCase):
    def test_empty_gate_payload_skips_volume_but_preserves_r4(self):
        for payload in ({}, {'DJI_0596': {'lines': {}}}):
            with self.subTest(payload=payload), tempfile.TemporaryDirectory() as directory:
                spec=importlib.util.spec_from_file_location('empty_gate_filter',ROOT/'scripts/diagnostics/task009_filter_and_volume.py')
                module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
                root=Path(directory);local_script=root/'filter.py';local_script.write_text(Path(module.__file__).read_text());module.__file__=str(local_script);cid='DJI_0596';attempt=root/'tracks'/cid/'attempt_001';attempt.mkdir(parents=True)
                cfg=yaml.safe_load((ROOT/'configs/before_after_am_v2.yaml').read_text())
                cfg['periods']['after'].update(clip_manifest='clips.yaml',vehicle_gates='gates.json',
                    pedestrian_gates='gates.json',mask_root='masks',background_root='backgrounds')
                (root/'cfg.yaml').write_text(yaml.safe_dump(cfg))
                (root/'clips.yaml').write_text(yaml.safe_dump({'clips':[{'clip_id':cid,'duration_s':2,'usable_duration_s':2}]}))
                (root/'gates.json').write_text(json.dumps({'clips':payload}))
                (attempt/'.complete').write_text('complete')
                (attempt/'meta.json').write_text(json.dumps({'weights_sha256':cfg['weights']['sha256'],'processed_frames':10000}))
                records=[]
                for tid,kind,y in [('1','car',50),('2','car',250),('3','person',300)]:
                    for i in range(20):
                        x=10+i*10;row={key:'' for key in module.TRACK_COLUMNS}
                        row.update(video_id=cid,frame_index=i*2,timestamp_seconds=i*2*1001/30000,
                            track_id=tid,object_class=kind,class_id=2 if kind=='car' else 0,source_class_id=2 if kind=='car' else 0,
                            source_class_name=kind,confidence=.9,x1=x-5,x2=x+5,y1=y-15,y2=y,
                            center_x=x,center_y=y-7.5,foot_x=x,foot_y=y,coordinate_system='source_px')
                        records.append(row)
                module.write_csv(attempt/'tracks.csv',records,list(module.TRACK_COLUMNS))
                (root/'masks').mkdir();mask=np.zeros((400,400),np.uint8);mask[:100]=255
                cv2.imwrite(str(root/'masks'/f'{cid}_roadway_mask.png'),mask)
                (root/'backgrounds').mkdir();cv2.imwrite(str(root/'backgrounds'/f'{cid}_mid_source.png'),np.zeros((400,400,3),np.uint8))
                args=['filter','--period','after','--config','cfg.yaml','--run-root','tracks','--output','out']
                with patch.object(module,'ROOT',root),patch.object(sys,'argv',args),patch.object(module.subprocess,'check_output',return_value='testcommit'):
                    module.run()
                with (root/'out/track_filter_summary.csv').open(encoding='utf-8-sig') as f:
                    decisions={r['track_id']:r['removal_reason'] for r in csv.DictReader(f)}
                self.assertEqual(decisions,{'1':'','2':'R4_roadway_fraction','3':''})
                status=json.loads((root/'out/vehicle_volume_status.json').read_text())
                self.assertIsNone(status['vehicle_count'])
                self.assertEqual(status['label'],'미산출(수동 집계 없음)')
                with (root/'out/traffic_volume.csv').open(encoding='utf-8-sig') as f:self.assertEqual(list(csv.DictReader(f)),[])
                self.assertFalse((root/'out/pedestrian_manual_comparison.csv').exists())


if __name__=='__main__':unittest.main()
