"""
crawler/crawler_d2_watch.py
2일차 감시 (선거 종료 후 사후조작 감시용).

d2 기본 수집(정시 1회)과는 별개로,
선거 종료 후(투표 마감 18시)부터 매 10분마다 07~18시 전 시간대를 전수 재수집 →
사전투표_2일차_통합_{관내|관외}.xlsx에 append.

실행: python -m crawler.crawler_d2_watch
"""

from __future__ import annotations

from datetime import datetime

from crawler.scrape_nec import CrawlerDaemon
from shared.config import settings


class CrawlerD2WatchDaemon(CrawlerDaemon):
    """d2 10분 감시 (선거 종료 후 사후조작 감시)."""

    name = "crawler_d2_watch"
    interval_sec = 600  # 10분

    def __init__(self) -> None:
        # 환경설정 강제: DATE_CODE=2, COLLECT_FULL_DAY=1
        # (원래 settings는 이미 로드됐으므로 여기서 변경 불가능 → 컨테이너 env 설정 요구)
        if settings.date_code != "2":
            raise RuntimeError(f"DATE_CODE=2 필수 (현재: {settings.date_code})")
        if not settings.collect_full_day:
            raise RuntimeError("COLLECT_FULL_DAY=1 필수")

        super().__init__()
        self.logger.info("d2 10분 감시 데몬 시작 (선거 종료 후 사후조작 감시)")

    def _current_time_codes(self, now: datetime) -> list[str]:
        # d1과 동일: 07~18 전부 수집 (COLLECT_FULL_DAY=1이므로 현재 시각 무시)
        from crawler.scrape_nec import time_codes_until
        return time_codes_until(18)

    def _next_interval(self) -> int:
        # 기본 10분 고정 (정시 정렬 없음)
        return self.interval_sec


if __name__ == "__main__":
    CrawlerD2WatchDaemon().run()
