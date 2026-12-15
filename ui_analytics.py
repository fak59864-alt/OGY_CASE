"""
ui_analytics.py — Окно 3 «Аналитика».

Сверху вниз (страница прокручивается):
  1. Панель управления: монета, период 30/90/365 дней, источник данных и индикатор загрузки.
  2. Карточки статистики: минимум, максимум, средняя цена, волатильность.
  3. График курса: цвет по итогу периода, средняя цена, линии ценовых алертов, подсказка.
  4. Уведомления о цене (alerts): форма добавления и таблица всех алертов.

История курса всегда берётся за 365 дней ОДНИМ запросом и обрезается до 30/90 дней
локально (analytics.last_days) — переключение периода мгновенное и не тратит лимит API.
Сеть — только в фоновом потоке (FunctionThread); сначала показывается кэш из SQLite.

Алерты проверяет MainWindow при каждом пересчёте (обновление курсов, добавление алерта,
кнопка «Проверить сейчас»): вкладка лишь сообщает об изменениях сигналами.
"""
from __future__ import annotations

import logging
import sqlite3
import time
from datetime import datetime

from PyQt6.QtCore import QRegularExpression, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QRegularExpressionValidator
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

import analytics as A
import styles
from api_client import SOURCE_DEMO, CoinGeckoClient, HistoryResult, PriceResult
from config import COIN_NAMES, COINS, HISTORY_CACHE_TTL, MIN_REQUEST_INTERVAL, PORTFOLIO_HISTORY_DAYS
from database import Database
from ui_charts import PriceChart
from ui_common import (
    BadgeDelegate,
    BasePage,
    ElidedLabel,
    FunctionThread,
    SortableItem,
    SourceBadge,
    Spinner,
    SummaryCard,
    coin_icon,
    colored,
    fmt_age,
    fmt_money,
    fmt_pct,
    fmt_price,
    make_card,
    make_label,
    make_scroll_opaque,
    set_prop,
    style_table,
)

log = logging.getLogger(__name__)

PERIODS = (30, 90, 365)
HISTORY_DAYS = PORTFOLIO_HISTORY_DAYS  # 365: грузим максимум, режем локально
_NUMBER_RE = QRegularExpression(r"^\d{0,12}([.,]\d{0,8})?$")
_LEFT = Qt.AlignmentFlag.AlignLeft
_RIGHT = Qt.AlignmentFlag.AlignRight

ALERT_COLUMNS = ["Монета", "Условие", "Текущая цена", "До порога", "Статус", ""]
COL_STATUS, COL_ACTIONS = 4, 5


def _parse(text: str) -> float | None:
    try:
        return float(text.strip().replace(",", "."))
    except ValueError:
        return None


def _plain_number(value: float) -> str:
    return f"{value:.2f}" if value >= 1 else f"{value:.8f}".rstrip("0").rstrip(".")


def _container() -> QWidget:
    """Прозрачный контейнер для раскладки внутри карточки (см. QWidget#container в styles)."""
    widget = QWidget()
    widget.setObjectName("container")
    return widget


class AnalyticsPage(BasePage):
    alerts_check_requested = pyqtSignal()       # «Проверить сейчас» → MainWindow.check_alerts_now
    history_loaded = pyqtSignal(str, object)    # свежая история → MainWindow (график портфеля)

    def __init__(self, db: Database, client: CoinGeckoClient, parent: QWidget | None = None) -> None:
        super().__init__("Аналитика", "Курс монеты, статистика и уведомления о цене", parent)
        self.db = db
        self.client = client
        self._prices: PriceResult | None = None
        self._chart_key: tuple | None = None   # что сейчас нарисовано на графике курса
        self._histories: dict[str, HistoryResult] = {}   # только 365-дневные истории
        self._days = PERIODS[0]
        self._thread: FunctionThread | None = None
        self._last_attempt: dict[str, float] = {}

        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)
        layout.addWidget(self._build_toolbar())
        layout.addLayout(self._build_stats())
        layout.addWidget(self._build_chart_card())
        layout.addWidget(self._build_alerts_card())
        layout.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(body)
        make_scroll_opaque(scroll)
        self.content.addWidget(scroll, 1)
        self._update_chart_header()

    # =========================================================== построение
    def _build_toolbar(self) -> QFrame:
        card = make_card()
        row = QHBoxLayout(card)
        row.setContentsMargins(16, 12, 16, 12)
        row.setSpacing(10)

        row.addWidget(make_label("Монета", "fieldLabel"))
        self.coin_combo = QComboBox()
        self.coin_combo.setIconSize(QSize(18, 18))
        for symbol in COINS:
            self.coin_combo.addItem(coin_icon(symbol, 18), f"{symbol}  ·  {COIN_NAMES.get(symbol, symbol)}", symbol)
        self.coin_combo.setMinimumWidth(190)
        self.coin_combo.currentIndexChanged.connect(self._on_coin_changed)
        row.addWidget(self.coin_combo)
        row.addSpacing(10)

        row.addWidget(make_label("Период", "fieldLabel"))
        self.period_group = QButtonGroup(self)
        self.period_group.setExclusive(True)
        periods = QHBoxLayout()
        periods.setSpacing(6)
        for days in PERIODS:
            button = QPushButton(f"{days} дней")
            button.setObjectName("periodButton")
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            self.period_group.addButton(button, days)
            periods.addWidget(button)
        self.period_group.button(self._days).setChecked(True)
        self.period_group.idClicked.connect(self._on_period_changed)
        row.addLayout(periods)
        row.addSpacing(10)

        self.history_message = ElidedLabel()
        self.history_message.setProperty("role", "hint")
        self.history_message.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self.history_message, 1)
        self.spinner = Spinner()
        self.loading_label = make_label("Загрузка истории…", "hint")
        self.loading_label.hide()
        self.history_badge = SourceBadge()
        row.addWidget(self.spinner)
        row.addWidget(self.loading_label)
        row.addWidget(self.history_badge)
        return card

    def _build_stats(self) -> QHBoxLayout:
        self.card_min = SummaryCard("Минимум за период")
        self.card_max = SummaryCard("Максимум за период")
        self.card_avg = SummaryCard("Средняя цена")
        self.card_vol = SummaryCard("Волатильность")
        self.card_vol.setToolTip(
            "Дневная доходность: r = Pₜ / Pₜ₋₁ − 1 (по дневным ценам закрытия).\n"
            "Волатильность — выборочное стандартное отклонение σ этих доходностей, в %.\n"
            "Годовая = σ × √365 (крипторынок торгуется без выходных)."
        )
        row = QHBoxLayout()
        row.setSpacing(14)
        for card in (self.card_min, self.card_max, self.card_avg, self.card_vol):
            card.clear()
            row.addWidget(card, 1)
        return row

    def _build_chart_card(self) -> QFrame:
        card = make_card()
        card.setFixedHeight(390)
        box = QVBoxLayout(card)
        box.setContentsMargins(18, 14, 14, 8)
        box.setSpacing(6)

        head = QHBoxLayout()
        head.setSpacing(12)
        self.chart_icon = QLabel()
        self.chart_icon.setFixedSize(34, 34)
        head.addWidget(self.chart_icon, 0, Qt.AlignmentFlag.AlignTop)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        self.chart_title = make_label("", "sectionTitle")
        titles.addWidget(self.chart_title)
        price_row = QHBoxLayout()
        price_row.setSpacing(10)
        self.price_label = make_label("—", "cardValue")
        self.price_label.setFont(styles.numeric_font(self.price_label.font()))
        self.change_pill = make_label("", "cardDelta")
        self.change_hint = make_label("", "hint")
        price_row.addWidget(self.price_label)
        price_row.addWidget(self.change_pill, 0, Qt.AlignmentFlag.AlignVCenter)
        price_row.addWidget(self.change_hint, 0, Qt.AlignmentFlag.AlignVCenter)
        price_row.addStretch(1)
        titles.addLayout(price_row)
        head.addLayout(titles, 1)
        legend = make_label("┈┈ средняя цена      ╌╌ ценовой алерт", "hint")
        legend.setToolTip("Пунктир — средняя цена за период; жёлтый штрих — активный алерт, серый — сработавший")
        head.addWidget(legend, 0, Qt.AlignmentFlag.AlignBottom)
        box.addLayout(head)

        self.price_chart = PriceChart()
        box.addWidget(self.price_chart, 1)
        return card

    def _build_alerts_card(self) -> QFrame:
        card = make_card()
        outer = QVBoxLayout(card)
        outer.setContentsMargins(18, 14, 18, 16)
        outer.setSpacing(12)

        head = QHBoxLayout()
        head.addWidget(make_label("Уведомления о цене (Alerts)", "sectionTitle"))
        self.alerts_count = make_label("", "muted")
        head.addWidget(self.alerts_count)
        head.addStretch(1)
        head.addWidget(make_label("Проверяются при каждом обновлении курсов — по live / кэш ценам", "hint"))
        outer.addLayout(head)

        # --- форма
        form = _container()
        form.setFixedWidth(270)
        fbox = QVBoxLayout(form)
        fbox.setContentsMargins(0, 0, 0, 0)
        fbox.setSpacing(6)

        self.alert_coin = QComboBox()
        self.alert_coin.setIconSize(QSize(18, 18))
        for symbol in COINS:
            self.alert_coin.addItem(coin_icon(symbol, 18), f"{symbol}  ·  {COIN_NAMES.get(symbol, symbol)}", symbol)
        self.alert_coin.currentIndexChanged.connect(lambda _i: self._update_threshold_hint())
        self.alert_condition = QComboBox()
        self.alert_condition.addItem("Выше или равно  ≥", "above")
        self.alert_condition.addItem("Ниже или равно  ≤", "below")

        self.threshold_edit = QLineEdit()
        self.threshold_edit.setPlaceholderText("0.00")
        self.threshold_edit.setValidator(QRegularExpressionValidator(_NUMBER_RE, self.threshold_edit))
        self.threshold_edit.textEdited.connect(lambda _t: set_prop(self.threshold_edit, "invalid", False))
        self.threshold_edit.returnPressed.connect(self._add_alert)
        self.threshold_price_button = QPushButton("Текущая")
        self.threshold_price_button.setProperty("variant", "ghost")
        self.threshold_price_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.threshold_price_button.clicked.connect(self._fill_threshold)
        threshold_row = _container()
        trow = QHBoxLayout(threshold_row)
        trow.setContentsMargins(0, 0, 0, 0)
        trow.setSpacing(6)
        trow.addWidget(self.threshold_edit, 1)
        trow.addWidget(self.threshold_price_button)

        self.add_alert_button = QPushButton("＋  Добавить Alert")
        self.add_alert_button.setProperty("variant", "primary")
        self.add_alert_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.add_alert_button.clicked.connect(self._add_alert)
        self.check_button = QPushButton("Проверить сейчас")
        self.check_button.setProperty("variant", "ghost")
        self.check_button.setToolTip("Проверить все активные алерты по текущим курсам")
        self.check_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.check_button.clicked.connect(self.alerts_check_requested.emit)
        self.alert_message = make_label("", "hint")
        self.alert_message.setWordWrap(True)

        for label, widget in (("Монета", self.alert_coin), ("Условие", self.alert_condition),
                              ("Пороговая цена, $", threshold_row)):
            fbox.addWidget(make_label(label, "fieldLabel"))
            fbox.addWidget(widget)
            fbox.addSpacing(4)
        fbox.addSpacing(4)
        fbox.addWidget(self.add_alert_button)
        fbox.addWidget(self.check_button)
        fbox.addWidget(self.alert_message)
        fbox.addStretch(1)

        # --- таблица
        table = QTableWidget(0, len(ALERT_COLUMNS))
        table.setHorizontalHeaderLabels(ALERT_COLUMNS)
        for col in range(len(ALERT_COLUMNS)):
            table.horizontalHeaderItem(col).setTextAlignment(
                (_LEFT if col in (0, 1, COL_STATUS) else _RIGHT) | Qt.AlignmentFlag.AlignVCenter
            )
        table.horizontalHeaderItem(3).setToolTip("На сколько процентов должна измениться цена, чтобы алерт сработал")
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        table.setAlternatingRowColors(True)
        style_table(table)
        table.setShowGrid(False)
        table.setWordWrap(False)
        table.setIconSize(QSize(22, 22))
        table.verticalHeader().setVisible(False)
        table.verticalHeader().setDefaultSectionSize(46)
        header = table.horizontalHeader()
        header.setHighlightSections(False)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        header.setMinimumSectionSize(40)
        for col in (1, 3):  # порог и «до порога» — по содержимому, чтобы суммы не обрезались
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        for col, width in ((0, 90), (COL_STATUS, 102), (COL_ACTIONS, 92)):  # 92: ячейка минус padding 2×10 = место под 2 кнопки
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.Fixed)
            table.setColumnWidth(col, width)
        table.setItemDelegateForColumn(
            COL_STATUS, BadgeDelegate({"active": styles.ACCENT, "triggered": styles.NEUTRAL}, table)
        )
        table.setMinimumHeight(250)
        self.alerts_table = table

        self.alerts_empty = make_label("Алертов пока нет — добавьте первый в форме слева", "muted")
        self.alerts_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.alerts_empty.setMinimumHeight(250)
        self.alerts_empty.hide()

        body = QHBoxLayout()
        body.setSpacing(18)
        body.addWidget(form)
        body.addWidget(table, 1)
        body.addWidget(self.alerts_empty, 1)
        outer.addLayout(body)
        return card

    # ============================================================ интерфейс
    def update_data(self, prices: PriceResult | None) -> None:
        self._prices = prices
        self._fill_alerts()
        self._update_threshold_hint()
        if self.isVisible():
            self._ensure_history()
            self._render()

    def update_histories(self, histories: dict[str, HistoryResult]) -> None:
        changed = False
        for coin, history in histories.items():
            if history.days == HISTORY_DAYS and self._is_better(history, self._histories.get(coin)):
                self._histories[coin] = history
                changed |= coin == self._current_coin()
        if changed and self.isVisible():
            self._render()

    def shutdown(self) -> None:
        if self._thread is not None and self._thread.isRunning():
            self._thread.wait()

    def show_alert_message(self, text: str, *, error: bool = False) -> None:
        self.alert_message.setText(("⚠  " if error else "✓  ") + text)
        set_prop(self.alert_message, "tone", "loss" if error else "profit")

    def select_coin(self, symbol: str) -> None:
        index = self.coin_combo.findData(symbol)
        if index >= 0:
            self.coin_combo.setCurrentIndex(index)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._ensure_history()  # сеть трогаем только когда вкладку открыли
        self._render()

    # ============================================================== история
    def _current_coin(self) -> str:
        return self.coin_combo.currentData()

    @staticmethod
    def _is_better(new: HistoryResult, old: HistoryResult | None) -> bool:
        if old is None or old.source == SOURCE_DEMO:
            return True
        return new.source != SOURCE_DEMO and (new.updated_at or 0) >= (old.updated_at or 0)

    @staticmethod
    def _needs_refresh(history: HistoryResult | None) -> bool:
        if history is None or history.source == SOURCE_DEMO or history.updated_at is None:
            return True
        return time.time() - history.updated_at > HISTORY_CACHE_TTL

    def _ensure_history(self) -> None:
        """Кэш из SQLite — сразу; устаревшую или недостающую историю — фоном."""
        coin = self._current_coin()
        if coin not in self._histories:
            cached = self.client.get_cached_history(coin, HISTORY_DAYS)  # чтение БД, без сети
            if cached is not None:
                self._histories[coin] = cached
        if not self._needs_refresh(self._histories.get(coin)):
            return
        if time.time() - self._last_attempt.get(coin, 0.0) < MIN_REQUEST_INTERVAL:
            return  # недавно пробовали — не дёргаем API (лимит 60 с)
        if self._thread is not None:
            return  # по окончании текущей загрузки _on_thread_finished вызовет нас снова
        self._last_attempt[coin] = time.time()
        thread = FunctionThread(lambda c=coin: self.client.get_price_history(c, HISTORY_DAYS), self)
        thread.succeeded.connect(self._on_history_loaded)
        thread.failed.connect(self._on_history_failed)
        thread.finished.connect(self._on_thread_finished)
        self._thread = thread
        self._set_loading_history(True)
        thread.start()

    def _on_history_loaded(self, history: HistoryResult) -> None:
        if self._is_better(history, self._histories.get(history.symbol)):
            self._histories[history.symbol] = history
            if history.source != SOURCE_DEMO:
                self.history_loaded.emit(history.symbol, history)
        if history.symbol == self._current_coin():
            self._render()

    def _on_history_failed(self, message: str) -> None:
        self.status_message.emit(f"Не удалось загрузить историю курса: {message}")

    def _on_thread_finished(self) -> None:
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.deleteLater()
        self._set_loading_history(False)
        if self.isVisible():
            self._ensure_history()  # пользователь мог выбрать другую монету во время загрузки
            self._render()

    def _set_loading_history(self, loading: bool) -> None:
        if loading:
            self.spinner.start()
        else:
            self.spinner.stop()
        self.loading_label.setVisible(loading)

    # ============================================================ отрисовка
    def _on_coin_changed(self, _index: int) -> None:
        self.alert_coin.setCurrentIndex(self.coin_combo.currentIndex())  # форма алерта — за выбором сверху
        self._update_chart_header()
        if self.isVisible():
            self._ensure_history()
            self._render()

    def _on_period_changed(self, days: int) -> None:
        self._days = days
        self._render()  # мгновенно: режем уже загруженные 365 дней

    def _quote(self, coin: str):
        if self._prices is None:
            return None
        return self._prices.quotes.get(coin)

    def _update_chart_header(self) -> None:
        coin = self._current_coin()
        self.chart_icon.setPixmap(coin_icon(coin, 34).pixmap(34, 34))
        self.chart_title.setText(f"{COIN_NAMES.get(coin, coin)} · {coin}")

    def _points_for_period(self, coin: str, history: HistoryResult) -> list[tuple[datetime, float]]:
        points = A.last_days(history.points, self._days)
        quote = self._quote(coin)
        # Дорисовываем текущий курс, если он свежее истории (тогда цена и алерты на графике совпадают с таблицей).
        if (points and history.source != SOURCE_DEMO and quote is not None and quote.source != SOURCE_DEMO
                and quote.updated_at and quote.updated_at > points[-1][0].timestamp() + 60):
            points = points + [(datetime.fromtimestamp(quote.updated_at), quote.price)]
        return points

    def _render(self) -> None:
        coin = self._current_coin()
        self._update_chart_header()
        history = self._histories.get(coin)
        if history is None or len(history.points) < 2:
            loading = self._thread is not None
            self.price_chart.show_message("Загрузка истории курса…" if loading else "Нет данных об истории курса")
            self._chart_key = None
            for card in (self.card_min, self.card_max, self.card_avg, self.card_vol):
                card.clear()
            self.price_label.setText("—")
            self.change_pill.setText("")
            self.change_hint.setText("")
            self.history_badge.set_source("loading" if loading else SOURCE_DEMO)
            self.history_message.setText("")
            return

        points = self._points_for_period(coin, history)
        stats = A.price_statistics(points)
        alerts = self.db.get_alerts(coin=coin)
        # Полная перерисовка matplotlib — самая дорогая операция вкладки. Делаем её только
        # если данные графика изменились (раньше — при каждом открытии вкладки и каждом
        # обновлении курсов, даже когда рисовать нужно было то же самое).
        chart_key = (
            coin, self._days, history.source, history.updated_at, len(points), points[0], points[-1],
            stats.mean_price if stats else None,
            tuple((a["id"], a["direction"], a["threshold"], a.get("is_active")) for a in alerts),
        )
        if chart_key != self._chart_key:
            self.price_chart.plot(points, average=stats.mean_price if stats else None, alerts=alerts)
            self._chart_key = chart_key

        first, current = points[0][1], points[-1][1]
        change = current - first
        change_pct = change / first * 100 if first else 0.0
        tone = styles.tone_name(change)
        self.price_label.setText(fmt_price(current))
        self.change_pill.setText(fmt_pct(change_pct))
        set_prop(self.change_pill, "tone", tone)
        self.change_hint.setText(f"{fmt_money(change, signed=True)} за {self._days} дней")

        self._update_stats(stats, current)
        self.history_badge.set_source(history.source)
        age = fmt_age(history.updated_at) if history.updated_at else "демо-данные"
        self.history_message.setText(f"{history.message or 'История курса CoinGecko'} · {age}")

    def _update_stats(self, stats: A.PriceStats | None, current: float) -> None:
        if stats is None:
            for card in (self.card_min, self.card_max, self.card_avg, self.card_vol):
                card.clear()
            return

        def versus(reference: float, what: str) -> str:
            diff = (current / reference - 1) * 100 if reference else 0.0
            return f"Текущая {colored(fmt_pct(diff), diff)} от {what}"

        self.card_min.set_value(fmt_price(stats.min_price))
        self.card_min.set_subtitle(f"{stats.min_day:%d.%m.%Y}<br>{versus(stats.min_price, 'минимума')}")
        self.card_max.set_value(fmt_price(stats.max_price))
        self.card_max.set_subtitle(f"{stats.max_day:%d.%m.%Y}<br>{versus(stats.max_price, 'максимума')}")
        self.card_avg.set_value(fmt_price(stats.mean_price))
        self.card_avg.set_subtitle(f"По {stats.days} дневным закрытиям<br>{versus(stats.mean_price, 'средней')}")

        annual = stats.annualized_volatility_pct
        level = "низкая" if annual < 40 else "средняя" if annual < 80 else "высокая"
        self.card_vol.set_value(f"{stats.volatility_pct:.2f}%")
        self.card_vol.set_delta(level)
        self.card_vol.set_subtitle(f"σ дневных доходностей<br>Годовая: {annual:.1f}% (σ × √365)")

    # ============================================================== алерты
    def _fill_alerts(self) -> None:
        alerts = sorted(self.db.get_alerts(), key=lambda a: (0 if a["is_active"] else 1, -a["id"]))
        table = self.alerts_table
        table.clearContents()
        table.setRowCount(len(alerts))
        bold = styles.numeric_font(table.font(), bold=True)
        num = styles.numeric_font(table.font())

        for row, alert in enumerate(alerts):
            coin, active = alert["coin"], bool(alert["is_active"])
            sign = "≥" if alert["direction"] == "above" else "≤"
            quote = self._quote(coin)

            coin_item = SortableItem(f" {coin}", coin, align=_LEFT, font=bold)
            coin_item.setIcon(coin_icon(coin, 22))
            condition = SortableItem(f"{sign} {fmt_price(alert['threshold'])}", alert["threshold"], align=_LEFT,
                                     font=bold, color=styles.WARNING if active else styles.TEXT_MUTED)
            if quote is None:
                price_item = SortableItem("—", None, font=num)
            else:
                price_item = SortableItem(fmt_price(quote.price), quote.price, font=num,
                                          color=styles.TEXT_MUTED if quote.source == SOURCE_DEMO else None)
                if quote.source == SOURCE_DEMO:
                    price_item.setToolTip("Демо-цена — по ней алерты не проверяются")

            if not active:
                distance = SortableItem(
                    f"по {fmt_price(alert['triggered_price'])}" if alert["triggered_price"] else "—",
                    None, font=num, color=styles.TEXT_MUTED,
                )
            elif quote is not None and quote.price > 0:
                needed = (alert["threshold"] / quote.price - 1) * 100
                distance = SortableItem(fmt_pct(needed), needed, font=num, color=styles.TEXT_MUTED)
                distance.setToolTip(f"Цене {coin} нужно измениться на {fmt_pct(needed)}, чтобы алерт сработал")
            else:
                distance = SortableItem("—", None, font=num)

            status = SortableItem("АКТИВЕН" if active else "СРАБОТАЛ", None, align=_LEFT)
            status.setData(Qt.ItemDataRole.UserRole, "active" if active else "triggered")
            status.setToolTip(f"Создан: {alert['created_at']}" if active
                              else f"Сработал: {alert['triggered_at']} по {fmt_price(alert['triggered_price'] or 0)}")

            for col, item in enumerate((coin_item, condition, price_item, distance, status)):
                table.setItem(row, col, item)
            table.setCellWidget(row, COL_ACTIONS, self._actions_widget(alert["id"], active))

        active_count = sum(1 for a in alerts if a["is_active"])
        self.alerts_count.setText(
            f"· активных: {active_count} · сработало: {len(alerts) - active_count}" if alerts else ""
        )
        table.setVisible(bool(alerts))
        self.alerts_empty.setVisible(not alerts)

    def _actions_widget(self, alert_id: int, active: bool) -> QWidget:
        box = _container()
        row = QHBoxLayout(box)
        row.setContentsMargins(0, 0, 2, 0)
        row.setSpacing(5)
        row.addStretch(1)
        if not active:
            again = QPushButton("↺")
            again.setProperty("variant", "icon")
            again.setToolTip("Включить снова (сработает повторно, если условие всё ещё выполняется)")
            again.setCursor(Qt.CursorShape.PointingHandCursor)
            again.clicked.connect(lambda _=False, a=alert_id: self._reactivate_alert(a))
            row.addWidget(again)
        delete = QPushButton("✕")
        delete.setProperty("variant", "icon")
        delete.setProperty("danger", True)
        delete.setToolTip("Удалить алерт")
        delete.setCursor(Qt.CursorShape.PointingHandCursor)
        delete.clicked.connect(lambda _=False, a=alert_id: self._delete_alert(a))
        row.addWidget(delete)
        return box

    def _update_threshold_hint(self) -> None:
        quote = self._quote(self.alert_coin.currentData())
        coin = self.alert_coin.currentData()
        self.threshold_price_button.setToolTip(
            f"Подставить текущий курс {coin}: {fmt_price(quote.price)}" if quote else "Курс ещё не загружен"
        )

    def _fill_threshold(self) -> None:
        quote = self._quote(self.alert_coin.currentData())
        if quote is None:
            self.show_alert_message("Курс ещё не загружен — введите порог вручную", error=True)
            return
        self.threshold_edit.setText(_plain_number(quote.price))
        set_prop(self.threshold_edit, "invalid", False)

    def _add_alert(self) -> None:
        text = self.threshold_edit.text().strip()
        if not text:
            set_prop(self.threshold_edit, "invalid", True)
            self.threshold_edit.setFocus()
            self.show_alert_message("Укажите пороговую цену", error=True)
            return
        coin = self.alert_coin.currentData()
        direction = self.alert_condition.currentData()
        try:
            alert_id = self.db.add_alert(coin, direction, text)
        except ValueError as exc:
            set_prop(self.threshold_edit, "invalid", True)
            self.show_alert_message(str(exc), error=True)
            return
        except sqlite3.Error as exc:
            log.exception("Ошибка добавления алерта")
            self.show_alert_message(f"Ошибка базы данных: {exc}", error=True)
            return
        sign = "≥" if direction == "above" else "≤"
        self.show_alert_message(f"Alert #{alert_id}: {coin} {sign} {fmt_price(_parse(text) or 0)} добавлен")
        self.threshold_edit.clear()
        set_prop(self.threshold_edit, "invalid", False)
        # MainWindow.recalculate() сразу проверит алерты — если условие уже выполнено, будет уведомление.
        self.data_changed.emit()

    def _reactivate_alert(self, alert_id: int) -> None:
        if self.db.set_alert_active(alert_id, True):
            self.show_alert_message(f"Alert #{alert_id} снова активен")
            self.data_changed.emit()

    def _delete_alert(self, alert_id: int) -> None:
        if self.db.delete_alert(alert_id):
            self.show_alert_message(f"Alert #{alert_id} удалён")
            self.data_changed.emit()
