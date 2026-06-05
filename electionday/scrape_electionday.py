"""
electionday/scrape_electionday.py
선거일(2026-06-03) 투표상황 수집 데몬 — 구시군 단위.

동작:
  - 선관위 VCVP01은 timeCode(7~18)로 '해당 정시 누계'를 준다.
  - 매 사이클: 현재 시각까지의 모든 시간대(7~현재시)를 시도 17개 × timeCode 만큼 조회.
    → 늦게 발표/정정된 과거 시간대도 매번 재수집(확정 누계로 갱신).
  - 07시부터 시작, 기본 10분 간격(ELECTIONDAY_INTERVAL_MIN). 18시 이후 다음날까지 대기.
  - 취합: 투표소_전국_20260603.xlsx 의 (시도,구시군) 순서로 정렬해
          data/electionday/투표상황_취합_20260603.xlsx 갱신.
          컬럼 = 시도·구시군·선거인수 + '7시'·'8시'·…·'18시' (각 시간대 투표자수 누계).
  - 시간대별 스냅샷 csv: data/electionday/<YYYY_MM_DD_HH_MM>_<N>시.csv

실행:
    python -m electionday.scrape_electionday          # 데몬 (07~18시)
    python -m electionday.scrape_electionday once      # 1회 (현재 시각까지 전 시간대)
    python -m electionday.scrape_electionday once 14   # 14시 시간대만 1회
"""
from __future__ import annotations

import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

import pandas as pd

_file_lock = threading.Lock()

from electionday.electionday_client import (
    CITY_CODES,
    COLUMNS,
    fetch_city,
    new_session,
)
from shared.config import settings
from shared.logging import setup_logger

OUT_DIR = settings.data_dir / "electionday"
ORDER_FILE = settings.base_dir / "투표소_전국_20260603.xlsx"
MERGED_XLSX = OUT_DIR / "투표상황_취합_20260603.xlsx"

START_HOUR = int(os.environ.get("ELECTIONDAY_START_HOUR", "7"))
END_HOUR = int(os.environ.get("ELECTIONDAY_END_HOUR", "18"))
INTERVAL_MIN = int(os.environ.get("ELECTIONDAY_INTERVAL_MIN", "10"))
# 선거일(YYYY-MM-DD). 이 날짜가 지나면 시각 무관하게 7~18시 전수 재수집(아카이빙).
ELECTION_DATE = os.environ.get("ELECTIONDAY_DATE", "2026-06-03")
THREADS = settings.crawler_threads

logger = setup_logger("electionday", str(settings.logs_dir / "electionday.log"))


def _load_order() -> list[tuple[str, str]]:
    """투표소_전국 파일의 (시도,구시군) 등장 순서."""
    df = pd.read_excel(ORDER_FILE, usecols=["시도", "시군구"])
    pairs = df.drop_duplicates()
    return list(pairs.itertuples(index=False, name=None))


def collect_time_code(time_code: str, when: datetime) -> pd.DataFrame:
    """특정 시간대(timeCode)의 전국 17개 시도 병렬 수집 → 구시군 DataFrame.

    각 시도의 원본 HTML도 보존(사후조작 검증용):
      data/electionday/<YYYY_MM_DD_HH_MM>/<N시>/html/<시도>.html
    """
    session_pool: dict[int, object] = {}
    html_dir = OUT_DIR / f"{when:%Y_%m_%d_%H_%M}" / f"{time_code}시" / "html"
    with _file_lock:
        html_dir.mkdir(parents=True, exist_ok=True)

    def _fetch(code: str):
        tid = threading.get_ident()
        s = session_pool.get(tid)
        if s is None:
            s = new_session()
            session_pool[tid] = s
        return fetch_city(s, settings.election_id, code, time_code=time_code)

    rows: list[dict] = []
    errors: list[str] = []
    with ThreadPoolExecutor(max_workers=THREADS) as ex:
        futs = {ex.submit(_fetch, code): code for code in CITY_CODES}
        for fut in as_completed(futs):
            code = futs[fut]
            try:
                res = fut.result()
                if res:
                    rows.extend(res.rows)
                    # 시도별 원본 HTML 저장
                    (html_dir / f"{CITY_CODES[code]}.html").write_text(
                        res.html, encoding="utf-8"
                    )
                else:
                    errors.append(CITY_CODES[code])
            except Exception as e:
                errors.append(f"{CITY_CODES[code]}: {e}")
    if errors:
        logger.warning(f"[{time_code}시] 수집 실패 시도: {errors}")
    return pd.DataFrame(rows, columns=COLUMNS)


def _sorted_by_order(df: pd.DataFrame) -> pd.DataFrame:
    """투표소_전국 순서로 정렬. 순서표에 없는 행은 뒤에 붙임."""
    order = _load_order()
    rank = {pair: i for i, pair in enumerate(order)}
    df = df.copy()
    df["_rank"] = [rank.get((sd, gu), 10**6) for sd, gu in zip(df["시도"], df["구시군"])]
    return df.sort_values(["_rank"]).drop(columns="_rank").reset_index(drop=True)


def save_snapshot(df: pd.DataFrame, when: datetime, time_code: str) -> Path:
    """전체지역 CSV를 시각/시간대 폴더에 저장 (html과 같은 폴더 구조)."""
    df = _sorted_by_order(df)
    csv_dir = OUT_DIR / f"{when:%Y_%m_%d_%H_%M}" / f"{time_code}시" / "csv"
    with _file_lock:
        csv_dir.mkdir(parents=True, exist_ok=True)
    path = csv_dir / "전체지역.csv"
    df.to_csv(path, index=False, encoding="utf-8-sig")
    return path


# 시간대마다 기록할 값: (소스컬럼 → 라벨접미사)
HOUR_METRICS = [
    ("선거일투표", "선거일투표"),
    ("투표자수(계)", "계"),
    ("투표율(%)", "투표율"),
]
KEYS = ["시도", "구시군", "선거인수"]


def _hour_sort_key(col: str) -> tuple:
    """'14시_선거일투표' → (14, metric순서). 키 컬럼은 앞으로."""
    try:
        h = int(col.split("시")[0])
    except (ValueError, IndexError):
        return (99, 99)
    suffix = col.split("_", 1)[1] if "_" in col else ""
    order = {m[1]: i for i, m in enumerate(HOUR_METRICS)}
    return (h, order.get(suffix, 9))


def update_merged(df: pd.DataFrame, time_code: str) -> None:
    """취합 엑셀에 해당 시간대 컬럼들('N시_선거일투표','N시_계','N시_투표율')을 추가/갱신.

    매번 재수집해 덮어쓰므로 늦은 발표/정정도 최신 확정값으로 반영.
    """
    df = _sorted_by_order(df)
    labels = {src: f"{time_code}시_{suf}" for src, suf in HOUR_METRICS}
    snap = df[["시도", "구시군", "선거인수", *labels.keys()]].rename(columns=labels)

    if MERGED_XLSX.exists():
        base = pd.read_excel(MERGED_XLSX)
        base = base.drop(columns=[c for c in labels.values() if c in base.columns])
        merged = base.merge(
            snap[["시도", "구시군", *labels.values()]], on=["시도", "구시군"], how="left"
        )
    else:
        merged = snap

    hour_cols = sorted(
        [c for c in merged.columns if c not in KEYS], key=_hour_sort_key
    )
    merged = _sorted_by_order(merged)[KEYS + hour_cols]
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    merged.to_excel(MERGED_XLSX, index=False)


def run_time_code(time_code: str, when: datetime | None = None) -> None:
    """한 시간대 수집 → 원본 HTML + 전체지역 CSV 저장 + 현재값 취합 + 조작감시 append.

    when: 사이클 시작 시각. 한 사이클의 모든 시간대가 같은 폴더(YYYY_MM_DD_HH_MM)를
          쓰도록 호출측에서 한 번만 찍어 넘긴다(폴더 분리 방지).
    """
    now = when or datetime.now()
    df = collect_time_code(time_code, now)
    if df.empty:
        logger.error(f"[{time_code}시] 수집 결과 없음")
        return
    path = save_snapshot(df, now, time_code)
    update_merged(df, time_code)
    # 조작감시: 이번 스크랩 시각 컬럼을 증분 append (사전투표 append_cycle과 동일)
    html_dir = str(path.parent.parent / "html")
    try:
        from electionday.build_monitor_xlsx import append_snapshot, _scrape_label
        append_snapshot(time_code, html_dir, _scrape_label(path.parent.parent.parent.name))
    except Exception as e:
        logger.warning(f"[{time_code}시] 조작감시 append 실패: {e}")
    sd = pd.to_numeric(df["선거일투표"], errors="coerce").sum()
    folder = path.parent.parent.parent.name  # YYYY_MM_DD_HH_MM
    logger.info(
        f"[{time_code}시] 구시군 {len(df)}개 | 전국 선거일투표 {int(sd):,} "
        f"→ {folder}/{time_code}시 (html 17 + csv), 취합·조작감시 갱신"
    )


def run_once(only_tc: str | None = None) -> None:
    """현재 시각까지의 모든 시간대(7~현재시) 수집. only_tc 지정 시 그 시간대만.

    사이클 시작 시각을 한 번만 찍어 모든 시간대에 공유 → 한 사이클 = 한 폴더.
    """
    now = datetime.now()
    if only_tc:
        run_time_code(only_tc, when=now)
        return
    # 선거 당일은 현재 시각까지(7~now시), 선거일 이후는 전 시간대(7~18시) 전수.
    post_election = now.strftime("%Y-%m-%d") > ELECTION_DATE
    end = END_HOUR if post_election else min(max(now.hour, START_HOUR), END_HOUR)
    for h in range(START_HOUR, end + 1):
        run_time_code(str(h), when=now)


def _seconds_until_hour(now: datetime, hour: int) -> int:
    """오늘 또는 다음날 지정 정시까지 남은 초. 이미 지났으면 다음날."""
    from datetime import timedelta
    target = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return max(5, int((target - now).total_seconds()))


def _seconds_to_next_tick() -> int:
    """다음 INTERVAL_MIN 경계까지."""
    now = datetime.now()
    nxt_min = (now.minute // INTERVAL_MIN + 1) * INTERVAL_MIN
    if nxt_min >= 60:
        target = now.replace(minute=0, second=0, microsecond=0)
        target = target.replace(hour=(now.hour + 1) % 24)
        if now.hour == 23:
            target = target.replace(day=now.day + 1)
    else:
        target = now.replace(minute=nxt_min, second=0, microsecond=0)
    return max(5, int((target - now).total_seconds()))


def run_daemon() -> None:
    logger.info(
        f"선거일 투표상황 데몬 시작 | {START_HOUR}~{END_HOUR}시 | {INTERVAL_MIN}분 간격 | "
        f"마감 후에도 7~18시 전수 재수집(아카이빙) | 시도 {len(CITY_CODES)}개 | THREADS={THREADS}"
    )
    while True:
        now = datetime.now()
        post_election = now.strftime("%Y-%m-%d") > ELECTION_DATE
        # 선거 당일 07시 전에만 대기. 선거일이 지났으면(다음날 새벽 포함) 대기 없이
        # 시각 무관하게 7~18시 전수를 계속 재수집 → 사후 정정·조작 감시·아카이빙.
        if not post_election and now.hour < START_HOUR:
            secs = _seconds_until_hour(now, START_HOUR)
            logger.info(f"{START_HOUR}시 전 ({now:%H:%M}) — {secs//60}분 대기")
            time.sleep(min(1800, secs))
            continue
        try:
            run_once()
        except Exception as e:
            logger.error(f"사이클 오류: {e}", exc_info=True)
        time.sleep(_seconds_to_next_tick())


def main() -> None:
    if len(sys.argv) > 1 and sys.argv[1] == "once":
        only_tc = sys.argv[2] if len(sys.argv) > 2 else None
        run_once(only_tc=only_tc)
    else:
        run_daemon()


if __name__ == "__main__":
    main()
