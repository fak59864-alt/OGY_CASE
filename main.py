"""
main.py — точка входа и главное окно КриптоТрекера.

    python main.py

Главное окно:
* боковое меню и QStackedWidget с тремя вкладками;
* единственная точка загрузки курсов — refresh_all(): запрос к CoinGecko идёт
  в фоновом QThread, интерфейс не подвисает; результат раздаётся всем вкладкам;
* recalculate() — пересчёт вкладок по уже загруженным курсам без сети
  (вызывается по сигналу data_changed после добавления/удаления сделок);
* load_histories() — история курсов монет портфеля для графика стоимости:
  грузится в фоне по одной монете (с паузами, чтобы не словить 429) и
  раздаётся вкладкам через update_histories(); при старте берётся из кэша;
* проверка ценовых алертов при каждом пересчёте (новые курсы, новый алерт,
  «Проверить сейчас»): всплывающее уведомление + счётчик на пункте «Аналитика»;
* автообновление раз в минуту (лимит CoinGecko соблюдает api_client).
"""
from __future__ import annotations

import html
import logging
import sqlite3
import sys
import time
import traceback

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QCloseEvent, QKeySequence, QPainter, QPaintEvent, QResizeEvent, QShortcut
from PyQt6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

import analytics as A
import styles
from api_client import SOURCE_DEMO, CoinGeckoClient, HistoryResult, PriceResult
from config import HISTORY_CACHE_TTL, MIN_REQUEST_INTERVAL, PORTFOLIO_HISTORY_DAYS
from database import Database
from ui_analytics import AnalyticsPage
from ui_common import (
    BasePage,
    FunctionThread,
    GlassFrame,
    HistoryLoaderThread,
    LiquidBackground,
    Toast,
    attach_glow,
    fmt_age,
)
from ui_portfolio import PortfolioPage
from ui_trades import TradesPage

log = logging.getLogger("crypto_tracker")

APP_NAME = "КриптоТрекер"
AUTO_REFRESH_MS = MIN_REQUEST_INTERVAL * 1000
ANALYTICS_INDEX = 2  # позиция вкладки «Аналитика» в меню


class MainWindow(QMainWindow):
    def __init__(self, db: Database, client: CoinGeckoClient) -> None:
        super().__init__()
        self.db = db
        self.client = client
        self.prices: PriceResult | None = None   # последние курсы — общие для всех вкладок
        self._price_thread: FunctionThread | None = None
        self.histories: dict[str, HistoryResult] = {}  # история курсов для графиков
        self._history_thread: HistoryLoaderThread | None = None
        self._history_progress = (0, 0)
        self._unseen_alerts = 0  # сработавшие алерты, которые пользователь ещё не видел во вкладке

        self.setWindowTitle(f"{APP_NAME} — портфель криптовалют")
        self.resize(1380, 840)
        self.setMinimumSize(1240, 720)

        # --- вкладки (порядок = порядок кнопок меню)
        self.portfolio_page = PortfolioPage(db)
        self.history_page = TradesPage(db)
        self.analytics_page = AnalyticsPage(db, client)
        self.analytics_page.alerts_check_requested.connect(self.check_alerts_now)
        self.analytics_page.history_loaded.connect(self._merge_history)
        self._pages: list[tuple[str, BasePage]] = [
            ("Портфель", self.portfolio_page),
            ("История сделок", self.history_page),
            ("Аналитика", self.analytics_page),
        ]
        for _, page in self._pages:
            page.refresh_requested.connect(self._on_refresh_requested)
            page.data_changed.connect(self.recalculate)
            page.status_message.connect(self._show_status)

        self._build_ui()
        self.toast = Toast(self, action_text="Открыть «Аналитику»")
        self.toast.action_clicked.connect(lambda: self.navigate(ANALYTICS_INDEX))

        # --- автообновление (api_client сам не пустит чаще 1 запроса в минуту)
        self._auto_timer = QTimer(self)
        self._auto_timer.setInterval(AUTO_REFRESH_MS)
        self._auto_timer.timeout.connect(self.refresh_all)
        self._auto_timer.start()

        # Сразу показываем сохранённые курсы и историю (без сети), затем грузим свежие в фоне.
        self._apply_prices(self.client.get_cached_prices())
        self._load_cached_histories()
        QTimer.singleShot(0, self.refresh_all)

    # ================================================================== UI
    def _build_ui(self) -> None:
        # Живой фон «жидкого стекла» рисует само окно (paintEvent) — так он виден
        # и под вкладками, и под строкой состояния; центральный виджет прозрачный.
        self._liquid_bg = LiquidBackground()
        self.stack = QStackedWidget()
        for _, page in self._pages:
            self.stack.addWidget(page)

        central = QWidget()
        layout = QHBoxLayout(central)
        layout.setContentsMargins(14, 14, 0, 10)  # меню «парит» с отступом от краёв окна
        layout.setSpacing(0)
        layout.addWidget(self._build_sidebar())
        layout.addWidget(self.stack, 1)
        self.setCentralWidget(central)

        self.status_text = QLabel()
        self.status_age = QLabel()
        self.statusBar().addWidget(self.status_text, 1)
        self.statusBar().addPermanentWidget(self.status_age)
        self.statusBar().setSizeGripEnabled(False)

        # горячие клавиши: F5 — обновить, Ctrl+1..3 — вкладки
        QShortcut(QKeySequence("F5"), self, activated=self._on_refresh_requested)
        for index in range(len(self._pages)):
            QShortcut(QKeySequence(f"Ctrl+{index + 1}"), self,
                      activated=lambda i=index: self.navigate(i))

        self.navigate(0)

    def _build_sidebar(self) -> QFrame:
        sidebar = GlassFrame(variant="sidebar")  # парящая стеклянная капсула
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(204)
        box = QVBoxLayout(sidebar)
        box.setContentsMargins(14, 22, 14, 18)
        box.setSpacing(4)

        brand = QHBoxLayout()
        brand.setSpacing(10)
        logo = QLabel("◆")
        logo.setObjectName("appLogo")
        names = QVBoxLayout()
        names.setSpacing(0)
        name = QLabel(APP_NAME)
        name.setObjectName("appName")
        tagline = QLabel("портфель криптовалют")
        tagline.setObjectName("appTagline")
        names.addWidget(name)
        names.addWidget(tagline)
        brand.addWidget(logo)
        brand.addLayout(names)
        brand.addStretch(1)
        box.addLayout(brand)
        box.addSpacing(26)

        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        for index, (title, _) in enumerate(self._pages):
            button = QPushButton(title)
            button.setObjectName("navButton")
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setToolTip(f"Ctrl+{index + 1}")
            self.nav_group.addButton(button, index)
            box.addWidget(button)
            # активный пункт — стеклянная «капля» с мягким синим свечением
            attach_glow(button, styles.ACCENT, alpha=70, blur=20, only_when_checked=True)
            if index == ANALYTICS_INDEX:  # счётчик сработавших алертов на пункте меню
                self.alerts_badge = QLabel(button)
                self.alerts_badge.setObjectName("navBadge")
                self.alerts_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
                self.alerts_badge.setFixedHeight(18)  # круглая «таблетка», а не растянутый блок
                self.alerts_badge.setMinimumWidth(18)
                self.alerts_badge.setToolTip("Сработавшие алерты")
                self.alerts_badge.hide()
                inner = QHBoxLayout(button)
                inner.setContentsMargins(0, 0, 10, 0)
                inner.addStretch(1)
                inner.addWidget(self.alerts_badge)
        self.nav_group.idClicked.connect(self.navigate)

        box.addStretch(1)
        footer = QLabel(f"Данные: CoinGecko\nАвтообновление: раз в {MIN_REQUEST_INTERVAL} с · F5")
        footer.setObjectName("sidebarFooter")
        box.addWidget(footer)
        return sidebar

    def navigate(self, index: int) -> None:
        self.stack.setCurrentIndex(index)
        button = self.nav_group.button(index)
        if button is not None and not button.isChecked():
            button.setChecked(True)
        if index == ANALYTICS_INDEX and self._unseen_alerts:
            self._unseen_alerts = 0
            self._update_alerts_badge()

    def _update_alerts_badge(self) -> None:
        count = self._unseen_alerts
        self.alerts_badge.setText(str(count) if count < 100 else "99+")
        self.alerts_badge.setVisible(count > 0)

    # ============================================================ данные
    def refresh_all(self, force: bool = False) -> None:
        """
        Загружает курсы в фоне и обновляет все вкладки.
        force=True — по кнопке/F5: попытаться обойти свежий кэш (лимит 60 с всё равно действует).
        Повторный вызов во время загрузки игнорируется.
        """
        if self._price_thread is not None:
            return
        self._set_loading(True)
        thread = FunctionThread(lambda: self.client.get_prices(force=force), self)
        # Методы self живут в главном потоке → Qt доставит сигналы через очередь событий.
        thread.succeeded.connect(self._on_prices_loaded)
        thread.failed.connect(self._on_prices_failed)
        thread.finished.connect(self._on_thread_finished)
        self._price_thread = thread
        thread.start()

    def recalculate(self) -> None:
        """Пересчитать все вкладки по текущим курсам без запроса в сеть (после изменения сделок)."""
        self._apply_prices(self.prices)
        self.load_histories()  # если появилась новая монета — подгрузим её историю

    # ------------------------------------------------------- история курсов
    def _history_needs_update(self, history: HistoryResult | None) -> bool:
        if history is None or history.source == SOURCE_DEMO or history.updated_at is None:
            return True
        return time.time() - history.updated_at > HISTORY_CACHE_TTL

    def _load_cached_histories(self) -> None:
        for coin in self.db.get_trade_coins():
            cached = self.client.get_cached_history(coin, PORTFOLIO_HISTORY_DAYS)
            if cached is not None:
                self.histories[coin] = cached
        self._broadcast_histories()

    def load_histories(self) -> None:
        """Фоновая загрузка истории курсов монет из сделок (только устаревшей/недостающей)."""
        if self._history_thread is not None:
            return
        coins = [c for c in self.db.get_trade_coins() if self._history_needs_update(self.histories.get(c))]
        if not coins:
            return
        thread = HistoryLoaderThread(self.client, coins, PORTFOLIO_HISTORY_DAYS, parent=self)
        thread.loaded.connect(self._on_history_loaded)
        thread.finished.connect(self._on_history_finished)
        self._history_thread = thread
        self._history_progress = (0, len(coins))
        thread.start()

    def _on_history_loaded(self, coin: str, history: HistoryResult) -> None:
        if history.source != SOURCE_DEMO or coin not in self.histories:
            self.histories[coin] = history  # демо не затирает настоящую (пусть и старую) историю
        done, total = self._history_progress[0] + 1, self._history_progress[1]
        self._history_progress = (done, total)
        self._show_status(f"История курсов: {coin} ({done}/{total})"
                          + ("" if history.source != SOURCE_DEMO else " — нет данных, повторим позже"))
        self._broadcast_histories()

    def _on_history_finished(self) -> None:
        thread, self._history_thread = self._history_thread, None
        if thread is not None:
            thread.deleteLater()

    def _merge_history(self, coin: str, history: HistoryResult) -> None:
        """Свежая история из вкладки «Аналитика» пригодится и графику портфеля."""
        if history.source != SOURCE_DEMO and history.days == PORTFOLIO_HISTORY_DAYS:
            self.histories[coin] = history
            self._broadcast_histories()

    def _broadcast_histories(self) -> None:
        for title, page in self._pages:
            try:
                page.update_histories(self.histories)
            except Exception:
                log.exception("Ошибка обновления графиков вкладки «%s»", title)

    def _on_refresh_requested(self) -> None:
        self.refresh_all(force=True)

    def _on_prices_loaded(self, result: PriceResult) -> None:
        self._apply_prices(result)
        self._show_status(result.message or "Курсы CoinGecko обновлены")

    def _on_prices_failed(self, message: str) -> None:
        # api_client сетевых исключений не бросает — сюда попадают только неожиданные ошибки
        self._show_status(f"Ошибка обновления курсов: {message}")

    def _on_thread_finished(self) -> None:
        thread, self._price_thread = self._price_thread, None
        if thread is not None:
            thread.deleteLater()
        self._set_loading(False)
        self.load_histories()  # после курсов — история (не параллельно, бережём лимит API)

    def _apply_prices(self, prices: PriceResult | None) -> list[A.TriggeredAlert]:
        """Раздать курсы вкладкам. Сначала проверяются алерты, чтобы таблица алертов была актуальной."""
        self.prices = prices
        triggered = self._check_alerts(prices)
        for title, page in self._pages:
            try:
                page.update_data(prices)
            except Exception:  # одна сломанная вкладка не должна ронять остальные
                log.exception("Ошибка обновления вкладки «%s»", title)
                self._show_status(f"Не удалось обновить вкладку «{title}» — подробности в консоли")
        if prices is not None:
            stamps = [q.updated_at for q in prices.quotes.values() if q.updated_at is not None]
            self.status_age.setText(f"Курсы: {fmt_age(min(stamps))}" if stamps else "Курсы: демо-данные")
        if triggered:
            self._notify_alerts(triggered)
        return triggered

    # ------------------------------------------------------------- алерты
    def _check_alerts(self, prices: PriceResult | None) -> list[A.TriggeredAlert]:
        """Активные алерты против текущих курсов (демо-цены не учитываются); сработавшие — в БД."""
        if prices is None:
            return []
        try:
            triggered = A.check_alerts(self.db.get_alerts(active_only=True), prices.quotes)
            for alert in triggered:
                self.db.mark_alert_triggered(alert.alert_id, alert.price)
        except sqlite3.Error:
            log.exception("Ошибка проверки алертов")
            return []
        return triggered

    def _notify_alerts(self, triggered: list[A.TriggeredAlert]) -> None:
        title = "Сработал ценовой алерт" if len(triggered) == 1 else f"Сработало алертов: {len(triggered)}"
        lines = [f"• {html.escape(alert.message)}" for alert in triggered[:5]]
        if len(triggered) > 5:
            lines.append(f"…и ещё {len(triggered) - 5}")
        self.toast.show_message(title, "<br>".join(lines))
        QApplication.beep()
        self._show_status(f"{title}: " + "; ".join(alert.message for alert in triggered))
        if self.stack.currentIndex() != ANALYTICS_INDEX:
            self._unseen_alerts += len(triggered)
            self._update_alerts_badge()

    def check_alerts_now(self) -> None:
        """Кнопка «Проверить сейчас» во вкладке «Аналитика»."""
        prices = self.prices
        if prices is None or all(q.source == SOURCE_DEMO for q in prices.quotes.values()):
            self.analytics_page.show_alert_message(
                "Сейчас показаны демо-курсы — алерты проверяются только по реальным ценам (live / кэш). "
                "Обновите курсы (F5).", error=True)
            return
        active = len(self.db.get_alerts(active_only=True))
        triggered = self._apply_prices(prices)
        if triggered:
            text = f"Сработало алертов: {len(triggered)} из {active}"
        elif active:
            text = f"Проверено активных алертов: {active} — условия пока не выполнены"
        else:
            text = "Активных алертов нет — добавьте алерт в форме"
        self.analytics_page.show_alert_message(text)

    def _set_loading(self, loading: bool) -> None:
        for _, page in self._pages:
            page.set_loading(loading)
        if loading:
            self._show_status("Обновление курсов…")

    def _show_status(self, text: str) -> None:
        self.status_text.setText(text)

    # =========================================================== закрытие
    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        """Живой фон: готовый QPixmap из кэша (пересчитывается только при смене размера)."""
        painter = QPainter(self)
        self._liquid_bg.paint(painter, self)
        painter.end()

    def resizeEvent(self, event: QResizeEvent) -> None:  # noqa: N802
        super().resizeEvent(event)
        if hasattr(self, "toast"):
            self.toast.reposition()

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        self._auto_timer.stop()
        for _, page in self._pages:
            page.shutdown()  # фоновые потоки вкладок (история курса в «Аналитике»)
        if self._history_thread is not None and self._history_thread.isRunning():
            self._history_thread.requestInterruption()  # прервёт паузы между монетами
            self._history_thread.wait()
        if self._price_thread is not None and self._price_thread.isRunning():
            # дожидаемся сетевого запроса (таймаут requests ≈ 10 с), иначе Qt упадёт
            # с «QThread: Destroyed while thread is still running»
            self._show_status("Завершение фоновой загрузки…")
            self._price_thread.wait()
        self.client.close()
        super().closeEvent(event)


# =========================================================================
def _install_excepthook() -> None:
    """
    PyQt6 по умолчанию завершает программу при исключении в слоте.
    Вместо этого логируем ошибку и показываем диалог — приложение продолжает работать.
    """

    def hook(exc_type, exc, tb) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc, tb)
            return
        log.error("Необработанная ошибка:\n%s", "".join(traceback.format_exception(exc_type, exc, tb)))
        if QApplication.instance() is not None:
            QMessageBox.critical(None, "Ошибка", f"{exc_type.__name__}: {exc}")

    sys.excepthook = hook


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    styles.apply_theme(app)
    _install_excepthook()

    try:
        db = Database()  # при первом запуске создаст таблицы и демо-сделки
    except sqlite3.Error as exc:
        QMessageBox.critical(None, APP_NAME, f"Не удалось открыть базу данных:\n{exc}")
        return 1

    window = MainWindow(db, CoinGeckoClient(db))
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
