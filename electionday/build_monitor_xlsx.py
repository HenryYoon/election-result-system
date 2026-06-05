"""
electionday/build_monitor_xlsx.py
선거일 투표상황 조작감시 통합 엑셀 생성 (사전투표 export_excel.py와 동일 철학).

구조:
  - 시트 = 시간대(7시~18시)
  - 키 컬럼: 시도 | 구시군  (투표소_전국 순서로 정렬)
  - 시각 컬럼: 스크랩 시각(MM-DD HH:MM)마다 그 시간대의 '선거일투표' 값
  - 말미 '조작 여부' 수식:
      =IF(MAX(범위)<>MIN(범위), "⚠변동 "&(MAX-MIN), "이상 무")
    → 같은 시간대 누계가 스크랩 시각에 따라 바뀌면(사후정정·조작) 탐지

데이터 출처: data/electionday/<YYYY_MM_DD_HH_MM>/<N시>/html/<시도>.html (보존 원본)
재수집 없이 보존 HTML만으로 전 이력 재구성 가능.

실행:
    python -m electionday.build_monitor_xlsx
"""
from __future__ import annotations

import glob
import os
import re

import pandas as pd
from openpyxl import Workbook, load_workbook
from openpyxl.utils import get_column_letter

from electionday.electionday_client import CITY_CODES, _parse
from electionday.scrape_electionday import OUT_DIR, ORDER_FILE, START_HOUR, END_HOUR

MONITOR_XLSX = OUT_DIR / "투표상황_조작감시_20260603.xlsx"

KEY_COLS = ["시도", "구시군"]
N_KEYS = len(KEY_COLS)
FIRST_TIME_COL = N_KEYS + 1   # 시각 컬럼 시작 (C열)
FLAG_HEADER = "조작 여부"


def _order_pairs() -> list[tuple]:
    df = pd.read_excel(ORDER_FILE, usecols=["시도", "시군구"])
    return list(df.drop_duplicates().itertuples(index=False, name=None))


def _scrape_label(folder_name: str) -> str:
    """'2026_06_03_14_29' → '06-03 14:29'."""
    m = re.match(r"\d{4}_(\d{2})_(\d{2})_(\d{2})_(\d{2})", folder_name)
    return f"{m.group(1)}-{m.group(2)} {m.group(3)}:{m.group(4)}" if m else folder_name


def _votes_from_html_dir(html_dir: str) -> dict[tuple, int]:
    """한 스냅샷의 (시도,구시군)->선거일투표."""
    out: dict[tuple, int] = {}
    for sd in CITY_CODES.values():
        p = os.path.join(html_dir, f"{sd}.html")
        if not os.path.exists(p):
            continue
        for r in _parse(open(p, encoding="utf-8").read(), sd):
            out[(sd, r["구시군"])] = int(r["선거일투표"] or 0)
    return out


def _snapshots_for_hour(hour: int) -> list[tuple[str, str]]:
    """해당 시간대의 (스크랩라벨, html_dir) 목록 — 시각 오름차순, 라벨 중복 제거."""
    dirs = sorted(glob.glob(str(OUT_DIR / f"2026_*/{hour}시/html")))
    seen, out = set(), []
    for d in dirs:
        folder = d.split("/")[-3]
        label = _scrape_label(folder)
        if label in seen:
            continue
        seen.add(label)
        out.append((label, d))
    return out


def build() -> None:
    order = _order_pairs()
    wb = Workbook()
    wb.remove(wb.active)

    for hour in range(START_HOUR, END_HOUR + 1):
        ws = wb.create_sheet(title=f"{hour}시")
        for i, h in enumerate(KEY_COLS, start=1):
            ws.cell(1, i).value = h

        snaps = _snapshots_for_hour(hour)
        if not snaps:
            ws.cell(1, FIRST_TIME_COL).value = FLAG_HEADER
            continue

        # 키 행: 투표소_전국 순서
        row_of = {}
        for r, key in enumerate(order, start=2):
            ws.cell(r, 1).value = key[0]
            ws.cell(r, 2).value = key[1]
            row_of[key] = r

        # 시각 컬럼들
        col = FIRST_TIME_COL
        for label, html_dir in snaps:
            votes = _votes_from_html_dir(html_dir)
            if sum(votes.values()) == 0:  # 미발표 placeholder 제외
                continue
            ws.cell(1, col).value = label
            for key, v in votes.items():
                r = row_of.get(key)
                if r is None:
                    r = ws.max_row + 1
                    ws.cell(r, 1).value, ws.cell(r, 2).value = key
                    row_of[key] = r
                ws.cell(r, col).value = v
            col += 1

        # 조작여부 수식
        last_time_col = col - 1
        flag_col = last_time_col + 1
        ws.cell(1, flag_col).value = FLAG_HEADER
        if last_time_col >= FIRST_TIME_COL:
            start = get_column_letter(FIRST_TIME_COL)
            end = get_column_letter(last_time_col)
            for r in range(2, ws.max_row + 1):
                if ws.cell(r, 1).value in (None, ""):
                    continue
                rng = f"{start}{r}:{end}{r}"
                ws.cell(r, flag_col).value = (
                    f'=IF(MAX({rng})<>MIN({rng}), "⚠변동 "&(MAX({rng})-MIN({rng})), "이상 무")'
                )
        n_cols = last_time_col - FIRST_TIME_COL + 1
        print(f"  {hour}시: 스크랩시각 {n_cols}개 컬럼, {len(row_of)}구시군")

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    wb.save(MONITOR_XLSX)
    print(f"\n생성 → {MONITOR_XLSX}")


def _existing_labels(ws) -> set:
    return {
        ws.cell(1, c).value
        for c in range(FIRST_TIME_COL, ws.max_column + 1)
        if ws.cell(1, c).value and ws.cell(1, c).value != FLAG_HEADER
    }


def _rewrite_flags(ws, last_time_col: int) -> None:
    flag_col = last_time_col + 1
    ws.cell(1, flag_col).value = FLAG_HEADER
    start, end = get_column_letter(FIRST_TIME_COL), get_column_letter(last_time_col)
    for r in range(2, ws.max_row + 1):
        if ws.cell(r, 1).value in (None, ""):
            continue
        rng = f"{start}{r}:{end}{r}"
        ws.cell(r, flag_col).value = (
            f'=IF(MAX({rng})<>MIN({rng}), "⚠변동 "&(MAX({rng})-MIN({rng})), "이상 무")'
        )


def append_snapshot(time_code: str, html_dir: str, when_label: str) -> bool:
    """한 시간대의 한 스크랩 스냅샷을 조작감시 엑셀에 컬럼으로 추가(증분).

    이미 있는 시각 라벨이면 스킵. 추가했으면 True.
    매 사이클 호출 → 사전투표 append_cycle과 동일한 증분 누적.
    """
    hour = int(time_code)
    votes = _votes_from_html_dir(html_dir)
    if not votes or sum(votes.values()) == 0:
        return False

    if MONITOR_XLSX.exists():
        wb = load_workbook(MONITOR_XLSX)
    else:
        wb = Workbook()
        wb.remove(wb.active)

    title = f"{hour}시"
    if title not in wb.sheetnames:
        ws = wb.create_sheet(title=title)
        for i, h in enumerate(KEY_COLS, start=1):
            ws.cell(1, i).value = h
        for r, key in enumerate(_order_pairs(), start=2):
            ws.cell(r, 1).value, ws.cell(r, 2).value = key
    ws = wb[title]

    if when_label in _existing_labels(ws):
        return False

    # 키→행
    row_of = {}
    for r in range(2, ws.max_row + 1):
        k = (ws.cell(r, 1).value, ws.cell(r, 2).value)
        if k[0]:
            row_of[k] = r

    # 새 컬럼 = 기존 조작여부 자리(있으면 거기), 없으면 끝
    flag_col = None
    for c in range(FIRST_TIME_COL, ws.max_column + 1):
        if ws.cell(1, c).value == FLAG_HEADER:
            flag_col = c
            break
    col = flag_col if flag_col else max(ws.max_column + 1, FIRST_TIME_COL)

    ws.cell(1, col).value = when_label
    for key, v in votes.items():
        r = row_of.get(key)
        if r is None:
            r = ws.max_row + 1
            ws.cell(r, 1).value, ws.cell(r, 2).value = key
            row_of[key] = r
        ws.cell(r, col).value = v

    _rewrite_flags(ws, col)
    # 시트 시간대순 정렬
    wb._sheets.sort(key=lambda s: int(s.title.rstrip("시")) if s.title.rstrip("시").isdigit() else 99)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    wb.save(MONITOR_XLSX)
    return True


if __name__ == "__main__":
    build()
