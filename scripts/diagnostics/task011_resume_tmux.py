"""WSL tmux에서 추적 재개 → 정상 완료 검증 → PET 후보를 연속 실행한다."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[2]
SESSION = 'task011_after'


def record(path, data):
    with path.open('x', encoding='utf-8') as stream:
        json.dump({'at_utc': datetime.now(timezone.utc).isoformat(), **data}, stream, ensure_ascii=False, indent=2)
        stream.write('\n')


def supervise(run_root):
    expected = json.loads((run_root / 'launch.json').read_text())['frozen_config_sha256']
    assert hashlib.sha256((ROOT / 'configs/before_after_v1.yaml').read_bytes()).hexdigest() == expected
    python = str(ROOT / '.venv/bin/python')
    print(f'{datetime.now(timezone.utc).isoformat()} TRACKING RESUME START', flush=True)
    record(run_root / 'TRACKING_STARTED.json', {'status': 'tracking_resume_started'})
    tracking_output = run_root / 'tracking'
    with (run_root / 'tracking.log').open('x') as log:
        result = subprocess.run([python, '-u', 'scripts/diagnostics/task011_after_tracking.py',
                                 '--output', str(tracking_output.relative_to(ROOT)), '--track'],
                                cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
    if result.returncode:
        record(run_root / 'STOPPED_TRACKING.json', {'returncode': result.returncode, 'pet_started': False})
        print(f'TRACKING STOPPED returncode={result.returncode}; PET NOT STARTED', flush=True)
        return result.returncode
    record(run_root / 'TRACKING_FINISHED.json', {'returncode': 0})
    pet_output = run_root / 'pet_candidates'
    print(f'{datetime.now(timezone.utc).isoformat()} TRACKING COMPLETE; PET GATE START', flush=True)
    with (run_root / 'pet.log').open('x') as log:
        result = subprocess.run([python, '-u', 'scripts/diagnostics/task011_run_after_pet_candidates.py',
                                 '--output', str(pet_output.relative_to(ROOT)),
                                 '--source-audit', str((tracking_output / 'input_audit.json').relative_to(ROOT)),
                                 '--wait-tracking-pid', str(os.getpid())],
                                cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
    record(run_root / ('COMPLETE.json' if result.returncode == 0 else 'STOPPED_PET.json'),
           {'returncode': result.returncode, 'pet_output': str(pet_output.relative_to(ROOT)),
            'review_status': 'automatic_candidates_require_human_review'})
    print(f'{datetime.now(timezone.utc).isoformat()} PIPELINE END returncode={result.returncode}', flush=True)
    return result.returncode


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-root', required=True)
    parser.add_argument('--supervise', action='store_true')
    args = parser.parse_args()
    run_root = ROOT / args.run_root
    if args.supervise:
        return supervise(run_root)
    if subprocess.run(['tmux', 'has-session', '-t', '=' + SESSION], capture_output=True).returncode == 0:
        raise RuntimeError(f'tmux session already exists: {SESSION}; refusing to replace it')
    run_root.mkdir(parents=True, exist_ok=False)
    cfg = ROOT / 'configs/before_after_v1.yaml'
    record(run_root / 'launch.json', {'tmux_session': SESSION, 'frozen_config_sha256': hashlib.sha256(cfg.read_bytes()).hexdigest(),
           'script_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
           'pipeline': 'tracking_resume_then_verified_pet_candidates', 'codex_exec_lifetime_independent': True})
    command = [str(ROOT / '.venv/bin/python'), '-u', str(Path(__file__).resolve()),
               '--run-root', str(run_root.relative_to(ROOT)), '--supervise']
    shell_command = 'exec ' + shlex.join(command) + ' >> ' + shlex.quote(str(run_root / 'pipeline.log')) + ' 2>&1'
    subprocess.run(['tmux', 'new-session', '-d', '-s', SESSION, '-c', str(ROOT), shell_command], check=True)
    subprocess.run(['tmux', 'set-option', '-t', SESSION, 'remain-on-exit', 'on'], check=True)
    print(json.dumps({'session': SESSION, 'pipeline_log': str(run_root / 'pipeline.log'),
                       'tracking_log': str(run_root / 'tracking.log')}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
