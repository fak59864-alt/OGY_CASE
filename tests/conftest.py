"""
Общие заготовки для автотестов КриптоТрекера.

* Каждый тест работает со своей временной базой SQLite: рабочая crypto_tracker.db не трогается.
* В интернет тесты не ходят: вместо requests.Session подставляется FakeSession,
  которая отвечает как CoinGecko (или как CoinGecko с ошибкой 429 / без сети).
* Интерфейс проверяется без окна на экране (Qt-платформа offscreen).
"""
from __future__ import annotations

import os
import sys
import time
from typing import Any, Callable

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")  # до импорта PyQt6

import pytest
import requests

from config import COINS

# Курсы, которыми «отвечает» подставной CoinGecko
FAKE_PRICES = {"BTC": 45000.0, "ETH": 1600.0, "SOL": 75.0, "BNB": 600.0,
               "TON": 0.7, "XRP": 0.74, "ADA": 0.33, "DOGE": 0.1}


class FakeResponse:
    def __init__(self, status_code: int = 200, payload: Any = None, headers: dict | None = None) -> None:
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}

    def json(self) -> Any:
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


def simple_price_payload(prices: dict[str, float] = FAKE_PRICES) -> dict:
    return {COINS[s]: {"usd": p, "usd_24h_change": 1.5} for s, p in prices.items()}


def market_chart_payload(price: float, days: int) -> dict:
    """Дневные точки за `days` дней: курс плавно растёт на 0,1% в день."""
    now_ms = time.time() * 1000
    day_ms = 86_400_000
    return {"prices": [[now_ms - (days - i) * day_ms, price * (1 + 0.001 * i)] for i in range(days + 1)]}


def coingecko_ok(url: str, params: dict) -> FakeResponse:
    """Нормальный ответ CoinGecko на оба метода, которыми пользуется приложение."""
    if url.endswith("/simple/price"):
        return FakeResponse(200, simple_price_payload())
    coin_id = url.split("/coins/")[1].split("/")[0]
    symbol = next(s for s, cid in COINS.items() if cid == coin_id)
    return FakeResponse(200, market_chart_payload(FAKE_PRICES[symbol], int(params["days"])))


class FakeSession:
    """Замена requests.Session: считает запросы и отвечает через handler(url, params)."""

    def __init__(self, handler: Callable[[str, dict], FakeResponse] = coingecko_ok) -> None:
        self.handler = handler
        self.headers: dict[str, str] = {}
        self.calls: list[str] = []

    def get(self, url: str, params: dict | None = None, timeout: float | None = None) -> FakeResponse:
        self.calls.append(url)
        return self.handler(url, params or {})

    def close(self) -> None:
        pass


def offline(url: str, params: dict) -> FakeResponse:
    raise requests.ConnectionError("нет сети (тест)")


@pytest.fixture
def db(tmp_path):
    from database import Database
    return Database(tmp_path / "test.db", seed_demo=False)


@pytest.fixture
def demo_db(tmp_path):
    from database import Database
    return Database(tmp_path / "demo.db")  # с демо-сделками, как при первом запуске


@pytest.fixture
def make_client():
    """make_client(db, handler=..., **kwargs) -> (client, session)"""
    from api_client import CoinGeckoClient
    clients = []

    def factory(database, handler=coingecko_ok, **kwargs):
        session = FakeSession(handler)
        client = CoinGeckoClient(database, session=session, **kwargs)
        clients.append(client)
        return client, session

    yield factory
    for c in clients:
        c.close()


# ------------------------------------------------------------------ Qt
@pytest.fixture(scope="session")
def qapp():
    from PyQt6.QtWidgets import QApplication
    import styles
    app = QApplication.instance() or QApplication(sys.argv[:1])
    styles.apply_theme(app)
    return app


@pytest.fixture
def qt_errors(monkeypatch):
    """Собирает исключения из слотов Qt: тест падает, если интерфейс где-то «тихо» сломался."""
    errors: list[BaseException] = []
    monkeypatch.setattr(sys, "excepthook", lambda t, e, tb: errors.append(e))
    return errors


def pump(app, condition: Callable[[], bool] = lambda: False, timeout: float = 10.0) -> bool:
    """Крутит цикл событий Qt, пока не выполнится условие (или не выйдет время)."""
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if condition():
            return True
        time.sleep(0.02)
    app.processEvents()
    return condition()
