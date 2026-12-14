"""
analytics.py — расчёты портфеля. Чистые функции: без UI, без сети и без SQL.

Методика (метод средней цены, average cost):
* Комиссия покупки входит в себестоимость, поэтому «средняя цена покупки» —
  это цена безубыточности с учётом комиссий.
* Комиссия продажи уменьшает выручку и, значит, реализованный P&L.
* При продаже себестоимость списывается по текущей средней цене:
      реализованный P&L = (объём × цена − комиссия) − объём × средняя цена.
* Нереализованный P&L = рыночная стоимость остатка − себестоимость остатка.
* Общий P&L = реализованный + нереализованный; его % считается от суммы всех покупок.

Сделки принимаются в виде словарей, как их отдаёт Database.get_trades():
    {'id', 'trade_date', 'coin', 'trade_type', 'amount', 'price', 'fee'}
Цены — словарь {тикер: Quote} из api_client (или просто {тикер: float}).
"""
from __future__ import annotations

import csv
import math
import statistics
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from database import EPS, normalize_date

Trade = Mapping[str, Any]
PricePoint = tuple[datetime | date, float]


# ===========================================================================
# Модели результатов
# ===========================================================================
@dataclass
class Position:
    coin: str
    amount: float = 0.0           # текущий остаток монет
    cost_basis: float = 0.0       # себестоимость остатка, $ (с комиссиями покупок)
    realized_pnl: float = 0.0     # зафиксированный результат продаж, $
    fees_paid: float = 0.0        # все комиссии по монете, $
    total_buy_cost: float = 0.0   # сумма всех покупок с комиссиями, $
    last_trade_price: float = 0.0
    current_price: float = 0.0
    change_24h: float | None = None
    price_source: str = "trade"   # live / cache / demo / trade (= цена последней сделки)

    @property
    def is_open(self) -> bool:
        return self.amount > EPS

    @property
    def avg_price(self) -> float:
        return self.cost_basis / self.amount if self.is_open else 0.0

    @property
    def market_value(self) -> float:
        return self.amount * self.current_price if self.is_open else 0.0

    @property
    def unrealized_pnl(self) -> float:
        return self.market_value - self.cost_basis if self.is_open else 0.0

    @property
    def unrealized_pnl_pct(self) -> float:
        return _pct(self.unrealized_pnl, self.cost_basis)

    @property
    def total_pnl(self) -> float:
        return self.realized_pnl + self.unrealized_pnl

    @property
    def total_pnl_pct(self) -> float:
        return _pct(self.total_pnl, self.total_buy_cost)


@dataclass(frozen=True)
class PortfolioSummary:
    total_value: float
    total_cost_basis: float
    unrealized_pnl: float
    unrealized_pnl_pct: float
    realized_pnl: float
    total_pnl: float
    total_pnl_pct: float
    total_fees: float
    best: Position | None         # лучший открытый актив по нереализованному P&L, %
    worst: Position | None
    open_positions: int


@dataclass(frozen=True)
class TradeResult:
    id: int | None
    trade_date: date
    coin: str
    trade_type: str
    amount: float
    price: float
    fee: float
    total: float      # buy: затраты (объём × цена + комиссия); sell: выручка (объём × цена − комиссия)
    pnl: float        # buy: оценка лота по текущей цене; sell: реализованный P&L
    pnl_pct: float
    realized: bool    # True — результат продажи зафиксирован; False — бумажная оценка покупки


@dataclass(frozen=True)
class AllocationItem:
    coin: str
    value: float
    share_pct: float


@dataclass(frozen=True)
class ValuePoint:
    day: date
    value: float        # рыночная стоимость портфеля на конец дня, $
    cost_basis: float   # себестоимость открытых позиций, $ (сколько «вложено» в остаток)


@dataclass(frozen=True)
class PriceStats:
    days: int                          # количество дневных точек
    min_price: float
    max_price: float
    mean_price: float
    first_price: float
    last_price: float
    change_pct: float                  # изменение за период, %
    volatility_pct: float              # σ дневных доходностей, %
    annualized_volatility_pct: float   # σ × √365 (крипторынок работает без выходных)
    min_day: date | None = None        # дата минимума
    max_day: date | None = None        # дата максимума


@dataclass(frozen=True)
class TriggeredAlert:
    alert_id: int
    coin: str
    direction: str
    threshold: float
    price: float

    @property
    def message(self) -> str:
        side = "выше" if self.direction == "above" else "ниже"
        return f"{self.coin}: цена ${_human_price(self.price)} {side} порога ${_human_price(self.threshold)}"


# ===========================================================================
# Внутренние помощники
# ===========================================================================
def _pct(part: float, base: float) -> float:
    return part / base * 100.0 if abs(base) > EPS else 0.0


def _human_price(value: float) -> str:
    if abs(value) >= 1:
        return f"{value:,.2f}"
    if abs(value) >= 0.01:
        return f"{value:.4f}"
    return f"{value:.8f}".rstrip("0").rstrip(".")


def _quote_values(quote: Any) -> tuple[float, float | None, str]:
    """(цена, изменение 24ч, источник) из Quote / float / dict."""
    if isinstance(quote, (int, float)):
        return float(quote), None, "live"
    if isinstance(quote, Mapping):
        return float(quote["price"]), quote.get("change_24h"), quote.get("source", "live")
    return float(quote.price), getattr(quote, "change_24h", None), getattr(quote, "source", "live")


def _sorted_trades(trades: Iterable[Trade]) -> list[Trade]:
    return sorted(trades, key=lambda t: (normalize_date(t["trade_date"]), t.get("id") or 0))


@dataclass(frozen=True)
class _Effect:
    realized_pnl: float | None   # только для sell
    cost_of_sold: float          # себестоимость проданного (для sell)


def _apply_trade(pos: Position, trade: Trade) -> _Effect:
    """Применяет одну сделку к позиции (мутирует pos)."""
    amount = float(trade["amount"])
    price = float(trade["price"])
    fee = float(trade.get("fee") or 0.0)
    pos.fees_paid += fee
    pos.last_trade_price = price

    if trade["trade_type"] == "buy":
        cost = amount * price + fee
        pos.amount += amount
        pos.cost_basis += cost
        pos.total_buy_cost += cost
        return _Effect(None, 0.0)

    if trade["trade_type"] != "sell":
        raise ValueError(f"Неизвестный тип сделки: {trade['trade_type']!r}")
    if amount > pos.amount + EPS:
        raise ValueError(
            f"Сделка #{trade.get('id')}: продажа {amount:g} {pos.coin}, а в наличии только {pos.amount:g}"
        )
    cost_of_sold = pos.avg_price * amount
    realized = (amount * price - fee) - cost_of_sold
    pos.realized_pnl += realized
    pos.amount -= amount
    pos.cost_basis -= cost_of_sold
    if pos.amount <= EPS:  # позиция закрыта — убираем «хвосты» float
        pos.amount = 0.0
        pos.cost_basis = 0.0
    return _Effect(realized, cost_of_sold)


def _replay(trades: Iterable[Trade]) -> tuple[dict[str, Position], list[tuple[Trade, _Effect]]]:
    positions: dict[str, Position] = {}
    effects: list[tuple[Trade, _Effect]] = []
    for t in _sorted_trades(trades):
        pos = positions.setdefault(t["coin"], Position(t["coin"]))
        effects.append((t, _apply_trade(pos, t)))
    return positions, effects


# ===========================================================================
# Портфель
# ===========================================================================
def build_positions(trades: Iterable[Trade], prices: Mapping[str, Any] | None = None) -> list[Position]:
    """
    Позиции по всем монетам (включая закрытые — у них есть реализованный P&L).
    Для таблицы «Портфель» используйте open_positions().
    Если цены монеты нет в `prices`, берётся цена её последней сделки (price_source='trade').
    """
    positions, _ = _replay(trades)
    prices = prices or {}
    for pos in positions.values():
        if pos.coin in prices:
            pos.current_price, pos.change_24h, pos.price_source = _quote_values(prices[pos.coin])
        else:
            pos.current_price, pos.change_24h, pos.price_source = pos.last_trade_price, None, "trade"
    return sorted(positions.values(), key=lambda p: (-p.market_value, p.coin))


def open_positions(positions: Iterable[Position]) -> list[Position]:
    return [p for p in positions if p.is_open]


def summarize(positions: Sequence[Position]) -> PortfolioSummary:
    opened = open_positions(positions)
    total_value = sum(p.market_value for p in opened)
    total_cost = sum(p.cost_basis for p in opened)
    unrealized = total_value - total_cost
    realized = sum(p.realized_pnl for p in positions)
    total_pnl = realized + unrealized
    total_buy = sum(p.total_buy_cost for p in positions)
    ranked = sorted(opened, key=lambda p: p.unrealized_pnl_pct)
    return PortfolioSummary(
        total_value=total_value,
        total_cost_basis=total_cost,
        unrealized_pnl=unrealized,
        unrealized_pnl_pct=_pct(unrealized, total_cost),
        realized_pnl=realized,
        total_pnl=total_pnl,
        total_pnl_pct=_pct(total_pnl, total_buy),
        total_fees=sum(p.fees_paid for p in positions),
        best=ranked[-1] if ranked else None,
        worst=ranked[0] if ranked else None,
        open_positions=len(opened),
    )


def portfolio_change_24h(positions: Iterable[Position]) -> tuple[float, float, int] | None:
    """
    Изменение стоимости открытых позиций за 24 ч: ($, %, сколько активов учтено).
    Вчерашняя стоимость восстанавливается из change_24h: V₀ = V / (1 + ch/100).
    Активы без данных об изменении (демо-цены) пропускаются; None — если данных нет совсем.
    """
    now_value = prev_value = 0.0
    covered = 0
    for p in open_positions(positions):
        if p.change_24h is None or p.change_24h <= -100:
            continue
        now_value += p.market_value
        prev_value += p.market_value / (1 + p.change_24h / 100)
        covered += 1
    if covered == 0 or prev_value <= 0:
        return None
    delta = now_value - prev_value
    return delta, _pct(delta, prev_value), covered


def allocation(positions: Iterable[Position], *, min_share_pct: float = 0.0) -> list[AllocationItem]:
    """
    Доли активов для круговой диаграммы (по убыванию).
    Активы с долей < min_share_pct объединяются в «Другие».
    """
    items = [(p.coin, p.market_value) for p in positions if p.is_open and p.market_value > 0]
    total = sum(v for _, v in items)
    if total <= 0:
        return []
    result: list[AllocationItem] = []
    other = 0.0
    for coin, value in sorted(items, key=lambda x: -x[1]):
        share = value / total * 100.0
        if share < min_share_pct:
            other += value
        else:
            result.append(AllocationItem(coin, value, share))
    if other > 0:
        result.append(AllocationItem("Другие", other, other / total * 100.0))
    return result


# ===========================================================================
# Сделки
# ===========================================================================
def trade_results(trades: Iterable[Trade], prices: Mapping[str, Any] | None = None) -> list[TradeResult]:
    """
    Доходность каждой сделки (в хронологическом порядке):
    * sell — реализованный P&L относительно средней цены на момент продажи;
    * buy  — сколько принёс бы лот, если оценить его по текущей цене (с учётом комиссии).
    """
    positions, effects = _replay(trades)
    prices = prices or {}
    current = {
        coin: _quote_values(prices[coin])[0] if coin in prices else pos.last_trade_price
        for coin, pos in positions.items()
    }
    results: list[TradeResult] = []
    for t, eff in effects:
        amount, price = float(t["amount"]), float(t["price"])
        fee = float(t.get("fee") or 0.0)
        if t["trade_type"] == "buy":
            total = amount * price + fee
            pnl = amount * current[t["coin"]] - total
            pnl_pct, realized = _pct(pnl, total), False
        else:
            total = amount * price - fee
            pnl = eff.realized_pnl or 0.0
            pnl_pct, realized = _pct(pnl, eff.cost_of_sold), True
        results.append(TradeResult(
            id=t.get("id"), trade_date=normalize_date(t["trade_date"]), coin=t["coin"],
            trade_type=t["trade_type"], amount=amount, price=price, fee=fee,
            total=total, pnl=pnl, pnl_pct=pnl_pct, realized=realized,
        ))
    return results


def filter_trade_results(
    results: Iterable[TradeResult], coin: str | None = None, trade_type: str | None = None
) -> list[TradeResult]:
    """Фильтр для таблицы. P&L считается по ВСЕМ сделкам, а фильтруется уже результат."""
    return [
        r for r in results
        if (not coin or r.coin == coin.upper()) and (not trade_type or r.trade_type == trade_type.lower())
    ]


# ===========================================================================
# Стоимость портфеля во времени
# ===========================================================================
def resample_daily(points: Iterable[PricePoint]) -> list[tuple[date, float]]:
    """Одна цена на день — последняя по времени (закрытие дня)."""
    as_dt = [
        (m if isinstance(m, datetime) else datetime.combine(m, datetime.min.time()), float(price))
        for m, price in points
    ]
    by_day: dict[date, float] = {}
    for moment, price in sorted(as_dt, key=lambda p: p[0]):
        by_day[moment.date()] = price  # более поздняя точка дня перезаписывает раннюю
    return sorted(by_day.items())


def portfolio_value_history(
    trades: Iterable[Trade],
    histories: Mapping[str, Iterable[PricePoint]] | None = None,
    *,
    current_prices: Mapping[str, Any] | None = None,
    end: date | None = None,
) -> list[ValuePoint]:
    """
    Накопительная стоимость портфеля по дням — от первой сделки до `end` (по умолчанию сегодня).

    histories — {тикер: [(datetime, цена), ...]} из CoinGeckoClient.get_price_history().
    Цена на день: история за этот день → последняя известная (forward fill) → цена сделки.
    current_prices — если переданы, последняя точка (сегодня) считается по ним,
    чтобы график совпадал со сводкой портфеля.
    """
    ordered = _sorted_trades(trades)
    if not ordered:
        return []
    start = normalize_date(ordered[0]["trade_date"])
    end = end or date.today()
    daily = {coin: dict(resample_daily(pts)) for coin, pts in (histories or {}).items()}

    positions: dict[str, Position] = {}
    last_price: dict[str, float] = {}
    result: list[ValuePoint] = []
    i, day = 0, start
    while day <= end:
        while i < len(ordered) and normalize_date(ordered[i]["trade_date"]) <= day:
            t = ordered[i]
            _apply_trade(positions.setdefault(t["coin"], Position(t["coin"])), t)
            last_price[t["coin"]] = float(t["price"])
            i += 1
        value = basis = 0.0
        for coin, pos in positions.items():
            if day in daily.get(coin, {}):
                last_price[coin] = daily[coin][day]
            if day == end and current_prices and coin in current_prices:
                last_price[coin] = _quote_values(current_prices[coin])[0]
            if pos.is_open:
                value += pos.amount * last_price[coin]
                basis += pos.cost_basis
        result.append(ValuePoint(day, value, basis))
        day += timedelta(days=1)
    return result


# ===========================================================================
# Статистика курса и алерты
# ===========================================================================
def price_statistics(points: Iterable[PricePoint]) -> PriceStats | None:
    """
    Мин / макс / среднее по дневным закрытиям и волатильность —
    выборочное стандартное отклонение дневных доходностей r = Pₜ / Pₜ₋₁ − 1, в %.
    None — если данных нет.
    """
    daily = [(day, p) for day, p in resample_daily(points) if p > 0]
    if not daily:
        return None
    closes = [p for _, p in daily]
    returns = [b / a - 1.0 for a, b in zip(closes, closes[1:])]
    vol = statistics.stdev(returns) * 100.0 if len(returns) >= 2 else 0.0
    low = min(daily, key=lambda item: item[1])
    high = max(daily, key=lambda item: item[1])
    return PriceStats(
        days=len(closes),
        min_price=low[1],
        max_price=high[1],
        mean_price=statistics.fmean(closes),
        first_price=closes[0],
        last_price=closes[-1],
        change_pct=_pct(closes[-1] - closes[0], closes[0]),
        volatility_pct=vol,
        annualized_volatility_pct=vol * math.sqrt(365),
        min_day=low[0],
        max_day=high[0],
    )


def last_days(points: Sequence[PricePoint], days: int) -> list[PricePoint]:
    """
    Последние `days` дней истории (точки отсортированы по времени).
    Позволяет из одной загруженной истории за 365 дней мгновенно показать 30 и 90 дней.
    """
    if not points:
        return []
    last = points[-1][0]
    last_dt = last if isinstance(last, datetime) else datetime.combine(last, datetime.min.time())
    cutoff = last_dt - timedelta(days=days)
    result = []
    for moment, price in points:
        moment_dt = moment if isinstance(moment, datetime) else datetime.combine(moment, datetime.min.time())
        if moment_dt >= cutoff:
            result.append((moment, price))
    return result


def check_alerts(
    alerts: Iterable[Mapping[str, Any]], prices: Mapping[str, Any], *, allow_demo: bool = False
) -> list[TriggeredAlert]:
    """
    Возвращает сработавшие активные алерты: above — цена ≥ порога, below — цена ≤ порога.
    По демо-ценам алерты не срабатывают (иначе будут ложные уведомления офлайн).
    После показа уведомления вызовите Database.mark_alert_triggered().
    """
    triggered: list[TriggeredAlert] = []
    for a in alerts:
        if not a.get("is_active", 1) or a["coin"] not in prices:
            continue
        price, _change, source = _quote_values(prices[a["coin"]])
        if source == "demo" and not allow_demo:
            continue
        threshold = float(a["threshold"])
        if (a["direction"] == "above" and price >= threshold) or (a["direction"] == "below" and price <= threshold):
            triggered.append(TriggeredAlert(int(a["id"]), a["coin"], a["direction"], threshold, price))
    return triggered


# ===========================================================================
# Экспорт в CSV
# ===========================================================================
class _Fmt:
    """
    Форматирование чисел для CSV. По умолчанию — под русский Excel:
    разделитель столбцов ';' и десятичная запятая.
    """

    def __init__(self, decimal_comma: bool) -> None:
        self.decimal_comma = decimal_comma

    def num(self, value: float | None, digits: int = 2) -> str:
        if value is None:
            return ""
        text = f"{value:.{digits}f}"
        if text.startswith("-") and float(text) == 0:
            text = text[1:]
        return text.replace(".", ",") if self.decimal_comma else text

    def price(self, value: float) -> str:
        if abs(value) >= 1:
            return self.num(value, 2)
        text = self.num(value, 6)  # мелкие монеты: до 6 знаков, но без хвостовых нулей
        sep = "," if self.decimal_comma else "."
        return text.rstrip("0").rstrip(sep)

    def amount(self, value: float) -> str:
        text = self.num(value, 8)
        sep = "," if self.decimal_comma else "."
        return text.rstrip("0").rstrip(sep) if sep in text else text


_TYPE_RU = {"buy": "Покупка", "sell": "Продажа"}
_SOURCE_RU = {"live": "CoinGecko", "cache": "кэш", "demo": "демо", "trade": "цена сделки"}


def _trade_rows(results: Iterable[TradeResult], fmt: _Fmt) -> list[list[str]]:
    rows = [["Дата", "Монета", "Тип", "Объём", "Цена, $", "Комиссия, $", "Сумма, $",
             "P&L, $", "P&L, %", "Вид P&L"]]
    for r in results:
        rows.append([
            r.trade_date.strftime("%d.%m.%Y"), r.coin, _TYPE_RU.get(r.trade_type, r.trade_type),
            fmt.amount(r.amount), fmt.price(r.price), fmt.num(r.fee), fmt.num(r.total),
            fmt.num(r.pnl), fmt.num(r.pnl_pct), "реализованный" if r.realized else "по текущей цене",
        ])
    return rows


def _write_csv(path: str | Path, rows: Iterable[Sequence[str]], delimiter: str) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # utf-8-sig добавляет BOM — Excel по нему понимает, что файл в UTF-8 (кириллица не «ломается»)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        csv.writer(f, delimiter=delimiter).writerows(rows)
    return path


def export_trades_csv(
    path: str | Path, results: Iterable[TradeResult], *, delimiter: str = ";", decimal_comma: bool = True
) -> Path:
    return _write_csv(path, _trade_rows(results, _Fmt(decimal_comma)), delimiter)


def export_report_csv(
    path: str | Path,
    positions: Sequence[Position],
    results: Iterable[TradeResult] | None = None,
    *,
    delimiter: str = ";",
    decimal_comma: bool = True,
) -> Path:
    """Полный отчёт: сводка, открытые позиции и (если переданы) сделки — секциями в одном CSV."""
    fmt = _Fmt(decimal_comma)
    s = summarize(positions)

    def asset(p: Position | None) -> str:
        return f"{p.coin} ({fmt.num(p.unrealized_pnl_pct)}%)" if p else "—"

    rows: list[list[str]] = [
        ["Отчёт КриптоТрекер", datetime.now().strftime("%d.%m.%Y %H:%M")],
        [],
        ["СВОДКА"],
        ["Общая стоимость, $", fmt.num(s.total_value)],
        ["Себестоимость, $", fmt.num(s.total_cost_basis)],
        ["Нереализованный P&L, $", fmt.num(s.unrealized_pnl)],
        ["Нереализованный P&L, %", fmt.num(s.unrealized_pnl_pct)],
        ["Реализованный P&L, $", fmt.num(s.realized_pnl)],
        ["Общий P&L, $", fmt.num(s.total_pnl)],
        ["Общий P&L, %", fmt.num(s.total_pnl_pct)],
        ["Комиссии всего, $", fmt.num(s.total_fees)],
        ["Лучший актив", asset(s.best)],
        ["Худший актив", asset(s.worst)],
        [],
        ["ПОЗИЦИИ"],
        ["Монета", "Количество", "Средняя цена, $", "Текущая цена, $", "Изм. 24ч, %",
         "Стоимость, $", "P&L, $", "P&L, %", "Реализованный P&L, $", "Источник цены"],
    ]
    for p in open_positions(positions):
        rows.append([
            p.coin, fmt.amount(p.amount), fmt.price(p.avg_price), fmt.price(p.current_price),
            fmt.num(p.change_24h), fmt.num(p.market_value), fmt.num(p.unrealized_pnl),
            fmt.num(p.unrealized_pnl_pct), fmt.num(p.realized_pnl), _SOURCE_RU.get(p.price_source, p.price_source),
        ])
    if results is not None:
        rows += [[], ["СДЕЛКИ"], *_trade_rows(results, fmt)]
    return _write_csv(path, rows, delimiter)
