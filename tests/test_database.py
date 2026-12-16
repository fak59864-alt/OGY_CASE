"""База данных: демо-сделки, проверка ввода, защита от «невозможных» продаж, алерты."""
from datetime import date, timedelta

import pytest


def test_demo_trades_created_once(tmp_path):
    from database import Database
    first = Database(tmp_path / "app.db")
    trades = first.get_trades()
    assert 12 <= len(trades) <= 15
    assert {t["trade_type"] for t in trades} == {"buy", "sell"}
    # повторный запуск не дублирует демо-сделки
    again = Database(tmp_path / "app.db")
    assert len(again.get_trades()) == len(trades)


def test_add_trade_normalizes_input(db):
    trade_id = db.add_trade("2026-01-10", " btc ", "BUY", "0,5", "40000", "")
    [t] = db.get_trades()
    assert t["id"] == trade_id
    assert (t["coin"], t["trade_type"], t["amount"], t["fee"]) == ("BTC", "buy", 0.5, 0.0)


def test_cannot_sell_more_than_owned(db):
    db.add_trade("2026-01-10", "SOL", "buy", 20, 100, 0)
    with pytest.raises(ValueError, match="Недостаточно SOL"):
        db.add_trade("2026-01-11", "SOL", "sell", 1000, 120, 0)
    assert len(db.get_trades()) == 1  # неверная сделка не записана


def test_cannot_sell_before_buying(db):
    db.add_trade("2026-02-01", "ETH", "buy", 1, 2000, 0)
    with pytest.raises(ValueError):
        db.add_trade("2026-01-01", "ETH", "sell", 1, 2100, 0)  # продажа раньше покупки


@pytest.mark.parametrize(
    "amount, price, fee",
    [(0, 100, 0), (-1, 100, 0), (1, 0, 0), (1, "abc", 0), ("", 100, 0), (1, 100, -5)],
)
def test_invalid_numbers_rejected(db, amount, price, fee):
    with pytest.raises(ValueError):
        db.add_trade("2026-01-10", "BTC", "buy", amount, price, fee)


def test_future_date_rejected(db):
    with pytest.raises(ValueError, match="будущем"):
        db.add_trade(date.today() + timedelta(days=1), "BTC", "buy", 1, 100, 0)


def test_delete_buy_needed_by_later_sell_is_blocked(db):
    buy = db.add_trade("2026-01-10", "ETH", "buy", 2, 2000, 0)
    db.add_trade("2026-02-10", "ETH", "sell", 1.5, 2500, 0)
    with pytest.raises(ValueError):
        db.delete_trade(buy)
    extra = db.add_trade("2026-03-01", "ETH", "buy", 1, 1800, 0)
    assert db.delete_trade(extra) is True
    assert len(db.get_trades()) == 2


def test_trade_filters(demo_db):
    eth = demo_db.get_trades(coin="ETH")
    assert eth and all(t["coin"] == "ETH" for t in eth)
    sells = demo_db.get_trades(trade_type="sell")
    assert sells and all(t["trade_type"] == "sell" for t in sells)
    assert demo_db.get_trades(coin="DOGE") == []


def test_alerts_lifecycle(db):
    alert_id = db.add_alert("BTC", "below", 50000)
    [a] = db.get_alerts(active_only=True)
    assert (a["coin"], a["direction"], a["threshold"]) == ("BTC", "below", 50000)
    db.mark_alert_triggered(alert_id, 45000)
    assert db.get_alerts(active_only=True) == []
    db.set_alert_active(alert_id, True)
    assert len(db.get_alerts(active_only=True)) == 1
    with pytest.raises(ValueError):
        db.add_alert("BTC", "sideways", 50000)
