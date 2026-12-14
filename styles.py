"""
styles.py — тёмная тема КриптоТрекера в стиле торгового терминала.

Использование:
    app = QApplication(sys.argv)
    styles.apply_theme(app)

Виджеты оформляются через objectName и динамические свойства (property),
а не через inline-стили — так тема меняется в одном месте:
    QFrame[card="true"]          — карточка/панель
    QLabel[role="..."]           — типографика: title, subtitle, cardTitle, cardValue, ...
    QLabel[tone="profit|loss"]   — цвет прибыли/убытка
    QPushButton[variant="primary"] — акцентная кнопка
    QLabel#sourceBadge[source="live|cache|demo|mixed|loading"] — бейдж источника данных
После смены свойства у живого виджета вызовите ui_common.set_prop() (он делает repolish).
"""
from __future__ import annotations

import tempfile
from pathlib import Path

from PyQt6.QtCore import QPointF, Qt
from PyQt6.QtGui import QColor, QFont, QPainter, QPalette, QPen, QPixmap
from PyQt6.QtWidgets import QApplication

from config import COIN_COLORS as _CONFIG_COIN_COLORS
from config import OTHER_COLOR as _CONFIG_OTHER_COLOR

# ---------------------------------------------------------------- палитра
BG = "#0E1117"          # фон окна
CARD = "#161B22"        # карточки, панели, таблицы
CARD_ALT = "#1A2029"    # чередующиеся строки / hover
BORDER = "#262C36"      # тонкие границы
BORDER_STRONG = "#30363D"
TEXT = "#E6EDF3"        # основной текст
TEXT_MUTED = "#8B949E"  # подписи
TEXT_DIM = "#6E7681"    # неактивное
ACCENT = "#3B82F6"
ACCENT_HOVER = "#2563EB"
PROFIT = "#00C853"
LOSS = "#FF5252"
WARNING = "#F5B700"     # бейдж «кэш»
NEUTRAL = "#8B949E"     # бейдж «демо»

FONT_FAMILIES = ["Segoe UI", "Inter", "Roboto", "Helvetica Neue", "Arial", "DejaVu Sans"]
FONT_SIZE_PT = 10

# Цвета монет живут в config.py (их используют и иконки, и графики).
COIN_COLORS = _CONFIG_COIN_COLORS
OTHER_COLOR = _CONFIG_OTHER_COLOR
SELL_COLOR = "#F59E0B"  # бейдж SELL — оранжевый, чтобы не путать с убытком


def tone_color(value: float | None) -> str:
    """Цвет числа: зелёный > 0, красный < 0, обычный для 0/None."""
    if value is None or abs(value) < 1e-9:
        return TEXT
    return PROFIT if value > 0 else LOSS


def tone_name(value: float | None) -> str:
    """Значение для свойства tone: 'profit' / 'loss' / 'neutral'."""
    if value is None or abs(value) < 1e-9:
        return "neutral"
    return "profit" if value > 0 else "loss"


STYLESHEET = f"""
/* ===================== база ===================== */
QWidget {{
    background-color: {BG};
    color: {TEXT};
    font-size: 13px;
}}
QLabel {{ background: transparent; }}
QToolTip {{
    background-color: {CARD};
    color: {TEXT};
    border: 1px solid {BORDER_STRONG};
    border-radius: 6px;
    padding: 6px 8px;
}}

/* ===================== боковое меню ===================== */
QFrame#sidebar {{
    background-color: {CARD};
    border-right: 1px solid {BORDER};
}}
QLabel#appLogo {{
    color: {ACCENT};
    font-size: 22px;
    font-weight: 700;
}}
QLabel#appName {{
    font-size: 16px;
    font-weight: 700;
}}
QLabel#appTagline, QLabel#sidebarFooter {{
    color: {TEXT_DIM};
    font-size: 11px;
}}
QPushButton#navButton {{
    text-align: left;
    padding: 10px 14px;
    border: none;
    border-left: 3px solid transparent;
    border-radius: 8px;
    color: {TEXT_MUTED};
    font-size: 14px;
    font-weight: 500;
    background: transparent;
}}
QPushButton#navButton:hover {{
    background-color: {CARD_ALT};
    color: {TEXT};
}}
QPushButton#navButton:checked {{
    background-color: rgba(59, 130, 246, 0.14);
    border-left: 3px solid {ACCENT};
    color: {TEXT};
    font-weight: 600;
}}

/* ===================== карточки ===================== */
QFrame[card="true"] {{
    background-color: {CARD};
    border: 1px solid {BORDER};
    border-radius: 12px;
}}

/* ===================== типографика ===================== */
QLabel[role="pageTitle"] {{ font-size: 24px; font-weight: 700; }}
QLabel[role="pageSubtitle"] {{ font-size: 13px; color: {TEXT_MUTED}; }}
QLabel[role="sectionTitle"] {{ font-size: 15px; font-weight: 600; }}
QLabel[role="cardTitle"] {{ font-size: 12px; font-weight: 600; color: {TEXT_MUTED}; }}
QLabel[role="cardValue"] {{ font-size: 22px; font-weight: 700; }}
QLabel[role="cardDelta"] {{
    font-size: 12px;
    font-weight: 700;
    border-radius: 8px;
    padding: 2px 8px;
    background-color: rgba(139, 148, 158, 0.14);
}}
QLabel[role="cardDelta"][tone="profit"] {{ background-color: rgba(0, 200, 83, 0.14); }}
QLabel[role="cardDelta"][tone="loss"] {{ background-color: rgba(255, 82, 82, 0.14); }}
QLabel[role="cardSub"] {{ font-size: 12px; color: {TEXT_MUTED}; }}
QLabel[role="muted"] {{ color: {TEXT_MUTED}; }}
QLabel[role="hint"] {{ color: {TEXT_DIM}; font-size: 12px; }}
QLabel[role="placeholderIcon"] {{ font-size: 40px; color: {BORDER_STRONG}; }}

QLabel[tone="profit"] {{ color: {PROFIT}; }}
QLabel[tone="loss"] {{ color: {LOSS}; }}

/* ===================== бейдж источника ===================== */
QLabel#sourceBadge {{
    border-radius: 10px;
    padding: 3px 10px;
    font-size: 11px;
    font-weight: 700;
    color: {NEUTRAL};
    background-color: rgba(139, 148, 158, 0.12);
    border: 1px solid rgba(139, 148, 158, 0.35);
}}
QLabel#sourceBadge[source="live"] {{
    color: {PROFIT};
    background-color: rgba(0, 200, 83, 0.12);
    border: 1px solid rgba(0, 200, 83, 0.40);
}}
QLabel#sourceBadge[source="cache"], QLabel#sourceBadge[source="mixed"] {{
    color: {WARNING};
    background-color: rgba(245, 183, 0, 0.12);
    border: 1px solid rgba(245, 183, 0, 0.40);
}}
QLabel#sourceBadge[source="loading"] {{
    color: {ACCENT};
    background-color: rgba(59, 130, 246, 0.12);
    border: 1px solid rgba(59, 130, 246, 0.40);
}}

/* ===================== кнопки ===================== */
QPushButton {{
    background-color: #21262D;
    color: {TEXT};
    border: 1px solid {BORDER_STRONG};
    border-radius: 8px;
    padding: 8px 16px;
    font-weight: 600;
}}
QPushButton:hover {{ background-color: #2A313C; border-color: #3B4452; }}
QPushButton:pressed {{ background-color: #1B2028; }}
QPushButton:disabled {{ color: {TEXT_DIM}; background-color: #1B2028; border-color: {BORDER}; }}
QPushButton:focus {{ outline: none; }}

QPushButton[variant="primary"] {{
    background-color: {ACCENT};
    border: 1px solid {ACCENT};
    color: #FFFFFF;
}}
QPushButton[variant="primary"]:hover {{ background-color: {ACCENT_HOVER}; border-color: {ACCENT_HOVER}; }}
QPushButton[variant="primary"]:pressed {{ background-color: #1D4ED8; }}
QPushButton[variant="primary"]:disabled {{
    background-color: #1E3A5F;
    border-color: #1E3A5F;
    color: #9DB6D9;
}}

/* ===================== таблицы ===================== */
QTableView, QTableWidget {{
    background-color: {CARD};
    alternate-background-color: {CARD_ALT};
    border: none;
    gridline-color: transparent;
    selection-background-color: rgba(59, 130, 246, 0.22);
    outline: none;
}}
QTableView::item {{
    padding: 0px 10px;
    border-bottom: 1px solid {BORDER};
}}
QHeaderView {{ background-color: {CARD}; }}
QHeaderView::section {{
    background-color: {CARD};
    color: {TEXT_MUTED};
    border: none;
    border-bottom: 1px solid {BORDER_STRONG};
    padding: 10px 10px;
    padding-right: 16px;   /* место под стрелку сортировки */
    font-size: 12px;
    font-weight: 600;
}}
QHeaderView::section:hover {{ color: {TEXT}; }}
QTableCornerButton::section {{ background-color: {CARD}; border: none; }}

/* ===================== поля ввода (пригодятся во вкладке 2/3) ===================== */
QLineEdit, QComboBox, QDateEdit, QDoubleSpinBox, QSpinBox {{
    background-color: {BG};
    border: 1px solid {BORDER_STRONG};
    border-radius: 8px;
    padding: 6px 10px;
    min-height: 20px;
    selection-background-color: {ACCENT};
}}
QLineEdit:focus, QComboBox:focus, QDateEdit:focus, QDoubleSpinBox:focus, QSpinBox:focus {{
    border: 1px solid {ACCENT};
}}
QComboBox::drop-down, QDateEdit::drop-down {{
    subcontrol-origin: padding;
    subcontrol-position: center right;
    border: none;
    width: 26px;
}}
QComboBox::down-arrow, QDateEdit::down-arrow {{
    image: url(__ARROW_ICON__);   /* PNG рисуется при запуске: _arrow_icon_path() */
    width: 12px;
    height: 12px;
}}
QComboBox::down-arrow:on {{ top: 1px; }}
QComboBox QAbstractItemView {{
    background-color: {CARD};
    border: 1px solid {BORDER_STRONG};
    selection-background-color: {ACCENT};
    outline: none;
    padding: 4px;
}}

/* ===================== скроллбары ===================== */
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:vertical, QScrollBar::handle:horizontal {{
    background-color: {BORDER_STRONG};
    border-radius: 3px;
}}
QScrollBar::handle:vertical {{ min-height: 32px; }}
QScrollBar::handle:horizontal {{ min-width: 32px; }}
QScrollBar::handle:hover {{ background-color: #3B4452; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; border: none; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: none; }}

/* ===================== форма сделки ===================== */
QLabel[role="fieldLabel"] {{ font-size: 12px; font-weight: 600; color: {TEXT_MUTED}; }}
QLabel[role="fieldValue"] {{ font-size: 17px; font-weight: 700; }}
QLineEdit[invalid="true"], QComboBox[invalid="true"], QDateEdit[invalid="true"] {{
    border: 1px solid {LOSS};
}}
QPushButton#segment {{
    background-color: {BG};
    border: 1px solid {BORDER_STRONG};
    color: {TEXT_MUTED};
    padding: 7px 0px;
}}
QPushButton#segment:hover {{ color: {TEXT}; }}
QPushButton#segment[side="buy"]:checked {{
    background-color: rgba(0, 200, 83, 0.16);
    border: 1px solid {PROFIT};
    color: {PROFIT};
}}
QPushButton#segment[side="sell"]:checked {{
    background-color: rgba(245, 158, 11, 0.16);
    border: 1px solid {SELL_COLOR};
    color: {SELL_COLOR};
}}
QPushButton[variant="ghost"] {{
    background-color: transparent;
    border: 1px solid {BORDER_STRONG};
    color: {TEXT_MUTED};
    padding: 7px 10px;
}}
QPushButton[variant="ghost"]:hover {{ color: {TEXT}; border-color: {ACCENT}; }}
QPushButton[variant="danger"] {{
    background-color: transparent;
    border: 1px solid rgba(255, 82, 82, 0.45);
    color: {LOSS};
}}
QPushButton[variant="danger"]:hover {{ background-color: rgba(255, 82, 82, 0.12); border-color: {LOSS}; }}
QPushButton[variant="danger"]:disabled {{
    background-color: transparent;
    border-color: {BORDER};
    color: {TEXT_DIM};
}}

/* ===================== календарь QDateEdit ===================== */
QCalendarWidget QWidget#qt_calendar_navigationbar {{ background-color: {CARD}; }}
QCalendarWidget QToolButton {{
    color: {TEXT};
    background: transparent;
    border: none;
    border-radius: 6px;
    padding: 4px 8px;
    font-weight: 600;
}}
QCalendarWidget QToolButton:hover {{ background-color: {CARD_ALT}; }}
QCalendarWidget QMenu {{ background-color: {CARD}; color: {TEXT}; }}
QCalendarWidget QSpinBox {{ background-color: {BG}; padding: 2px 6px; }}
QCalendarWidget QAbstractItemView {{
    background-color: {CARD};
    color: {TEXT};
    selection-background-color: {ACCENT};
    selection-color: #FFFFFF;
    outline: none;
}}
QCalendarWidget QAbstractItemView:disabled {{ color: {TEXT_DIM}; }}

/* ===================== легенда графика ===================== */
QWidget#allocLegend, QWidget#allocLegend QWidget {{ background: transparent; }}

/* ===================== аналитика ===================== */
QPushButton#periodButton {{
    background-color: {BG};
    border: 1px solid {BORDER_STRONG};
    color: {TEXT_MUTED};
    padding: 7px 14px;
}}
QPushButton#periodButton:hover {{ color: {TEXT}; }}
QPushButton#periodButton:checked {{
    background-color: rgba(59, 130, 246, 0.16);
    border: 1px solid {ACCENT};
    color: {TEXT};
}}
QLabel#navBadge {{
    background-color: {LOSS};
    color: #FFFFFF;
    border-radius: 9px;
    padding: 1px 6px;
    font-size: 11px;
    font-weight: 700;
}}

QPushButton[variant="icon"] {{
    background-color: transparent;
    border: 1px solid {BORDER_STRONG};
    border-radius: 6px;
    color: {TEXT_MUTED};
    padding: 0px;
    min-width: 30px;
    max-width: 30px;
    min-height: 28px;
    max-height: 28px;
    font-size: 14px;
}}
QPushButton[variant="icon"]:hover {{ color: {TEXT}; border-color: {ACCENT}; }}
QPushButton[variant="icon"][danger="true"]:hover {{ color: {LOSS}; border-color: {LOSS}; }}

/* прозрачные контейнеры раскладки внутри карточек и ячеек таблиц */
QWidget#container {{ background: transparent; }}

/* ===================== всплывающее уведомление ===================== */
QFrame#toast {{
    background-color: #1C2330;
    border: 1px solid rgba(245, 183, 0, 0.60);
    border-radius: 12px;
}}
QLabel#toastIcon {{ color: {WARNING}; font-size: 18px; }}
QLabel#toastTitle {{ font-size: 14px; font-weight: 700; }}
QLabel#toastBody {{ color: {TEXT}; font-size: 13px; }}
QPushButton#toastClose {{
    background: transparent;
    border: none;
    color: {TEXT_MUTED};
    padding: 2px 6px;
    font-size: 14px;
}}
QPushButton#toastClose:hover {{ color: {TEXT}; }}

/* ===================== прокручиваемые страницы ===================== */
QScrollArea {{ border: none; background: transparent; }}

/* ===================== прочее ===================== */
QStatusBar {{
    background-color: {CARD};
    color: {TEXT_MUTED};
    border-top: 1px solid {BORDER};
}}
QStatusBar QLabel {{ color: {TEXT_MUTED}; padding: 0 6px; }}
QMessageBox, QDialog {{ background-color: {CARD}; }}
QMessageBox QLabel {{ color: {TEXT}; }}
QMessageBox QPushButton {{ min-width: 90px; }}
"""


def _build_palette() -> QPalette:
    """Палитра для того, что не покрывает QSS (контекстные меню, системные диалоги Qt)."""
    pal = QPalette()
    roles = {
        QPalette.ColorRole.Window: BG,
        QPalette.ColorRole.WindowText: TEXT,
        QPalette.ColorRole.Base: CARD,
        QPalette.ColorRole.AlternateBase: CARD_ALT,
        QPalette.ColorRole.Text: TEXT,
        QPalette.ColorRole.Button: CARD,
        QPalette.ColorRole.ButtonText: TEXT,
        QPalette.ColorRole.ToolTipBase: CARD,
        QPalette.ColorRole.ToolTipText: TEXT,
        QPalette.ColorRole.Highlight: ACCENT,
        QPalette.ColorRole.HighlightedText: "#FFFFFF",
        QPalette.ColorRole.PlaceholderText: TEXT_DIM,
        QPalette.ColorRole.Link: ACCENT,
    }
    for role, color in roles.items():
        pal.setColor(role, QColor(color))
    for role in (QPalette.ColorRole.Text, QPalette.ColorRole.WindowText, QPalette.ColorRole.ButtonText):
        pal.setColor(QPalette.ColorGroup.Disabled, role, QColor(TEXT_DIM))
    return pal


def app_font() -> QFont:
    font = QFont()
    font.setFamilies(FONT_FAMILIES)
    font.setPointSize(FONT_SIZE_PT)
    return font


def numeric_font(base: QFont | None = None, *, bold: bool = False) -> QFont:
    """Шрифт для чисел: моноширинные (табличные) цифры, чтобы столбцы стояли ровно."""
    font = QFont(base) if base is not None else app_font()
    font.setBold(bold)
    try:  # Qt ≥ 6.7: OpenType-фича tnum
        font.setFeature(QFont.Tag("tnum"), 1)
    except (AttributeError, TypeError):
        pass  # в старых Qt цифры большинства UI-шрифтов (Segoe UI, Roboto) и так табличные
    return font


def _arrow_icon_path() -> str:
    """
    Рисует шеврон «▾» для QComboBox/QDateEdit в PNG во временной папке.
    Так в проекте не нужны файлы картинок, а стрелка видна на тёмном фоне.
    """
    path = Path(tempfile.gettempdir()) / "crypto_tracker_ui" / "chevron_down.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    pixmap = QPixmap(24, 24)  # рисуем 2× и показываем 12×12 — чётко на HiDPI
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor(TEXT_MUTED), 2.6)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.drawPolyline([QPointF(6, 9), QPointF(12, 15), QPointF(18, 9)])
    painter.end()
    pixmap.save(str(path), "PNG")
    return path.as_posix()  # прямые слэши — QSS url() их понимает и на Windows


def apply_theme(app: QApplication) -> None:
    app.setStyle("Fusion")  # одинаковая отрисовка на Windows/macOS/Linux
    app.setPalette(_build_palette())
    app.setFont(app_font())
    try:
        arrow = _arrow_icon_path()
    except OSError:  # нет доступа к временной папке — останемся без стрелки, но с темой
        arrow = ""
    app.setStyleSheet(STYLESHEET.replace("__ARROW_ICON__", arrow))
