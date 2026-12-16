"""Экспорт отчёта в CSV: кодировка utf-8-sig и разделители под русский и английский Excel."""
import csv

import pytest

import analytics as A
from tests.conftest import FAKE_PRICES


def export(demo_db, path, **fmt):
    trades = demo_db.get_trades()
    positions = A.build_positions(trades, FAKE_PRICES)
    A.export_report_csv(path, positions, A.trade_results(trades, FAKE_PRICES), **fmt)
    return positions


def read_rows(path, delimiter):
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.reader(f, delimiter=delimiter))


def test_file_starts_with_utf8_bom(demo_db, tmp_path):
    path = tmp_path / "report.csv"
    export(demo_db, path)
    raw = path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")  # по этой метке Excel узнаёт UTF-8
    assert "Отчёт КриптоТрекер".encode() in raw


@pytest.mark.parametrize(
    "delimiter, decimal_comma, value",
    [(";", True, "8440,00"), (",", False, "8440.00")],
    ids=["русский Excel", "английский Excel"],
)
def test_columns_survive_both_excel_formats(demo_db, tmp_path, delimiter, decimal_comma, value):
    path = tmp_path / "report.csv"
    positions = export(demo_db, path, delimiter=delimiter, decimal_comma=decimal_comma)
    rows = read_rows(path, delimiter)

    total = next(r for r in rows if r and r[0] == "Общая стоимость, $")
    assert total == ["Общая стоимость, $", value]

    header = next(r for r in rows if r and r[0] == "Монета")
    assert len(header) == 10 and "Средняя цена, $" in header  # запятая в заголовке не режет столбец
    position_rows = [r for r in rows[rows.index(header) + 1:] if r and r[0] in FAKE_PRICES]
    assert len(position_rows) == len(A.open_positions(positions))
    assert all(len(r) == 10 for r in position_rows)

    trades_header = next(r for r in rows if r and r[0] == "Дата")
    assert len(trades_header) == 10
