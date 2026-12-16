"""Интерфейс без экрана: три вкладки, добавление сделки, защита от неверной продажи, экспорт."""
import sys
import types

import pytest

from tests.conftest import pump


@pytest.fixture
def window(qapp, qt_errors, demo_db, make_client):
    import main
    client, _ = make_client(demo_db)
    win = main.MainWindow(demo_db, client)
    win.show()
    assert pump(qapp, lambda: win.prices is not None and win.prices.source == "live"
                and win._price_thread is None, timeout=15)
    yield win
    win.close()
    qapp.processEvents()
    assert qt_errors == [], f"ошибки в интерфейсе: {qt_errors!r}"


def test_three_tabs_switch(window, qapp):
    for index in (0, 1, 2, 0):
        window.navigate(index)
        qapp.processEvents()
        assert window.stack.currentIndex() == index


def test_portfolio_table_and_cards(window):
    page = window.portfolio_page
    assert page.table.rowCount() == 5  # открытые позиции демо-портфеля
    assert page.card_value.value_label.text().startswith("$")
    assert "LIVE" in page.source_badge.text()


def test_add_trade_updates_portfolio(window, qapp, demo_db):
    page = window.history_page
    window.navigate(1)
    before_rows = len(demo_db.get_trades())
    before_value = window.portfolio_page.card_value.value_label.text()

    page.buy_button.click()
    page.coin_combo.setCurrentIndex(page.coin_combo.findData("BTC"))
    page.amount_edit.setText("0.01")
    page.price_edit.setText("45000")
    page.fee_edit.setText("1")
    page.add_button.click()
    qapp.processEvents()

    assert len(demo_db.get_trades()) == before_rows + 1
    assert window.portfolio_page.card_value.value_label.text() != before_value


def test_invalid_sell_shows_message_and_is_not_saved(window, qapp, demo_db):
    page = window.history_page
    window.navigate(1)
    before_rows = len(demo_db.get_trades())

    page.sell_button.click()
    page.coin_combo.setCurrentIndex(page.coin_combo.findData("SOL"))
    page.amount_edit.setText("1000")
    page.price_edit.setText("50")
    page.add_button.click()
    qapp.processEvents()

    assert "Недостаточно" in page.form_message.fullText()
    assert len(demo_db.get_trades()) == before_rows


def test_trade_filters(window, qapp):
    page = window.history_page
    total = page.table.rowCount()
    page.coin_filter.setCurrentIndex(page.coin_filter.findData("ETH"))
    qapp.processEvents()
    assert 0 < page.table.rowCount() < total
    page.reset_filters()
    qapp.processEvents()
    assert page.table.rowCount() == total


def test_export_csv_from_portfolio(window, tmp_path, monkeypatch):
    from PyQt6.QtWidgets import QFileDialog, QMessageBox
    target = tmp_path / "report"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(target), "CSV (*.csv)"))
    monkeypatch.setattr(QMessageBox, "exec", lambda self: 0)  # окно «Экспорт завершён»
    window.portfolio_page.export_csv()
    saved = tmp_path / "report.csv"
    assert saved.exists() and saved.read_bytes().startswith(b"\xef\xbb\xbf")


@pytest.mark.parametrize(
    "list_sep, decimal, expected",
    [(";", ",", (";", True)), (",", ".", (",", False))],
    ids=["русские настройки Windows", "английские настройки Windows"],
)
def test_csv_separators_follow_windows_settings(qapp, monkeypatch, list_sep, decimal, expected):
    import ui_portfolio

    class Key:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    fake_winreg = types.SimpleNamespace(
        HKEY_CURRENT_USER=0,
        OpenKey=lambda *a: Key(),
        QueryValueEx=lambda key, name: ({"sList": list_sep, "sDecimal": decimal}[name], 1),
    )
    monkeypatch.setitem(sys.modules, "winreg", fake_winreg)
    monkeypatch.setattr(sys, "platform", "win32")
    assert ui_portfolio.excel_csv_format() == expected


def test_price_alert_fires_on_creation(window, qapp):
    page = window.analytics_page
    window.navigate(2)
    qapp.processEvents()
    page.select_coin("BTC")
    page.alert_condition.setCurrentIndex(page.alert_condition.findData("below"))
    page.threshold_edit.setText("50000")  # курс в тесте $45,000 — условие уже выполнено
    page.add_alert_button.click()
    assert pump(qapp, lambda: window.toast.isVisible(), timeout=5)
    [alert] = window.db.get_alerts()
    assert not alert["is_active"]  # отмечен как сработавший
