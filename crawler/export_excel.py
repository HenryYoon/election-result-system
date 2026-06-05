"""
crawler/export_excel.py
d1/d2 수집 결과를 일차별·관내/관외별 '통합' 엑셀에 시각 컬럼으로 append.

통합 파일 포맷 (사전투표_{n}일차_통합_{관내|관외}.xlsx):
  - 시트: 7시 ~ 18시 (12개, 누계 시간대)
  - 컬럼: 도시 | 시군구 | 읍면동 | 투표소 | {MM-DD HH:MM ...스크래핑 시각} | 조작 여부
  - '조작 여부' 셀은 수식:
      =IF(MAX(E{r}:{end}{r})<>MIN(E{r}:{end}{r}), "⚠변동 "&(MAX-MIN), "이상 무")

핵심:
  - 행 순서가 통합 파일과 원본 CSV가 다르므로, 값은 반드시 키(도시·시군구·읍면동·투표소)
    매칭으로 채운다(위치 append 금지).
  - 헤더에 이미 있는 시각은 스킵(멱등). 새 완전 폴더의 시각만 조작여부 왼쪽에 삽입.
  - 통합 파일이 없으면(2일차 최초) 1일차와 동일 포맷으로 신규 생성.

직접 실행(일회성):  python -m crawler.export_excel
"""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path

import pandas as pd
from openpyxl import Workbook, load_workbook
from openpyxl.utils import get_column_letter

from shared.config import settings


# 시간(정시) → 누계 시간대 폴더명. time_codes_until/time_suffix 규칙과 동일.
SUFFIX_BY_HOUR = {
    7: "07시", 8: "07~08시", 9: "07~09시", 10: "07~10시",
    11: "07~11시", 12: "07~12시", 13: "07~13시", 14: "07~14시",
    15: "07~15시", 16: "07~16시", 17: "07~17시", 18: "07~18시",
}
HOURS = sorted(SUFFIX_BY_HOUR)

KEY_SRC = ["시도명", "구군명", "읍면동명", "사전투표소명"]
KEY_OUT = ["도시", "시군구", "읍면동", "투표소"]
N_KEYS = len(KEY_OUT)              # 키 컬럼 수 (A~D)
FIRST_TIME_COL = N_KEYS + 1        # 첫 시각 컬럼 = E (1-based 5)
VALUE_COL = {"관내": "관내사전투표자수", "관외": "관외사전투표자수"}
FLAG_HEADER = "조작 여부"

# 통합 파일 경로. 기본은 프로젝트 루트. 컨테이너에선 WORKBOOK_DIR로 마운트 경로 지정.
WB_DIR = Path(os.environ.get("WORKBOOK_DIR", str(settings.base_dir)))


def workbook_path(date_code: str, kind: str) -> Path:
    n = "1" if str(date_code) == "1" else "2"
    return WB_DIR / f"사전투표_{n}일차_통합_{kind}.xlsx"


def _csv_path(folder: Path, hour: int) -> Path:
    return folder / SUFFIX_BY_HOUR[hour] / "csv" / "전체지역.csv"


def _scrape_time_label(folder_name: str) -> str:
    """폴더명 2026_05_30_07_47 → 'MM-DD HH:MM' 컬럼 머리글."""
    return datetime.strptime(folder_name, "%Y_%m_%d_%H_%M").strftime("%m-%d %H:%M")


def _to_int(value) -> int | None:
    """'1,485' → 1485. 빈값/결측은 None."""
    s = str(value).replace(",", "").strip()
    if s in ("", "nan", "None", "<NA>"):
        return None
    try:
        return int(float(s))
    except ValueError:
        return None


def _all_folders(date_code: str) -> list[Path]:
    """d{n} 아래 모든 스크래핑 폴더(시각순)."""
    base = settings.data_dir / f"d{date_code}"
    if not base.exists():
        return []
    return sorted(p for p in base.iterdir() if p.is_dir())


def _folders_with_hour(date_code: str, hour: int) -> list[Path]:
    """해당 시간대 전체지역.csv가 존재하는 폴더만(시각순).
    완전 폴더(12시간대 전부) 제약 없음 → 시트마다 컬럼 수가 다를 수 있다."""
    return [f for f in _all_folders(date_code) if _csv_path(f, hour).exists()]


def _read_value_map(folder: Path, hour: int, kind: str) -> dict[tuple, int | None]:
    """한 폴더·시간대·관내|관외 → {(도시,시군구,읍면동,투표소): 값}. 합계행 제외."""
    df = pd.read_csv(_csv_path(folder, hour), dtype=str)
    name = df["사전투표소명"]
    df = df[name.notna() & (name.astype(str).str.strip() != "")]
    out: dict[tuple, int | None] = {}
    vcol = VALUE_COL[kind]
    for _, row in df.iterrows():
        key = tuple(str(row[k]).strip() for k in KEY_SRC)
        out[key] = _to_int(row[vcol])
    return out


# ----- openpyxl 시트 조작 -----

def _existing_time_labels(ws) -> set[str]:
    """시트 헤더(E열~조작여부 직전)의 시각 라벨 집합."""
    labels = set()
    for c in range(FIRST_TIME_COL, ws.max_column + 1):
        v = ws.cell(1, c).value
        if v == FLAG_HEADER or v is None:
            continue
        labels.add(str(v))
    return labels


def _flag_col_index(ws) -> int | None:
    for c in range(1, ws.max_column + 1):
        if ws.cell(1, c).value == FLAG_HEADER:
            return c
    return None


def _row_key_map(ws) -> dict[tuple, int]:
    """시트의 키(A~D) → 행번호(2-based)."""
    m: dict[tuple, int] = {}
    for r in range(2, ws.max_row + 1):
        key = tuple(
            ("" if ws.cell(r, c).value is None else str(ws.cell(r, c).value).strip())
            for c in range(1, N_KEYS + 1)
        )
        if any(key):
            m.setdefault(key, r)
    return m


def _write_flag_formulas(ws, last_time_col: int) -> None:
    """조작여부 열을 last_time_col 바로 오른쪽으로 두고, 모든 데이터 행에 수식 기입."""
    flag_col = last_time_col + 1
    ws.cell(1, flag_col).value = FLAG_HEADER
    start = get_column_letter(FIRST_TIME_COL)
    end = get_column_letter(last_time_col)
    for r in range(2, ws.max_row + 1):
        # 키가 빈 행은 건너뜀
        if all(ws.cell(r, c).value in (None, "") for c in range(1, N_KEYS + 1)):
            continue
        rng = f"{start}{r}:{end}{r}"
        ws.cell(r, flag_col).value = (
            f'=IF(MAX({rng})<>MIN({rng}), "⚠변동 "&(MAX({rng})-MIN({rng})), "이상 무")'
        )


def _ensure_workbook(path: Path, date_code: str, kind: str):
    """통합 파일이 없으면 포맷대로 신규 생성(키4열 + 조작여부 헤더, 시각은 append에서).
    시트별 키 행은 그 시간대 데이터가 있는 첫 폴더 CSV에서 추출(시트마다 다를 수 있음)."""
    if path.exists():
        return load_workbook(path)

    wb = Workbook()
    wb.remove(wb.active)
    for hour in HOURS:
        ws = wb.create_sheet(title=f"{hour}시")
        for i, h in enumerate(KEY_OUT, start=1):
            ws.cell(1, i).value = h
        ws.cell(1, FIRST_TIME_COL).value = FLAG_HEADER
        hour_folders = _folders_with_hour(date_code, hour)
        if hour_folders:  # 키 행 채우기 (해당 시간대 첫 폴더 기준)
            vmap = _read_value_map(hour_folders[0], hour, kind)
            for r, key in enumerate(sorted(vmap.keys()), start=2):
                for ci, val in enumerate(key, start=1):
                    ws.cell(r, ci).value = val
    return wb


def append_cycle(date_code: str, kind: str) -> int:
    """각 시트(시간대)마다, 그 시간대 CSV가 있는 폴더의 시각을 컬럼으로 append.
    완전 폴더 제약 없음 → 시트마다 컬럼 수가 다를 수 있다. 추가한 시각 컬럼 총수 반환."""
    path = workbook_path(date_code, kind)
    if not _all_folders(date_code):
        print(f"[d{date_code} {kind}] 데이터 폴더 없음 → 스킵")
        return 0

    wb = _ensure_workbook(path, date_code, kind)
    added_total = 0

    for hour in HOURS:
        ws = wb[f"{hour}시"]
        existing = _existing_time_labels(ws)
        # 이 시간대 데이터가 있는 폴더 중 아직 헤더에 없는 시각만
        new_folders = [
            f for f in _folders_with_hour(date_code, hour)
            if _scrape_time_label(f.name) not in existing
        ]
        if not new_folders:
            continue

        key_to_row = _row_key_map(ws)
        flag_col = _flag_col_index(ws)
        # 새 시각 컬럼이 들어갈 시작 위치 = 조작여부 자리(있으면 그 자리부터 밀어쓰기)
        insert_at = flag_col if flag_col else ws.max_column + 1

        col = insert_at
        for folder in new_folders:
            vmap = _read_value_map(folder, hour, kind)
            # 미발표 시점 placeholder(전국 합계 0) 컬럼은 제외 → 조작여부 오탐 방지
            if sum(v for v in vmap.values() if v) == 0:
                continue
            label = _scrape_time_label(folder.name)
            ws.cell(1, col).value = label
            for key, val in vmap.items():
                r = key_to_row.get(key)
                if r is None:  # 통합 파일에 없던 신규 투표소 → 맨 아래 추가
                    r = ws.max_row + 1
                    for ci, kv in enumerate(key, start=1):
                        ws.cell(r, ci).value = kv
                    key_to_row[key] = r
                ws.cell(r, col).value = val
            col += 1
            added_total += 1

        last_time_col = col - 1
        _write_flag_formulas(ws, last_time_col)

    if added_total:
        wb.save(path)
        print(f"[d{date_code} {kind}] 시각 컬럼 {added_total}개 추가(시트 합계) → {path.name}")
    else:
        print(f"[d{date_code} {kind}] 추가할 새 시각 없음 (변경 없음)")
    return added_total


def main() -> None:
    for dc in ("1", "2"):
        for kind in ("관내", "관외"):
            append_cycle(dc, kind)


if __name__ == "__main__":
    main()
