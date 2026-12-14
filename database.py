"""
database.py — слой хранения данных КриптоТрекера (SQLite).

Таблицы:
    trades         — сделки buy/sell; комиссия хранится в USD;
    alerts         — ценовые алерты (выше / ниже порога);
    price_cache    — последние полученные текущие цены (кэш + fallback);
    history_cache  — кэш истории курса CoinGecko (market_chart);
    meta           — служебные флаги (например, «демо-сделки уже созданы»).

Каждая операция открывает своё короткое соединение, поэтому один объект
Database можно безопасно использовать из разных потоков (UI + QThread для API).
"""
from __future__ import annotations

import json
import logging
import math
import sqlite3
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence

from config import COINS, DB_PATH

log = logging.getLogger(__name__)

TRADE_TYPES = ("buy", "sell")
ALERT_DIRECTIONS = ("above", "below")
EPS = 1e-9  # допуск для сравнения количеств монет (float)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS trades (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    trade_date  TEXT    NOT NULL,                        -- 'YYYY-MM-DD'
    coin        TEXT    NOT NULL,                        -- тикер: BTC, ETH...
    trade_type  TEXT    NOT NULL CHECK (trade_type IN ('buy', 'sell')),
    amount      REAL    NOT NULL CHECK (amount > 0),
    price       REAL    NOT NULL CHECK (price > 0),       -- USD за 1 монету
    fee         REAL    NOT NULL DEFAULT 0 CHECK (fee >= 0), -- USD
    created_at  TEXT    NOT NULL DEFAULT (datetime('now', 'localtime'))
);
CREATE INDEX IF NOT EXISTS idx_trades_coin_date ON trades (coin, trade_date);

CREATE TABLE IF NOT EXISTS alerts (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    coin            TEXT    NOT NULL,
    direction       TEXT    NOT NULL CHECK (direction IN ('above', 'below')),
    threshold       REAL    NOT NULL CHECK (threshold > 0),
    is_active       INTEGER NOT NULL DEFAULT 1,
    created_at      TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
    triggered_at    TEXT,
    triggered_price REAL
);

CREATE TABLE IF NOT EXISTS price_cache (
    coin        TEXT PRIMARY KEY,
    price       REAL NOT NULL,
    change_24h  REAL,
    updated_at  REAL NOT NULL                            -- unix time, сек
);

CREATE TABLE IF NOT EXISTS history_cache (
    coin        TEXT    NOT NULL,
    days        INTEGER NOT NULL,
    data        TEXT    NOT NULL,                        -- JSON [[unix_ms, price], ...]
    updated_at  REAL    NOT NULL,
    PRIMARY KEY (coin, days)
);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);
"""

# Демо-сделки за последние ~6 месяцев: (дней назад, монета, тип, объём, цена $, комиссия $).
# Цены — реальные дневные курсы CoinGecko (декабрь 2026), комиссия ≈ 0.1% от суммы.
# Сценарий «свинг-трейдер»: покупки летом, фиксация прибыли на осеннем пике,
# частичный возврат в рынок после обвала. На курсах середины декабря 2026:
#   BTC +9%, TON +11%, XRP +6% (в плюсе), ETH −12%, SOL −19% (в минусе),
#   BNB закрыт с прибылью; общий P&L портфеля ≈ +11%.
# Последовательность согласована: продаж никогда не больше, чем куплено.
_DEMO_TRADES: tuple[tuple[int, str, str, float, float, float], ...] = (
    (178, "BTC", "buy", 0.040, 62_900.0, 2.52),
    (173, "SOL", "buy", 20.0, 69.60, 1.39),
    (166, "ETH", "buy", 1.500, 1_570.0, 2.35),
    (138, "BNB", "buy", 1.500, 570.70, 0.86),
    (131, "BNB", "sell", 1.500, 592.70, 0.89),
    (124, "XRP", "buy", 1_000.0, 1.022, 1.02),
    (117, "SOL", "sell", 10.0, 77.00, 0.77),
    (96, "BTC", "sell", 0.040, 78_500.0, 3.14),
    (96, "XRP", "sell", 1_000.0, 1.417, 1.42),
    (47, "ETH", "sell", 0.800, 2_347.0, 1.88),
    (26, "ETH", "buy", 0.500, 1_823.0, 0.91),
    (12, "SOL", "buy", 10.0, 72.40, 0.72),
    (9, "TON", "buy", 1_200.0, 0.687, 0.82),
    (9, "XRP", "buy", 2_000.0, 0.734, 1.47),
    (8, "BTC", "buy", 0.060, 43_000.0, 2.58),
)


# ---------------------------------------------------------------------------
# Вспомогательные функции валидации
# ---------------------------------------------------------------------------
def normalize_date(value: date | datetime | str) -> date:
    """Приводит дату к datetime.date. Строки: 'YYYY-MM-DD[ HH:MM[:SS]]' или 'DD.MM.YYYY'."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        text = value.strip()
        try:
            return datetime.fromisoformat(text).date()
        except ValueError:
            pass
        try:
            return datetime.strptime(text, "%d.%m.%Y").date()
        except ValueError as exc:
            raise ValueError(f"Некорректная дата: {value!r}") from exc
    raise TypeError(f"Ожидалась дата, получено {type(value).__name__}")


def _to_number(field: str, value: Any, *, allow_zero: bool) -> float:
    """Число из float/int/строки ('0,5' тоже допустимо). Проверяет конечность и знак."""
    if isinstance(value, str):
        value = value.strip().replace(" ", "").replace(",", ".")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field}: ожидалось число, получено {value!r}") from exc
    if not math.isfinite(number):
        raise ValueError(f"{field}: недопустимое значение")
    if number < 0 or (number == 0 and not allow_zero):
        raise ValueError(f"{field}: значение должно быть {'≥ 0' if allow_zero else '> 0'}")
    return number


def _normalize_coin(coin: Any) -> str:
    symbol = str(coin).strip().upper()
    if symbol not in COINS:
        raise ValueError(f"Неизвестная монета: {coin!r}. Доступны: {', '.join(COINS)}")
    return symbol


# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------
class Database:
    def __init__(self, path: str | Path = DB_PATH, *, seed_demo: bool = True) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(_SCHEMA)
        if seed_demo:
            self.seed_demo_trades()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        """Короткое соединение: commit при успехе, rollback при исключении, всегда close."""
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    # ------------------------------------------------------------------ trades
    @staticmethod
    def _validate_trade(trade_date, coin, trade_type, amount, price, fee) -> dict[str, Any]:
        day = normalize_date(trade_date)
        if day > date.today():
            raise ValueError("Дата сделки не может быть в будущем")
        ttype = str(trade_type).strip().lower()
        if ttype not in TRADE_TYPES:
            raise ValueError("Тип сделки должен быть 'buy' или 'sell'")
        return {
            "trade_date": day.isoformat(),
            "coin": _normalize_coin(coin),
            "trade_type": ttype,
            "amount": _to_number("Объём", amount, allow_zero=False),
            "price": _to_number("Цена", price, allow_zero=False),
            "fee": _to_number("Комиссия", 0 if fee in (None, "") else fee, allow_zero=True),
        }

    @staticmethod
    def _check_balance(
        conn: sqlite3.Connection,
        coin: str,
        *,
        exclude_id: int | None = None,
        new: Mapping[str, Any] | None = None,
    ) -> None:
        """
        Проверяет, что остаток монеты ни в один момент не уходит в минус
        (нельзя продать больше, чем куплено к дате продажи).
        Порядок сделок — (дата, id), как и в analytics.py.
        """
        rows = conn.execute(
            "SELECT id, trade_date, trade_type, amount FROM trades WHERE coin = ?", (coin,)
        ).fetchall()
        items: list[tuple[str, float, str, float]] = [
            (r["trade_date"], r["id"], r["trade_type"], r["amount"])
            for r in rows
            if r["id"] != exclude_id
        ]
        if new is not None:
            # новая сделка встаёт последней в своём дне; изменённая — на своё место
            order = exclude_id if exclude_id is not None else math.inf
            items.append((new["trade_date"], order, new["trade_type"], new["amount"]))
        items.sort(key=lambda item: (item[0], item[1]))

        balance = 0.0
        for trade_date, _order, ttype, amount in items:
            balance += amount if ttype == "buy" else -amount
            if balance < -EPS:
                raise ValueError(
                    f"Недостаточно {coin} для продажи на {trade_date}: "
                    f"не хватает {-balance:.8g} {coin}"
                )

    @staticmethod
    def _insert_trade(conn: sqlite3.Connection, rec: Mapping[str, Any]) -> int:
        cur = conn.execute(
            "INSERT INTO trades (trade_date, coin, trade_type, amount, price, fee) "
            "VALUES (:trade_date, :coin, :trade_type, :amount, :price, :fee)",
            rec,
        )
        return int(cur.lastrowid)

    def add_trade(
        self,
        trade_date: date | datetime | str,
        coin: str,
        trade_type: str,
        amount: float | str,
        price: float | str,
        fee: float | str = 0.0,
    ) -> int:
        """Добавляет сделку и возвращает её id. Ошибки валидации — ValueError с текстом для UI."""
        rec = self._validate_trade(trade_date, coin, trade_type, amount, price, fee)
        with self._connect() as conn:
            self._check_balance(conn, rec["coin"], new=rec)
            return self._insert_trade(conn, rec)

    def update_trade(
        self,
        trade_id: int,
        trade_date: date | datetime | str,
        coin: str,
        trade_type: str,
        amount: float | str,
        price: float | str,
        fee: float | str = 0.0,
    ) -> None:
        rec = self._validate_trade(trade_date, coin, trade_type, amount, price, fee)
        with self._connect() as conn:
            old = conn.execute("SELECT coin FROM trades WHERE id = ?", (trade_id,)).fetchone()
            if old is None:
                raise ValueError(f"Сделка #{trade_id} не найдена")
            # если монета изменилась — проверяем и старую (из неё сделка «уходит»)
            for coin_to_check in {old["coin"], rec["coin"]}:
                self._check_balance(
                    conn,
                    coin_to_check,
                    exclude_id=trade_id,
                    new=rec if coin_to_check == rec["coin"] else None,
                )
            conn.execute(
                "UPDATE trades SET trade_date = :trade_date, coin = :coin, trade_type = :trade_type, "
                "amount = :amount, price = :price, fee = :fee WHERE id = :id",
                {**rec, "id": trade_id},
            )

    def delete_trade(self, trade_id: int) -> bool:
        """Удаляет сделку. Нельзя удалить покупку, если без неё более поздняя продажа станет невозможной."""
        with self._connect() as conn:
            row = conn.execute("SELECT coin FROM trades WHERE id = ?", (trade_id,)).fetchone()
            if row is None:
                return False
            self._check_balance(conn, row["coin"], exclude_id=trade_id)
            conn.execute("DELETE FROM trades WHERE id = ?", (trade_id,))
            return True

    def get_trades(self, coin: str | None = None, trade_type: str | None = None) -> list[dict[str, Any]]:
        """Сделки в хронологическом порядке (дата, id). Фильтры необязательны."""
        sql = "SELECT id, trade_date, coin, trade_type, amount, price, fee, created_at FROM trades"
        where: list[str] = []
        params: list[Any] = []
        if coin:
            where.append("coin = ?")
            params.append(_normalize_coin(coin))
        if trade_type:
            where.append("trade_type = ?")
            params.append(str(trade_type).lower())
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY trade_date, id"
        with self._connect() as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def get_trade_coins(self) -> list[str]:
        """Монеты, по которым есть сделки (в порядке COINS)."""
        with self._connect() as conn:
            present = {r[0] for r in conn.execute("SELECT DISTINCT coin FROM trades")}
        return [c for c in COINS if c in present]

    # -------------------------------------------------------------- demo data
    def seed_demo_trades(self) -> bool:
        """
        Заполняет БД демо-сделками при первом запуске. Повторно не срабатывает,
        даже если пользователь потом удалит все сделки (флаг в meta).
        Возвращает True, если сделки были добавлены.
        """
        with self._connect() as conn:
            if self._get_meta(conn, "demo_seeded") is not None:
                return False
            added = False
            if conn.execute("SELECT COUNT(*) FROM trades").fetchone()[0] == 0:
                today = date.today()
                for days_ago, coin, ttype, amount, price, fee in _DEMO_TRADES:
                    rec = self._validate_trade(
                        today - timedelta(days=days_ago), coin, ttype, amount, price, fee
                    )
                    self._check_balance(conn, rec["coin"], new=rec)
                    self._insert_trade(conn, rec)
                added = True
                log.info("Добавлено %d демо-сделок", len(_DEMO_TRADES))
            self._set_meta(conn, "demo_seeded", "1")
            return added

    def reset_demo_data(self) -> None:
        """Удаляет все сделки и заново создаёт демо-набор (удобно для отладки)."""
        with self._connect() as conn:
            conn.execute("DELETE FROM trades")
            conn.execute("DELETE FROM sqlite_sequence WHERE name = 'trades'")
            conn.execute("DELETE FROM meta WHERE key = 'demo_seeded'")
        self.seed_demo_trades()

    # ----------------------------------------------------------------- alerts
    def add_alert(self, coin: str, direction: str, threshold: float | str) -> int:
        direction = str(direction).strip().lower()
        if direction not in ALERT_DIRECTIONS:
            raise ValueError("Направление алерта должно быть 'above' или 'below'")
        params = (_normalize_coin(coin), direction, _to_number("Порог", threshold, allow_zero=False))
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO alerts (coin, direction, threshold) VALUES (?, ?, ?)", params
            )
            return int(cur.lastrowid)

    def get_alerts(self, *, active_only: bool = False, coin: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM alerts"
        where, params = [], []
        if active_only:
            where.append("is_active = 1")
        if coin:
            where.append("coin = ?")
            params.append(_normalize_coin(coin))
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY id"
        with self._connect() as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def mark_alert_triggered(self, alert_id: int, price: float) -> bool:
        """Деактивирует сработавший алерт (чтобы уведомление не повторялось каждую минуту)."""
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE alerts SET is_active = 0, triggered_at = datetime('now', 'localtime'), "
                "triggered_price = ? WHERE id = ? AND is_active = 1",
                (float(price), alert_id),
            )
            return cur.rowcount > 0

    def set_alert_active(self, alert_id: int, active: bool) -> bool:
        with self._connect() as conn:
            if active:
                cur = conn.execute(
                    "UPDATE alerts SET is_active = 1, triggered_at = NULL, triggered_price = NULL "
                    "WHERE id = ?",
                    (alert_id,),
                )
            else:
                cur = conn.execute("UPDATE alerts SET is_active = 0 WHERE id = ?", (alert_id,))
            return cur.rowcount > 0

    def delete_alert(self, alert_id: int) -> bool:
        with self._connect() as conn:
            return conn.execute("DELETE FROM alerts WHERE id = ?", (alert_id,)).rowcount > 0

    # ------------------------------------------------------------ price cache
    def save_prices(
        self,
        quotes: Mapping[str, tuple[float, float | None]],
        updated_at: float | None = None,
    ) -> None:
        """quotes: {'BTC': (price, change_24h), ...}"""
        ts = time.time() if updated_at is None else updated_at
        rows = [(coin, float(price), change, ts) for coin, (price, change) in quotes.items()]
        with self._connect() as conn:
            conn.executemany(
                "INSERT INTO price_cache (coin, price, change_24h, updated_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(coin) DO UPDATE SET price = excluded.price, "
                "change_24h = excluded.change_24h, updated_at = excluded.updated_at",
                rows,
            )

    def get_cached_prices(self) -> dict[str, dict[str, Any]]:
        """{'BTC': {'price': ..., 'change_24h': ..., 'updated_at': unix_ts}, ...}"""
        with self._connect() as conn:
            rows = conn.execute("SELECT coin, price, change_24h, updated_at FROM price_cache").fetchall()
        return {
            r["coin"]: {"price": r["price"], "change_24h": r["change_24h"], "updated_at": r["updated_at"]}
            for r in rows
        }

    def save_history(
        self, coin: str, days: int, points: Sequence[Sequence[float]], updated_at: float | None = None
    ) -> None:
        """points — в формате CoinGecko: [[unix_ms, price], ...]"""
        ts = time.time() if updated_at is None else updated_at
        payload = json.dumps([[float(t), float(p)] for t, p in points])
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO history_cache (coin, days, data, updated_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(coin, days) DO UPDATE SET data = excluded.data, updated_at = excluded.updated_at",
                (_normalize_coin(coin), int(days), payload, ts),
            )

    def get_cached_history(self, coin: str, days: int) -> tuple[list[list[float]], float] | None:
        """(points, updated_at) или None, если кэша нет или он повреждён."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT data, updated_at FROM history_cache WHERE coin = ? AND days = ?",
                (_normalize_coin(coin), int(days)),
            ).fetchone()
        if row is None:
            return None
        try:
            points = json.loads(row["data"])
        except (TypeError, ValueError):
            log.warning("Повреждён кэш истории %s/%s — игнорирую", coin, days)
            return None
        return points, row["updated_at"]

    # ------------------------------------------------------------------- meta
    @staticmethod
    def _get_meta(conn: sqlite3.Connection, key: str) -> str | None:
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return None if row is None else row[0]

    @staticmethod
    def _set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
        conn.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
