import dataclasses

import pandas as pd
import pytest

from crawler import scrape_nec
from crawler.nec_client import EXTRA_COLS, CycleAbortedError, FetchResult, NotPublishedError
from shared.config import settings


class FakeClient:
    """실제 클라이언트처럼 요청 전 guard 를 확인하고, 설정에 따라 미발표/중단을 흉내낸다.

    unpublished: 미발표로 응답할 (town, tc) 집합. town='*'는 모든 지역.
    abort_on_call: n번째 요청에서 가드를 '사이클 중단' 상태로 만들고 예외.
    """

    def __init__(self, log, guard, unpublished=(), abort_on_call=None):
        self.log = log
        self.guard = guard
        self.unpublished = set(unpublished)
        self.abort_on_call = abort_on_call

    def fetch(self, city, town, date, tc, city_name, town_name, max_attempts=None):
        if self.guard.aborted:
            raise CycleAbortedError("abort")
        self.log.append((town, tc))
        if self.abort_on_call is not None and len(self.log) >= self.abort_on_call:
            self.guard.aborted = True
            raise CycleAbortedError("abort")
        if (town, tc) in self.unpublished or ("*", tc) in self.unpublished:
            raise NotPublishedError("미발표")
        return FetchResult(
            rows=[[town, f"{town}투표소", "10", city_name, town_name, city, town, date, tc]],
            headers=["읍면동명", "사전투표소명", "사전투표자수", *EXTRA_COLS],
            html="<html/>",
        )

    def close(self):
        pass


@pytest.fixture
def daemon(tmp_path, monkeypatch):
    csv = tmp_path / "urls.csv"
    pd.DataFrame(
        [{"cityCode": 1100, "cityName": "서울특별시", "townCode": 1100 + i, "townName": f"구{i}"} for i in range(1, 6)]
    ).to_csv(csv, index=False)
    s = dataclasses.replace(
        settings, url_csv=csv, data_dir=tmp_path / "data", crawler_threads=2,
        test_mode=False, collect_full_day=False, backup_drive_folder_id="", slack_webhook_url="",
    )
    monkeypatch.setattr(scrape_nec, "settings", s)

    log: list = []
    state = {"kw": {}}

    def fake_make_client(guard=None, **_kw):
        return FakeClient(log, guard, **state["kw"])

    monkeypatch.setattr(scrape_nec, "make_client", fake_make_client)
    d = scrape_nec.CrawlerDaemon()
    d.log = log
    d.client_kw = state["kw"]
    d.notified = []
    monkeypatch.setattr(d, "_notify_cycle", lambda *a: d.notified.append(a))
    # 사이클 시각을 13시로 고정 → 07~13시 수집 대상
    monkeypatch.setattr(d, "_current_time_codes", lambda now: scrape_nec.time_codes_until(13))
    return d


def test_unpublished_latest_tc_is_probed_once_and_skipped(daemon):
    daemon.client_kw["unpublished"] = {("*", "13")}
    daemon.tick()

    tc13 = [x for x in daemon.log if x[1] == "13"]
    assert len(tc13) == 1  # 대표 지역 1곳만 확인하고 나머지 4곳은 요청 안 함
    assert {tc for _, tc in daemon.log} == {f"{h:02d}" for h in range(7, 14)}
    assert len(daemon.log) == 1 + 5 * 6  # 확인 1건 + 07~12시 전 지역
    latest_suffix, _folder, _rows, errors = daemon.notified[0]
    assert latest_suffix == "07~12시" and errors == []


def test_published_probe_result_is_reused(daemon):
    daemon.tick()
    tc13 = [x for x in daemon.log if x[1] == "13"]
    assert len(tc13) == 5  # 대표 지역 1 + 나머지 4, 중복 요청 없음
    assert len(daemon.log) == 5 * 7


def test_past_tc_missing_is_reported_as_error(daemon):
    daemon.client_kw["unpublished"] = {("1102", "09")}
    daemon.tick()
    errors = daemon.notified[0][3]
    assert any("tc=09" in e and "데이터 없음" in e for e in errors)


def test_abort_stops_remaining_requests(daemon):
    daemon.client_kw["abort_on_call"] = 3
    daemon.tick()
    # 3번째 요청에서 중단 → 이후 요청 없음, 남은 시간대(12시 이하)는 시도조차 안 함
    assert len(daemon.log) == 3
    assert {tc for _, tc in daemon.log} == {"13"}
    errors = daemon.notified[0][3]
    assert any("사이클 중단" in e for e in errors)


def test_full_day_mode_does_not_skip_and_reports_missing(daemon, monkeypatch):
    monkeypatch.setattr(scrape_nec, "settings", dataclasses.replace(scrape_nec.settings, collect_full_day=True))
    daemon.client_kw["unpublished"] = {("*", "13")}
    daemon.tick()
    tc13 = [x for x in daemon.log if x[1] == "13"]
    assert len(tc13) == 5  # 확정일은 건너뛰지 않고 전 지역 확인
    errors = daemon.notified[0][3]
    assert any("tc=13" in e and "데이터 없음" in e for e in errors)
