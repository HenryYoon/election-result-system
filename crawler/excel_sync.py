"""
crawler/excel_sync.py
d1/d2 수집 결과를 통합 엑셀에 주기적으로 append하는 폴링 데몬.

매 사이클(10분)마다 data/d1·d2의 새 완전 폴더 시각을
사전투표_{n}일차_통합_{관내|관외}.xlsx 12개 시트에 추가한다(멱등).

실행:  python -m crawler.excel_sync
"""

from __future__ import annotations

from crawler.export_excel import append_cycle
from shared.daemon import Daemon


class ExcelSyncDaemon(Daemon):
    name = "excel_sync"
    interval_sec = 600  # 10분

    def tick(self) -> None:
        total = 0
        for date_code in ("1", "2"):
            for kind in ("관내", "관외"):
                try:
                    total += append_cycle(date_code, kind)
                except Exception as e:
                    self.logger.error(f"[d{date_code} {kind}] append 실패: {e}", exc_info=True)
        if total:
            self.logger.info(f"통합 엑셀 갱신 완료 (시각 컬럼 {total}개 추가)")
        else:
            self.logger.info("통합 엑셀 변경 없음")


if __name__ == "__main__":
    ExcelSyncDaemon().run()
