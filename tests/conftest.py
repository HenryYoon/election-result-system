import pytest

HEAD = "<thead><tr><th>읍면동명</th><th>사전투표소명</th><th>사전투표자수</th></tr></thead>"


def page(rows: list[list[str]] | None) -> str:
    """선관위 응답 HTML 흉내. rows=None 이면 테이블 자체가 없는 페이지."""
    if rows is None:
        return "<html><body><p>서비스 점검 중</p></body></html>"
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
    return f"<html><body><table id='table01'>{HEAD}<tbody>{body}</tbody></table></body></html>"


PUBLISHED = page([["합계", "", "1,234"], ["청운효자동", "청운효자동사전투표소", "1,234"]])
UNPUBLISHED = page([["합계", "", "0"]])
NO_TABLE = page(None)


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    """재시도 백오프/요청 간격 sleep 제거 (테스트 속도)."""
    import time
    monkeypatch.setattr(time, "sleep", lambda _s: None)
