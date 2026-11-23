#!/usr/bin/env bash

# Sequential before-video detector/tracker run. Completed clips are never rerun;
# incomplete attempts are preserved and a new attempt directory is used.
set -uo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd -- "$SCRIPT_DIR/../.." && pwd)"
PYTHON="$ROOT/.venv/bin/python"
MODEL="$ROOT/outputs/task009/train_20261112/site_finetune_r01_v1/weights/best.pt"
RUN_ROOT="${TASK009_RUN_ROOT:-$ROOT/outputs/task009/final_pipeline/before8_tracks_20261112}"
RUN_ID="$(date +%Y%m%d_%H%M%S)"

CLIP_IDS=(DJI_0481 DJI_0482 DJI_0483 DJI_0484 DJI_0485 DJI_0486 DJI_0487 DJI_0488)
CLIP_FILES=(
  "$ROOT/data/raw/before/DJI_0481.MP4"
  "$ROOT/data/raw/before/DJI_0482.MP4"
  "$ROOT/data/raw/before/DJI_0483.MP4"
  "$ROOT/data/raw/before/DJI_0484.MP4"
  "$ROOT/data/raw/before/DJI_0485.MP4"
  "$ROOT/data/raw/before/DJI_0486.MP4"
  "$ROOT/data/raw/before/DJI_0487.MP4"
  "$ROOT/data/raw/before/DJI_0488.MP4"
)
CLIP_ENDS=(290.823867 290.990700 157.023533 28.795433 290.823867 290.990700 290.957333 119.185733)

format_elapsed() {
    local seconds="$1"
    printf '%02d:%02d:%02d' "$((seconds / 3600))" "$(((seconds % 3600) / 60))" "$((seconds % 60))"
}

notify() {
    local message="$1"
    if [[ -n "${NTFY_TOPIC:-}" ]]; then
        if [[ ! "$NTFY_TOPIC" =~ ^[A-Za-z0-9_-]+$ ]]; then
            printf 'Invalid NTFY_TOPIC; notification skipped.\n' >&2
            return 0
        fi
        if ! curl --silent --show-error --fail --max-time 10 \
            -d "$message" "https://ntfy.sh/$NTFY_TOPIC" >/dev/null 2>&1; then
            printf 'ntfy notification failed.\n' >&2
        fi
    fi
}

if [[ ! -x "$PYTHON" ]]; then
    printf 'Missing project Python: %s\n' "$PYTHON" >&2
    exit 2
fi
if [[ ! -f "$MODEL" ]]; then
    printf 'Missing best.pt: %s\n' "$MODEL" >&2
    exit 2
fi
if [[ -e "$RUN_ROOT" && ! -d "$RUN_ROOT" ]]; then
    printf 'Run root is not a directory: %s\n' "$RUN_ROOT" >&2
    exit 2
fi
mkdir -p "$RUN_ROOT"

OVERALL_STARTED="$(date +%s)"
if ! CUDA_VISIBLE_DEVICES=0 PYTHONPATH="$ROOT/src" "$PYTHON" -c \
    'import torch; assert torch.cuda.is_available(), "CUDA is required"; print(torch.cuda.get_device_name(0))'; then
    overall_elapsed="$(( $(date +%s) - OVERALL_STARTED ))"
    notify "전체 CUDA 사전검사 오류 $(format_elapsed "$overall_elapsed")"
    exit 2
fi

ERROR_COUNT=0
for index in "${!CLIP_IDS[@]}"; do
    clip_id="${CLIP_IDS[$index]}"
    video_path="${CLIP_FILES[$index]}"
    end_seconds="${CLIP_ENDS[$index]}"
    clip_root="$RUN_ROOT/$clip_id"
    mkdir -p "$clip_root"

    completed_attempt=""
    shopt -s nullglob
    for candidate in "$clip_root"/attempt_*; do
        if [[ -f "$candidate/.complete" && -s "$candidate/tracks.csv" \
            && -s "$candidate/summary.json" && -s "$candidate/meta.json" ]]; then
            completed_attempt="$candidate"
            break
        fi
    done
    shopt -u nullglob

    clip_started="$(date +%s)"
    if [[ -n "$completed_attempt" ]]; then
        clip_elapsed=0
        printf '%s 이미 완료(건너뜀), 기존 결과: %s\n' "$clip_id" "$completed_attempt"
        notify "$clip_id 이미완료 $(format_elapsed "$clip_elapsed")"
        continue
    fi

    attempt_number=1
    while :; do
        attempt_name="attempt_$(printf '%03d' "$attempt_number")"
        attempt_dir="$clip_root/$attempt_name"
        if [[ ! -e "$attempt_dir" ]]; then
            break
        fi
        attempt_number="$((attempt_number + 1))"
    done
    mkdir -p "$attempt_dir"
    console_log="$attempt_dir/console.log"

    printf '%s 시작, 구간 0~%s초, 출력 %s\n' "$clip_id" "$end_seconds" "$attempt_dir"
    if [[ ! -f "$video_path" ]]; then
        run_status="오류"
        printf 'Missing video: %s\n' "$video_path" >"$console_log"
        run_exit=2
    else
        CUDA_VISIBLE_DEVICES=0 PYTHONPATH="$ROOT/src" "$PYTHON" -u -m roundabout.detect_track \
            --video "$video_path" \
            --model "$MODEL" \
            --output-dir "$attempt_dir" \
            --start-seconds 0 --end-seconds "$end_seconds" \
            --frame-step 2 \
            --slice-width 1024 --slice-height 1024 --overlap 0.2 \
            --image-size 1024 --confidence 0.15 --nms-iou 0.5 \
            --class-profile coco --lost-seconds 3.0 --matching-threshold 0.8 \
            --device 0 --require-cuda >"$console_log" 2>&1
        run_exit="$?"
        if [[ "$run_exit" -eq 0 && -s "$attempt_dir/tracks.csv" \
            && -s "$attempt_dir/summary.json" && -s "$attempt_dir/meta.json" ]]; then
            nms_warnings="$(grep -Eic 'NMS time limit.*exceeded' "$console_log" || true)"
            if ! "$PYTHON" - "$attempt_dir/summary.json" "$nms_warnings" "$console_log" <<'PY'
import json
import sys
from pathlib import Path

summary_path = Path(sys.argv[1])
summary = json.loads(summary_path.read_text(encoding="utf-8"))
summary["nms_time_limit_warning_count"] = int(sys.argv[2])
summary["console_log"] = str(Path(sys.argv[3]).resolve())
summary["completion_state"] = "complete"
summary_path.write_text(
    json.dumps(summary, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
)
PY
            then
                run_exit=3
            else
                printf 'completed_at=%s\n' "$(date -Is)" >"$attempt_dir/.complete"
            fi
        elif [[ "$run_exit" -eq 0 ]]; then
            printf 'Inference exited 0 but required output files are missing or empty.\n' >>"$console_log"
            run_exit=3
        fi
        if [[ "$run_exit" -eq 0 ]]; then
            run_status="완료"
        else
            run_status="오류"
            printf 'exit_code=%s\nstatus=%s\n' "$run_exit" "$run_status" >"$attempt_dir/status.txt"
        fi
    fi

    clip_elapsed="$(( $(date +%s) - clip_started ))"
    printf '%s %s, 경과 %s, exit=%s\n' \
        "$clip_id" "$run_status" "$(format_elapsed "$clip_elapsed")" "$run_exit"
    notify "$clip_id $run_status $(format_elapsed "$clip_elapsed")"
    if [[ "$run_exit" -ne 0 ]]; then
        ERROR_COUNT="$((ERROR_COUNT + 1))"
    fi
done

REPORT_DIR="$RUN_ROOT/reports/$RUN_ID"
if [[ -e "$REPORT_DIR" ]]; then
    suffix=1
    while [[ -e "${REPORT_DIR}_$suffix" ]]; do
        suffix="$((suffix + 1))"
    done
    REPORT_DIR="${REPORT_DIR}_$suffix"
fi
mkdir -p "$(dirname -- "$REPORT_DIR")"
if ! PYTHONPATH="$ROOT/src" "$PYTHON" "$ROOT/scripts/site_finetune/summarize_before8_tracking.py" \
    --run-root "$RUN_ROOT" --output-dir "$REPORT_DIR"; then
    ERROR_COUNT="$((ERROR_COUNT + 1))"
fi

overall_elapsed="$(( $(date +%s) - OVERALL_STARTED ))"
if [[ "$ERROR_COUNT" -eq 0 ]]; then
    overall_status="전체완료"
    printf '%s, 경과 %s, 보고서 %s\n' \
        "$overall_status" "$(format_elapsed "$overall_elapsed")" "$REPORT_DIR"
    notify "$overall_status $(format_elapsed "$overall_elapsed")"
    exit 0
fi

overall_status="전체오류"
printf '%s, 오류 %s개, 경과 %s, 보고서 %s\n' \
    "$overall_status" "$ERROR_COUNT" "$(format_elapsed "$overall_elapsed")" "$REPORT_DIR"
notify "$overall_status $(format_elapsed "$overall_elapsed")"
exit 1
