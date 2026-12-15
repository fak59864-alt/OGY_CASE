"""
ui_trades.py — Окно 2 «История сделок».

Сверху вниз (страница прокручивается, заголовок остаётся на месте):
  1. Форма новой сделки (тип, дата, монета, объём, цена с подстановкой курса, комиссия).
  2. Графики: накопительная стоимость портфеля и donut распределения активов.
  3. Таблица всех сделок с фильтрами, P&L каждой сделки и удалением.

Вкладка не ходит в сеть: курсы приходят через update_data(), история курсов — через
update_histories(). После добавления/удаления сделки испускается data_changed,
и MainWindow пересчитывает ВСЕ вкладки по уже загруженным курсам.
"""
from __future__ import annotations

import logging
import sqlite3

from PyQt6.QtCore import QDate, QRegularExpression, QSize, Qt, QTimer
from PyQt6.QtGui import QKeySequence, QRegularExpressionValidator, QShortcut
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QComboBox,
    QDateEdit,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

import analytics as A
import styles
from api_client import SOURCE_DEMO, HistoryResult, PriceResult
from config import COIN_NAMES, COINS
from database import Database
from ui_charts import AllocationChart, AllocationLegend, ValueChart
from ui_common import (
    BadgeDelegate,
    BasePage,
    ElidedLabel,
    SortableItem,
    coin_icon,
    fmt_amount,
    fmt_money,
    fmt_pct,
    fmt_price,
    PRIMARY_GLOW,
    attach_glow,
    make_card,
    make_label,
    make_scroll_transparent,
    set_prop,
    style_glass_table,
)

log = logging.getLogger(__name__)

_LEFT = Qt.AlignmentFlag.AlignLeft
_RIGHT = Qt.AlignmentFlag.AlignRight
ID_ROLE = Qt.ItemDataRole.UserRole + 2  # id сделки в ячейке «Дата»

COLUMNS: list[tuple[str, str]] = [
    ("Дата", ""),
    ("Монета", ""),
    ("Тип", "BUY — покупка, SELL — продажа"),
    ("Объём", ""),
    ("Цена", "Цена за одну монету"),
    ("Комиссия", ""),
    ("Сумма", "Покупка: объём × цена + комиссия (затраты).\nПродажа: объём × цена − комиссия (выручка)."),
    ("P&L, $", "Покупка — оценка по текущему курсу.\nПродажа — зафиксированный результат."),
    ("P&L, %", "Покупка — от затрат на покупку.\nПродажа — от себестоимости проданных монет."),
]
COL_DATE, COL_TYPE = 0, 2
FIXED_WIDTHS = {0: 110, 1: 104, 2: 86}

_NUMBER_RE = QRegularExpression(r"^\d{0,12}([.,]\d{0,8})?$")
FEE_RATE = 0.001  # кнопка «0.1%»


def _parse(text: str) -> float | None:
    try:
        return float(text.strip().replace(",", "."))
    except ValueError:
        return None


def _plain_number(value: float) -> str:
    """Число для поля ввода: 46997.00 / 0.763288 (без разделителей тысяч)."""
    if value >= 1:
        return f"{value:.2f}"
    return f"{value:.8f}".rstrip("0").rstrip(".")


class TradesPage(BasePage):
    MAX_VISIBLE_ROWS = 10  # дальше таблица прокручивается сама

    def __init__(self, db: Database, parent: QWidget | None = None) -> None:
        super().__init__("История сделок", "Новые сделки, доходность каждой сделки и динамика портфеля", parent)
        self.db = db
        self._prices: PriceResult | None = None
        self._histories: dict[str, HistoryResult] = {}
        self._trades: list[dict] = []
        self._results: list[A.TradeResult] = []
        self._positions: list[A.Position] = []
        self._price_autofilled = True  # цену подставили мы, а не пользователь → можно обновлять

        self._message_timer = QTimer(self)
        self._message_timer.setSingleShot(True)
        self._message_timer.timeout.connect(lambda: self.form_message.setText(""))

        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)
        layout.addWidget(self._build_form())
        layout.addLayout(self._build_charts())
        layout.addWidget(self._build_table_card())
        layout.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(body)
        make_scroll_transparent(scroll)
        self.content.addWidget(scroll, 1)

    # =================================================================== форма
    def _build_form(self) -> QFrame:
        card = make_card()
        outer = QVBoxLayout(card)
        outer.setContentsMargins(18, 14, 18, 16)
        outer.setSpacing(12)

        head = QHBoxLayout()
        head.addWidget(make_label("Новая сделка", "sectionTitle"))
        head.addSpacing(16)
        self.form_message = ElidedLabel()
        self.form_message.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        head.addWidget(self.form_message, 1)
        outer.addLayout(head)

        # --- тип: сегменты «Покупка / Продажа»
        self.buy_button = self._segment("Покупка", "buy")
        self.sell_button = self._segment("Продажа", "sell")
        self.buy_button.setChecked(True)
        self.type_group = QButtonGroup(self)
        self.type_group.setExclusive(True)
        self.type_group.addButton(self.buy_button)
        self.type_group.addButton(self.sell_button)
        self.type_group.buttonClicked.connect(lambda _b: self._on_form_context_changed())
        segments = QWidget()
        segments.setObjectName("container")
        seg_row = QHBoxLayout(segments)
        seg_row.setContentsMargins(0, 0, 0, 0)
        seg_row.setSpacing(6)
        seg_row.addWidget(self.buy_button)
        seg_row.addWidget(self.sell_button)

        # --- дата и монета
        self.date_edit = QDateEdit(QDate.currentDate())
        self.date_edit.setCalendarPopup(True)
        self.date_edit.setDisplayFormat("dd.MM.yyyy")
        self.date_edit.setMinimumDate(QDate(2009, 1, 3))
        self.date_edit.setMaximumDate(QDate.currentDate())  # будущие даты выбрать нельзя
        self.date_edit.dateChanged.connect(lambda _d: set_prop(self.date_edit, "invalid", False))

        self.coin_combo = QComboBox()
        self.coin_combo.setIconSize(QSize(18, 18))
        for symbol in COINS:
            self.coin_combo.addItem(coin_icon(symbol, 18), f"{symbol}  ·  {COIN_NAMES.get(symbol, symbol)}", symbol)
        self.coin_combo.currentIndexChanged.connect(self._on_coin_changed)

        # --- числа
        self.amount_edit = self._number_edit("0.00")
        self.price_edit = self._number_edit("0.00")
        self.price_edit.textEdited.connect(lambda _t: setattr(self, "_price_autofilled", False))
        self.fee_edit = self._number_edit("0.00")

        self.price_button = QPushButton("Текущая")
        self.price_button.setProperty("variant", "ghost")
        self.price_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.price_button.clicked.connect(self._fill_current_price)
        self.fee_button = QPushButton("0.1%")
        self.fee_button.setProperty("variant", "ghost")
        self.fee_button.setToolTip("Посчитать типичную комиссию биржи: 0.1% от суммы сделки")
        self.fee_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.fee_button.clicked.connect(self._fill_fee)

        self.total_label = make_label("—", "fieldValue")
        self.total_label.setFont(styles.numeric_font(self.total_label.font(), bold=True))
        self.total_label.setToolTip("Покупка: объём × цена + комиссия\nПродажа: объём × цена − комиссия")

        self.add_button = QPushButton("＋  Добавить сделку")
        self.add_button.setProperty("variant", "primary")
        attach_glow(self.add_button, PRIMARY_GLOW, alpha=80, blur=20)
        self.add_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.add_button.clicked.connect(self._add_trade)

        self.amount_label = make_label("Объём", "fieldLabel")
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(6)
        cells = [
            (0, 0, make_label("Тип сделки", "fieldLabel"), segments),
            (0, 1, make_label("Дата", "fieldLabel"), self.date_edit),
            (0, 2, make_label("Монета", "fieldLabel"), self.coin_combo),
            (0, 3, self.amount_label, self.amount_edit),
            (1, 0, make_label("Цена за монету, $", "fieldLabel"), self._with_button(self.price_edit, self.price_button)),
            (1, 1, make_label("Комиссия, $", "fieldLabel"), self._with_button(self.fee_edit, self.fee_button)),
            (1, 2, make_label("Сумма сделки", "fieldLabel"), self.total_label),
            (1, 3, make_label("", "fieldLabel"), self.add_button),
        ]
        for row, col, label, field in cells:
            grid.addWidget(label, row * 2, col)
            grid.addWidget(field, row * 2 + 1, col)
        for col in range(4):
            grid.setColumnStretch(col, 1)
        grid.setRowMinimumHeight(2, 22)  # воздух между рядами полей
        outer.addLayout(grid)
        return card

    @staticmethod
    def _segment(text: str, side: str) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName("segment")
        button.setProperty("side", side)
        button.setCheckable(True)
        # выбранная сторона — цветная стеклянная капля с мягким свечением
        attach_glow(button, styles.PROFIT if side == "buy" else styles.SELL_COLOR,
                    alpha=70, blur=18, only_when_checked=True)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        return button

    def _number_edit(self, placeholder: str) -> QLineEdit:
        edit = QLineEdit()
        edit.setPlaceholderText(placeholder)
        edit.setValidator(QRegularExpressionValidator(_NUMBER_RE, edit))  # только число, «.» или «,»
        edit.textEdited.connect(lambda _t, e=edit: set_prop(e, "invalid", False))
        edit.textChanged.connect(lambda _t: self._update_total())
        edit.returnPressed.connect(self._add_trade)
        return edit

    @staticmethod
    def _with_button(edit: QLineEdit, button: QPushButton) -> QWidget:
        box = QWidget()
        box.setObjectName("container")
        row = QHBoxLayout(box)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        row.addWidget(edit, 1)
        row.addWidget(button)
        return box

    # ================================================================= графики
    def _build_charts(self) -> QHBoxLayout:
        value_card = make_card()
        value_card.setFixedHeight(310)
        box = QVBoxLayout(value_card)
        box.setContentsMargins(18, 14, 14, 8)
        box.setSpacing(4)
        head = QHBoxLayout()
        head.addWidget(make_label("Стоимость портфеля", "sectionTitle"))
        self.value_hint = make_label("", "hint")
        self.value_hint.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        head.addWidget(self.value_hint, 1)
        box.addLayout(head)
        self.value_chart = ValueChart()
        box.addWidget(self.value_chart, 1)

        alloc_card = make_card()
        alloc_card.setFixedHeight(310)
        box = QVBoxLayout(alloc_card)
        box.setContentsMargins(18, 14, 18, 12)
        box.setSpacing(4)
        head = QHBoxLayout()
        head.addWidget(make_label("Распределение активов", "sectionTitle"))
        head.addStretch(1)
        head.addWidget(make_label("по текущей стоимости", "hint"))
        box.addLayout(head)
        inner = QHBoxLayout()
        inner.setSpacing(10)
        self.alloc_chart = AllocationChart()
        self.alloc_legend = AllocationLegend()
        inner.addWidget(self.alloc_chart, 1)
        inner.addWidget(self.alloc_legend)
        box.addLayout(inner, 1)

        row = QHBoxLayout()
        row.setSpacing(16)
        row.addWidget(value_card, 3)
        row.addWidget(alloc_card, 2)
        return row

    # ================================================================= таблица
    def _build_table_card(self) -> QFrame:
        card = make_card()
        box = QVBoxLayout(card)
        box.setContentsMargins(0, 14, 0, 12)
        box.setSpacing(10)

        head = QHBoxLayout()
        head.setContentsMargins(18, 0, 18, 0)
        head.setSpacing(10)
        head.addWidget(make_label("Сделки", "sectionTitle"))
        self.count_label = make_label("", "muted")
        head.addWidget(self.count_label)
        head.addStretch(1)

        self.coin_filter = QComboBox()
        self.coin_filter.setIconSize(QSize(16, 16))
        self.coin_filter.addItem("Все монеты", None)
        for symbol in COINS:
            self.coin_filter.addItem(coin_icon(symbol, 16), symbol, symbol)
        self.coin_filter.setMinimumWidth(140)
        self.type_filter = QComboBox()
        for text, value in (("Все типы", None), ("Покупки", "buy"), ("Продажи", "sell")):
            self.type_filter.addItem(text, value)
        self.type_filter.setMinimumWidth(130)
        for combo in (self.coin_filter, self.type_filter):
            combo.currentIndexChanged.connect(lambda _i: self._fill_table())

        self.reset_button = QPushButton("Сбросить")
        self.reset_button.setProperty("variant", "ghost")
        self.reset_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.reset_button.clicked.connect(self.reset_filters)
        self.delete_button = QPushButton("Удалить")
        self.delete_button.setProperty("variant", "danger")
        self.delete_button.setToolTip("Удалить выбранную сделку (Delete)")
        self.delete_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.delete_button.setEnabled(False)
        self.delete_button.clicked.connect(self.delete_selected)

        for widget in (self.coin_filter, self.type_filter, self.reset_button):
            head.addWidget(widget)
        head.addSpacing(8)
        head.addWidget(self.delete_button)
        box.addLayout(head)

        table = QTableWidget(0, len(COLUMNS))
        for col, (title, tip) in enumerate(COLUMNS):
            item = SortableItem(title, align=_LEFT if col <= COL_TYPE else _RIGHT)
            item.setToolTip(tip)
            table.setHorizontalHeaderItem(col, item)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.setAlternatingRowColors(True)
        style_glass_table(table)
        table.setShowGrid(False)
        table.setWordWrap(False)
        table.setIconSize(QSize(22, 22))
        table.verticalHeader().setVisible(False)
        table.verticalHeader().setDefaultSectionSize(44)
        table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        header = table.horizontalHeader()
        header.setHighlightSections(False)
        header.setMinimumSectionSize(70)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        for col, width in FIXED_WIDTHS.items():
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.Fixed)
            table.setColumnWidth(col, width)
        self._badge_delegate = BadgeDelegate({"buy": styles.PROFIT, "sell": styles.SELL_COLOR}, table)
        table.setItemDelegateForColumn(COL_TYPE, self._badge_delegate)
        table.setSortingEnabled(True)
        table.sortByColumn(COL_DATE, Qt.SortOrder.DescendingOrder)  # новые сделки сверху
        table.itemSelectionChanged.connect(
            lambda: self.delete_button.setEnabled(self._selected_trade() is not None)
        )
        QShortcut(QKeySequence(QKeySequence.StandardKey.Delete), table, activated=self.delete_selected)
        self._num_font = styles.numeric_font(table.font())
        self._bold_font = styles.numeric_font(table.font(), bold=True)
        self.table = table
        box.addWidget(table)

        self.empty_label = make_label("", "muted")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setContentsMargins(0, 28, 0, 28)
        self.empty_label.hide()
        box.addWidget(self.empty_label)

        foot = make_label(
            "P&L покупки — как изменилась стоимость купленных монет по текущему курсу; "
            "P&L продажи — зафиксированный результат относительно средней цены покупки (с комиссиями).",
            "hint",
        )
        foot.setWordWrap(True)
        foot.setContentsMargins(18, 0, 18, 0)
        box.addWidget(foot)
        return card

    # ================================================================== данные
    def update_data(self, prices: PriceResult | None) -> None:
        self._prices = prices
        quotes = prices.quotes if prices else {}
        self._trades = self.db.get_trades()
        self._results = A.trade_results(self._trades, quotes)
        self._positions = A.build_positions(self._trades, quotes)

        self._fill_table()
        self._redraw_value_chart()
        self._redraw_allocation()
        if self._price_autofilled:
            self._fill_current_price(silent=True)
        self._on_form_context_changed()

    def update_histories(self, histories: dict[str, HistoryResult]) -> None:
        self._histories = dict(histories)
        self._redraw_value_chart()

    def reset_filters(self) -> None:
        for combo in (self.coin_filter, self.type_filter):
            combo.blockSignals(True)
            combo.setCurrentIndex(0)
            combo.blockSignals(False)
        self._fill_table()

    # ================================================================ таблица
    def _fill_table(self) -> None:
        rows = A.filter_trade_results(self._results, self.coin_filter.currentData(), self.type_filter.currentData())
        table = self.table
        table.setSortingEnabled(False)  # иначе строки перемешаются во время заполнения
        table.clearContents()
        table.setRowCount(len(rows))
        num, bold = self._num_font, self._bold_font

        for row, r in enumerate(rows):
            date_item = SortableItem(f"{r.trade_date:%d.%m.%Y}", r.trade_date.toordinal() * 1e6 + (r.id or 0),
                                     align=_LEFT, font=num)
            date_item.setData(ID_ROLE, r.id)
            coin_item = SortableItem(f" {r.coin}", r.coin, align=_LEFT, font=bold)
            coin_item.setIcon(coin_icon(r.coin, 22))
            coin_item.setToolTip(COIN_NAMES.get(r.coin, r.coin))
            type_item = SortableItem("BUY" if r.trade_type == "buy" else "SELL", r.trade_type, align=_LEFT)
            type_item.setData(Qt.ItemDataRole.UserRole, r.trade_type)  # ключ цвета для BadgeDelegate
            type_item.setToolTip("Покупка" if r.trade_type == "buy" else "Продажа")

            pnl_tip = ("Зафиксированный результат продажи" if r.realized
                       else "Оценка по текущему курсу (монеты ещё не проданы)")
            pnl_font = bold if r.realized else num
            pnl = SortableItem(fmt_money(r.pnl, signed=True), r.pnl, font=pnl_font,
                               color=styles.tone_color(r.pnl))
            pnl_pct = SortableItem(fmt_pct(r.pnl_pct), r.pnl_pct, font=pnl_font, color=styles.tone_color(r.pnl_pct))
            pnl.setToolTip(pnl_tip)
            pnl_pct.setToolTip(pnl_tip)

            items = [
                date_item,
                coin_item,
                type_item,
                SortableItem(fmt_amount(r.amount), r.amount, font=num),
                SortableItem(fmt_price(r.price), r.price, font=num),
                SortableItem(fmt_money(r.fee), r.fee, font=num, color=styles.TEXT_MUTED),
                SortableItem(fmt_money(r.total), r.total, font=num),
                pnl,
                pnl_pct,
            ]
            for col, item in enumerate(items):
                table.setItem(row, col, item)

        table.setSortingEnabled(True)
        self._fit_table_height(len(rows))

        total = len(self._results)
        self.count_label.setText("" if not total else f"· {total}" if len(rows) == total else f"· {len(rows)} из {total}")
        self.empty_label.setText("Сделок пока нет — добавьте первую в форме выше" if not total
                                 else "Нет сделок по выбранным фильтрам")
        self.empty_label.setVisible(not rows)
        table.setVisible(bool(rows))
        self.delete_button.setEnabled(self._selected_trade() is not None)

    def _fit_table_height(self, rows: int) -> None:
        """Таблица по высоте строк (до MAX_VISIBLE_ROWS) — страница прокручивается целиком."""
        visible = max(1, min(rows, self.MAX_VISIBLE_ROWS))
        header = self.table.horizontalHeader().sizeHint().height()
        row_height = self.table.verticalHeader().defaultSectionSize()
        self.table.setFixedHeight(header + visible * row_height + 2 * self.table.frameWidth() + 2)

    def _selected_trade(self) -> A.TradeResult | None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return None
        item = self.table.item(rows[0].row(), COL_DATE)
        trade_id = item.data(ID_ROLE) if item is not None else None
        return next((r for r in self._results if r.id == trade_id), None)

    def delete_selected(self) -> None:
        trade = self._selected_trade()
        if trade is None:
            return
        kind = "BUY" if trade.trade_type == "buy" else "SELL"
        answer = QMessageBox.question(
            self,
            "Удаление сделки",
            f"Удалить сделку #{trade.id}?\n\n{trade.trade_date:%d.%m.%Y} · {kind} "
            f"{fmt_amount(trade.amount)} {trade.coin} по {fmt_price(trade.price)}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            deleted = self.db.delete_trade(trade.id)
        except ValueError as exc:  # на эту покупку опирается более поздняя продажа
            QMessageBox.warning(
                self,
                "Сделку нельзя удалить",
                f"{exc}.\n\nНа эту покупку опирается более поздняя продажа — "
                "сначала удалите продажу, затем покупку.",
            )
            return
        except sqlite3.Error as exc:
            log.exception("Ошибка удаления сделки")
            QMessageBox.critical(self, "Ошибка базы данных", str(exc))
            return
        message = f"Сделка #{trade.id} удалена" if deleted else f"Сделка #{trade.id} уже была удалена"
        self.status_message.emit(message)
        self.data_changed.emit()

    # ================================================================ графики
    def _redraw_value_chart(self) -> None:
        usable = {coin: h.points for coin, h in self._histories.items() if h.source != SOURCE_DEMO and h.points}
        quotes = self._prices.quotes if self._prices else {}
        self.value_chart.plot(A.portfolio_value_history(self._trades, usable, current_prices=quotes))

        needed = {t["coin"] for t in self._trades}
        covered = needed & usable.keys()
        if not needed or covered == needed:
            self.value_hint.setText("дневные курсы CoinGecko" if needed else "")
            self.value_hint.setToolTip("")
        else:
            self.value_hint.setText(f"история курсов: {len(covered)} из {len(needed)} монет")
            self.value_hint.setToolTip("История загружается в фоне. Пока для остальных монет "
                                       "используются цены сделок — график дорисуется сам.")

    def _redraw_allocation(self) -> None:
        items = A.allocation(self._positions, min_share_pct=3.0)  # мелочь < 3% → «Другие»
        self.alloc_chart.plot(items)
        self.alloc_legend.set_items(items)

    # ================================================================== форма
    def _current_price(self, coin: str) -> float | None:
        if self._prices is None or coin not in self._prices.quotes:
            return None
        return self._prices.quotes[coin].price

    def _holding(self, coin: str) -> float:
        return next((p.amount for p in self._positions if p.coin == coin), 0.0)

    def _on_coin_changed(self, _index: int) -> None:
        if self._price_autofilled or not self.price_edit.text().strip():
            self._fill_current_price(silent=True)
        self._on_form_context_changed()

    def _on_form_context_changed(self) -> None:
        """Подписи, зависящие от монеты и типа сделки."""
        coin = self.coin_combo.currentData()
        if self.sell_button.isChecked():
            held = self._holding(coin)
            self.amount_label.setText(f"Объём · доступно {fmt_amount(held)}" if held > 0 else "Объём · нет в портфеле")
        else:
            self.amount_label.setText("Объём")
        price = self._current_price(coin)
        self.price_button.setToolTip(
            f"Подставить текущий курс {coin}: {fmt_price(price)}" if price else "Курс ещё не загружен"
        )
        self._update_total()

    def _fill_current_price(self, *, silent: bool = False) -> None:
        coin = self.coin_combo.currentData()
        price = self._current_price(coin)
        if price is None:
            if not silent:
                self._show_form_message(f"Курс {coin} ещё не загружен — введите цену вручную", error=True)
            return
        self.price_edit.setText(_plain_number(price))
        set_prop(self.price_edit, "invalid", False)
        self._price_autofilled = True

    def _fill_fee(self) -> None:
        amount, price = _parse(self.amount_edit.text()), _parse(self.price_edit.text())
        if not amount or not price:
            self._show_form_message("Сначала укажите объём и цену — комиссия считается от суммы", error=True)
            return
        fee = amount * price * FEE_RATE
        self.fee_edit.setText(f"{fee:.2f}" if fee >= 0.01 else f"{fee:.6f}".rstrip("0").rstrip("."))
        set_prop(self.fee_edit, "invalid", False)

    def _update_total(self) -> None:
        amount, price = _parse(self.amount_edit.text()), _parse(self.price_edit.text())
        fee = _parse(self.fee_edit.text()) or 0.0
        if not amount or not price:
            self.total_label.setText("—")
            return
        gross = amount * price
        self.total_label.setText(fmt_money(gross + fee if self.buy_button.isChecked() else gross - fee))

    def _show_form_message(self, text: str, *, error: bool) -> None:
        self.form_message.setText(("⚠  " if error else "✓  ") + text)
        set_prop(self.form_message, "tone", "loss" if error else "profit")
        self._message_timer.start(12_000 if error else 6_000)

    def _mark_invalid(self, message: str) -> None:
        """Подсвечивает поле, к которому относится ошибка из database.py."""
        targets = {
            "Объём": self.amount_edit,
            "Недостаточно": self.amount_edit,
            "Цена": self.price_edit,
            "Комиссия": self.fee_edit,
            "Дата": self.date_edit,
        }
        for prefix, widget in targets.items():
            if message.startswith(prefix):
                set_prop(widget, "invalid", True)
                widget.setFocus()
                return

    def _add_trade(self) -> None:
        empty = [(edit, name) for edit, name in ((self.amount_edit, "объём"), (self.price_edit, "цену"))
                 if not edit.text().strip()]
        if empty:
            for edit, _ in empty:
                set_prop(edit, "invalid", True)
            empty[0][0].setFocus()
            self._show_form_message("Укажите " + " и ".join(name for _, name in empty), error=True)
            return

        coin = self.coin_combo.currentData()
        trade_type = "buy" if self.buy_button.isChecked() else "sell"
        try:
            trade_id = self.db.add_trade(
                self.date_edit.date().toPyDate(),
                coin,
                trade_type,
                self.amount_edit.text(),
                self.price_edit.text(),
                self.fee_edit.text() or 0,
            )
        except ValueError as exc:  # понятное сообщение из database.py — прямо в форме
            self._mark_invalid(str(exc))
            self._show_form_message(str(exc), error=True)
            return
        except sqlite3.Error as exc:
            log.exception("Ошибка добавления сделки")
            self._show_form_message(f"Ошибка базы данных: {exc}", error=True)
            return

        verb = "Покупка" if trade_type == "buy" else "Продажа"
        text = f"{verb} {fmt_amount(_parse(self.amount_edit.text()) or 0)} {coin} добавлена — сделка #{trade_id}"
        self._show_form_message(text, error=False)
        self.amount_edit.clear()
        self.fee_edit.clear()
        self.status_message.emit(text)
        self.data_changed.emit()  # MainWindow.recalculate(): пересчёт всех вкладок без запроса к API
