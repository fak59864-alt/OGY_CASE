"""
styles.py — тема «Dark Liquid Glass» (тёмное жидкое стекло) для КриптоТрекера.

Использование:
    app = QApplication(sys.argv)
    styles.apply_theme(app)

Как устроено «стекло» (в QSS нет backdrop-filter, а QGraphicsBlurEffect
размыл бы и текст внутри карточки):
    • фон окна рисует MainWindow.paintEvent → ui_common.LiquidBackground:
      тёмная база + мягкие цветные пятна, кэшируется в QPixmap;
    • все промежуточные контейнеры прозрачны (здесь в QSS), поэтому
      фон просвечивает сквозь карточки;
    • карточки — ui_common.GlassFrame: сами рисуют полупрозрачную заливку,
      глянец сверху и 1px рамку-блик (светлая сверху-слева → тусклая
      снизу-справа). Текст и дочерние виджеты остаются идеально чёткими.

Виджеты оформляются через objectName и динамические свойства (property):
    QFrame[card="true"]            — стеклянная карточка (рисует GlassFrame)
    QLabel[role="..."]             — типографика: pageTitle, cardValue, ...
    QLabel[tone="profit|loss"]     — цвет прибыли/убытка
    QPushButton[variant="primary|ghost|danger|icon"]
    QLabel#sourceBadge[source="live|cache|demo|mixed|loading"]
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
# Имена констант прежние — их используют графики и страницы.
BG = "#060913"            # обсидиановая база окна
CARD = "#0F1626"          # непрозрачный «эквивалент» стекла: попапы, подсказки, диалоги
CARD_ALT = "#16203A"      # hover в попапах
BORDER = "#1C263A"        # тонкие разделители (непрозрачный вариант)
BORDER_STRONG = "#2A364D"
TEXT = "#EAF0F8"          # основной текст
TEXT_MUTED = "#9AA8BD"    # подписи (контраст ≈ 7:1 на стекле)
TEXT_DIM = "#75849B"      # второстепенное (≈ 4.6:1)
ACCENT = "#3B82F6"        # синий
ACCENT_HOVER = "#2563EB"
ACCENT_CYAN = "#22D3EE"   # циан — вторая половина акцентного градиента
PROFIT = "#00C853"
LOSS = "#FF5252"
WARNING = "#F5B700"       # бейдж «кэш», алерты
NEUTRAL = "#9AA8BD"       # бейдж «демо»

# Цветные пятна живого фона: (цвет, непрозрачность в центре).
BG_BLOBS = (
    ("#1D4ED8", 0.18),    # глубокий синий
    ("#06B6D4", 0.12),    # бирюза / циан
    ("#6D28D9", 0.14),    # индиго / фиолет
    ("#1D4ED8", 0.10),
)

# Параметры стекла (RGBA, альфа 0–255) — их читает ui_common.GlassFrame.
GLASS_FILL = (20, 28, 46, 133)          # rgba(20, 28, 46, 0.52)
GLASS_FILL_DENSE = (16, 22, 36, 222)    # тост: плотное «матовое» стекло
GLASS_EDGE_HI = (255, 255, 255, 66)     # блик рамки сверху-слева, 0.26
GLASS_EDGE_LO = (255, 255, 255, 13)     # затухание снизу-справа, 0.05
GLASS_SHEEN = (255, 255, 255, 13)       # внутренний глянец верхней трети, 0.05
GLASS_RADIUS = 18
SIDEBAR_RADIUS = 22
GRID_ALPHA = 0.08                       # сетка и оси графиков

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


# Повторяющиеся фрагменты QSS
_GLASS_BTN = (
    "background-color: rgba(255, 255, 255, 0.06);"
    "border: 1px solid rgba(255, 255, 255, 0.10);"
    "border-top-color: rgba(255, 255, 255, 0.22);"   # световая кромка сверху
)
_RECESSED = (
    "background-color: rgba(6, 10, 20, 0.45);"
    "border: 1px solid rgba(255, 255, 255, 0.09);"
    "border-top-color: rgba(0, 0, 0, 0.55);"          # «утопленность»: тень сверху
    "border-bottom-color: rgba(255, 255, 255, 0.14);" # и отсвет снизу
)
# «Капля» выбранного пункта: стеклянный градиент + яркая верхняя кромка
_DROP = (
    "background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1,"
    " stop:0 rgba(255, 255, 255, 0.16), stop:0.5 rgba(255, 255, 255, 0.07),"
    " stop:1 rgba(255, 255, 255, 0.04));"
    "border: 1px solid rgba(255, 255, 255, 0.12);"
    "border-top-color: rgba(255, 255, 255, 0.42);"
)

STYLESHEET = f"""
/* ===================== база =====================
   Глобального фона нет: всё прозрачно, чтобы просвечивал живой фон окна. */
QWidget {{
    color: {TEXT};
    font-size: 13px;
}}
QMainWindow {{ background-color: {BG}; }}
QLabel {{ background: transparent; }}
QStackedWidget, QStackedWidget > QWidget {{ background: transparent; }}
QToolTip {{
    background-color: #101A2E;
    color: {TEXT};
    border: 1px solid rgba(255, 255, 255, 0.16);
    border-radius: 8px;
    padding: 6px 9px;
}}

/* ===================== боковое меню — парящая стеклянная капсула ===================== */
QFrame#sidebar {{ background: transparent; border: none; }}
QLabel#appLogo {{
    color: {ACCENT_CYAN};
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
    border: 1px solid transparent;
    border-radius: 14px;
    color: {TEXT_MUTED};
    font-size: 14px;
    font-weight: 500;
    background: transparent;
}}
QPushButton#navButton:hover {{
    background-color: rgba(255, 255, 255, 0.05);
    color: {TEXT};
}}
QPushButton#navButton:checked {{
    {_DROP}
    color: #FFFFFF;
    font-weight: 600;
}}

/* ===================== карточки =====================
   Заливку, глянец и рамку-блик рисует GlassFrame.paintEvent. */
QFrame[card="true"] {{ background: transparent; border: none; }}

/* ===================== типографика ===================== */
QLabel[role="pageTitle"] {{ font-size: 24px; font-weight: 700; color: #F4F7FC; }}
QLabel[role="pageSubtitle"] {{ font-size: 13px; color: {TEXT_MUTED}; }}
QLabel[role="sectionTitle"] {{ font-size: 15px; font-weight: 600; color: #F1F5FB; }}
QLabel[role="cardTitle"] {{ font-size: 12px; font-weight: 600; color: {TEXT_MUTED}; }}
QLabel[role="cardValue"] {{ font-size: 22px; font-weight: 700; color: #F6F9FD; }}
/* неоновые стеклянные таблетки: фон ~16% + яркий текст + цветная обводка 35% */
QLabel[role="cardDelta"] {{
    font-size: 12px;
    font-weight: 700;
    border-radius: 10px;
    padding: 2px 8px;
    background-color: rgba(154, 168, 189, 0.14);
    border: 1px solid rgba(154, 168, 189, 0.35);
}}
QLabel[role="cardDelta"][tone="profit"] {{
    background-color: rgba(0, 200, 83, 0.16);
    border: 1px solid rgba(0, 200, 83, 0.35);
}}
QLabel[role="cardDelta"][tone="loss"] {{
    background-color: rgba(255, 82, 82, 0.16);
    border: 1px solid rgba(255, 82, 82, 0.35);
}}
QLabel[role="cardSub"] {{ font-size: 12px; color: {TEXT_MUTED}; }}
QLabel[role="muted"] {{ color: {TEXT_MUTED}; }}
QLabel[role="hint"] {{ color: {TEXT_DIM}; font-size: 12px; }}
QLabel[role="placeholderIcon"] {{ font-size: 40px; color: rgba(255, 255, 255, 0.18); }}

QLabel[tone="profit"] {{ color: {PROFIT}; }}
QLabel[tone="loss"] {{ color: {LOSS}; }}

/* ===================== бейдж источника ===================== */
QLabel#sourceBadge {{
    border-radius: 11px;
    padding: 3px 11px;
    font-size: 11px;
    font-weight: 700;
    color: {NEUTRAL};
    background-color: rgba(154, 168, 189, 0.14);
    border: 1px solid rgba(154, 168, 189, 0.35);
}}
QLabel#sourceBadge[source="live"] {{
    color: #19E07A;
    background-color: rgba(0, 200, 83, 0.16);
    border: 1px solid rgba(0, 200, 83, 0.35);
}}
QLabel#sourceBadge[source="cache"], QLabel#sourceBadge[source="mixed"] {{
    color: #FFC929;
    background-color: rgba(245, 183, 0, 0.16);
    border: 1px solid rgba(245, 183, 0, 0.35);
}}
QLabel#sourceBadge[source="loading"] {{
    color: #6EA8FF;
    background-color: rgba(59, 130, 246, 0.16);
    border: 1px solid rgba(59, 130, 246, 0.35);
}}

/* ===================== кнопки — стеклянные капсулы ===================== */
QPushButton {{
    {_GLASS_BTN}
    color: {TEXT};
    border-radius: 12px;
    padding: 8px 16px;
    font-weight: 600;
}}
QPushButton:hover {{
    background-color: rgba(255, 255, 255, 0.10);
    border-color: rgba(255, 255, 255, 0.16);
    border-top-color: rgba(255, 255, 255, 0.30);
}}
QPushButton:pressed {{ background-color: rgba(255, 255, 255, 0.04); }}
QPushButton:disabled {{
    color: {TEXT_DIM};
    background-color: rgba(255, 255, 255, 0.03);
    border-color: rgba(255, 255, 255, 0.06);
}}
QPushButton:focus {{ outline: none; }}

/* главная кнопка: сочный полупрозрачный градиент синий → циан + яркая кромка сверху.
   Края градиента темнее неона, чтобы белый текст читался (контраст ≥ 4.5:1). */
QPushButton[variant="primary"] {{
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:1,
        stop:0 rgba(37, 99, 235, 0.92), stop:1 rgba(14, 135, 168, 0.92));
    border: 1px solid rgba(103, 232, 249, 0.30);
    border-top-color: rgba(255, 255, 255, 0.60);
    border-bottom-color: rgba(8, 47, 73, 0.60);
    color: #FFFFFF;
}}
QPushButton[variant="primary"]:hover {{
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:1,
        stop:0 rgba(59, 130, 246, 0.95), stop:1 rgba(8, 145, 178, 0.95));
    border-top-color: rgba(255, 255, 255, 0.75);
}}
QPushButton[variant="primary"]:pressed {{
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:1,
        stop:0 rgba(29, 78, 216, 0.95), stop:1 rgba(14, 116, 144, 0.95));
    border-top-color: rgba(255, 255, 255, 0.35);
}}
QPushButton[variant="primary"]:disabled {{
    background-color: rgba(59, 130, 246, 0.18);
    border: 1px solid rgba(59, 130, 246, 0.25);
    border-top-color: rgba(255, 255, 255, 0.20);
    color: #A9C2E6;
}}

/* ===================== таблицы: прозрачные строки на стекле ===================== */
QTableView, QTableWidget {{
    background: transparent;
    alternate-background-color: rgba(255, 255, 255, 0.022);
    border: none;
    gridline-color: transparent;
    selection-background-color: rgba(59, 130, 246, 0.20);
    selection-color: {TEXT};
    outline: none;
}}
QTableView::item {{
    padding: 0px 10px;
    border-bottom: 1px solid rgba(255, 255, 255, 0.055);
}}
QTableView::item:selected {{
    background-color: rgba(59, 130, 246, 0.20);
    color: {TEXT};
}}
QHeaderView {{ background: transparent; border: none; }}
QHeaderView::section {{
    background: transparent;
    color: {TEXT_MUTED};
    border: none;
    border-bottom: 1px solid rgba(255, 255, 255, 0.10);
    padding: 10px 10px;
    padding-right: 16px;   /* место под стрелку сортировки */
    font-size: 12px;
    font-weight: 600;
}}
QHeaderView::section:hover {{ color: {TEXT}; }}
QTableCornerButton::section {{ background: transparent; border: none; }}

/* ===================== поля ввода — «утопленное» тёмное стекло ===================== */
QLineEdit, QComboBox, QDateEdit, QDoubleSpinBox, QSpinBox {{
    {_RECESSED}
    border-radius: 12px;
    padding: 6px 12px;
    min-height: 20px;
    selection-background-color: {ACCENT};
}}
QLineEdit:hover, QComboBox:hover, QDateEdit:hover {{
    border-color: rgba(255, 255, 255, 0.16);
    border-top-color: rgba(0, 0, 0, 0.55);
}}
QLineEdit:focus, QComboBox:focus, QDateEdit:focus, QDoubleSpinBox:focus, QSpinBox:focus {{
    background-color: rgba(59, 130, 246, 0.08);
    border: 1px solid rgba(96, 165, 250, 0.85);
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
/* выпадающие списки — отдельные окна, поэтому непрозрачные */
QComboBox QAbstractItemView {{
    background-color: {CARD};
    border: 1px solid rgba(255, 255, 255, 0.14);
    selection-background-color: rgba(59, 130, 246, 0.45);
    selection-color: #FFFFFF;
    outline: none;
    padding: 4px;
}}
QMenu {{
    background-color: {CARD};
    border: 1px solid rgba(255, 255, 255, 0.14);
    padding: 4px;
}}
QMenu::item {{ padding: 6px 18px; border-radius: 6px; }}
QMenu::item:selected {{ background-color: rgba(59, 130, 246, 0.35); }}

/* ===================== скроллбары ===================== */
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:vertical, QScrollBar::handle:horizontal {{
    background-color: rgba(255, 255, 255, 0.14);
    border-radius: 3px;
}}
QScrollBar::handle:vertical {{ min-height: 32px; }}
QScrollBar::handle:horizontal {{ min-width: 32px; }}
QScrollBar::handle:hover {{ background-color: rgba(255, 255, 255, 0.26); }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; border: none; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: none; }}

/* ===================== форма сделки ===================== */
QLabel[role="fieldLabel"] {{ font-size: 12px; font-weight: 600; color: {TEXT_MUTED}; }}
QLabel[role="fieldValue"] {{ font-size: 17px; font-weight: 700; }}
QLineEdit[invalid="true"], QComboBox[invalid="true"], QDateEdit[invalid="true"] {{
    background-color: rgba(255, 82, 82, 0.07);
    border: 1px solid rgba(255, 82, 82, 0.85);
}}
/* переключатель «Покупка / Продажа»: выбранный сегмент — цветная стеклянная капля */
QPushButton#segment {{
    {_RECESSED}
    color: {TEXT_MUTED};
    padding: 7px 0px;
}}
QPushButton#segment:hover {{ color: {TEXT}; }}
QPushButton#segment[side="buy"]:checked {{
    background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 rgba(0, 200, 83, 0.30), stop:1 rgba(0, 200, 83, 0.12));
    border: 1px solid rgba(0, 200, 83, 0.45);
    border-top-color: rgba(190, 255, 214, 0.70);
    color: #2BE786;
}}
QPushButton#segment[side="sell"]:checked {{
    background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 rgba(245, 158, 11, 0.30), stop:1 rgba(245, 158, 11, 0.12));
    border: 1px solid rgba(245, 158, 11, 0.45);
    border-top-color: rgba(255, 226, 170, 0.70);
    color: #FFB43A;
}}
QPushButton[variant="ghost"] {{
    background-color: rgba(255, 255, 255, 0.03);
    border: 1px solid rgba(255, 255, 255, 0.12);
    border-top-color: rgba(255, 255, 255, 0.20);
    color: {TEXT_MUTED};
    padding: 7px 12px;
}}
QPushButton[variant="ghost"]:hover {{
    color: {TEXT};
    background-color: rgba(59, 130, 246, 0.10);
    border-color: rgba(96, 165, 250, 0.60);
}}
QPushButton[variant="danger"] {{
    background-color: rgba(255, 82, 82, 0.06);
    border: 1px solid rgba(255, 82, 82, 0.40);
    border-top-color: rgba(255, 160, 160, 0.50);
    color: #FF6B6B;
}}
QPushButton[variant="danger"]:hover {{ background-color: rgba(255, 82, 82, 0.16); border-color: {LOSS}; }}
QPushButton[variant="danger"]:disabled {{
    background-color: transparent;
    border-color: rgba(255, 255, 255, 0.07);
    color: {TEXT_DIM};
}}

/* ===================== календарь QDateEdit (отдельное окно — непрозрачный) ===================== */
QCalendarWidget {{ background-color: {CARD}; }}
QCalendarWidget QWidget#qt_calendar_navigationbar {{ background-color: {CARD_ALT}; }}
QCalendarWidget QToolButton {{
    color: {TEXT};
    background: transparent;
    border: none;
    border-radius: 8px;
    padding: 4px 8px;
    font-weight: 600;
}}
QCalendarWidget QToolButton:hover {{ background-color: rgba(255, 255, 255, 0.08); }}
QCalendarWidget QMenu {{ background-color: {CARD}; color: {TEXT}; }}
QCalendarWidget QSpinBox {{ background-color: {BG}; padding: 2px 6px; border-radius: 6px; }}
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

/* ===================== аналитика: кнопки периода — стеклянные капли ===================== */
QPushButton#periodButton {{
    {_RECESSED}
    color: {TEXT_MUTED};
    padding: 7px 16px;
    border-radius: 14px;
}}
QPushButton#periodButton:hover {{ color: {TEXT}; }}
QPushButton#periodButton:checked {{
    background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 rgba(96, 165, 250, 0.34), stop:1 rgba(37, 99, 235, 0.16));
    border: 1px solid rgba(96, 165, 250, 0.50);
    border-top-color: rgba(220, 235, 255, 0.70);
    color: #FFFFFF;
}}
QLabel#navBadge {{
    background-color: rgba(255, 82, 82, 0.92);
    color: #FFFFFF;
    border: 1px solid rgba(255, 190, 190, 0.70);
    border-radius: 9px;
    padding: 0px 6px;
    font-size: 11px;
    font-weight: 700;
}}

QPushButton[variant="icon"] {{
    background-color: rgba(255, 255, 255, 0.04);
    border: 1px solid rgba(255, 255, 255, 0.12);
    border-top-color: rgba(255, 255, 255, 0.22);
    border-radius: 10px;
    color: {TEXT_MUTED};
    padding: 0px;
    min-width: 30px;
    max-width: 30px;
    min-height: 28px;
    max-height: 28px;
    font-size: 14px;
}}
QPushButton[variant="icon"]:hover {{ color: {TEXT}; border-color: rgba(96, 165, 250, 0.70); }}
QPushButton[variant="icon"][danger="true"]:hover {{
    color: {LOSS};
    background-color: rgba(255, 82, 82, 0.12);
    border-color: rgba(255, 82, 82, 0.70);
}}

/* прозрачные контейнеры раскладки внутри карточек и ячеек таблиц */
QWidget#container {{ background: transparent; }}

/* ===================== всплывающее уведомление =====================
   Плотное матовое стекло и янтарный блик рисует GlassFrame (variant="toast"). */
QFrame#toast {{ background: transparent; border: none; }}
QLabel#toastIcon {{ color: {WARNING}; font-size: 18px; }}
QLabel#toastTitle {{ font-size: 14px; font-weight: 700; color: #FFE7A3; }}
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
QScrollArea > QWidget > QWidget {{ background: transparent; }}

/* ===================== прочее ===================== */
QStatusBar {{
    background-color: rgba(8, 12, 24, 0.55);
    color: {TEXT_MUTED};
    border-top: 1px solid rgba(255, 255, 255, 0.06);
}}
QStatusBar QLabel {{ color: {TEXT_MUTED}; padding: 0 6px; }}
QStatusBar::item {{ border: none; }}
QMessageBox, QDialog {{ background-color: {CARD}; }}
QMessageBox QLabel {{ color: {TEXT}; }}
QMessageBox QPushButton {{ min-width: 90px; }}
"""


def _build_palette() -> QPalette:
    """
    Палитра для того, что не покрывает QSS: отдельные окна (диалоги, меню,
    календарь, выпадающие списки) — они должны быть непрозрачными.
    """
    pal = QPalette()
    roles = {
        QPalette.ColorRole.Window: CARD,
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
