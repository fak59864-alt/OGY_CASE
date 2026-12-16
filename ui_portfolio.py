"""
ui_portfolio.py — Окно 1 «Портфель».

Сводка (5 карточек) → строка статуса источника данных → таблица открытых позиций.
Вкладка не ходит в сеть сама: курсы ей передаёт MainWindow через update_data(),
а кнопка «Обновить курсы» лишь испускает refresh_requested.
"""
from __future__ import annotations

import logging
import sys
from datetime import date
from pathlib import Path

from PyQt6.QtCore import QLocale, QSize, QStandardPaths, Qt, QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

import analytics as A
import styles
from api_client import SOURCE_DEMO, PriceResult
from config import COIN_NAMES
from database import Database
from ui_common import (
    BasePage,
    ElidedLabel,
    SortableItem,
    SourceBadge,
    SummaryCard,
    coin_icon,
    colored,
    fmt_age,
    fmt_amount,
    fmt_money,
    fmt_pct,
    fmt_price,
    make_card,
    make_label,
    style_table,
)

log = logging.getLogger(__name__)


def excel_csv_format() -> tuple[str, bool]:
    """
    Разделители CSV под региональные настройки, с которыми Excel открывает файл
    двойным щелчком: (разделитель столбцов, десятичная запятая?).

    Excel берёт «разделитель элементов списка» и «десятичный разделитель» из
    настроек Windows. В русском формате это ';' и ',', в английском — ',' и '.'.
    Если писать файл всегда в русском формате, Excel с английскими настройками
    режет строки по запятым внутри чисел и заголовков.
    """
    list_sep = decimal = ""
    if sys.platform == "win32":
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\International") as key:
                list_sep = str(winreg.QueryValueEx(key, "sList")[0])
                decimal = str(winreg.QueryValueEx(key, "sDecimal")[0])
        except OSError:
            log.warning("Не удалось прочитать региональные настройки Windows", exc_info=True)
    if len(decimal) != 1:
        decimal = QLocale.system().decimalPoint() or ","
    decimal_comma = decimal == ","
    if len(list_sep) != 1 or list_sep in "\"\r\n":
        list_sep = ";" if decimal_comma else ","
    return list_sep, decimal_comma


_RIGHT = Qt.AlignmentFlag.AlignRight
_LEFT = Qt.AlignmentFlag.AlignLeft

# (заголовок, подсказка к заголовку)
COLUMNS: list[tuple[str, str]] = [
    ("Монета", ""),
    ("Количество", "Текущий остаток монет"),
    ("Средняя цена", "Средняя цена покупки с учётом комиссий (цена безубыточности)"),
    ("Текущая цена", "Курс CoinGecko (или сохранённый / демо — см. бейдж источника)"),
    ("Изм. 24ч", "Изменение курса за 24 часа"),
    ("Стоимость", "Количество × текущая цена"),
    ("P&L, $", "Нереализованный результат: стоимость − себестоимость остатка"),
    ("P&L, %", "Нереализованный результат в % от себестоимости остатка"),
]
COL_VALUE = 5


class PortfolioPage(BasePage):
    def __init__(self, db: Database, parent: QWidget | None = None) -> None:
        super().__init__("Портфель", "Открытые позиции и доходность по текущим курсам", parent)
        self.db = db
        self._prices: PriceResult | None = None
        self._positions: list[A.Position] = []

        self._build_actions()
        self._build_summary()
        self._build_status_strip()
        self._build_table()

    # ================================================================ build
    def _build_actions(self) -> None:
        self.export_button = QPushButton("Экспорт в CSV")
        self.export_button.setToolTip("Сохранить отчёт (сводка, позиции, сделки) для Excel")
        self.export_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.export_button.clicked.connect(self.export_csv)

        self.refresh_button = QPushButton("⟳  Обновить курсы")
        self.refresh_button.setProperty("variant", "primary")
        self.refresh_button.setToolTip("Запросить свежие курсы CoinGecko (не чаще раза в минуту)")
        self.refresh_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.refresh_button.setMinimumWidth(170)
        self.refresh_button.clicked.connect(self.refresh_requested.emit)

        self.header_actions.addWidget(self.export_button)
        self.header_actions.addWidget(self.refresh_button)

    def _build_summary(self) -> None:
        self.card_value = SummaryCard("Общая стоимость")
        self.card_pnl = SummaryCard("Общий P&L")
        self.card_day = SummaryCard("За 24 часа")
        self.card_best = SummaryCard("Лучший актив", delta_position="value")
        self.card_worst = SummaryCard("Худший актив", delta_position="value")
        row = QHBoxLayout()
        row.setSpacing(14)
        # карточкам с дельтой в заголовке (P&L, 24 ч) чуть больше места
        weights = ((self.card_value, 5), (self.card_pnl, 6), (self.card_day, 6),
                   (self.card_best, 5), (self.card_worst, 5))
        for card, weight in weights:
            card.clear()
            row.addWidget(card, weight)
        self.content.addLayout(row)

    def _build_status_strip(self) -> None:
        self.source_badge = SourceBadge()
        self.message_label = ElidedLabel()
        self.message_label.setProperty("role", "muted")
        self.updated_label = make_label("", "hint")

        row = QHBoxLayout()
        row.setContentsMargins(2, 0, 2, 0)
        row.setSpacing(10)
        row.addWidget(self.source_badge)
        row.addWidget(self.message_label, 1)
        row.addWidget(self.updated_label)
        self.content.addLayout(row)

    def _build_table(self) -> None:
        card = make_card()
        box = QVBoxLayout(card)
        box.setContentsMargins(1, 14, 1, 14)  # 1px — таблица не закрывает рамку и скругления карточки
        box.setSpacing(10)

        head = QHBoxLayout()
        head.setContentsMargins(17, 0, 17, 0)
        head.addWidget(make_label("Позиции", "sectionTitle"))
        self.count_label = make_label("", "muted")
        head.addWidget(self.count_label)
        head.addStretch(1)
        head.addWidget(make_label("Сортировка — клик по заголовку столбца", "hint"))
        box.addLayout(head)

        table = QTableWidget(0, len(COLUMNS))
        for col, (title, tip) in enumerate(COLUMNS):
            item = SortableItem(title, align=_LEFT if col == 0 else _RIGHT)
            item.setToolTip(tip)
            table.setHorizontalHeaderItem(col, item)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        table.setAlternatingRowColors(True)
        style_table(table)  # сплошной графит + подсветка строки под курсором
        table.setShowGrid(False)
        table.setWordWrap(False)
        table.setIconSize(QSize(26, 26))
        table.verticalHeader().setVisible(False)
        table.verticalHeader().setDefaultSectionSize(48)
        table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)

        header = table.horizontalHeader()
        header.setHighlightSections(False)
        header.setDefaultAlignment(_RIGHT | Qt.AlignmentFlag.AlignVCenter)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        table.setColumnWidth(0, 124)
        header.setMinimumSectionSize(80)
        header.setSortIndicatorShown(True)
        table.setSortingEnabled(True)
        table.sortByColumn(COL_VALUE, Qt.SortOrder.DescendingOrder)

        self._num_font = styles.numeric_font(table.font())
        self._bold_font = styles.numeric_font(table.font(), bold=True)
        self.table = table
        box.addWidget(table, 1)

        self.empty_label = make_label(
            "Открытых позиций нет — добавьте покупку во вкладке «История сделок»", "muted"
        )
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setContentsMargins(0, 24, 0, 24)
        self.empty_label.hide()
        box.addWidget(self.empty_label)

        self.content.addWidget(card, 1)

    # =============================================================== public
    def set_loading(self, loading: bool) -> None:
        self.refresh_button.setEnabled(not loading)
        self.refresh_button.setText("Обновление..." if loading else "⟳  Обновить курсы")
        if loading:
            self.source_badge.set_source("loading")
            self.message_label.setText("Загрузка курсов CoinGecko…")
        elif self._prices is not None:
            self._update_status(self._prices)

    def update_data(self, prices: PriceResult | None) -> None:
        """Пересчитывает портфель по сделкам из БД и переданным курсам."""
        self._prices = prices
        quotes = prices.quotes if prices else {}
        self._positions = A.build_positions(self.db.get_trades(), quotes)
        opened = A.open_positions(self._positions)

        self._update_cards(A.summarize(self._positions), opened)
        self._fill_table(opened)
        self._update_status(prices)

    # ============================================================== render
    def _update_cards(self, s: A.PortfolioSummary, opened: list[A.Position]) -> None:
        # 1. Стоимость
        self.card_value.set_value(fmt_money(s.total_value))
        self.card_value.set_delta("")
        self.card_value.set_subtitle(
            f"Вложено {fmt_money(s.total_cost_basis)}<br>Активов: {s.open_positions}"
        )

        # 2. Общий P&L = нереализованный + реализованный
        tone = styles.tone_name(s.total_pnl)
        self.card_pnl.set_value(fmt_money(s.total_pnl, signed=True), tone)
        self.card_pnl.set_delta(fmt_pct(s.total_pnl_pct), tone)
        self.card_pnl.set_subtitle(
            f"Нереализ. {colored(fmt_money(s.unrealized_pnl, signed=True), s.unrealized_pnl)}"
            f"<br>Реализ. {colored(fmt_money(s.realized_pnl, signed=True), s.realized_pnl)}"
        )
        self.card_pnl.setToolTip(
            "Общий P&L = нереализованный (открытые позиции) + реализованный (продажи).\n"
            f"Процент — от суммы всех покупок. Комиссии всего: {fmt_money(s.total_fees)}"
        )

        # 3. За 24 часа
        day = A.portfolio_change_24h(opened)
        if day is None:
            self.card_day.set_value("—")
            self.card_day.set_delta("")
            self.card_day.set_subtitle("Нет данных об изменении<br>курсов за 24 ч")
        else:
            delta, pct, covered = day
            tone = styles.tone_name(delta)
            self.card_day.set_value(fmt_money(delta, signed=True), tone)
            self.card_day.set_delta(fmt_pct(pct), tone)
            note = "всех активов" if covered == len(opened) else f"{covered} из {len(opened)} активов"
            self.card_day.set_subtitle(f"Изменение стоимости<br>{note}")

        # 4–5. Лучший / худший актив (по P&L % открытой позиции)
        for card, pos in ((self.card_best, s.best), (self.card_worst, s.worst)):
            if pos is None:
                card.clear()
                continue
            tone = styles.tone_name(pos.unrealized_pnl_pct)
            card.set_value(pos.coin)
            card.set_delta(fmt_pct(pos.unrealized_pnl_pct), tone)
            card.set_subtitle(
                f"{COIN_NAMES.get(pos.coin, pos.coin)}<br>"
                f"P&amp;L {colored(fmt_money(pos.unrealized_pnl, signed=True), pos.unrealized_pnl)}"
            )

    def _fill_table(self, positions: list[A.Position]) -> None:
        table = self.table
        # Пока заполняем — сортировку выключаем, иначе строки «разъезжаются» посреди заполнения.
        table.setSortingEnabled(False)
        table.clearContents()
        table.setRowCount(len(positions))
        num, bold = self._num_font, self._bold_font

        for row, p in enumerate(positions):
            coin = SortableItem(f"  {p.coin}", p.coin, align=_LEFT, font=bold)
            coin.setIcon(coin_icon(p.coin))
            coin.setToolTip(COIN_NAMES.get(p.coin, p.coin))

            price_tip = {"live": "CoinGecko", "cache": "сохранённый курс", "demo": "демо-курс",
                         "trade": "цена последней сделки"}.get(p.price_source, p.price_source)
            approximate = p.price_source in (SOURCE_DEMO, "trade")  # приглушаем неточную цену
            current = SortableItem(fmt_price(p.current_price), p.current_price, font=num,
                                   color=styles.TEXT_MUTED if approximate else None)
            current.setToolTip(f"Источник: {price_tip}")

            items = [
                coin,
                SortableItem(fmt_amount(p.amount), p.amount, font=num),
                SortableItem(fmt_price(p.avg_price), p.avg_price, font=num),
                current,
                SortableItem(fmt_pct(p.change_24h), p.change_24h, font=num,
                             color=styles.tone_color(p.change_24h)),
                SortableItem(fmt_money(p.market_value), p.market_value, font=bold),
                SortableItem(fmt_money(p.unrealized_pnl, signed=True), p.unrealized_pnl, font=bold,
                             color=styles.tone_color(p.unrealized_pnl)),
                SortableItem(fmt_pct(p.unrealized_pnl_pct), p.unrealized_pnl_pct, font=bold,
                             color=styles.tone_color(p.unrealized_pnl_pct)),
            ]
            for col, item in enumerate(items):
                table.setItem(row, col, item)

        table.setSortingEnabled(True)  # пересортирует по текущему заголовку
        table.setVisible(bool(positions))
        self.empty_label.setVisible(not positions)
        self.count_label.setText(f"· {len(positions)}" if positions else "")

    def _update_status(self, prices: PriceResult | None) -> None:
        if prices is None:
            self.source_badge.set_source(SOURCE_DEMO)
            self.message_label.setText("Курсы ещё не загружены — показаны цены последних сделок")
            self.updated_label.setText("")
            return
        self.source_badge.set_source(prices.source)
        self.message_label.setText(prices.message or "Курсы CoinGecko актуальны")
        stamps = [q.updated_at for q in prices.quotes.values() if q.updated_at is not None]
        # самая старая цена — честная оценка свежести всего набора
        self.updated_label.setText(fmt_age(min(stamps)) if stamps else "демо-данные")

    # =============================================================== export
    def export_csv(self) -> None:
        trades = self.db.get_trades()
        if not trades:
            QMessageBox.information(self, "Экспорт", "Нет сделок — экспортировать нечего.")
            return

        folder = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation)
        default = str(Path(folder or Path.home()) / f"crypto_report_{date.today():%Y-%m-%d}.csv")
        path, _ = QFileDialog.getSaveFileName(self, "Сохранить отчёт", default, "CSV (*.csv)")
        if not path:
            return  # пользователь отменил
        if not path.lower().endswith(".csv"):
            path += ".csv"

        quotes = self._prices.quotes if self._prices else {}
        try:
            delimiter, decimal_comma = excel_csv_format()
            saved = A.export_report_csv(
                path, self._positions, A.trade_results(trades, quotes),
                delimiter=delimiter, decimal_comma=decimal_comma,
            )
        except OSError as exc:
            log.exception("Не удалось сохранить CSV")
            QMessageBox.critical(self, "Ошибка экспорта", f"Не удалось сохранить файл:\n{exc}")
            return

        self.status_message.emit(f"Отчёт сохранён: {saved}")
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Information)
        box.setWindowTitle("Экспорт завершён")
        box.setText("Отчёт успешно сохранён")
        box.setInformativeText(str(saved))
        open_btn = box.addButton("Открыть папку", QMessageBox.ButtonRole.ActionRole)
        box.addButton(QMessageBox.StandardButton.Ok)
        box.exec()
        if box.clickedButton() is open_btn:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(saved.parent)))

    # ============================================================== helpers
    def current_positions(self) -> list[A.Position]:
        """Последний расчёт позиций (пригодится вкладкам 2 и 3)."""
        return list(self._positions)
