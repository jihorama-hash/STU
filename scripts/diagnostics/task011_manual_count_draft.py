"""TASK-011 원본 XLSX 수동 집계를 읽어 별도 초안과 검산표를 생성한다."""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import subprocess
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from zipfile import ZipFile
import xml.etree.ElementTree as ET

import yaml


NS = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
VEHICLE = "개선전후_차량교통량_집계표.xlsx"
PEDESTRIAN = "26-1125 무단횡단 비율 검토.xlsx"


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_sheet(path: Path, sheet: str = "sheet1") -> dict:
    """표준 라이브러리로 OOXML 값·수식·캐시를 읽는다. Excel은 실행하지 않는다."""
    with ZipFile(path) as archive:
        strings = []
        if "xl/sharedStrings.xml" in archive.namelist():
            root = ET.fromstring(archive.read("xl/sharedStrings.xml"))
            strings = ["".join(t.text or "" for t in n.findall(".//s:t", NS)) for n in root]
        root = ET.fromstring(archive.read(f"xl/worksheets/{sheet}.xml"))
        cells = {}
        for cell in root.findall("s:sheetData/s:row/s:c", NS):
            value_node = cell.find("s:v", NS)
            value = value_node.text if value_node is not None else None
            kind = cell.get("t")
            if kind == "s":
                value = strings[int(value)] if value is not None else None
            elif kind == "inlineStr":
                value = "".join(t.text or "" for t in cell.findall(".//s:t", NS))
            elif value is not None:
                value = Decimal(value)
            formula = cell.find("s:f", NS)
            cells[cell.get("r")] = {
                "value": value, "formula": formula.text if formula is not None else None
            }
        return cells


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--attachments", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    repo = Path(__file__).resolve().parents[2]
    sources = [args.attachments / VEHICLE, args.attachments / PEDESTRIAN,
               repo / "manifests/clips.yaml", repo / "manifests/clips_after.yaml",
               repo / "configs/before_after_v1.yaml", Path(__file__).resolve()]
    hashes = {str(p): sha256(p) for p in sources}
    cells = read_sheet(sources[0])
    ped = read_sheet(sources[1])

    def value(sheet: dict, cell: str):
        return sheet.get(cell, {}).get("value")

    def integer(sheet: dict, cell: str) -> int:
        number = value(sheet, cell)
        assert isinstance(number, Decimal) and number >= 0 and number == int(number), cell
        return int(number)

    manifests = {}
    for period, path in zip(("before", "after"), sources[2:4]):
        data = yaml.safe_load(path.read_text())
        manifests[period] = {c["clip_id"]: c for c in data["clips"] if c.get("status") != "superseded"}
    labels = ["남서(SW) 진입", "남서(SW) 진출", "북동(NE) 진입", "북동(NE) 진출",
              "동측(E) 진입", "동측(E) 진출"]
    columns = list("EFGHIJ")
    totals = {p: [0] * 6 for p in manifests}
    seconds = {p: Decimal(0) for p in manifests}
    clip_rows = []
    for row in range(2, 17):
        period = {"개선 전": "before", "개선 후": "after"}[value(cells, f"A{row}")]
        clip = value(cells, f"C{row}")
        duration = value(cells, f"D{row}")
        assert isinstance(duration, Decimal) and duration > 0
        manifest_clip = manifests[period][clip]
        canonical_duration = Decimal(str(manifest_clip.get("usable_duration_s", manifest_clip["duration_s"])))
        assert abs(duration - canonical_duration) < Decimal("0.000001"), clip
        counts = [integer(cells, f"{col}{row}") for col in columns]
        assert all(not cells[f"{col}{row}"]["formula"] for col in columns)
        date = (datetime(1899, 12, 30) + timedelta(days=integer(cells, f"B{row}"))).date().isoformat()
        clip_rows.append([period, date, clip, str(duration), str(canonical_duration),
                          str(duration - canonical_duration), *counts, sum(counts[::2]),
                          sum(counts[1::2]), 0, f"'{value(cells, 'A1') and '개선전후_차량교통량_집계표'}'!A{row}:K{row}",
                          value(cells, f"K{row}") or ""])
        seconds[period] += duration
        totals[period] = [a + b for a, b in zip(totals[period], counts)]
    for period in manifests:
        rows = [r for r in clip_rows if r[0] == period]
        assert len(rows) == len(manifests[period])
        assert {r[2] for r in rows} == set(manifests[period])
        assert len({r[2] for r in rows}) == len(rows)
    assert (sum(totals['before'][::2]), sum(totals['before'][1::2])) == (174, 168)
    assert (sum(totals['after'][::2]), sum(totals['after'][1::2])) == (164, 172)
    for cell, period in (("B19", "before"), ("C19", "after")):
        assert abs(value(cells, cell) - seconds[period]) < Decimal("0.000001")
    for row, total in zip(range(22, 28), totals['before']):
        assert integer(cells, f"B{row}") == total
        assert abs(value(cells, f"D{row}") - Decimal(total) * 60 / seconds['before']) < Decimal("0.0005")

    comparisons = []
    for index, label in enumerate(labels + ["共通3接近路 進入合計", "共通3接近路 退出合計"]):
        if index < 6:
            before, after = totals['before'][index], totals['after'][index]
        else:
            start = index - 6
            before, after = sum(totals['before'][start::2]), sum(totals['after'][start::2])
            label = ["공통 3접근로 진입 합계", "공통 3접근로 진출 합계"][start]
        before_rate = Decimal(before) * 60 / seconds['before']
        after_rate = Decimal(after) * 60 / seconds['after']
        change = (after_rate / before_rate - 1) * 100 if before_rate else None
        comparisons.append([label, before, after, str(seconds['before']), str(seconds['after']),
                            f"{before_rate:.9f}", f"{after_rate:.9f}",
                            f"{after_rate - before_rate:.9f}", f"{change:.9f}" if change is not None else "PENDING_VERIFICATION"])

    # 오후 영역만 계산한다. 오전 셀과 별도 동측 35명은 분자·분모에 넣지 않는다.
    assert value(ped, "A4") == "오후"
    for cell in ("C4", "C5"):
        terms = ped[cell]["formula"].split("+")
        assert sum(int(t) for t in terms) == integer(ped, cell)
    assert integer(ped, "C4") + integer(ped, "C5") == integer(ped, "C6") == 71
    assert integer(ped, "E4") + integer(ped, "E5") == integer(ped, "E6") == 11
    assert ped['C6']['formula'] == 'SUM(C4:C5)' and ped['E6']['formula'] == 'SUM(E4:E5)'
    assert ped['E8']['formula'] == 'E6/C6'
    assert abs(value(ped, "E8") - Decimal(11) / 71) < Decimal("1e-15")
    assert (integer(ped, "C4"), integer(ped, "E4"), integer(ped, "C5"), integer(ped, "E5"), integer(ped, "E10")) == (66, 10, 5, 1, 35)
    for path in sources:
        assert sha256(path) == hashes[str(path)], f"入力変更: {path}"
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    generated = datetime.now(timezone.utc).isoformat()
    meta = {"generated_at_utc": generated,
            "code_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip(),
            "working_tree_status": subprocess.check_output(["git", "status", "--porcelain"], cwd=repo, text=True).splitlines(),
            "inputs_sha256": hashes, "config_use": "설정 변경·파이프라인 실행 없음; 자동값 참고 출처만 읽음",
            "coordinate_system": "not_applicable", "units": ["vehicle", "person", "second", "vehicle/minute", "percent"],
            "review_status": "draft", "verification": "원본 셀·수식 캐시·합계·manifest 대조; 영상 재계수 없음"}

    def write(name: str, text: str) -> None:
        path = output / name
        with path.open('x', encoding='utf-8-sig' if name.endswith('.csv') else 'utf-8', newline='') as stream:
            stream.write(text)
        with (output / f"{name}.meta.json").open('x', encoding='utf-8') as stream:
            json.dump({**meta, "artifact": name, "artifact_sha256": sha256(path)}, stream, ensure_ascii=False, indent=2)

    def csv_text(header: list, rows: list) -> str:
        stream = io.StringIO(newline='')
        writer = csv.writer(stream)
        writer.writerow(header)
        writer.writerows(rows)
        return stream.getvalue()

    write('vehicle_by_clip_audit.csv', csv_text(
        ['period', 'survey_date', 'clip_id', 'xlsx_usable_seconds', 'manifest_usable_seconds', 'difference_seconds',
         'sw_entry', 'sw_exit', 'ne_entry', 'ne_exit', 'e_entry', 'e_exit', 'entry_total', 'exit_total',
         'blank_count_cells', 'source_cells', 'source_note'], clip_rows))
    write('vehicle_before_after_comparison.csv', csv_text(
        ['approach_direction', 'before_manual_vehicles', 'after_manual_vehicles', 'before_seconds', 'after_seconds',
         'before_vehicles_per_min', 'after_vehicles_per_min', 'difference_vehicles_per_min', 'change_percent'], comparisons))
    ped_rows = [
        ['오후', value(ped, 'B4'), 66, 10, '', 'Sheet1!B4:E4', '남서·동북 구역 표시값의 구성항목'],
        ['오후', value(ped, 'B5'), 5, 1, '', 'Sheet1!B5:E5', '남서·동북 구역 표시값의 구성항목'],
        ['오후', '남서·동북 두 구역 표시 합계', 71, 11, '', 'Sheet1!C6,E6,E8', '11/71=15.5%; 전체 무단횡단율 아님'],
        ['오후 별도 항목', value(ped, 'B10'), '', '', 35, 'Sheet1!B10,E10', '집계 단위·A1/A2·시설 대응 미확정; 비율 미산출']]
    write('pedestrian_afternoon_source.csv', csv_text(
        ['source_period', 'source_label', 'crosswalk_pedestrians', 'jaywalking_pedestrians', 'separate_source_value', 'source_cells', 'scope_note'], ped_rows))
    # 방향별 자동 참고표의 합은 107/165로 전체 자동 기준값 113/173과 다르므로 별도 보존한다.
    config = yaml.safe_load(sources[4].read_text())
    auto_rows = [[value(cells, f'A{r}'), integer(cells, f'B{r}'), integer(cells, f'C{r}'),
                  f'차량 XLSX!A{r}:C{r}', '방향別参考; 전체 자동값과 범위 일치 미확인'] for r in range(34, 37)]
    auto_rows.append(['방향별 참고값의 산술합', sum(r[1] for r in auto_rows), sum(r[2] for r in auto_rows),
                      '차량 XLSX!B34:C36', '107/165; 113/173과 대체·결합 금지'])
    auto_rows.append(['기존 Codex 자동 기준값', 113, 173, 'configs/before_after_v1.yaml 및 사용자 지정', '별도 참고만; 수동표 계산 제외'])
    assert '113' in sources[4].read_text() and '173' in sources[4].read_text()
    write('automatic_reference_only.csv', csv_text(['reference_scope', 'entry', 'exit', 'source', 'note'], auto_rows))

    report = [
        '# TASK-011 수동 집계 전후 비교 초안', '',
        '- 작성 기준일: 2026-11-26. 원본 XLSX를 직접 읽은 집계 정리 초안이며 영상 재계수·인과효과 검증은 하지 않았다.',
        '- 개선 전 수동 진입 **174대**, 진출 **168대** / 개선 후 수동 진입 **164대**, 진출 **172대**. 사용자 검산 기준과 모두 일치한다.',
        '- 공통 접근로 남서(SW)·북동(NE)·동측(E)의 시기별 합계를 사용했다. 영상별 일대일 대응·영상별 증감률 평균은 사용하지 않았다.', '',
        '## 1. 입력 및 추적성', '',
        f'- WSL 원본 폴더: `{args.attachments}`',
        '- Windows 원본 폴더: `C:\\Users\\Jiho\\.aside\\u\\0\\sessions\\2026-11-25_0h74eoXWKh4T62H5\\attachments\\`',
        '- XLSX(OOXML)를 읽기 전용으로 해석했다. 입력 수식은 실행하지 않고 구성 수의 합·캐시값을 별도 계산해 대조했다.',
        '- 모든 입력과 생성 스크립트의 SHA-256은 아래 및 각 산출물의 `.meta.json`에 기록했다.', '',
        '| 입력 | SHA-256 |', '|---|---|']
    report += [f'| `{p}` | `{hashes[str(p)]}` |' for p in sources]
    report += ['', '## 2. 영상별 빈칸·합계·관측시간 검산', '',
               '- 차량 시트 `개선전후_차량교통량_집계표!A2:K16`: 개선 전 8개·개선 후 7개 고유 영상, 집계 90셀(E2:J16)의 빈칸 0개. 0대는 실제 입력값이며 결측 대체가 아니다.',
               '- 아래 시기별 진입/진출은 각각 SW·NE·E의 합이다. 세 접근로의 공통 관측시간을 각 방향에 적용하며 시간에 3을 곱하지 않는다.', '',
               '| 시기 | 영상 | 유효 관측(초) | 진입 합계(대) | 진출 합계(대) | 빈 집계 셀 |', '|---|---|---:|---:|---:|---:|']
    report += [f"| {'전' if r[0] == 'before' else '후'} | {r[2]} | {Decimal(r[3]):.6f} | {r[12]} | {r[13]} | {r[14]} |" for r in clip_rows]
    report += ['', f"- 개선 전 합계 **{seconds['before']:.6f}초 = {seconds['before']/60:.9f}분** (2026-06-11).",
               f"- 개선 후 합계 **{seconds['after']:.6f}초 = {seconds['after']/60:.9f}분** (2026-11-24).",
               '- XLSX B19/C19 합계 및 manifest의 영상별 유효시간과 0.000001초 이내 일치한다. 개선 후 manifest 요약 1822.954초와 영상별 합계의 0.000466초 차이는 표시 반올림이며, 계산에는 영상별 합계를 사용했다.',
               '- 개선 전 DJI_0483은 157.023533초, DJI_0488은 119.185733초만 사용하며 이동·착륙 구간을 제외한다. `DJI_0483_Cut`은 superseded이므로 이중 산입하지 않았다.',
               '- 개선 전후 클립 사이 미관측 공백은 분모에서 제외한다. 특히 개선 후 DJI_0605–DJI_0607 사이 215.689초는 포함하지 않는다. 개선 후 전체 구간 사용 판단은 manifest상 시작·중간·끝 프레임 표본 검수에 한정된다.',
               '- 원본 비교표 B22:B27의 개선 전 합계와 D22:D27의 분당 값(소수 셋째 자리 반올림)을 재계산값과 대조해 일치했다.',
               '- 원본 하단 C22:C27(개선 후 합계), E22:G27(개선 후 분당·차이·증감률)은 각각 6셀, 총 24셀 빈칸이다. 원본 오류나 0대로 처리하지 않고 이번 초안에서 새로 계산했다.', '',
               '## 3. 공통 접근로 수동 차량 비교', '',
               r'- 계산식: $T_p=\sum_i t_{p,i}/60$, $q_{p,a,d}=\sum_i N_{p,i,a,d}/T_p$ (대/분).',
               r'- 차이: $\Delta q=q_{after}-q_{before}$, 증감률: $(q_{after}/q_{before}-1)\times100$ (%). 반올림 전 값으로 계산한다.',
               '- 진입·진출은 별개 통과량이다. 둘을 합쳐 차량 대수나 고유 차량 수로 보고하지 않는다.', '',
               '| 접근로·방향 | 개선 전(대) | 개선 후(대) | 전(대/분) | 후(대/분) | 차이(대/분) | 증감률(%) |',
               '|---|---:|---:|---:|---:|---:|---:|']
    report += [f'| {r[0]} | {r[1]} | {r[2]} | {float(r[5]):.3f} | {float(r[6]):.3f} | {float(r[7]):+.3f} | {float(r[8]):+.2f} |' for r in comparisons]
    report += ['', '- 위 수치는 조사된 시간의 통과량 차이를 기술한다. 표본 두 시기의 차이를 개선공사의 인과효과·안전성 변화로 확정하지 않는다.', '',
               '## 4. 개선 후 보행 원자료 — 오후만', '',
               f'- 출처: `{PEDESTRIAN}`, `Sheet1`. 오전 영역(A13:E19)은 계산·합계에서 제외했다. Sheet2에는 셀 값이 없다.',
               '- 오후 원문은 A4의 “오후”, A5의 “12”로 표시돼 있다. 파일명 26-1125를 촬영일로 간주하지 않으며, 사용자 지정에 따라 이번 개선 후 영상의 오후 계수로만 다룬다.', '',
               '| 원문 구역 | 총 횡단보도 보행자 | 무단횡단 보행자 | 원문 위치·해석 |', '|---|---:|---:|---|',
               '| 남서측 횡단보도 | 66명 | 10명 | C4=`22+34+5+5`, E4=10 |',
               '| 동북측 횡단보도 | 5명 | 1명 | C5=`3+1+1`, E5=1 |',
               '| 남서·동북 두 구역 표시 합계 | 71명 | 11명 | C6/E6; E8=`E6/C6`=15.492957…% → **15.5%** |',
               '| 동측 횡단보도X | 미확정 | 미확정 | B10/E10의 별도 값 **35명**; E열에 적혔다는 이유로 무단횡단 분자로 확정하지 않음 |', '',
               '- **11/71=15.5%는 남서·동북 두 구역의 시트 표시값이다. 전체 무단횡단율은 산출하지 않았다.** 동측 35명을 분모·분자에 합산하지 않았다.',
               '- 원문 판정 기준(B24:B25): “횡단보도 양쪽 2.0m 유효보도폭”, “횡단보도 길이 50% 통과시 횡단보도 이용”. 별도 기준을 추가하지 않았다.',
               '- 보행 시트에는 영상별 계수·관측 시작/종료·시간이 없으므로 영상별 보행 빈칸 검산과 7개 영상 전체 포괄 여부는 이 파일만으로 검증할 수 없다. 보행 분당 값·전후 비율 비교는 계산하지 않았다.', '',
               '## 5. 기존 자동 차량값 — 별도 참고', '',
               '- 기존 Codex 개선 전 자동값 **진입 113회·진출 173회**는 사용자 지정 및 `configs/before_after_v1.yaml`의 회귀 기준값이다. 모든 수동 비교 계산에서 제외했다.',
               '- 차량 XLSX A34:C36의 방향별 자동 참고는 SW 38/84, NE 46/49, E 23/32(진입/진출)로, 산술합은 **107/165**다. 전체 자동 기준값 113/173과 집계 범위·중복제거 단계의 일치 여부가 미확정이므로 서로 대체하지 않았다.',
               '- 자동값과 수동값의 차이에 대한 검출·추적 오차 원인 진단은 이번 범위에서 수행하지 않았다.', '',
               '## 6. 미확정 항목과 적용 한계', '',
               '- 동측 횡단보도X 35명의 집계 단위, 대상 범위, A1/A2 대응, 개선 전 시설 대응: **PENDING_VERIFICATION**.',
               '- 보행 오후 집계의 영상별·시간별 상세와 7개 영상 전체 포괄 여부: **PENDING_VERIFICATION**. 남서·동북 원문 구역명을 차량 기준선·개선 전 시설과 자동 대응시키지 않았다.',
               '- 수동 집계가 실제 영상을 빠짐없이 정확히 반영하는지는 재계수하지 않았다. 관측시간은 원본 XLSX와 현 manifest의 교차검산이다.',
               '- 입력의 날짜·자료 구분을 유지했다. 개선 전 보행 자료는 이번 입력에 없으므로 전후 보행 변화나 전체 무단횡단율은 산출하지 않았다.',
               '- PET 계산, GPU 실행, ROI·설정 수정, 커밋·push는 수행하지 않았다. 기존 결과·원본 및 프로젝트 상태 문서는 수정하지 않았다.', '',
               '## 7. 생성 파일', '',
               '- `report.md`: 이 초안.',
               '- `vehicle_before_after_comparison.csv`: 공통 3접근로 6방향 및 진입/진출 별도 합계.',
               '- `vehicle_by_clip_audit.csv`: 영상별 90셀 집계·관측시간·합계·출처 셀 검산.',
               '- `pedestrian_afternoon_source.csv`: 오후 원문 구분을 유지한 보행 집계.',
               '- `automatic_reference_only.csv`: 수동 계산에서 분리한 자동 참고값.',
               '- 각 파일에 `.meta.json`: 입력 해시, 생성시각, 코드 커밋·작업트리 상태, 단위·검토 상태.',
               '- 재현 스크립트: `scripts/diagnostics/task011_manual_count_draft.py`. 출력 폴더가 이미 존재하면 중단하며 덮어쓰지 않는다.', '']
    write('report.md', '\n'.join(report))
    for path in sources:
        assert sha256(path) == hashes[str(path)], path
    print(output)
    for row in comparisons:
        print(row[0], row[1], row[2], row[5], row[6], row[8])


if __name__ == '__main__':
    main()
