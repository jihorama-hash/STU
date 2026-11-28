from __future__ import annotations

import csv
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]


def load_review():
    spec = importlib.util.spec_from_file_location('am_review_test', ROOT/'scripts/diagnostics/task011_build_pet_video_review.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class MorningPipelineTests(unittest.TestCase):
    def test_morning_preserves_numerical_baseline_and_separates_paths(self):
        source = ROOT/'configs/before_after_am_v1.yaml'
        if not source.exists():
            self.skipTest('AM registration not present')
        cfg = yaml.safe_load(source.read_text())
        base = yaml.safe_load((ROOT/'configs/before_after_v1.yaml').read_text())
        for key in ('weights','tracking','filters'):
            self.assertEqual(cfg[key],base[key])
        self.assertEqual({k:v for k,v in cfg['pet'].items() if k!='roi_json_by_period'},
                         {k:v for k,v in base['pet'].items() if k!='roi_json_by_period'})
        self.assertNotEqual(cfg['outputs']['after_tracks'],base['outputs']['after_tracks'])
        self.assertEqual(cfg['periods']['after']['manual_pedestrian_exposure'],{'SW':11,'EN':3})

    def test_approved_revision_only_trims_dji0599_and_preserves_raw_duration(self):
        path = ROOT/'manifests/clips_after_am_v2.yaml'
        if not path.exists():
            self.skipTest('Approved AM revision unavailable')
        manifest = yaml.safe_load(path.read_text())
        original = yaml.safe_load((ROOT/'manifests/clips_after_am.yaml').read_text())
        for active, raw in zip(manifest['clips'], original['clips']):
            self.assertEqual(active['duration_s'], raw['duration_s'])
            self.assertEqual(active['usable_duration_s'],
                             205.0 if active['clip_id']=='DJI_0599' else raw['duration_s'])
        self.assertAlmostEqual(manifest['observation']['total_duration_s'],1458.585667)
        cfg = yaml.safe_load((ROOT/'configs/before_after_am_v2.yaml').read_text())
        self.assertEqual(cfg['periods']['after']['clip_manifest'],str(path.relative_to(ROOT)))
        scope = yaml.safe_load((ROOT/'configs/pet_scope_after_am_v2.yaml').read_text())
        self.assertEqual(scope['base_config'],'configs/before_after_am_v2.yaml')

    def test_zero_candidate_review_has_blank_header_and_no_afternoon_annotations(self):
        module=load_review()
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); source=root/'candidates';source.mkdir()
            events=source/'candidate_events_review.csv'
            events.write_text('event_id,radius_px,pet_seconds\n')
            Path(str(events)+'.meta.json').write_text(json.dumps({'artifact_sha256':module.digest(events)}))
            config=root/'cfg.yaml'
            config.write_text(yaml.safe_dump({'tracking':{'fps':'30000/1001','frame_step':2}}))
            audit=root/'audit.json';audit.write_text('{"inputs_sha256":{}}')
            output=root/'review'
            args=['review','--source','candidates','--source-audit','audit.json','--config','cfg.yaml','--output','review']
            with patch.object(module,'ROOT',root),patch.object(sys,'argv',args),patch.object(module.subprocess,'check_output',return_value='testcommit'):
                module.main()
            with (output/'review_table.csv').open(encoding='utf-8-sig') as f:
                table=csv.DictReader(f)
                self.assertIn('judgment',table.fieldnames)
                self.assertEqual(list(table),[])
            text=(output/'README.md').read_text()
            self.assertIn('자동 후보 없음',text)
            self.assertNotIn('9건',text)
            self.assertTrue((output/'review_table.csv.meta.json').exists())


if __name__=='__main__':unittest.main()
