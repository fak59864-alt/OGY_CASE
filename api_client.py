"""
api_client.py — клиент CoinGecko с кэшированием и fallback-режимом.

Правила работы:
* Не чаще одного сетевого запроса к одному ресурсу за MIN_REQUEST_INTERVAL (60 с).
  Текущие цены ВСЕХ монет берутся одним запросом /simple/price, поэтому для цен
  лимит фактически глобальный: максимум 1 запрос в минуту (и после перезапуска
  программы тоже — время последнего успешного запроса берётся из БД).
* После ответа 429 (Too Many Requests) клиент молчит Retry-After секунд (или 60 с).
* Публичные методы НЕ бросают сетевых исключений. При любой ошибке (нет интернета,
  таймаут, 429, 5xx, пустой/битый ответ) возвращаются последние сохранённые данные
  из SQLite, а если их нет — демо-данные. Откуда данные — видно по полю `source`.

Методы потокобезопасны: их можно вызывать из QThread, не блокируя интерфейс.
"""
from __future__ import annotations

import logging
import math
import os
import random
import threading
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Iterable

import requests

from config import (
    API_BASE_URL,
    API_TIMEOUT,
    COINS,
    DEMO_PRICES,
    HISTORY_CACHE_TTL,
    HISTORY_PERIODS,
    MIN_REQUEST_INTERVAL,
)
from database import Database

log = logging.getLogger(__name__)

SOURCE_LIVE = "live"    # только что получено от CoinGecko
SOURCE_CACHE = "cache"  # из локального кэша (SQLite)
SOURCE_DEMO = "demo"    # сгенерированные демо-данные
SOURCE_MIXED = "mixed"  # у разных монет разные источники

# Дневная волатильность для генерации демо-истории (доля, не %).
_DEMO_DAILY_VOL = {"BTC": 0.025, "ETH": 0.033, "BNB": 0.025, "SOL": 0.045, "TON": 0.04,
                   "XRP": 0.045, "ADA": 0.045, "DOGE": 0.055}


class ApiError(Exception):
    """Любая ошибка получения данных от CoinGecko (текст пригоден для показа в UI)."""


class RateLimitError(ApiError):
    def __init__(self, retry_after: float) -> None:
        super().__init__(f"CoinGecko ограничил частоту запросов (429), пауза {retry_after:.0f} с")
        self.retry_after = retry_after


@dataclass(frozen=True)
class Quote:
    price: float
    change_24h: float | None      # изменение за 24 ч, %; None — нет данных
    source: str                   # live / cache / demo
    updated_at: float | None      # unix time получения цены; None для демо


@dataclass
class PriceResult:
    quotes: dict[str, Quote]
    message: str = ""             # пояснение для статус-бара (почему кэш/демо)

    @property
    def source(self) -> str:
        kinds = {q.source for q in self.quotes.values()}
        if len(kinds) == 1:
            return kinds.pop()
        return SOURCE_MIXED if kinds else SOURCE_DEMO

    @property
    def is_live(self) -> bool:
        return self.source == SOURCE_LIVE


@dataclass
class HistoryResult:
    symbol: str
    days: int
    points: list[tuple[datetime, float]] = field(default_factory=list)  # (локальное время, цена $)
    source: str = SOURCE_DEMO
    updated_at: float | None = None
    message: str = ""


def _parse_retry_after(value: str | None, default: float) -> float:
    try:
        return max(float(value), 1.0) if value is not None else default
    except ValueError:  # бывает HTTP-дата — не усложняем
        return default


class CoinGeckoClient:
    PRICE_KEY = "simple_price"

    def __init__(
        self,
        db: Database,
        *,
        base_url: str = API_BASE_URL,
        timeout: float = API_TIMEOUT,
        min_interval: float = MIN_REQUEST_INTERVAL,
        history_ttl: float = HISTORY_CACHE_TTL,
        api_key: str | None = None,
        session: requests.Session | None = None,
    ) -> None:
        self.db = db
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.min_interval = min_interval
        self.history_ttl = history_ttl

        self._session = session or requests.Session()
        self._session.headers.update(
            {"Accept": "application/json", "User-Agent": "CryptoTracker/1.0 (educational project)"}
        )
        # Необязательный бесплатный Demo API key CoinGecko повышает лимиты.
        api_key = api_key or os.getenv("COINGECKO_API_KEY")
        if api_key:
            self._session.headers["x-cg-demo-api-key"] = api_key

        self._lock = threading.Lock()
        self._last_request: dict[str, float] = {}
        self._cooldown_until = 0.0

        # Лимит переживает перезапуск: считаем последним запросом время свежайшей цены в кэше.
        cached = self.db.get_cached_prices()
        if cached:
            self._last_request[self.PRICE_KEY] = max(c["updated_at"] for c in cached.values())

    # ================================================================ public
    def get_prices(self, symbols: Iterable[str] | None = None, *, force: bool = False) -> PriceResult:
        """
        Текущие цены и изменение за 24 ч.
        force=True — попытаться обновить, даже если кэш свежий (лимит 60 с всё равно соблюдается).
        """
        wanted = self._normalize_symbols(symbols)
        with self._lock:
            now = time.time()
            cached = self.db.get_cached_prices()
            if not force and all(
                s in cached and now - cached[s]["updated_at"] < self.min_interval for s in wanted
            ):
                return PriceResult(self._from_cache(wanted, cached), "Цены из кэша (обновлены < 1 мин назад)")
            wait = self._seconds_until_allowed(self.PRICE_KEY, now)
            if wait > 0:
                return self._price_fallback(
                    wanted, cached, f"Обновление цен будет доступно через {math.ceil(wait)} с"
                )
            self._last_request[self.PRICE_KEY] = now  # резервируем слот до запроса

        try:
            payload = self._get_json(
                "/simple/price",
                {"ids": ",".join(COINS.values()), "vs_currencies": "usd", "include_24hr_change": "true"},
            )
            fresh = self._parse_simple_price(payload, now)
        except ApiError as exc:
            log.warning("Цены CoinGecko недоступны: %s", exc)
            return self._price_fallback(wanted, cached, str(exc))

        self.db.save_prices({s: (q.price, q.change_24h) for s, q in fresh.items()}, now)
        missing = [s for s in wanted if s not in fresh]
        quotes = {s: fresh[s] if s in fresh else self._fallback_quote(s, cached) for s in wanted}
        message = f"Нет данных CoinGecko для: {', '.join(missing)}" if missing else ""
        return PriceResult(quotes, message)

    def get_cached_prices(self, symbols: Iterable[str] | None = None) -> PriceResult:
        """Мгновенно, без сети: сохранённые цены (или демо). Удобно для первой отрисовки UI."""
        wanted = self._normalize_symbols(symbols)
        return self._price_fallback(wanted, self.db.get_cached_prices(), "Ожидание обновления курсов")

    def get_price(self, symbol: str, *, force: bool = False) -> Quote:
        symbol = self._normalize_symbol(symbol)
        return self.get_prices([symbol], force=force).quotes[symbol]

    def get_price_history(self, symbol: str, days: int = 30, *, force: bool = False) -> HistoryResult:
        """История курса за `days` дней (дневные точки). Публичный API отдаёт максимум 365 дней."""
        symbol = self._normalize_symbol(symbol)
        days = int(days)
        if not 1 <= days <= 365:
            raise ValueError("Период истории должен быть от 1 до 365 дней")
        key = self.history_key(symbol, days)

        with self._lock:
            now = time.time()
            cached = self.db.get_cached_history(symbol, days)
            if cached and not force and now - cached[1] < self.history_ttl:
                return self._history_result(symbol, days, cached[0], SOURCE_CACHE, cached[1], "История из кэша")
            wait = self._seconds_until_allowed(key, now)
            if wait > 0:
                return self._history_fallback(
                    symbol, days, f"Повторный запрос истории возможен через {math.ceil(wait)} с"
                )
            self._last_request[key] = now

        try:
            payload = self._get_json(
                f"/coins/{COINS[symbol]}/market_chart",
                {"vs_currency": "usd", "days": days, "interval": "daily"},
            )
            raw = self._parse_market_chart(payload)
        except ApiError as exc:
            log.warning("История %s/%s недоступна: %s", symbol, days, exc)
            return self._history_fallback(symbol, days, str(exc))

        self.db.save_history(symbol, days, raw, now)
        return self._history_result(symbol, days, raw, SOURCE_LIVE, now, "")

    def get_cached_history(self, symbol: str, days: int) -> HistoryResult | None:
        """Мгновенно, без сети: сохранённая история (любой давности) или None."""
        symbol = self._normalize_symbol(symbol)
        cached = self.db.get_cached_history(symbol, int(days))
        if not cached:
            return None
        return self._history_result(symbol, int(days), cached[0], SOURCE_CACHE, cached[1], "История из кэша")

    @staticmethod
    def history_key(symbol: str, days: int) -> str:
        """Ключ лимита запросов для истории (см. seconds_until_next_request)."""
        return f"market_chart:{str(symbol).upper()}:{int(days)}"

    def seconds_until_next_request(self, key: str = PRICE_KEY) -> float:
        """Сколько секунд осталось до разрешённого запроса (для таймера в UI)."""
        with self._lock:
            return self._seconds_until_allowed(key, time.time())

    def close(self) -> None:
        self._session.close()

    # ============================================================== network
    def _seconds_until_allowed(self, key: str, now: float) -> float:
        last = self._last_request.get(key)
        by_interval = 0.0 if last is None else last + self.min_interval - now
        return max(by_interval, self._cooldown_until - now, 0.0)

    def _get_json(self, path: str, params: dict[str, Any]) -> Any:
        url = f"{self.base_url}{path}"
        try:
            resp = self._session.get(url, params=params, timeout=self.timeout)
        except requests.Timeout as exc:
            raise ApiError("CoinGecko не ответил вовремя (таймаут)") from exc
        except requests.ConnectionError as exc:
            raise ApiError("Нет подключения к интернету или CoinGecko недоступен") from exc
        except requests.RequestException as exc:
            raise ApiError(f"Сетевая ошибка: {exc}") from exc

        if resp.status_code == 429:
            retry_after = _parse_retry_after(resp.headers.get("Retry-After"), self.min_interval)
            with self._lock:
                self._cooldown_until = max(self._cooldown_until, time.time() + retry_after)
            raise RateLimitError(retry_after)
        if resp.status_code in (401, 403):
            raise ApiError(f"CoinGecko отказал в доступе (HTTP {resp.status_code}), возможно нужен API-ключ")
        if resp.status_code >= 400:
            raise ApiError(f"CoinGecko вернул ошибку HTTP {resp.status_code}")
        try:
            return resp.json()
        except ValueError as exc:
            raise ApiError("CoinGecko вернул некорректный JSON") from exc

    # ============================================================== parsing
    @staticmethod
    def _parse_simple_price(payload: Any, ts: float) -> dict[str, Quote]:
        """{'bitcoin': {'usd': 97000, 'usd_24h_change': -1.2}, ...} -> {'BTC': Quote}"""
        if not isinstance(payload, dict):
            raise ApiError("Неожиданный формат ответа /simple/price")
        quotes: dict[str, Quote] = {}
        for symbol, coin_id in COINS.items():
            entry = payload.get(coin_id)
            if not isinstance(entry, dict):
                continue
            price, change = entry.get("usd"), entry.get("usd_24h_change")
            if not isinstance(price, (int, float)) or not math.isfinite(price) or price <= 0:
                continue
            if not isinstance(change, (int, float)) or not math.isfinite(change):
                change = None
            quotes[symbol] = Quote(float(price), None if change is None else float(change), SOURCE_LIVE, ts)
        if not quotes:
            raise ApiError("CoinGecko вернул пустой ответ без цен")
        return quotes

    @staticmethod
    def _parse_market_chart(payload: Any) -> list[list[float]]:
        """{'prices': [[unix_ms, price], ...], ...} -> отсортированный список [[ms, price], ...]"""
        prices = payload.get("prices") if isinstance(payload, dict) else None
        if not isinstance(prices, list):
            raise ApiError("Неожиданный формат ответа /market_chart")
        points: list[list[float]] = []
        for item in prices:
            if (
                isinstance(item, (list, tuple)) and len(item) >= 2
                and all(isinstance(v, (int, float)) and math.isfinite(v) for v in item[:2])
                and item[1] > 0
            ):
                points.append([float(item[0]), float(item[1])])
        if len(points) < 2:
            raise ApiError("CoinGecko вернул пустую историю цен")
        points.sort(key=lambda p: p[0])
        return points

    # ============================================================= fallback
    def _from_cache(self, symbols: list[str], cached: dict[str, dict]) -> dict[str, Quote]:
        return {s: self._fallback_quote(s, cached) for s in symbols}

    @staticmethod
    def _fallback_quote(symbol: str, cached: dict[str, dict]) -> Quote:
        if symbol in cached:
            c = cached[symbol]
            return Quote(c["price"], c["change_24h"], SOURCE_CACHE, c["updated_at"])
        return Quote(DEMO_PRICES[symbol], None, SOURCE_DEMO, None)

    def _price_fallback(self, symbols: list[str], cached: dict[str, dict], reason: str) -> PriceResult:
        quotes = self._from_cache(symbols, cached)
        kinds = {q.source for q in quotes.values()}
        if kinds == {SOURCE_CACHE}:
            tail = "показаны последние сохранённые цены"
        elif kinds == {SOURCE_DEMO}:
            tail = "показаны демо-цены"
        else:
            tail = "показаны сохранённые цены, для части монет — демо"
        return PriceResult(quotes, f"{reason}; {tail}")

    def _history_fallback(self, symbol: str, days: int, reason: str) -> HistoryResult:
        # 1) кэш этого же периода любой давности
        cached = self.db.get_cached_history(symbol, days)
        if cached:
            return self._history_result(
                symbol, days, cached[0], SOURCE_CACHE, cached[1], f"{reason}; показана сохранённая история"
            )
        # 2) кэш более длинного периода, обрезанный до нужного
        for longer in sorted(p for p in HISTORY_PERIODS if p > days):
            cached = self.db.get_cached_history(symbol, longer)
            if cached and cached[0]:
                cutoff = cached[0][-1][0] - days * 86_400_000
                trimmed = [p for p in cached[0] if p[0] >= cutoff]
                if len(trimmed) >= 2:
                    return self._history_result(
                        symbol, days, trimmed, SOURCE_CACHE, cached[1],
                        f"{reason}; показана сохранённая история (из периода {longer} дн.)",
                    )
        # 3) демо-данные
        return self._history_result(
            symbol, days, self._demo_history(symbol, days), SOURCE_DEMO, None, f"{reason}; показаны демо-данные"
        )

    def _demo_history(self, symbol: str, days: int) -> list[list[float]]:
        """
        Детерминированное случайное блуждание (одинаковое при каждом запуске),
        которое заканчивается текущей сохранённой (или демо-) ценой.
        """
        cached = self.db.get_cached_prices().get(symbol)
        end_price = cached["price"] if cached else DEMO_PRICES[symbol]
        rng = random.Random(f"{symbol}:{days}")
        vol = _DEMO_DAILY_VOL.get(symbol, 0.04)

        prices = [end_price]
        for _ in range(days):  # идём назад во времени
            prices.append(prices[-1] / math.exp(rng.gauss(0.0, vol)))
        prices.reverse()

        start = datetime.combine(date.today(), datetime.min.time()) - timedelta(days=days)
        return [[(start + timedelta(days=i)).timestamp() * 1000, p] for i, p in enumerate(prices)]

    @staticmethod
    def _history_result(
        symbol: str, days: int, raw: list[list[float]], source: str, updated_at: float | None, message: str
    ) -> HistoryResult:
        points = [(datetime.fromtimestamp(ts / 1000), float(price)) for ts, price in raw]
        return HistoryResult(symbol, days, points, source, updated_at, message)

    # =============================================================== helpers
    @staticmethod
    def _normalize_symbol(symbol: str) -> str:
        s = str(symbol).strip().upper()
        if s not in COINS:
            raise ValueError(f"Неизвестная монета: {symbol!r}")
        return s

    def _normalize_symbols(self, symbols: Iterable[str] | None) -> list[str]:
        if symbols is None:
            return list(COINS)
        return list(dict.fromkeys(self._normalize_symbol(s) for s in symbols))
