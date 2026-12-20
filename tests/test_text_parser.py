from ocr.text_parser import CSV_COLUMNS, parse, to_csv_row

TEXT = """[사전투표자수 - 5월 28일]
홍길동 (010-1234-0603)
서울 강남구 압구정동사전투표소
- 7시까지 관내: 10명 / 관외: 3명
- 8시까지 관내: 25명 / 관외: 7명
- 18시까지 관내: 400명 / 관외: 120명
"""
NAME = "0528_서울_강남구_압구정동사전투표소_홍길동_0603.TXT"


def test_parse_body_and_filename():
    r = parse(TEXT, NAME)
    assert r.날짜 == "5.28"
    assert (r.참관인, r.전화번호) == ("홍길동", "010-1234-0603")
    assert (r.도시, r.시군구, r.투표소) == ("서울", "강남구", "압구정동사전투표소")
    assert r.관내 == {7: 10, 8: 25, 18: 400}
    assert r.관외[18] == 120


def test_parse_without_counts_returns_none():
    assert parse("[사전투표자수 - 5월 28일]\n홍길동 (010)", NAME) is None


def test_csv_row_has_all_columns():
    r = parse(TEXT, NAME)
    row = to_csv_row(r, r.관내)
    assert list(row) == CSV_COLUMNS
    assert row["7시"] == 10 and row["9시"] == ""
