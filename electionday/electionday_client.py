"""
electionday/electionday_client.py
선거일(투표일) 투표상황 조회 — 중앙선관위 VCVP01 메뉴.

사전투표(VCAP02, crawler/nec_client.py)와의 차이:
  - 단위가 '투표소'가 아니라 '구시군'. cityCode(시도) 하나로 그 시도의 모든 구시군이 한 응답에 옴.
  - statementId = VCVP01_#2_SUM
  - timeCode = 시간대(7~18, '30'=전체). 선관위는 매 정시 누계를 발표 →
    timeCode=N 이면 'N시 현재 누계'. 시간대별 확정값을 정확히 받을 수 있음.
  - 전국 = 17개 시도(cityCode) 순회.

실측(2026-06-03 기준):
  POST https://info.nec.go.kr/electioninfo/electionInfo_report.xhtml
  thead 2단 / tbody: [구시군명, 선거인수, 투표자수(잠정), 계, 선거일투표, 우편+관내사전(신고), 계, 투표율, 집계상황]
"""
from __future__ import annotations

import time
from dataclasses import dataclass

import requests
from bs4 import BeautifulSoup

REPORT_URL = "https://info.nec.go.kr/electioninfo/electionInfo_report.xhtml"

# cityCode → 시도명 (VCVP01 cityCode select 실측). '0'(전체)는 구시군 세부가 없어 제외.
CITY_CODES: dict[str, str] = {
    "1100": "서울특별시", "2600": "부산광역시", "2700": "대구광역시",
    "2800": "인천광역시", "2900": "광주광역시", "3000": "대전광역시",
    "3100": "울산광역시", "5100": "세종특별자치시", "4100": "경기도",
    "5200": "강원특별자치도", "4300": "충청북도", "4400": "충청남도",
    "5300": "전북특별자치도", "4600": "전라남도", "4700": "경상북도",
    "4800": "경상남도", "4900": "제주특별자치도",
}

# 출력 컬럼(구시군 단위). thead 2단을 평탄화한 고정 헤더.
# thead가 colspan=3 묶음 2개 → tbody td는 9칸:
#   td0 구시군 | td1~3 선거인수(선거일/우편+관내사전/계) | td4~6 투표자수(선거일/우편+관내사전/계)
#   | td7 투표율 | td8 집계상황
# 시간대(timeCode)별로 증가하는 값은 td4(선거일투표). td6(계)은 13시경 사전투표 합산으로 점프.
COLUMNS = [
    "시도", "구시군", "선거인수",
    "선거일투표", "우편+관내사전투표", "투표자수(계)", "투표율(%)", "집계상황(완료/전체)",
]


@dataclass
class CityResult:
    rows: list[dict]   # 구시군별 dict (COLUMNS 키)
    html: str


def _num(s: str) -> str:
    return (s or "").replace(",", "").strip()


def fetch_city(session: requests.Session, election_id: str, city_code: str,
               time_code: str = "30", max_attempts: int = 5) -> CityResult | None:
    """한 시도(cityCode)의 모든 구시군 투표상황을 조회.

    time_code: '7'~'18' 시간대 누계, '30'=전체(최신). 기본 '30'.
    """
    sd_name = CITY_CODES.get(city_code, city_code)
    data = {
        "electionId": election_id,
        "requestURI": f"/electioninfo/{election_id}/vc/vcvp01.jsp",
        "topMenuId": "VC", "secondMenuId": "VCVP01", "menuId": "VCVP01",
        "statementId": "VCVP01_#2_SUM",
        "cityCode": city_code, "townCode": "-1", "timeCode": time_code,
    }
    for attempt in range(1, max_attempts + 1):
        try:
            resp = session.post(REPORT_URL, data=data, timeout=30)
            resp.raise_for_status()
            rows = _parse(resp.text, sd_name)
            if not rows:
                raise ValueError("데이터 행 없음")
            return CityResult(rows=rows, html=resp.text)
        except Exception:
            if attempt < max_attempts:
                time.sleep(min(10, 2 ** attempt))
    return None


def _parse(html: str, sd_name: str) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    table = soup.find("table", id="table01")
    if not table or not table.find("tbody"):
        return []
    out: list[dict] = []
    for tr in table.find("tbody").find_all("tr"):
        tds = [td.get_text(strip=True) for td in tr.find_all("td")]
        if len(tds) < 9:
            continue
        gu = tds[0]
        if gu in ("합계", "총계", ""):  # 합계행 제외 (취합 단계에서 재계산)
            continue
        # td0 구시군 | td1~3 선거인수(선거일/우편+관내사전/계) |
        # td4~6 투표자수(선거일/우편+관내사전/계) | td7 투표율 | td8 집계상황
        out.append({
            "시도": sd_name,
            "구시군": gu,
            "선거인수": _num(tds[3]),          # 선거인수 계
            "선거일투표": _num(tds[4]),         # 당일투표(시간대별 증가)
            "우편+관내사전투표": _num(tds[5]),
            "투표자수(계)": _num(tds[6]),       # 합계(13시경 사전투표 합산 점프)
            "투표율(%)": tds[7],
            "집계상황(완료/전체)": tds[8],
        })
    return out


def new_session() -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": "Mozilla/5.0"})
    return s
