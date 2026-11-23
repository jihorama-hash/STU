"""Shuffle D-4 visual-review crops and create model-blind contact sheets."""
from __future__ import annotations

import csv
import random
from pathlib import Path

import cv2
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[2]
AUDIT_ROOT = ROOT / "outputs/task009/d4_unmatched_audit_20261112"
BLIND_ROOT = ROOT / "outputs/task009/d4_blind_review_20261112"
MODEL_KEY = ROOT / "outputs/task009/d4_blind_review_20261112_model_key.csv"
VIDEO = ROOT / "data/raw/before/DJI_0482.MP4"
SHUFFLE_SEED = 20261112
PER_SHEET = 20
COLS = 4
CELL_W, CELL_H = 460, 350
CROP_W, CROP_H = 440, 300


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def crop_context(frame, box: list[float]):
    x1, y1, x2, y2 = box
    width, height = max(1.0, x2 - x1), max(1.0, y2 - y1)
    # Generous, symmetric scene context. At least 180 px per side and 2.5x box size.
    margin_x, margin_y = max(180, round(width * 2.5)), max(180, round(height * 2.5))
    left, top = max(0, int(x1 - margin_x)), max(0, int(y1 - margin_y))
    right = min(frame.shape[1], int(x2 + margin_x))
    bottom = min(frame.shape[0], int(y2 + margin_y))
    crop = frame[top:bottom, left:right].copy()
    p1 = (max(0, round(x1 - left)), max(0, round(y1 - top)))
    p2 = (min(crop.shape[1] - 1, round(x2 - left)),
          min(crop.shape[0] - 1, round(y2 - top)))
    cv2.rectangle(crop, p1, p2, (0, 0, 255), 3)
    return Image.fromarray(cv2.cvtColor(crop, cv2.COLOR_BGR2RGB))


def load_font(size: int):
    for candidate in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
                      "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf"):
        if Path(candidate).is_file():
            return ImageFont.truetype(candidate, size)
    return ImageFont.load_default()


def main() -> None:
    if BLIND_ROOT.exists() or MODEL_KEY.exists():
        raise FileExistsError("Refusing to overwrite blind review artifacts or model key")
    if not VIDEO.is_file():
        raise FileNotFoundError(VIDEO)
    records = []
    for model in ("baseline", "best"):
        audit_path = AUDIT_ROOT / model / "audit.csv"
        for row in read_csv(audit_path):
            if row["category"] != "d_visual_review":
                continue
            records.append({
                "model": model,
                "source_audit_csv": audit_path.relative_to(ROOT).as_posix(),
                "source_detection_id": row["detection_id"],
                "frame_index": int(row["frame_index"]),
                "confidence": float(row["confidence"]),
                "box": [float(row[key]) for key in ("x1", "y1", "x2", "y2")],
            })
    if len(records) != 207:
        raise RuntimeError(f"Expected 207 d-category crops, found {len(records)}")
    random.Random(SHUFFLE_SEED).shuffle(records)
    cap = cv2.VideoCapture(str(VIDEO))
    if not cap.isOpened():
        raise OSError(f"Cannot open video {VIDEO}")
    frame_cache = {}
    try:
        crops = {}
        for index, record in enumerate(records, start=1):
            blind_id = f"{index:03d}"
            record["blind_id"] = blind_id
            record["sheet"] = (index - 1) // PER_SHEET + 1
            frame_index = record["frame_index"]
            if frame_index not in frame_cache:
                cap.set(cv2.CAP_PROP_POS_FRAMES, frame_index)
                ok, frame = cap.read()
                decoded = int(round(cap.get(cv2.CAP_PROP_POS_FRAMES))) - 1
                if not ok or decoded != frame_index:
                    raise RuntimeError(f"Frame seek mismatch: requested {frame_index}, got {decoded}")
                frame_cache[frame_index] = frame
            crop = crop_context(frame_cache[frame_index], record["box"])
            crops[blind_id] = crop
    finally:
        cap.release()

    (BLIND_ROOT / "crops").mkdir(parents=True)
    (BLIND_ROOT / "contact_sheets").mkdir()
    font_id = load_font(34)
    font_sheet = load_font(44)
    review_index = []
    key_rows = []
    sheet_count = (len(records) + PER_SHEET - 1) // PER_SHEET
    for index, record in enumerate(records, start=1):
        blind_id = record["blind_id"]
        crop = crops[blind_id]
        # Per-item image exposes only the blind number, never the source model or ID.
        banner = Image.new("RGB", (crop.width, 52), "white")
        ImageDraw.Draw(banner).text((10, 5), blind_id, fill="black", font=font_id)
        labelled = Image.new("RGB", (crop.width, crop.height + 52), "white")
        labelled.paste(banner, (0, 0)); labelled.paste(crop, (0, 52))
        labelled.save(BLIND_ROOT / "crops" / f"{blind_id}.jpg", quality=94)
        review_index.append({"blind_id": blind_id, "sheet": f"{record['sheet']:02d}",
                             "image_path": f"crops/{blind_id}.jpg"})
        key_rows.append({
            "blind_id": blind_id, "model": record["model"],
            "source_detection_id": record["source_detection_id"],
            "source_audit_csv": record["source_audit_csv"],
            "frame_index": record["frame_index"],
            "confidence": f"{record['confidence']:.6f}",
        })

    for sheet_number in range(1, sheet_count + 1):
        start = (sheet_number - 1) * PER_SHEET
        selected = records[start:start + PER_SHEET]
        rows = (len(selected) + COLS - 1) // COLS
        sheet = Image.new("RGB", (COLS * CELL_W, rows * CELL_H), "#d8d8d8")
        draw = ImageDraw.Draw(sheet)
        for offset, record in enumerate(selected):
            col, row_num = offset % COLS, offset // COLS
            x, y = col * CELL_W, row_num * CELL_H
            draw.rectangle((x, y, x + CELL_W - 1, y + CELL_H - 1), fill="white")
            blind_id = record["blind_id"]
            draw.text((x + 14, y + 5), blind_id, fill="black", font=font_sheet)
            crop = crops[blind_id]
            scale = min(CROP_W / crop.width, CROP_H / crop.height)
            resized = crop.resize((max(1, round(crop.width * scale)),
                                   max(1, round(crop.height * scale))), Image.Resampling.LANCZOS)
            px = x + (CELL_W - resized.width) // 2
            py = y + 48 + (CROP_H - resized.height) // 2
            sheet.paste(resized, (px, py))
        sheet.save(BLIND_ROOT / "contact_sheets" / f"sheet_{sheet_number:02d}.jpg", quality=94)

    with (BLIND_ROOT / "review_index.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=["blind_id", "sheet", "image_path"])
        writer.writeheader(); writer.writerows(review_index)
    (BLIND_ROOT / "REVIEW_INSTRUCTIONS.md").write_text(
        "# D-4 블라인드 육안 감사\n\n"
        "총 207건을 무작위 순서로 번호화했습니다. 접촉 시트는 시트당 최대 20건이며, "
        "빨간 사각형은 미매칭 검출 박스입니다.\n\n"
        "입력 파일 `responses.txt`에 시트별로 아래 세 항목의 번호만 적으세요. "
        "어느 항목에도 적지 않은 번호는 `보행자(GT 누락)`로 처리합니다.\n\n"
        "```text\n시트 01\n탑승자: 004, 017\n사람 아님: 006\n판단 불가: 012\n\n"
        "시트 02\n탑승자:\n사람 아님: 021\n판단 불가:\n```\n\n"
        "응답 적용은 `scripts/diagnostics/apply_d4_blind_review.py`로 수행하고, "
        "기존 자동 감사 CSV는 덮어쓰지 않습니다.\n",
        encoding="utf-8",
    )
    with MODEL_KEY.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(key_rows[0]))
        writer.writeheader(); writer.writerows(key_rows)
    print(f"blind review: {BLIND_ROOT}")
    print(f"contact sheets: {BLIND_ROOT / 'contact_sheets'} ({sheet_count} sheets)")
    print(f"model key (separate): {MODEL_KEY}")


if __name__ == "__main__":
    main()
