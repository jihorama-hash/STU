from __future__ import annotations

from decimal import Decimal
import importlib.util
from pathlib import Path
import unittest

from scipy.stats import binom, norm, poisson

ROOT=Path(__file__).resolve().parents[1]
SPEC=importlib.util.spec_from_file_location('integrated_am_report',ROOT/'scripts/diagnostics/task011_update_integrated_am_report.py')
MODULE=importlib.util.module_from_spec(SPEC);SPEC.loader.exec_module(MODULE)


class IntegratedMorningReportTests(unittest.TestCase):
    def setUp(self):
        before=MODULE.summarize('before',{'SW':48,'E':172,'NW':92},{'SW':16,'E':9,'NW':7},
            {'SW':3,'E':8,'NW':0},Decimal('1759.591166'),
            {'SW':{'interactions':16,'near':3},'E':{'interactions':21,'near':8},'NW':{'interactions':1,'near':0}})
        after=MODULE.summarize('after_total',{'SW':77,'EN':8},{'SW':11,'EN':1},{'SW':2,'EN':0},
            Decimal('3281.540466'),{'SW':{'interactions':23,'near':2},'EN':{'interactions':13,'near':8}})
        self.before=before[-1];self.after=after[-1]

    def test_pooled_counts_and_time_use_totals_not_average_rates(self):
        self.assertEqual(self.after['pedestrian_exposure'],85)
        self.assertEqual(self.after['confirmed_pet_count'],2)
        self.assertEqual(self.after['jaywalking_count'],12)
        self.assertAlmostEqual(self.after['pet_events_per_minute'],120/3281.540466)
        self.assertAlmostEqual(self.after['pedestrians_per_minute'],5100/3281.540466)
        self.assertNotAlmostEqual(self.after['pedestrians_per_minute'],(14*60/1458.586+71*60/1822.954466)/2)

    def test_combined_exact_intervals_have_expected_tail_probabilities(self):
        low=self.after['poisson_95_lower']*85/100;high=self.after['poisson_95_upper']*85/100
        self.assertAlmostEqual(poisson.sf(1,low),.025)
        self.assertAlmostEqual(poisson.cdf(2,high),.025)
        comp=MODULE.compare_to_before(self.after,self.before)
        self.assertAlmostEqual(comp['rate_ratio'],(2/85)/(11/312))
        lo=comp['conditional_exact_95_lower'];hi=comp['conditional_exact_95_upper']
        self.assertAlmostEqual(binom.sf(1,13,lo*85/(312+lo*85)),.025)
        self.assertAlmostEqual(binom.cdf(2,13,hi*85/(312+hi*85)),.025)
        self.assertLess(lo,1);self.assertGreater(hi,1)

    def test_combined_wilson_and_newcombe_direction(self):
        for p in [self.after['wilson_95_lower_percent']/100,self.after['wilson_95_upper_percent']/100]:
            z=(12/85-p)/(p*(1-p)/85)**.5
            self.assertAlmostEqual(abs(z),norm.ppf(.975))
        comp=MODULE.compare_to_before(self.after,self.before)
        reverse=MODULE.compare_to_before(self.before,self.after)
        self.assertAlmostEqual(comp['jaywalking_difference_pp'],3.861236802413273)
        self.assertAlmostEqual(comp['newcombe_95_lower_pp'],-reverse['newcombe_95_upper_pp'])
        self.assertLess(comp['newcombe_95_lower_pp'],0)

    def test_exact_am_time_keeps_report_precision_stable(self):
        spec=importlib.util.spec_from_file_location('pm_primary_report',ROOT/'scripts/diagnostics/task011_reframe_report_pm_primary.py')
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        import json
        inputs=json.loads((ROOT/'outputs/task011/integrated_am_20261128_01/inputs.json').read_text())
        rows,comparisons,durations=module.statistics(inputs)
        self.assertEqual(durations['after_am'],Decimal('1458.585667'))
        self.assertEqual(durations['after_total'],Decimal('3281.540133'))
        combined=next(r for r in rows if r['period']=='after_total' and r['facility']=='ALL')
        self.assertEqual(format(combined['pet_events_per_minute'],'.4f'),'0.0366')
        self.assertEqual(format(combined['pedestrians_per_minute'],'.3f'),'1.554')
        self.assertEqual(comparisons[0]['period'],'after_pm')

    def test_manifest_window_excludes_superseded_and_uses_usable_end(self):
        window=MODULE.manifest_window(ROOT/'manifests/clips.yaml')
        self.assertEqual(window['clips'],8)
        self.assertEqual(window['first_started_at'],'2026-06-11T11:59:47+09:00')
        self.assertEqual(window['last_usable_end_at'],'2026-06-11T12:33:47.185733+09:00')
        self.assertEqual(window['duration_s'],Decimal('1759.591166'))


if __name__=='__main__':unittest.main()
