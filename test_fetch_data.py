"""fetch_data.py 테스트 (표준 라이브러리 unittest 만 쓴다).

    python -m unittest -v
    FRED_LIVE=1 python -m unittest -v   # 실제 FRED 에서 8개 시리즈를 받아 보는 테스트까지

pytest 로도 그대로 돌아간다.
"""

from __future__ import annotations

import datetime as dt
import io
import os
import unittest
import zipfile
from unittest import mock

import fetch_data


def build_xlsx(sheets: list[tuple[str, str]], shared: list[str] | None = None) -> bytes:
    """작은 xlsx(zip)를 만든다. sheets 는 (시트 이름, sheet XML).

    shared 가 있으면 xl/sharedStrings.xml 을 넣고, 없으면 넣지 않는다.
    """
    wb_sheets = "".join(
        f'<sheet name="{name}" sheetId="{i}" r:id="rId{i}"/>' for i, (name, _) in enumerate(sheets, 1)
    )
    rels = "".join(
        f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet"'
        f' Target="worksheets/sheet{i}.xml"/>'
        for i in range(1, len(sheets) + 1)
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
            ' xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f"<sheets>{wb_sheets}</sheets></workbook>",
        )
        z.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f"{rels}</Relationships>",
        )
        for i, (_, xml) in enumerate(sheets, 1):
            z.writestr(f"xl/worksheets/sheet{i}.xml", xml)
        if shared is not None:
            items = "".join(f"<si><t>{s}</t></si>" for s in shared)
            z.writestr(
                "xl/sharedStrings.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                f"{items}</sst>",
            )
    return buf.getvalue()


def sheet_xml(rows: str) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f"<sheetData>{rows}</sheetData></worksheet>"
    )


# FRED 엑셀 내보내기 모양: 첫 시트 README, 둘째 시트가 관측치.
# 날짜는 엑셀 일련번호(46372 = 2026-12-16), 값이 없는 관측은 B열 셀이 없다.
FRED_ROWS = (
    '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>'
    '<row r="2"><c r="A2"><v>46372</v></c><c r="B2"><v>4.14</v></c></row>'
    '<row r="3"><c r="A3"><v>46373</v></c></row>'
    '<row r="4"><c r="A4"><v>46374</v></c><c r="B4"><v>4.15</v></c></row>'
)
FRED_XLSX = build_xlsx(
    [("README", sheet_xml('<row r="1"><c r="A1" t="s"><v>0</v></c></row>')), ("Daily", sheet_xml(FRED_ROWS))],
    shared=["observation_date", "DFF", "FRED Graph Observations"],
)


class FredXlsTest(unittest.TestCase):
    def test_reads_observations_and_skips_missing(self) -> None:
        got = fetch_data.parse_fred_xls(FRED_XLSX)
        self.assertEqual(got, [(dt.date(2026, 12, 16), 4.14), (dt.date(2026, 12, 18), 4.15)])

    def test_csv_parser_skips_missing(self) -> None:
        text = "observation_date,DFF\n2026-12-16,4.14\n2026-12-17,.\n2026-12-18,\n2026-12-19,4.15\n"
        self.assertEqual(
            fetch_data.parse_fred_csv(text),
            [(dt.date(2026, 12, 16), 4.14), (dt.date(2026, 12, 19), 4.15)],
        )

    def test_fred_uses_xls_export(self) -> None:
        with mock.patch.object(fetch_data, "http_get", return_value=FRED_XLSX) as get:
            got = fetch_data.fred("DFF")
        self.assertEqual(got[-1], (dt.date(2026, 12, 18), 4.15))
        get.assert_called_once_with(fetch_data.FRED_XLSX.format("DFF"))
        self.assertIn("fredgraph.xls", fetch_data.FRED_XLSX)

    def test_fred_falls_back_to_csv(self) -> None:
        csv_body = b"observation_date,DFF\n2026-12-16,4.14\n"
        calls = []

        def fake_get(url: str) -> bytes:
            calls.append(url)
            if "fredgraph.xls" in url:
                raise OSError("HTTP Error 403: Forbidden")
            return csv_body

        with mock.patch.object(fetch_data, "http_get", side_effect=fake_get):
            got = fetch_data.fred("DFF")
        self.assertEqual(got, [(dt.date(2026, 12, 16), 4.14)])
        self.assertEqual(calls, [fetch_data.FRED_XLSX.format("DFF"), fetch_data.FRED_CSV.format("DFF")])


class FinraTest(unittest.TestCase):
    def test_inline_str_without_shared_strings(self) -> None:
        # 2026-12 이후 FINRA 파일처럼 공유 문자열 표가 없고 inlineStr 만 있어도 읽는다.
        rows = (
            '<row r="1"><c r="A1" t="inlineStr"><is><t>Year-Month</t></is></c>'
            '<c r="B1" t="inlineStr"><is><t>Debit Balances</t></is></c></row>'
            '<row r="2"><c r="A2" t="inlineStr"><is><t>2026-10</t></is></c>'
            '<c r="B2"><v>1234567</v></c></row>'
            '<row r="3"><c r="A3" t="inlineStr"><is><t>2026-11</t></is></c>'
            '<c r="B3"><v>1300000</v></c></row>'
        )
        body = build_xlsx([("data", sheet_xml(rows))], shared=None)
        with mock.patch.object(fetch_data, "http_get", return_value=body):
            got = fetch_data.finra_margin()
        self.assertEqual(got, [(dt.date(2026, 10, 1), 1234567.0), (dt.date(2026, 11, 1), 1300000.0)])


@unittest.skipUnless(os.environ.get("FRED_LIVE"), "FRED_LIVE=1 일 때만 실제 FRED 로 받아 본다")
class LiveFredTest(unittest.TestCase):
    def test_all_fred_series_download(self) -> None:
        symbols = [s["symbol"] for s in fetch_data.SOURCES if s["kind"] == "fred"]
        self.assertEqual(len(symbols), 8)
        today = dt.datetime.now(dt.timezone.utc).date()
        for symbol in symbols:
            with self.subTest(symbol=symbol):
                series = fetch_data.fred(symbol)
                self.assertGreater(len(series), 100)
                self.assertLess((today - series[-1][0]).days, 90)


if __name__ == "__main__":
    unittest.main()
