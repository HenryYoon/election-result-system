import pytest

from crawler import nec_client
from crawler.nec_client import (
    BlockGuard,
    CycleAbortedError,
    NotPublishedError,
    RequestsNECClient,
    SuspiciousResponseError,
    _parse,
)
from tests.conftest import NO_TABLE, PUBLISHED, UNPUBLISHED


class FakeResp:
    def __init__(self, text="", status=200):
        self.text = text
        self.status_code = status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class FakeSession:
    """post() 호출마다 responses 를 순서대로 돌려준다 (마지막 값은 반복)."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = 0
        self.headers = {}

    def post(self, *_a, **_kw):
        self.calls += 1
        return self.responses[min(self.calls, len(self.responses)) - 1]


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


def client_with(responses, guard=None):
    c = RequestsNECClient(guard=guard)
    c.session = FakeSession(responses)
    return c


def fetch(c):
    return c.fetch("1100", "1101", "1", "18", "서울특별시", "종로구")


# ---------- 파싱 ----------

def test_parse_published_rows_and_extra_columns():
    r = _parse(PUBLISHED, "서울특별시", "종로구", "1100", "1101", "1", "18")
    assert len(r.rows) == 2
    assert r.headers[:3] == ["읍면동명", "사전투표소명", "사전투표자수"]
    assert r.rows[1][-6:] == ["서울특별시", "종로구", "1100", "1101", "1", "18"]


def test_parse_unpublished_raises_not_published():
    with pytest.raises(NotPublishedError):
        _parse(UNPUBLISHED, "a", "b", "c", "d", "1", "18")


def test_parse_no_table_raises_suspicious():
    with pytest.raises(SuspiciousResponseError):
        _parse(NO_TABLE, "a", "b", "c", "d", "1", "18")


# ---------- 재시도 정책 ----------

def test_not_published_is_not_retried():
    c = client_with([FakeResp(UNPUBLISHED)])
    with pytest.raises(NotPublishedError):
        fetch(c)
    assert c.session.calls == 1


def test_suspicious_response_retried_then_success():
    c = client_with([FakeResp(NO_TABLE), FakeResp("", 503), FakeResp(PUBLISHED)])
    r = fetch(c)
    assert r is not None and len(r.rows) == 2
    assert c.session.calls == 3


def test_gives_up_after_max_attempts():
    c = client_with([FakeResp(NO_TABLE)])
    assert fetch(c) is None
    assert c.session.calls == RequestsNECClient.default_attempts


# ---------- 차단 감지 ----------

def test_block_status_trips_guard_immediately_and_pauses():
    clock = FakeClock()
    trips = []
    guard = BlockGuard(cooldown_sec=300, on_trip=trips.append, sleep=clock.sleep, clock=clock)
    c = client_with([FakeResp("", 429), FakeResp(PUBLISHED)], guard=guard)

    r = fetch(c)

    assert r is not None
    assert guard.trips == 1 and len(trips) == 1 and "300초" in trips[0]
    assert clock.t >= 300  # 두 번째 요청 전 쿨다운만큼 대기함


def test_consecutive_suspicious_trips_after_threshold():
    clock = FakeClock()
    guard = BlockGuard(threshold=3, sleep=clock.sleep, clock=clock)
    guard.record_suspicious("x")
    guard.record_suspicious("x")
    guard.record_ok()  # 정상 응답이 끼면 연속 카운트 초기화
    guard.record_suspicious("x")
    guard.record_suspicious("x")
    assert guard.trips == 0
    guard.record_suspicious("x")
    assert guard.trips == 1


def test_signals_during_cooldown_do_not_stack_trips():
    clock = FakeClock()
    guard = BlockGuard(sleep=clock.sleep, clock=clock)
    guard.record_blocked("a")
    guard.record_blocked("b")  # 이미 쿨다운 중인 다른 스레드의 응답
    assert guard.trips == 1


def test_max_trips_aborts_cycle_and_start_cycle_resets():
    clock = FakeClock()
    trips = []
    guard = BlockGuard(max_trips=2, cooldown_sec=10, on_trip=trips.append, sleep=clock.sleep, clock=clock)
    guard.record_blocked("1")
    guard.wait()  # 쿨다운 끝날 때까지 대기
    guard.record_blocked("2")
    assert guard.aborted and "사이클 중단" in trips[-1]
    with pytest.raises(CycleAbortedError):
        guard.wait()

    guard.start_cycle()
    guard.wait()  # 다음 사이클은 정상 진행
    assert guard.trips == 0


def test_abort_propagates_from_fetch_without_request():
    guard = BlockGuard()
    guard.aborted = True
    c = client_with([FakeResp(PUBLISHED)], guard=guard)
    with pytest.raises(CycleAbortedError):
        fetch(c)
    assert c.session.calls == 0


def test_make_client_defaults_to_requests():
    assert isinstance(nec_client.make_client(), RequestsNECClient)
