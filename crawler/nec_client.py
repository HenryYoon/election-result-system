"""
crawler/nec_client.py
선관위 사이트에서 한 지역의 사전투표 집계 테이블을 가져오는 클라이언트.

Strategy 패턴(NECClient):
  - RequestsNECClient : POST 한 방으로 수집 (크롬 불필요, 빠름) — 기본
  - SeleniumNECClient : 헤드리스 크롬 (폴백/디버그용)

엔진 선택: settings.crawler_engine ("requests" | "selenium")

응답 분류:
  - 정상            → FetchResult 반환
  - 미발표(행 없음) → NotPublishedError 즉시 전파 (재시도 안 함 → 헛요청 방지)
  - 403/429         → BlockedError    → BlockGuard 즉시 발동 (전 스레드 일시정지)
  - 그 외 이상 응답 → 재시도 + BlockGuard에 누적 (연속 N회면 발동)
"""

from __future__ import annotations

import random
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Callable, Optional

import requests
from bs4 import BeautifulSoup

from shared.config import settings


BASE_URL = "https://info.nec.go.kr/main/showDocument.xhtml"
REPORT_URL = "https://info.nec.go.kr/electioninfo/electionInfo_report.xhtml"
EXTRA_COLS = ["시도명", "구군명", "조회_시도코드", "조회_구군코드", "조회_일자", "조회_시간코드"]
BLOCK_STATUS_CODES = (403, 429)


# ==========================================
# 예외
# ==========================================

class NotPublishedError(Exception):
    """해당 시간대가 아직 발표되지 않음 (테이블은 있으나 데이터 행 없음). 재시도 대상 아님."""


class SuspiciousResponseError(Exception):
    """테이블 자체가 없는 등 정상 페이지가 아닌 응답 (점검/차단 페이지 가능성)."""


class BlockedError(SuspiciousResponseError):
    """HTTP 403/429 — 차단 또는 요청 제한 신호."""


class CycleAbortedError(Exception):
    """차단 감지가 반복되어 이번 사이클의 남은 요청을 중단함."""


# ==========================================
# 차단 감지 (전 스레드 공유 서킷 브레이커)
# ==========================================

class BlockGuard:
    """차단 신호가 보이면 모든 스레드의 요청을 일정 시간 멈춘다.

    - 403/429 1회 → 즉시 발동
    - 이상 응답(테이블 없음, 5xx, 연결 오류 등)이 연속 threshold회 → 발동
    - 발동 시 cooldown_sec 동안 wait()가 블록 → 요청 중단
    - 한 사이클에서 max_trips회 발동 → 사이클 중단 (wait()가 CycleAbortedError)
    """

    def __init__(
        self,
        threshold: int = 5,
        cooldown_sec: float = 300,
        max_trips: int = 3,
        on_trip: Optional[Callable[[str], None]] = None,
        logger=None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.threshold = threshold
        self.cooldown_sec = cooldown_sec
        self.max_trips = max_trips
        self.on_trip = on_trip
        self.logger = logger
        self._sleep = sleep
        self._clock = clock
        self._lock = threading.Lock()
        self._consecutive = 0
        self._cooldown_until = 0.0
        self.trips = 0
        self.aborted = False

    def start_cycle(self) -> None:
        """사이클 시작 시 발동 횟수/중단 상태 초기화 (진행 중인 쿨다운은 유지)."""
        with self._lock:
            self.trips = 0
            self.aborted = False
            self._consecutive = 0

    def _cooling(self) -> bool:
        return self._clock() < self._cooldown_until

    def wait(self) -> None:
        """요청 직전에 호출. 쿨다운 중이면 끝날 때까지 대기, 사이클 중단 상태면 예외."""
        while True:
            if self.aborted:
                raise CycleAbortedError("차단 감지 반복으로 사이클 중단")
            remaining = self._cooldown_until - self._clock()
            if remaining <= 0:
                return
            self._sleep(min(5.0, remaining))

    def record_ok(self) -> None:
        with self._lock:
            self._consecutive = 0

    def record_blocked(self, reason: str) -> None:
        with self._lock:
            if self._cooling() or self.aborted:
                return
            self._trip(reason)

    def record_suspicious(self, reason: str) -> None:
        with self._lock:
            if self._cooling() or self.aborted:
                return
            self._consecutive += 1
            if self._consecutive >= self.threshold:
                self._trip(f"이상 응답 연속 {self._consecutive}회 (마지막: {reason})")

    def _trip(self, reason: str) -> None:
        # _lock 보유 상태에서 호출
        self.trips += 1
        self._consecutive = 0
        if self.trips >= self.max_trips:
            self.aborted = True
            msg = f"🛑 차단 의심 {self.trips}회 → 이번 사이클 중단 | {reason}"
        else:
            self._cooldown_until = self._clock() + self.cooldown_sec
            msg = f"⛔ 차단 의심 → {int(self.cooldown_sec)}초 전체 일시정지 ({self.trips}/{self.max_trips}) | {reason}"
        if self.logger:
            self.logger.warning(msg)
        if self.on_trip:
            try:
                self.on_trip(msg)
            except Exception:
                pass


class _NullGuard(BlockGuard):
    """가드 미지정 시 사용. 아무것도 막지 않음."""

    def wait(self) -> None:
        return

    def record_blocked(self, reason: str) -> None:
        return

    def record_suspicious(self, reason: str) -> None:
        return


# ==========================================
# 파싱
# ==========================================

@dataclass
class FetchResult:
    rows: list[list[str]]
    headers: list[str]
    html: str


def build_url(city_code: str, town_code: str, date_code: str, time_code: str) -> str:
    return (
        f"{BASE_URL}?electionId={settings.election_id}"
        f"&topMenuId=VC&secondMenuId=VCAP02"
        f"&cityCode={city_code}&townCode={town_code}"
        f"&dateCode={date_code}&timeCode={time_code}"
    )


def _parse(html: str, city_name, town_name, city_code, town_code, date_code, time_code) -> FetchResult:
    soup = BeautifulSoup(html, "html.parser")
    table = soup.find("table", id="table01")
    if not table or not table.find("tbody"):
        raise SuspiciousResponseError("테이블 구조 없음")
    body_rows = table.find("tbody").find_all("tr")
    if len(body_rows) <= 1:
        raise NotPublishedError("데이터 행 없음 (미발표)")

    headers = [th.get_text(strip=True) for th in table.find("thead").find_all("th")]
    headers.extend(EXTRA_COLS)
    rows: list[list[str]] = []
    for tr in body_rows:
        cells = [td.get_text(strip=True) for td in tr.find_all("td")]
        cells.extend([city_name, town_name, city_code, town_code, date_code, time_code])
        rows.append(cells)
    return FetchResult(rows=rows, headers=headers, html=html)


# ==========================================
# 클라이언트
# ==========================================

class NECClient(ABC):
    default_attempts: int = 5

    def __init__(self, logger=None, guard: Optional[BlockGuard] = None) -> None:
        self.logger = logger
        self.guard = guard or _NullGuard()

    @abstractmethod
    def _request(self, city_code, town_code, date_code, time_code) -> str:
        """HTML 1회 요청. 차단 응답이면 BlockedError."""

    @abstractmethod
    def _backoff(self, attempt: int) -> float:
        """attempt회 실패 후 재시도 전 대기 초."""

    def close(self) -> None:  # 기본 no-op
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def fetch(self, city_code, town_code, date_code, time_code,
              city_name, town_name, max_attempts: Optional[int] = None) -> Optional[FetchResult]:
        """정상이면 FetchResult, 재시도 소진 시 None.

        NotPublishedError / CycleAbortedError 는 재시도 없이 호출자에게 전파.
        """
        max_attempts = max_attempts or self.default_attempts
        tag = f"[{city_name} {town_name}] tc={time_code}"
        for attempt in range(1, max_attempts + 1):
            self.guard.wait()
            try:
                html = self._request(city_code, town_code, date_code, time_code)
                result = _parse(html, city_name, town_name, city_code, town_code, date_code, time_code)
            except NotPublishedError:
                self.guard.record_ok()  # 정상 응답(서버는 멀쩡함)
                raise
            except BlockedError as e:
                self.guard.record_blocked(f"{tag} {e}")
                self._warn(f"⛔ {tag} 차단 응답 {attempt}/{max_attempts}: {e}")
            except Exception as e:
                self.guard.record_suspicious(f"{tag} {e}")
                self._warn(f"↻ {tag} 재시도 {attempt}/{max_attempts}: {e}")
            else:
                self.guard.record_ok()
                if self.logger:
                    self.logger.info(f"✓ {tag} ({len(result.rows)}행)")
                return result
            if attempt < max_attempts:
                time.sleep(self._backoff(attempt))
        if self.logger:
            self.logger.error(f"✗ {tag} 수집 실패")
        return None

    def _warn(self, msg: str) -> None:
        if self.logger:
            self.logger.warning(msg)


class RequestsNECClient(NECClient):
    """POST electionInfo_report.xhtml (statementId=VCAP02_#3) 한 방으로 수집."""

    def __init__(self, logger=None, guard: Optional[BlockGuard] = None) -> None:
        super().__init__(logger, guard)
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": "Mozilla/5.0"})

    def _request(self, city_code, town_code, date_code, time_code) -> str:
        data = {
            "electionId": settings.election_id,
            "requestURI": f"/electioninfo/{settings.election_id}/vc/vcap02.jsp",
            "topMenuId": "VC", "secondMenuId": "VCAP02", "menuId": "VCAP02",
            "statementId": "VCAP02_#3",
            "prevoteDate1": "20260529", "prevoteDate2": "20260530",
            "cityCode": city_code, "townCode": town_code,
            "dateCode": date_code, "timeCode": time_code,
        }
        resp = self.session.post(REPORT_URL, data=data, timeout=30)
        if resp.status_code in BLOCK_STATUS_CODES:
            raise BlockedError(f"HTTP {resp.status_code}")
        resp.raise_for_status()
        return resp.text

    def _backoff(self, attempt: int) -> float:
        return min(10, 2 ** attempt)


class SeleniumNECClient(NECClient):
    """헤드리스 크롬 폴백. selenium은 이 클래스 사용 시에만 import."""

    default_attempts = 10

    def __init__(self, logger=None, guard: Optional[BlockGuard] = None) -> None:
        super().__init__(logger, guard)
        self._driver = None

    def _driver_lazy(self):
        if self._driver is None:
            from selenium import webdriver
            from selenium.webdriver.chrome.options import Options
            opts = Options()
            for a in ("--headless", "--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"):
                opts.add_argument(a)
            opts.add_argument(
                "user-agent=Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
            )
            self._driver = webdriver.Chrome(options=opts)
        return self._driver

    def close(self) -> None:
        if self._driver is not None:
            try:
                self._driver.quit()
            except Exception:
                pass
            self._driver = None

    def _request(self, city_code, town_code, date_code, time_code) -> str:
        from selenium.webdriver.common.by import By
        driver = self._driver_lazy()
        driver.get(build_url(city_code, town_code, date_code, time_code))
        time.sleep(random.uniform(1.5, 2.5))
        try:
            driver.find_element(By.TAG_NAME, "form").submit()
            time.sleep(random.uniform(2.0, 3.0))
        except Exception:
            pass
        return driver.page_source

    def _backoff(self, attempt: int) -> float:
        return min(60, 5 * 2 ** (attempt - 1))


def make_client(logger=None, guard: Optional[BlockGuard] = None) -> NECClient:
    if settings.crawler_engine == "selenium":
        return SeleniumNECClient(logger=logger, guard=guard)
    return RequestsNECClient(logger=logger, guard=guard)
