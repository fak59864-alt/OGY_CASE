"""
styles.py — тема «Тёмный графит · тёплый янтарь · бронза» для КриптоТрекера.

Использование:
    app = QApplication(sys.argv)
    styles.apply_theme(app)

Производительность — главное правило темы:
    • все карточки, таблицы и графики НЕПРОЗРАЧНЫЕ (матовый графит). Тогда Qt
      прокручивает страницы быстрым копированием пикселей (blit) и не перерисовывает
      всё, что лежит под карточками;
    • никаких QGraphicsEffect (тени, свечение, размытие) — в Qt они рисуются на CPU;
    • «металлический» объём карточек — это лишь тонкая градиентная рамка 1px
      и лёгкий верхний блик, их рисует ui_common.SatinFrame.paintEvent;
    • фон окна (графит + еле заметное янтарное свечение в углу) рисуется один раз
      в QPixmap при изменении размера окна.

Виджеты оформляются через objectName и динамические свойства (property):
    QFrame[card="true"]            — карточка (рисует SatinFrame)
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
BG = "#0C0D10"            # глубокий графит — фон окна и страниц
CARD = "#15161B"          # матовый графит: карточки, таблицы, графики
CARD_ALT = "#191B22"      # боковая панель, попапы, hover
INPUT = "#0F1014"         # утопленные поля ввода
BORDER = "#2A2724"        # тёплая бронзово-графитовая рамка в покое
BORDER_STRONG = "#3A352F"
DIVIDER = "#22232A"       # разделители строк таблиц
GRID = "#23252D"          # сетка графиков
TEXT = "#F3EFEA"          # тёплый светлый: цифры и заголовки
TEXT_MUTED = "#9A948C"    # вторичные подписи (контраст ≈ 6:1 на карточке)
TEXT_DIM = "#66615B"      # мелкие метаданные, неактивное
ACCENT = "#E5A93C"        # тёплый янтарь — главный акцент
ACCENT_HOVER = "#F2BE54"
ACCENT_PRESSED = "#C88B28"
BRONZE = "#B87333"        # вторичный акцент
BRONZE_SOFT = "#A8794C"
BASIS = "#8C6B4A"         # пунктир «Вложено» на графике
PROFIT = "#22C55E"        # изумруд: прибыль, BUY, LIVE
LOSS = "#EF4444"          # тёплый коралл: убыток
WARNING = "#E5A93C"       # бейдж «кэш», линии активных алертов
NEUTRAL = "#9A948C"       # бейдж «демо», сработавшие алерты

# Карточки (RGBA, альфа 0–255) — их читает ui_common.SatinFrame
CARD_RADIUS = 16
SIDEBAR_RADIUS = 18
EDGE_TOP = (229, 169, 60, 56)       # тёплый янтарный блик сверху, rgba(229,169,60,0.22)
EDGE_MID = (58, 52, 46, 255)        # бронзовый графит по бокам
EDGE_BOTTOM = (36, 32, 29, 255)     # тёмная бронза снизу
SHEEN = (255, 236, 200, 9)          # лёгкий тёплый внутренний блик верхней части
GLOW = ("#E5A93C", 0.05)            # еле заметное свечение в углу окна (5%)

FONT_FAMILIES = ["Segoe UI", "Inter", "Roboto", "Helvetica Neue", "Arial", "DejaVu Sans"]
FONT_SIZE_PT = 10

# Цвета монет живут в config.py (их используют и иконки, и графики).
COIN_COLORS = _CONFIG_COIN_COLORS
OTHER_COLOR = _CONFIG_OTHER_COLOR
SELL_COLOR = "#D97736"  # бейдж SELL — бронзово-медный, чтобы не путать с убытком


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


# Повторяющиеся фрагменты QSS (всё — сплошные цвета или простые градиенты, без эффектов)
_SATIN_BTN = (
    f"background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #22232A, stop:1 #1B1C22);"
    f"border: 1px solid {BORDER};"
    f"border-top-color: #3D372F;"          # тёплая кромка сверху
)
_RECESSED = (
    f"background-color: {INPUT};"
    f"border: 1px solid #24221F;"
    f"border-top-color: #070809;"          # «утопленность»: тень сверху
    f"border-bottom-color: #2E2A25;"       # и отсвет снизу
)
_AMBER_SELECTED = (
    "background-color: rgba(229, 169, 60, 0.14);"
    "border: 1px solid rgba(229, 169, 60, 0.40);"
    f"color: {ACCENT};"
)

STYLESHEET = f"""
/* ===================== база =====================
   Страницы прозрачные только в шапке (там виден фон окна); прокручиваемое
   содержимое, карточки и таблицы — сплошные. */
QWidget {{
    color: {TEXT};
    font-size: 13px;
}}
QMainWindow {{ background-color: {BG}; }}
QLabel {{ background: transparent; }}
QStackedWidget, QStackedWidget > QWidget {{ background: transparent; }}
QToolTip {{
    background-color: {CARD_ALT};
    color: {TEXT};
    border: 1px solid {BORDER_STRONG};
    border-radius: 8px;
    padding: 6px 9px;
}}

/* ===================== боковое меню ===================== */
QFrame#sidebar {{ background: transparent; border: none; }}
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
    border: 1px solid transparent;
    border-radius: 12px;
    color: {TEXT_MUTED};
    font-size: 14px;
    font-weight: 500;
    background: transparent;
}}
QPushButton#navButton:hover {{
    background-color: rgba(243, 239, 234, 0.05);
    color: {TEXT};
}}
QPushButton#navButton:checked {{
    {_AMBER_SELECTED}
    font-weight: 600;
}}

/* ===================== карточки =====================
   Сплошную заливку, рамку-блик и верхний блик рисует SatinFrame.paintEvent. */
QFrame[card="true"] {{ background: transparent; border: none; }}

/* ===================== типографика ===================== */
QLabel[role="pageTitle"] {{ font-size: 24px; font-weight: 700; color: {TEXT}; }}
QLabel[role="pageSubtitle"] {{ font-size: 13px; color: {TEXT_MUTED}; }}
QLabel[role="sectionTitle"] {{ font-size: 15px; font-weight: 600; color: {TEXT}; }}
QLabel[role="cardTitle"] {{ font-size: 12px; font-weight: 600; color: {TEXT_MUTED}; }}
QLabel[role="cardValue"] {{ font-size: 22px; font-weight: 700; color: {TEXT}; }}
/* бейджи-таблетки: мягкий фон 14% + яркий текст + тонкая цветная рамка */
QLabel[role="cardDelta"] {{
    font-size: 12px;
    font-weight: 700;
    border-radius: 10px;
    padding: 2px 8px;
    background-color: rgba(154, 148, 140, 0.14);
    border: 1px solid rgba(154, 148, 140, 0.35);
}}
QLabel[role="cardDelta"][tone="profit"] {{
    background-color: rgba(34, 197, 94, 0.14);
    border: 1px solid rgba(34, 197, 94, 0.38);
}}
QLabel[role="cardDelta"][tone="loss"] {{
    background-color: rgba(239, 68, 68, 0.14);
    border: 1px solid rgba(239, 68, 68, 0.38);
}}
QLabel[role="cardSub"] {{ font-size: 12px; color: {TEXT_MUTED}; }}
QLabel[role="muted"] {{ color: {TEXT_MUTED}; }}
QLabel[role="hint"] {{ color: {TEXT_MUTED}; font-size: 12px; }}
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
    background-color: rgba(154, 148, 140, 0.14);
    border: 1px solid rgba(154, 148, 140, 0.35);
}}
QLabel#sourceBadge[source="live"] {{
    color: {PROFIT};
    background-color: rgba(34, 197, 94, 0.14);
    border: 1px solid rgba(34, 197, 94, 0.38);
}}
QLabel#sourceBadge[source="cache"], QLabel#sourceBadge[source="mixed"] {{
    color: {ACCENT};
    background-color: rgba(229, 169, 60, 0.14);
    border: 1px solid rgba(229, 169, 60, 0.40);
}}
QLabel#sourceBadge[source="loading"] {{
    color: {BRONZE_SOFT};
    background-color: rgba(184, 115, 51, 0.14);
    border: 1px solid rgba(184, 115, 51, 0.40);
}}

/* ===================== кнопки ===================== */
QPushButton {{
    {_SATIN_BTN}
    color: {TEXT};
    border-radius: 12px;
    padding: 8px 16px;
    font-weight: 600;
}}
QPushButton:hover {{
    background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #2A2A30, stop:1 #212228);
    border-color: #4A4238;
    border-top-color: #5A4E3E;
}}
QPushButton:pressed {{ background-color: #18191E; }}
QPushButton:disabled {{
    color: {TEXT_DIM};
    background-color: #17181D;
    border-color: #222226;
}}
QPushButton:focus {{ outline: none; }}

/* главная кнопка: янтарь → бронза, тёмный графитовый жирный текст (контраст ≈ 8:1) */
QPushButton[variant="primary"] {{
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 {ACCENT}, stop:1 {BRONZE});
    border: 1px solid #C4863A;
    border-top-color: #F6CC78;
    border-bottom-color: #8A5526;
    color: {BG};
    font-weight: 700;
}}
QPushButton[variant="primary"]:hover {{
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 {ACCENT_HOVER}, stop:1 #C9803D);
    border-top-color: #FFDD94;
}}
QPushButton[variant="primary"]:pressed {{
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 {ACCENT_PRESSED}, stop:1 #9C5F29);
    border-top-color: #D9A24A;
}}
QPushButton[variant="primary"]:disabled {{
    background-color: #3A3226;
    border: 1px solid #4A3F2E;
    color: #9C8F7C;
}}

/* ===================== таблицы: сплошной графит ===================== */
QTableView, QTableWidget {{
    background-color: {CARD};
    alternate-background-color: #17181D;
    border: none;
    gridline-color: transparent;
    selection-background-color: rgba(229, 169, 60, 0.16);
    selection-color: {TEXT};
    outline: none;
}}
QTableView::item {{
    padding: 0px 10px;
    border-bottom: 1px solid {DIVIDER};
}}
QTableView::item:selected {{
    background-color: rgba(229, 169, 60, 0.16);
    color: {TEXT};
}}
QHeaderView {{ background-color: {CARD}; border: none; }}
QHeaderView::section {{
    background-color: {CARD};
    color: {TEXT_MUTED};
    border: none;
    border-bottom: 1px solid {BORDER};
    padding: 10px 10px;
    padding-right: 16px;   /* место под стрелку сортировки */
    font-size: 12px;
    font-weight: 600;
}}
QHeaderView::section:hover {{ color: {TEXT}; }}
QTableCornerButton::section {{ background-color: {CARD}; border: none; }}

/* ===================== поля ввода — утопленный графит ===================== */
QLineEdit, QComboBox, QDateEdit, QDoubleSpinBox, QSpinBox {{
    {_RECESSED}
    border-radius: 10px;
    padding: 6px 12px;
    min-height: 20px;
    selection-background-color: rgba(229, 169, 60, 0.45);
    selection-color: {TEXT};
}}
QLineEdit:hover, QComboBox:hover, QDateEdit:hover {{
    border-color: #3A342C;
    border-top-color: #070809;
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
    background-color: {CARD_ALT};
    border: 1px solid {BORDER_STRONG};
    selection-background-color: rgba(229, 169, 60, 0.22);
    selection-color: {TEXT};
    outline: none;
    padding: 4px;
}}
QMenu {{
    background-color: {CARD_ALT};
    border: 1px solid {BORDER_STRONG};
    padding: 4px;
}}
QMenu::item {{ padding: 6px 18px; border-radius: 6px; }}
QMenu::item:selected {{ background-color: rgba(229, 169, 60, 0.22); }}

/* ===================== скроллбары ===================== */
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:vertical, QScrollBar::handle:horizontal {{
    background-color: #2E2B28;
    border-radius: 3px;
}}
QScrollBar::handle:vertical {{ min-height: 32px; }}
QScrollBar::handle:horizontal {{ min-width: 32px; }}
QScrollBar::handle:hover {{ background-color: #4A4238; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; border: none; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: none; }}

/* ===================== форма сделки ===================== */
QLabel[role="fieldLabel"] {{ font-size: 12px; font-weight: 600; color: {TEXT_MUTED}; }}
QLabel[role="fieldValue"] {{ font-size: 17px; font-weight: 700; }}
QLineEdit[invalid="true"], QComboBox[invalid="true"], QDateEdit[invalid="true"] {{
    border: 1px solid {LOSS};
}}
QPushButton#segment {{
    {_RECESSED}
    color: {TEXT_MUTED};
    padding: 7px 0px;
}}
QPushButton#segment:hover {{ color: {TEXT}; }}
QPushButton#segment[side="buy"]:checked {{
    background-color: rgba(34, 197, 94, 0.14);
    border: 1px solid rgba(34, 197, 94, 0.45);
    color: {PROFIT};
}}
QPushButton#segment[side="sell"]:checked {{
    background-color: rgba(217, 119, 54, 0.16);
    border: 1px solid rgba(217, 119, 54, 0.50);
    color: {SELL_COLOR};
}}
QPushButton[variant="ghost"] {{
    background-color: transparent;
    border: 1px solid {BORDER};
    color: {TEXT_MUTED};
    padding: 7px 12px;
}}
QPushButton[variant="ghost"]:hover {{
    color: {ACCENT};
    background-color: rgba(229, 169, 60, 0.08);
    border-color: rgba(229, 169, 60, 0.45);
}}
QPushButton[variant="danger"] {{
    background-color: transparent;
    border: 1px solid rgba(239, 68, 68, 0.40);
    color: {LOSS};
}}
QPushButton[variant="danger"]:hover {{ background-color: rgba(239, 68, 68, 0.12); border-color: {LOSS}; }}
QPushButton[variant="danger"]:disabled {{
    background-color: transparent;
    border-color: #222226;
    color: {TEXT_DIM};
}}

/* ===================== календарь QDateEdit ===================== */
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
QCalendarWidget QToolButton:hover {{ background-color: rgba(229, 169, 60, 0.12); }}
QCalendarWidget QMenu {{ background-color: {CARD}; color: {TEXT}; }}
QCalendarWidget QSpinBox {{ background-color: {INPUT}; padding: 2px 6px; border-radius: 6px; }}
QCalendarWidget QAbstractItemView {{
    background-color: {CARD};
    color: {TEXT};
    selection-background-color: {ACCENT};
    selection-color: {BG};
    outline: none;
}}
QCalendarWidget QAbstractItemView:disabled {{ color: {TEXT_DIM}; }}

/* ===================== легенда графика ===================== */
QWidget#allocLegend, QWidget#allocLegend QWidget {{ background: transparent; }}

/* ===================== аналитика ===================== */
QPushButton#periodButton {{
    {_RECESSED}
    color: {TEXT_MUTED};
    padding: 7px 16px;
    border-radius: 12px;
}}
QPushButton#periodButton:hover {{ color: {TEXT}; }}
QPushButton#periodButton:checked {{ {_AMBER_SELECTED} }}
QLabel#navBadge {{
    background-color: {LOSS};
    color: #FFFFFF;
    border-radius: 9px;
    padding: 0px 6px;
    font-size: 11px;
    font-weight: 700;
}}

QPushButton[variant="icon"] {{
    background-color: transparent;
    border: 1px solid {BORDER};
    border-radius: 8px;
    color: {TEXT_MUTED};
    padding: 0px;
    min-width: 30px;
    max-width: 30px;
    min-height: 28px;
    max-height: 28px;
    font-size: 14px;
}}
QPushButton[variant="icon"]:hover {{ color: {ACCENT}; border-color: rgba(229, 169, 60, 0.55); }}
QPushButton[variant="icon"][danger="true"]:hover {{
    color: {LOSS};
    background-color: rgba(239, 68, 68, 0.10);
    border-color: rgba(239, 68, 68, 0.60);
}}

/* прозрачные контейнеры раскладки внутри карточек и ячеек таблиц */
QWidget#container {{ background: transparent; }}

/* ===================== всплывающее уведомление =====================
   Сплошной графит и бронзово-янтарную рамку рисует SatinFrame (variant="toast"). */
QFrame#toast {{ background: transparent; border: none; }}
QLabel#toastIcon {{ color: {ACCENT}; font-size: 18px; }}
QLabel#toastTitle {{ font-size: 14px; font-weight: 700; color: {ACCENT_HOVER}; }}
QLabel#toastBody {{ color: {TEXT}; font-size: 13px; }}
QPushButton#toastClose {{
    background: transparent;
    border: none;
    color: {TEXT_MUTED};
    padding: 2px 6px;
    font-size: 14px;
}}
QPushButton#toastClose:hover {{ color: {TEXT}; }}

/* ===================== прокручиваемые страницы =====================
   Фон содержимого — сплошной BG (палитра + autoFillBackground в коде):
   так Qt прокручивает копированием пикселей, без перерисовки всего. */
QScrollArea {{ border: none; background: transparent; }}

/* ===================== прочее ===================== */
QStatusBar {{
    background-color: #0A0B0D;
    color: {TEXT_MUTED};
    border-top: 1px solid {DIVIDER};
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
    календарь, выпадающие списки) и сплошной фон прокручиваемых страниц.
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
        QPalette.ColorRole.HighlightedText: BG,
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
