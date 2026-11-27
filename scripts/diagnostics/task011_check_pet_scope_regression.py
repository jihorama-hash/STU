"""새 PET를 산출하지 않고 저장된 개선 전 사건과 변경 전 함수를 대조한다."""

from __future__ import annotations

import argparse
import ast
import csv
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import types


ROOT = Path(__file__).resolve().parents[2]


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load(path, name, baseline=None):
    if baseline:
        module = types.ModuleType(name)
        module.__file__ = str(path)
        exec(compile(baseline.read_text(), str(path), 'exec'), module.__dict__)
        return module
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--checkpoint', required=True)
    args = parser.parse_args()
    output = ROOT / args.checkpoint
    pet_path = ROOT / 'scripts/diagnostics/task009_pet_dei_v2.py'
    sup_path = ROOT / 'scripts/diagnostics/task009_pet_dei_v2_supplement.py'
    old_pet = output / 'before/scripts/diagnostics/task009_pet_dei_v2.py'
    old_sup = output / 'before/scripts/diagnostics/task009_pet_dei_v2_supplement.py'
    before = load(pet_path, 'old_pet', old_pet)
    after = load(pet_path, 'new_pet')
    before_sup = load(sup_path, 'old_sup', old_sup)
    after_sup = load(sup_path, 'new_sup')
    assert before.CROSSWALKS == after.CROSSWALKS
    preserved_functions = ['intersect_segments', 'folded_cross_angle', 'pet_from_occupancy_intervals',
                           'segment_circle_interval', 'circle_occupancy_intervals', 'interval_at_crossing',
                           'build_track_segments', 'intersections_for_roi', 'event_at_radius', 'deduplicate']
    old_ast, new_ast = ast.parse(old_pet.read_text()), ast.parse(pet_path.read_text())
    for name in preserved_functions:
        a = next(n for n in old_ast.body if isinstance(n, ast.FunctionDef) and n.name == name)
        b = next(n for n in new_ast.body if isinstance(n, ast.FunctionDef) and n.name == name)
        assert ast.dump(a) == ast.dump(b), name
    results = []
    inputs = {}
    for name, path, expected in [
        ('R5_off', 'outputs/task011/runs/before/v3', (39, 11)),
        ('R5_on_frozen', 'outputs/task011/runs/before/v3_r5/r5_on_final', (38, 11)),
    ]:
        run_root = ROOT / path
        event_path = run_root / 'pet_dei/pet_interactions_v2.csv'
        excluded_path = run_root / 'pet_dei/bicycle_motorcycle_duplicates_excluded.csv'
        with event_path.open(encoding='utf-8-sig', newline='') as stream:
            events = list(csv.DictReader(stream))
        with excluded_path.open(encoding='utf-8-sig', newline='') as stream:
            excluded = list(csv.DictReader(stream))
        for radius in (32, 64, 96):
            assert before.summarize(events, radius) == after.summarize(events, radius)
        assert before.histogram_rows(events) == after.histogram_rows(events)
        for event in events:
            assert before_sup.bicycle_motorcycle_duplicate(event) == after_sup.bicycle_motorcycle_duplicate(event)
        excluded_ids = {r['event_id'] for r in excluded if r['radius_px'] == '64'}
        eligible = [r for r in events if r['radius_px'] == '64' and r['event_id'] not in excluded_ids]
        count = len(eligible)
        near = sum(float(r['pet_seconds']) < 1.5 for r in eligible)
        assert (count, near) == expected
        with (run_root / 'pet_dei/conflict_rate_by_crosswalk_radius.csv').open(encoding='utf-8-sig', newline='') as stream:
            rate = next(r for r in csv.DictReader(stream) if r['radius_px'] == '64' and r['crosswalk'] == 'ALL')
        assert int(rate['manual_pedestrian_exposure']) == 312
        assert int(rate['pet_lt_1_5s_count_after_duplicate_exclusion']) == near
        results.append({'baseline': name, 'saved_interactions_r64': count, 'saved_pet_lt_1_5s_r64': near,
                        'saved_conflict_rate_percent': rate['conflict_rate_percent'],
                        'saved_poisson_exact_95_ci': [rate['poisson_exact_95_lower_percent'], rate['poisson_exact_95_upper_percent']],
                        'old_new_summary_all_radii': 'identical', 'old_new_histogram': 'identical',
                        'old_new_duplicate_decisions': 'identical'})
        inputs[str(event_path.relative_to(ROOT))] = digest(event_path)
        inputs[str(excluded_path.relative_to(ROOT))] = digest(excluded_path)
    protected = json.loads((output / 'protected_before_hashes.json').read_text())
    assert all(digest(ROOT / key) == value for key, value in protected.items())
    assert digest(ROOT / 'configs/before_after_v1.yaml') == digest(output / 'before/configs/before_after_v1.yaml')
    data = {'created_at_utc': datetime.now(timezone.utc).isoformat(),
            'method': 'cached_event_replay_and_AST_comparison_only', 'new_pet_calculation': False,
            'preserved_numerical_functions': preserved_functions, 'results': results,
            'protected_before_files_unchanged': len(protected), 'frozen_config_unchanged': True}
    artifact = output / 'regression_result.json'
    with artifact.open('x', encoding='utf-8') as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)
    with Path(str(artifact) + '.meta.json').open('x', encoding='utf-8') as stream:
        json.dump({'artifact_sha256': digest(artifact), 'inputs_sha256': inputs,
                   'code_commit': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
                   'config_file': 'configs/pet_scope_v1.yaml', 'config_sha256': digest(ROOT / 'configs/pet_scope_v1.yaml'),
                   'coordinate_system': 'not_applicable_cached_replay', 'units': ['count', 'percent', 'seconds'],
                   'review_status': 'regression_passed_no_new_pet'}, stream, ensure_ascii=False, indent=2)
    print(json.dumps(data, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
