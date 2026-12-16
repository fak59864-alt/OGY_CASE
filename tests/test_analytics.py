"""Расчёты: средняя цена, P&L с комиссиями, статистика, волатильность, алерты."""
import math
from datetime import datetime, timedelta

import pytest

import analytics as A
from tests.conftest import FAKE_PRICES

# Покупка 2 BTC по $100 с комиссией $2, затем продажа 1 BTC по $150 с комиссией $1
TRADES = [
    {"id": 1, "trade_date": "2026-01-01", "coin": "BTC", "trade_type": "buy", "amount": 2, "price": 100, "fee": 2},
    {"id": 2, "trade_date": "2026-02-01", "coin": "BTC", "trade_type": "sell", "amount": 1, "price": 150, "fee": 1},
]


def test_average_price_includes_buy_fee():
    [pos] = A.build_positions(TRADES[:1], {"BTC": 100})
    assert pos.amount == 2
    assert pos.avg_price == pytest.approx(101)  # (2 × 100 + 2) / 2


def test_realized_pnl_subtracts_sell_fee():
    [pos] = A.build_positions(TRADES, {"BTC": 120})
    # (1 × 150 − 1) − 1 × 101 = 48
    assert pos.realized_pnl == pytest.approx(48)
    assert pos.amount == 1
    assert pos.avg_price == pytest.approx(101)  # продажа не меняет среднюю цену остатка


def test_unrealized_and_total_pnl():
    [pos] = A.build_positions(TRADES, {"BTC": 120})
    assert pos.unrealized_pnl == pytest.approx(19)            # 120 − 101
    assert pos.unrealized_pnl_pct == pytest.approx(19 / 101 * 100)
    s = A.summarize([pos])
    assert s.total_pnl == pytest.approx(48 + 19)
    assert s.total_fees == pytest.approx(3)


def test_trade_results_mark_sales_as_realized():
    results = A.trade_results(TRADES, {"BTC": 120})
    buy, sell = results
    assert not buy.realized and sell.realized
    assert sell.pnl == pytest.approx(48)
    assert buy.total == pytest.approx(202)   # затраты с комиссией
    assert sell.total == pytest.approx(149)  # выручка за вычетом комиссии


def test_demo_portfolio_is_consistent(demo_db):
    """Сверка расчётов: P&L по продажам = реализованный P&L, последняя точка графика = сводка."""
    trades = demo_db.get_trades()
    positions = A.build_positions(trades, FAKE_PRICES)
    summary = A.summarize(positions)
    sold = sum(r.pnl for r in A.trade_results(trades, FAKE_PRICES) if r.realized)
    assert sold == pytest.approx(summary.realized_pnl)
    history = A.portfolio_value_history(trades, current_prices=FAKE_PRICES)
    assert history[-1].value == pytest.approx(summary.total_value)


def test_best_and_worst_asset():
    trades = [
        {"id": 1, "trade_date": "2026-01-01", "coin": "BTC", "trade_type": "buy", "amount": 1, "price": 100, "fee": 0},
        {"id": 2, "trade_date": "2026-01-01", "coin": "ETH", "trade_type": "buy", "amount": 1, "price": 100, "fee": 0},
    ]
    s = A.summarize(A.build_positions(trades, {"BTC": 130, "ETH": 80}))
    assert (s.best.coin, s.worst.coin) == ("BTC", "ETH")


def test_allocation_shares_sum_to_100(demo_db):
    items = A.allocation(A.build_positions(demo_db.get_trades(), FAKE_PRICES))
    assert sum(i.share_pct for i in items) == pytest.approx(100)


def test_volatility_formula():
    start = datetime(2026, 1, 1, 12)
    points = [(start + timedelta(days=i), p) for i, p in enumerate([100, 110, 99])]
    st = A.price_statistics(points)
    # доходности: +10% и −10%; выборочное σ = 0,1·√2 → 14,142%
    assert st.volatility_pct == pytest.approx(0.1 * math.sqrt(2) * 100)
    assert st.annualized_volatility_pct == pytest.approx(st.volatility_pct * math.sqrt(365))
    assert (st.min_price, st.max_price) == (99, 110)
    assert st.mean_price == pytest.approx(103)
    assert st.change_pct == pytest.approx(-1)


def test_last_days_cuts_history_without_new_request():
    start = datetime(2026, 1, 1)
    year = [(start + timedelta(days=i), 100.0 + i) for i in range(366)]
    month = A.last_days(year, 30)
    assert len(month) == 31 and month[-1] == year[-1]


@pytest.mark.parametrize(
    "direction, threshold, fires",
    [("above", 45000, True), ("above", 45001, False), ("below", 45000, True), ("below", 44999, False)],
)
def test_alert_conditions_are_inclusive(direction, threshold, fires):
    alerts = [{"id": 1, "coin": "BTC", "direction": direction, "threshold": threshold, "is_active": 1}]
    assert bool(A.check_alerts(alerts, {"BTC": 45000.0})) is fires


def test_alerts_ignore_demo_prices():
    from api_client import Quote
    alerts = [{"id": 1, "coin": "BTC", "direction": "below", "threshold": 10**6, "is_active": 1}]
    demo = {"BTC": Quote(45000.0, None, "demo", None)}
    assert A.check_alerts(alerts, demo) == []
