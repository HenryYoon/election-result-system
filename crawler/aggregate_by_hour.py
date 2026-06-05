"""
crawler/aggregate_by_hour.py
특정 일차/폴더의 시간대별 투표소 집계를 관내/관외 시트로 정리.

행=투표소(도시·시군구·읍면동·투표소), 열=7시~18시 누계값. 관내/관외 시트 분리.

실행: python -m crawler.aggregate_by_hour <date_code> <folder_name> <out_path>
예:   python -m crawler.aggregate_by_hour 2 2026_05_30_18_00 data/2일차_시간대별_집계.xlsx
"""

from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

from crawler.export_excel import HOURS, KEY_OUT, KEY_SRC, SUFFIX_BY_HOUR, VALUE_COL
from shared.config import settings


def _load(folder: Path, hour: int) -> pd.DataFrame:
    df = pd.read_csv(folder / SUFFIX_BY_HOUR[hour] / "csv" / "전체지역.csv", dtype=str)
    name = df["사전투표소명"]
    return df[name.notna() & (name.astype(str).str.strip() != "")].copy()


def _build(folder: Path, kind: str) -> pd.DataFrame:
    vcol = VALUE_COL[kind]
    merged: pd.DataFrame | None = None
    for h in HOURS:
        df = _load(folder, h)
        part = df[KEY_SRC].copy()
        part[f"{h}시"] = pd.to_numeric(
            df[vcol].astype(str).str.replace(",", "", regex=False), errors="coerce"
        ).astype("Int64")
        part = part.drop_duplicates(subset=KEY_SRC)
        merged = part if merged is None else merged.merge(part, on=KEY_SRC, how="outer")
    merged = merged.rename(columns=dict(zip(KEY_SRC, KEY_OUT)))
    return merged.sort_values(KEY_OUT).reset_index(drop=True)


def main() -> None:
    date_code = sys.argv[1] if len(sys.argv) > 1 else "2"
    folder_name = sys.argv[2] if len(sys.argv) > 2 else "2026_05_30_18_00"
    out = Path(sys.argv[3]) if len(sys.argv) > 3 else settings.data_dir / "2일차_시간대별_집계.xlsx"

    folder = settings.data_dir / f"d{date_code}" / folder_name
    if not (folder / SUFFIX_BY_HOUR[18] / "csv" / "전체지역.csv").exists():
        raise SystemExit(f"18시 누계 데이터 없음: {folder}")

    out.parent.mkdir(parents=True, exist_ok=True)
    with pd.ExcelWriter(out, engine="openpyxl") as w:
        for kind in ("관내", "관외"):
            f = _build(folder, kind)
            f.to_excel(w, sheet_name=kind, index=False)
            totals = {f"{h}시": int(f[f"{h}시"].sum()) for h in HOURS}
            print(f"[{kind}] {len(f):,}행 × {len(f.columns)}열")
            print(f"  시간대별 전국합계: {totals}")
    print(f"\n생성: {out}")


if __name__ == "__main__":
    main()
