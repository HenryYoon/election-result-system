"""
electionday/backfill_from_html.py
보존된 원본 HTML을 재파싱해 취합 엑셀을 처음부터 재생성한다.

용도: 파싱 로직 수정 후, 재수집 없이 과거 시간대 데이터를 올바른 값으로 복원.
각 시간대(N시)는 '가장 최신 스냅샷'의 HTML을 사용(= 그 시간대의 최종 확정값).

실행:
    python -m electionday.backfill_from_html
"""
from __future__ import annotations

import glob
import os
import re

import pandas as pd

from electionday.electionday_client import CITY_CODES, _parse
from electionday.scrape_electionday import (
    MERGED_XLSX,
    OUT_DIR,
    _sorted_by_order,
    update_merged,
)


def _latest_html_dir(hour: int) -> str | None:
    """N시 폴더 중 가장 최신 스냅샷의 html 디렉터리."""
    cands = sorted(glob.glob(str(OUT_DIR / f"2026_*/{hour}시/html")))
    return cands[-1] if cands else None


def _df_from_html_dir(html_dir: str) -> pd.DataFrame:
    rows: list[dict] = []
    for code, sd_name in CITY_CODES.items():
        path = os.path.join(html_dir, f"{sd_name}.html")
        if not os.path.exists(path):
            continue
        html = open(path, encoding="utf-8").read()
        rows.extend(_parse(html, sd_name))
    return pd.DataFrame(rows)


def main() -> None:
    # 기존 취합 파일 삭제 후 시간대 오름차순으로 재구성
    if MERGED_XLSX.exists():
        MERGED_XLSX.unlink()

    hours = sorted(
        int(re.search(r"/(\d+)시/html$", d).group(1))
        for d in glob.glob(str(OUT_DIR / "2026_*/*시/html"))
        if re.search(r"/(\d+)시/html$", d)
    )
    hours = sorted(set(hours))
    if not hours:
        print("HTML 스냅샷 없음")
        return

    for h in hours:
        hd = _latest_html_dir(h)
        if not hd:
            continue
        df = _df_from_html_dir(hd)
        if df.empty:
            print(f"{h}시: 파싱 결과 없음 ({hd})")
            continue
        df = _sorted_by_order(df)
        update_merged(df, str(h))
        sd = pd.to_numeric(df["선거일투표"], errors="coerce").sum()
        snap = hd.split("/")[-3]
        print(f"{h}시 복원 (스냅샷 {snap}): 구시군 {len(df)} | 전국 선거일투표 {int(sd):,}")

    print(f"\n취합 재생성 완료 → {MERGED_XLSX}")


if __name__ == "__main__":
    main()
