"""
ui_common.py — общие кирпичики интерфейса для всех вкладок.

* форматирование чисел ($, %, количества монет);
* BasePage — базовый класс вкладки (заголовок, сигналы, единый интерфейс обновления);
* GlassFrame / LiquidBackground — «жидкое стекло»: стеклянные карточки и живой фон окна;
* SummaryCard, SourceBadge, ElidedLabel, SortableItem, coin_icon — виджеты;
* FunctionThread — запуск функции в фоновом QThread (сеть не блокирует UI).
"""
from __future__ import annotations

import logging
import math
import time
from datetime import datetime
from typing import Any, Callable

from PyQt6.QtCore import QEvent, QObject, QPointF, QRectF, QSize, QThread, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetrics,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PyQt6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QFrame,
    QGraphicsDropShadowEffect,
    QPushButton,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableView,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

import styles
from api_client import (
    SOURCE_CACHE,
    SOURCE_DEMO,
    SOURCE_LIVE,
    SOURCE_MIXED,
    CoinGeckoClient,
    HistoryResult,
    PriceResult,
)

log = logging.getLogger(__name__)

MINUS = "−"  # типографский минус: ровнее смотрится в столбцах, чем дефис


# ===========================================================================
# Форматирование
# ===========================================================================
def fmt_money(value: float | None, *, signed: bool = False) -> str:
    """Денежная сумма: $12,345.67 (всегда 2 знака). signed=True → +$… / −$…"""
    if value is None or not math.isfinite(value):
        return "—"
    body = f"{abs(value):,.2f}"
    if value < 0 and body != "0.00":
        sign = MINUS
    elif signed and value > 0 and body != "0.00":
        sign = "+"
    else:
        sign = ""
    return f"{sign}${body}"


def fmt_price(value: float | None) -> str:
    """Цена за монету: $46,997.00; < $1 — 4 знака ($0.7635); < $0.01 — до 8 знаков."""
    if value is None or not math.isfinite(value):
        return "—"
    absolute = abs(value)
    if absolute >= 1 or absolute == 0:
        return fmt_money(value)
    if absolute >= 0.01:
        body = f"{absolute:.4f}"
    else:
        body = f"{absolute:.8f}".rstrip("0")
    return f"{MINUS if value < 0 else ''}${body}"


def fmt_pct(value: float | None, *, signed: bool = True, digits: int = 2) -> str:
    if value is None or not math.isfinite(value):
        return "—"
    text = f"{abs(value):.{digits}f}%"
    if round(value, digits) == 0:
        return text
    if value < 0:
        return MINUS + text
    return ("+" if signed else "") + text


def fmt_amount(value: float) -> str:
    """Количество монет: до 8 знаков без хвостовых нулей, с разделителем тысяч."""
    text = f"{value:,.8f}".rstrip("0").rstrip(".")
    return text or "0"


def fmt_age(ts: float | None) -> str:
    """'обновлено в 14:05:12' или 'обновлено 12.12 14:05' для старых данных."""
    if ts is None:
        return ""
    moment = datetime.fromtimestamp(ts)
    if time.time() - ts < 20 * 3600:
        return f"обновлено в {moment:%H:%M:%S}"
    return f"обновлено {moment:%d.%m.%Y %H:%M}"


# ===========================================================================
# Мелкие помощники
# ===========================================================================
def set_prop(widget: QWidget, name: str, value: Any) -> None:
    """Меняет динамическое свойство и заставляет QSS пересчитать стиль виджета."""
    if widget.property(name) == value:
        return
    widget.setProperty(name, value)
    widget.style().unpolish(widget)
    widget.style().polish(widget)
    widget.update()


def make_label(text: str = "", role: str | None = None, *, parent: QWidget | None = None) -> QLabel:
    label = QLabel(text, parent)
    if role:
        label.setProperty("role", role)
    return label


# ===========================================================================
# Жидкое стекло
# ===========================================================================
def _rgba(values: tuple[int, int, int, int]) -> QColor:
    return QColor(*values)


class LiquidBackground:
    """
    Живой фон окна: обсидиановая база + мягкие размытые цветные пятна
    (QRadialGradient). Картинка кэшируется в QPixmap и перерисовывается
    только при смене размера окна — paintEvent лишь копирует готовый пиксмап.

    Пример:  self._bg = LiquidBackground();  в paintEvent: self._bg.paint(painter, self)
    """

    # (центр в долях ширины/высоты, радиус в долях диагонали) — по углам и краям
    _LAYOUT = (
        ((0.02, 0.00), 0.55),   # синий — левый верхний угол (под меню)
        ((1.00, 0.08), 0.50),   # циан — правый верхний край
        ((0.92, 1.02), 0.55),   # индиго — правый нижний угол
        ((0.30, 1.00), 0.42),   # синий — снизу слева
    )

    def __init__(self) -> None:
        self._cache: QPixmap | None = None
        self._key: tuple[int, int, float] | None = None

    def pixmap(self, size: QSize, dpr: float) -> QPixmap:
        key = (size.width(), size.height(), dpr)
        if self._cache is None or self._key != key:
            self._cache = self._render(size, dpr)
            self._key = key
        return self._cache

    def paint(self, painter: QPainter, widget: QWidget) -> None:
        painter.drawPixmap(0, 0, self.pixmap(widget.size(), widget.devicePixelRatioF()))

    def _render(self, size: QSize, dpr: float) -> QPixmap:
        w, h = max(1, size.width()), max(1, size.height())
        pixmap = QPixmap(int(w * dpr), int(h * dpr))
        pixmap.setDevicePixelRatio(dpr)
        pixmap.fill(QColor(styles.BG))
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        diag = math.hypot(w, h)
        for (color, alpha), ((fx, fy), fr) in zip(styles.BG_BLOBS, self._LAYOUT):
            center = QPointF(w * fx, h * fy)
            radius = diag * fr
            grad = QRadialGradient(center, radius)
            # плавное затухание без «ступенек»: несколько опорных точек
            for pos, k in ((0.0, 1.0), (0.35, 0.62), (0.65, 0.24), (1.0, 0.0)):
                c = QColor(color)
                c.setAlphaF(alpha * k)
                grad.setColorAt(pos, c)
            painter.fillRect(QRectF(0, 0, w, h), QBrush(grad))
        # лёгкая виньетка к низу — глубина и спокойный фон под строкой состояния
        vignette = QLinearGradient(0, h * 0.55, 0, h)
        vignette.setColorAt(0.0, QColor(0, 0, 0, 0))
        vignette.setColorAt(1.0, QColor(0, 0, 0, 70))
        painter.fillRect(QRectF(0, 0, w, h), QBrush(vignette))
        painter.end()
        return pixmap


class GlassFrame(QFrame):
    """
    Стеклянная поверхность. Рисует сама (paintEvent), без QGraphicsBlurEffect,
    поэтому текст и дочерние виджеты остаются идеально чёткими:
      1) полупрозрачная тёмно-ледяная заливка — сквозь неё виден живой фон окна;
      2) мягкий глянец (sheen) в верхней части: белый ~5% → 0;
      3) рамка 1px с бликом: яркая по верхнему и левому краю (≈26% белого),
         плавно гаснущая к нижнему и правому (≈5%).
    variant: "card" — карточки; "sidebar" — парящая капсула меню;
             "toast" — плотное матовое стекло с янтарным бликом.
    """

    _VARIANTS = {
        "card": dict(fill=styles.GLASS_FILL, hi=styles.GLASS_EDGE_HI, lo=styles.GLASS_EDGE_LO,
                     sheen=styles.GLASS_SHEEN, radius=styles.GLASS_RADIUS),
        "sidebar": dict(fill=(16, 23, 40, 150), hi=(255, 255, 255, 70), lo=(255, 255, 255, 12),
                        sheen=(255, 255, 255, 14), radius=styles.SIDEBAR_RADIUS),
        "toast": dict(fill=styles.GLASS_FILL_DENSE, hi=(255, 206, 92, 190), lo=(245, 183, 0, 46),
                      sheen=(255, 214, 120, 22), radius=16),
    }

    def __init__(self, parent: QWidget | None = None, *, variant: str = "card") -> None:
        super().__init__(parent)
        self.setProperty("card", True)  # для QSS: прозрачный фон, без рамки
        spec = self._VARIANTS.get(variant, self._VARIANTS["card"])
        self._fill = _rgba(spec["fill"])
        self._edge_hi = _rgba(spec["hi"])
        self._edge_lo = _rgba(spec["lo"])
        self._sheen = _rgba(spec["sheen"])
        self._radius = float(spec["radius"])
        self._variant = variant

    @property
    def variant(self) -> str:
        return self._variant

    def paintEvent(self, _event) -> None:  # noqa: N802
        w, h = self.width(), self.height()
        if w < 4 or h < 4:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(0.5, 0.5, w - 1.0, h - 1.0)  # полпикселя — чёткая 1px линия
        radius = min(self._radius, h / 2, w / 2)
        path = QPainterPath()
        path.addRoundedRect(rect, radius, radius)

        # 1) заливка
        painter.fillPath(path, self._fill)

        # 2) глянец сверху: верхняя треть, но не выше 110px (у высоких таблиц)
        sheen_h = min(h / 3, 110.0)
        sheen = QLinearGradient(0, 0, 0, sheen_h)
        sheen.setColorAt(0.0, self._sheen)
        sheen.setColorAt(1.0, QColor(self._sheen.red(), self._sheen.green(), self._sheen.blue(), 0))
        painter.fillPath(path, QBrush(sheen))

        # 3) рамка-блик. Градиент идёт сверху-слева вниз-вправо, но подобран так,
        #    чтобы и у широкой низкой карточки весь верхний край оставался светлым:
        #    t = 0.38·x/w + 0.62·y/h  (0 — верхний левый угол, 1 — нижний правый).
        ax, ay = 0.38 / w, 0.62 / h
        norm = ax * ax + ay * ay
        edge = QLinearGradient(QPointF(0, 0), QPointF(ax / norm, ay / norm))
        mid = QColor(self._edge_hi)
        mid.setAlpha(int(self._edge_hi.alpha() * 0.42 + self._edge_lo.alpha() * 0.58))
        edge.setColorAt(0.0, self._edge_hi)
        edge.setColorAt(0.40, mid)
        edge.setColorAt(1.0, self._edge_lo)
        painter.strokePath(path, QPen(QBrush(edge), 1.0))
        painter.end()


PRIMARY_GLOW = "#2F7CF6"  # свечение главных кнопок (синий между акцентом и цианом)


def make_card(parent: QWidget | None = None, *, variant: str = "card") -> GlassFrame:
    """Стеклянная карточка — общий контейнер для блоков на всех вкладках."""
    return GlassFrame(parent, variant=variant)


def attach_glow(widget: QWidget, color: str, *, alpha: int = 120, blur: float = 22.0,
                only_when_checked: bool = False) -> QGraphicsDropShadowEffect:
    """
    Мягкое свечение вокруг виджета (QGraphicsDropShadowEffect без смещения).
    only_when_checked=True — светится только выбранная кнопка (меню, период, сегмент).
    """
    effect = QGraphicsDropShadowEffect(widget)
    effect.setOffset(0, 0)
    effect.setBlurRadius(blur)
    glow = QColor(color)
    glow.setAlpha(alpha)
    effect.setColor(glow)
    widget.setGraphicsEffect(effect)
    if only_when_checked and isinstance(widget, QAbstractButton):
        effect.setEnabled(widget.isChecked())
        widget.toggled.connect(effect.setEnabled)
    return effect


class _RowHoverFilter(QObject):
    """Отслеживает строку под курсором и просит таблицу перерисоваться."""

    def __init__(self, table: QTableView) -> None:
        super().__init__(table)
        self._table = table

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        kind = event.type()
        if kind == QEvent.Type.MouseMove:
            row = self._table.rowAt(int(event.position().y()))
            self._set_row(row)
        elif kind == QEvent.Type.Leave:
            self._set_row(-1)
        return False

    def _set_row(self, row: int) -> None:
        if self._table.property("hoverRow") != row:
            self._table.setProperty("hoverRow", row)
            self._table.viewport().update()


HOVER_ROW_COLOR = QColor(255, 255, 255, 15)  # rgba(255, 255, 255, 0.06)


class HoverRowDelegate(QStyledItemDelegate):
    """Обычный делегат + мягкая стеклянная подсветка всей строки под курсором."""

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index) -> None:
        paint_row_hover(painter, option, index)
        super().paint(painter, option, index)


def paint_row_hover(painter: QPainter, option: QStyleOptionViewItem, index) -> None:
    view = option.widget
    if view is not None and view.property("hoverRow") == index.row():
        painter.fillRect(option.rect, HOVER_ROW_COLOR)


def make_scroll_transparent(scroll) -> None:
    """Прокручиваемая страница не должна закрашивать живой фон окна."""
    scroll.viewport().setAutoFillBackground(False)
    body = scroll.widget()
    if body is not None:
        body.setAutoFillBackground(False)


def style_glass_table(table: QTableView) -> None:
    """
    Таблица на стекле: прозрачный фон и подсветка строки при наведении.
    Делегаты отдельных столбцов (BadgeDelegate) рисуют подсветку сами.
    """
    table.setProperty("hoverRow", -1)
    table.setMouseTracking(True)
    table.viewport().setAutoFillBackground(False)
    table.setItemDelegate(HoverRowDelegate(table))
    table.viewport().installEventFilter(_RowHoverFilter(table))


def coin_color(symbol: str) -> str:
    """Цвет монеты из config.COIN_COLORS; для «Другие»/неизвестных — нейтральный."""
    return styles.COIN_COLORS.get(symbol, styles.OTHER_COLOR)


_ICON_CACHE: dict[tuple[str, int], QIcon] = {}


def coin_icon(symbol: str, size: int = 26) -> QIcon:
    """Кружок фирменного цвета с первой буквой тикера (вместо логотипа)."""
    key = (symbol, size)
    if key in _ICON_CACHE:
        return _ICON_CACHE[key]
    app = QApplication.instance()
    dpr = app.devicePixelRatio() if app is not None else 1.0
    pixmap = QPixmap(int(size * dpr), int(size * dpr))
    pixmap.setDevicePixelRatio(dpr)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(coin_color(symbol)))
    painter.drawEllipse(QRectF(0.5, 0.5, size - 1, size - 1))
    font = QFont(styles.app_font())
    font.setBold(True)
    font.setPixelSize(int(size * 0.46))
    painter.setFont(font)
    painter.setPen(QColor("#FFFFFF"))
    painter.drawText(QRectF(0, 0, size, size), Qt.AlignmentFlag.AlignCenter, symbol[:1])
    painter.end()

    icon = QIcon(pixmap)
    _ICON_CACHE[key] = icon
    return icon


# ===========================================================================
# Виджеты
# ===========================================================================
class ElidedLabel(QLabel):
    """Однострочная подпись, которая обрезается многоточием, а полный текст — в подсказке."""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._full_text = ""
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(40)
        self.setText(text)

    def setText(self, text: str) -> None:  # noqa: N802 (Qt API)
        self._full_text = text or ""
        self.setToolTip(self._full_text if len(self._full_text) > 40 else "")
        self._refresh()

    def fullText(self) -> str:  # noqa: N802
        return self._full_text

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._refresh()

    def _refresh(self) -> None:
        elided = self.fontMetrics().elidedText(self._full_text, Qt.TextElideMode.ElideRight, max(self.width(), 10))
        super().setText(elided)


class SummaryCard(GlassFrame):
    """
    Карточка сводки:
        ЗАГОЛОВОК              [+дельта]      ← delta_position="top"
        Крупное значение  [+дельта]           ← delta_position="value" (для коротких значений: тикер)
        подпись (можно с HTML-разметкой, переносится по словам)
    Все карточки в ряду одинаковой ширины (stretch) и высоты.
    """

    def __init__(self, title: str, parent: QWidget | None = None, *, delta_position: str = "top") -> None:
        super().__init__(parent)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

        self.title_label = make_label(title.upper(), "cardTitle")
        self.delta_label = make_label("", "cardDelta")
        self.delta_label.setFont(styles.numeric_font(self.delta_label.font()))
        self.value_label = make_label("—", "cardValue")
        self.value_label.setFont(styles.numeric_font(self.value_label.font()))
        self.sub_label = make_label("", "cardSub")
        self.sub_label.setTextFormat(Qt.TextFormat.RichText)
        self.sub_label.setWordWrap(True)
        self.sub_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        # ширину карточки задаёт ряд, а не длина текста
        for label in (self.title_label, self.value_label, self.sub_label):
            label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.delta_label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

        top = QHBoxLayout()
        top.setSpacing(6)
        top.addWidget(self.title_label, 1)
        value_row = QHBoxLayout()
        value_row.setSpacing(10)
        if delta_position == "value":
            self.value_label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
            value_row.addWidget(self.value_label)
            value_row.addWidget(self.delta_label, 0, Qt.AlignmentFlag.AlignVCenter)
            value_row.addStretch(1)
        else:
            top.addWidget(self.delta_label, 0, Qt.AlignmentFlag.AlignVCenter)
            value_row.addWidget(self.value_label, 1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(6)
        layout.addLayout(top)
        layout.addLayout(value_row)
        layout.addWidget(self.sub_label, 1)

    def set_value(self, text: str, tone: str = "neutral") -> None:
        self.value_label.setText(text)
        set_prop(self.value_label, "tone", tone)

    def set_delta(self, text: str, tone: str = "neutral") -> None:
        self.delta_label.setText(text)
        self.delta_label.setVisible(bool(text))
        set_prop(self.delta_label, "tone", tone)

    def set_subtitle(self, html: str) -> None:
        self.sub_label.setText(html)

    def clear(self) -> None:
        self.set_value("—")
        self.set_delta("")
        self.set_subtitle("&nbsp;")


def colored(text: str, value: float | None) -> str:
    """HTML-фрагмент текста цветом прибыли/убытка (для подписей карточек)."""
    return f'<span style="color:{styles.tone_color(value)}">{text}</span>'


_BADGE_TEXT = {
    SOURCE_LIVE: "● LIVE",
    SOURCE_CACHE: "● КЭШ",
    SOURCE_MIXED: "● КЭШ + ДЕМО",
    SOURCE_DEMO: "● ДЕМО",
    "loading": "● ОБНОВЛЕНИЕ",
}
_BADGE_TOOLTIP = {
    SOURCE_LIVE: "Курсы только что получены от CoinGecko",
    SOURCE_CACHE: "Показаны последние сохранённые курсы",
    SOURCE_MIXED: "Часть курсов из кэша, часть — демо-данные",
    SOURCE_DEMO: "Нет связи с CoinGecko и сохранённых курсов — демо-данные",
    "loading": "Идёт загрузка курсов…",
}


class SourceBadge(QLabel):
    """Бейдж источника данных: live — зелёный, cache — жёлтый, demo — серый."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("sourceBadge")
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.set_source(SOURCE_DEMO)

    def set_source(self, source: str) -> None:
        self.setText(_BADGE_TEXT.get(source, "● —"))
        self.setToolTip(_BADGE_TOOLTIP.get(source, ""))
        set_prop(self, "source", source)
        self.adjustSize()


class SortableItem(QTableWidgetItem):
    """
    Ячейка таблицы, которая сортируется по числу, а не по тексту
    ('$9.00' < '$10.00'). None сортируется как самое маленькое значение.
    """

    SORT_ROLE = Qt.ItemDataRole.UserRole + 1

    def __init__(
        self,
        text: str,
        sort_value: float | str | None = None,
        *,
        align: Qt.AlignmentFlag = Qt.AlignmentFlag.AlignRight,
        color: str | None = None,
        font: QFont | None = None,
    ) -> None:
        super().__init__(text)
        self.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)  # без редактирования
        self.setTextAlignment(align | Qt.AlignmentFlag.AlignVCenter)
        key = -math.inf if sort_value is None else sort_value
        self.setData(self.SORT_ROLE, key)
        if color:
            self.setForeground(QColor(color))
        if font is not None:
            self.setFont(font)

    def __lt__(self, other: QTableWidgetItem) -> bool:
        mine, theirs = self.data(self.SORT_ROLE), other.data(self.SORT_ROLE)
        if mine is None or theirs is None or type(mine) is not type(theirs):
            return super().__lt__(other)
        return mine < theirs


class BadgeDelegate(HoverRowDelegate):
    """
    Рисует текст ячейки «таблеткой» (BUY / SELL). Цвет берётся по ключу из
    item.data(Qt.UserRole), например {'buy': зелёный, 'sell': оранжевый}.
    Делегат, а не setCellWidget, — поэтому работает сортировка и нет лишних виджетов.
    """

    def __init__(self, colors: dict[str, str], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._colors = colors

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index) -> None:
        paint_row_hover(painter, option, index)
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        text, opt.text = opt.text, ""
        style = opt.widget.style() if opt.widget is not None else QApplication.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)  # фон/выделение

        color = QColor(self._colors.get(index.data(Qt.ItemDataRole.UserRole), styles.TEXT_MUTED))
        font = QFont(opt.font)
        font.setBold(True)
        font.setPixelSize(11)
        width = QFontMetrics(font).horizontalAdvance(text) + 18
        rect = QRectF(opt.rect.x() + 10.5, opt.rect.center().y() - 10.5, width, 22)

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        fill, border = QColor(color), QColor(color)
        fill.setAlphaF(0.16)    # неоновая стеклянная таблетка: мягкий фон,
        border.setAlphaF(0.40)  # тонкая цветная обводка и яркий текст
        painter.setPen(QPen(border, 1))
        painter.setBrush(fill)
        painter.drawRoundedRect(rect, 11, 11)
        # блик по верхней кромке таблетки
        sheen = QLinearGradient(rect.topLeft(), rect.bottomLeft())
        sheen.setColorAt(0.0, QColor(255, 255, 255, 30))
        sheen.setColorAt(0.5, QColor(255, 255, 255, 0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(sheen))
        painter.drawRoundedRect(rect, 11, 11)
        painter.setPen(color)
        painter.setFont(font)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)
        painter.restore()


class Spinner(QWidget):
    """Небольшой вращающийся индикатор загрузки (дуга акцентного цвета)."""

    def __init__(self, size: int = 18, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(size, size)
        self._angle = 0
        self._timer = QTimer(self)
        self._timer.setInterval(30)
        self._timer.timeout.connect(self._tick)
        self.hide()

    def start(self) -> None:
        self.show()
        self._timer.start()

    def stop(self) -> None:
        self._timer.stop()
        self.hide()

    def is_spinning(self) -> bool:
        return self._timer.isActive()

    def _tick(self) -> None:
        self._angle = (self._angle + 12) % 360
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(2, 2, self.width() - 4, self.height() - 4)
        painter.setPen(QPen(QColor(255, 255, 255, 30), 2.2))
        painter.drawEllipse(rect)
        pen = QPen(QColor(styles.ACCENT_CYAN), 2.2)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.drawArc(rect, int(-self._angle * 16), 100 * 16)  # углы Qt — в 1/16 градуса
        painter.end()


class Toast(GlassFrame):
    """
    Всплывающее уведомление в правом нижнем углу окна (поверх содержимого).
    Само скрывается через duration_ms; кнопка действия испускает action_clicked.
    """

    action_clicked = pyqtSignal()

    def __init__(self, parent: QWidget, *, action_text: str = "") -> None:
        super().__init__(parent, variant="toast")  # плотное матовое стекло с янтарным бликом
        self.setObjectName("toast")
        self.setFixedWidth(380)
        shadow = QGraphicsDropShadowEffect(self)  # тёплое свечение + глубина
        shadow.setBlurRadius(36)
        shadow.setOffset(0, 8)
        shadow.setColor(QColor(0, 0, 0, 190))
        self.setGraphicsEffect(shadow)

        icon = QLabel("◆")
        icon.setObjectName("toastIcon")
        icon.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)
        self.title_label = QLabel()
        self.title_label.setObjectName("toastTitle")
        self.body_label = QLabel()
        self.body_label.setObjectName("toastBody")
        self.body_label.setWordWrap(True)
        self.body_label.setTextFormat(Qt.TextFormat.RichText)
        close = QPushButton("✕")
        close.setObjectName("toastClose")
        close.setCursor(Qt.CursorShape.PointingHandCursor)
        close.clicked.connect(self.hide)

        text = QVBoxLayout()
        text.setSpacing(4)
        text.addWidget(self.title_label)
        text.addWidget(self.body_label)
        if action_text:
            action = QPushButton(action_text)
            action.setProperty("variant", "ghost")
            action.setCursor(Qt.CursorShape.PointingHandCursor)
            action.clicked.connect(self.action_clicked.emit)
            action.clicked.connect(self.hide)
            row = QHBoxLayout()
            row.setContentsMargins(0, 6, 0, 0)
            row.addWidget(action)
            row.addStretch(1)
            text.addLayout(row)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(18, 16, 12, 16)
        layout.setSpacing(12)
        layout.addWidget(icon)
        layout.addLayout(text, 1)
        layout.addWidget(close, 0, Qt.AlignmentFlag.AlignTop)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)
        self.hide()

    def show_message(self, title: str, body_html: str, *, duration_ms: int = 12_000) -> None:
        self.title_label.setText(title)
        self.body_label.setText(body_html)
        self._fit_height()
        self.show()
        self.raise_()
        # После показа раскладка знает реальную ширину подписей — уточняем высоту
        # (иначе при первом показе длинный текст мог считаться одной строкой).
        self._fit_height()
        QTimer.singleShot(0, self._fit_height)
        self._timer.start(duration_ms)

    def _fit_height(self) -> None:
        """Высота по переносу строк: стили QSS (шрифты) применяются при polish, поэтому сначала он."""
        for widget in (self, *self.findChildren(QWidget)):
            widget.ensurePolished()
        layout = self.layout()
        layout.invalidate()
        layout.activate()
        height = max(layout.totalHeightForWidth(self.width()), layout.totalMinimumSize().height())
        # подстраховка: высота текста по фактической ширине подписи
        body = self.body_label
        if body.width() > 50:
            extra = body.heightForWidth(body.width()) - body.height()
            if extra > 0 and self.isVisible():
                height = max(height, self.height() + extra)
        if height != self.height():
            self.setFixedHeight(height)
        self.reposition()

    def reposition(self) -> None:
        """Правый нижний угол родителя (над строкой состояния)."""
        parent = self.parentWidget()
        if parent is None:
            return
        bottom_gap = 52  # строка состояния + воздух
        self.move(parent.width() - self.width() - 24, parent.height() - self.height() - bottom_gap)


# ===========================================================================
# Базовая вкладка
# ===========================================================================
class BasePage(QWidget):
    """
    Единый интерфейс вкладки для MainWindow:
        update_data(prices)        — перерисовать по свежим курсам (после refresh_all / recalculate);
        set_loading(bool)          — показать/снять состояние загрузки;
        update_histories(dict)     — пришла история курсов для графиков;
        shutdown()                 — окно закрывается (дождаться своих потоков);
    Сигналы:
        refresh_requested — пользователь просит обновить курсы (MainWindow.refresh_all);
        data_changed      — изменились данные в БД (MainWindow.recalculate, без сети);
        status_message    — текст для строки состояния главного окна.
    """

    refresh_requested = pyqtSignal()
    data_changed = pyqtSignal()
    status_message = pyqtSignal(str)

    def __init__(self, title: str, subtitle: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 24, 28, 20)
        root.setSpacing(16)

        header = QHBoxLayout()
        header.setSpacing(10)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        titles.addWidget(make_label(title, "pageTitle"))
        if subtitle:
            titles.addWidget(make_label(subtitle, "pageSubtitle"))
        header.addLayout(titles)
        header.addStretch(1)
        self.header_actions = QHBoxLayout()  # сюда наследники кладут кнопки
        self.header_actions.setSpacing(10)
        header.addLayout(self.header_actions)
        root.addLayout(header)

        self.content = QVBoxLayout()
        self.content.setSpacing(16)
        root.addLayout(self.content, 1)

    def update_data(self, prices: PriceResult | None) -> None:  # переопределяется
        pass

    def set_loading(self, loading: bool) -> None:  # переопределяется
        pass

    def update_histories(self, histories: dict[str, HistoryResult]) -> None:  # переопределяется
        """Пришла (частично) история курсов {тикер: HistoryResult} — для графиков."""
        pass

    def shutdown(self) -> None:  # переопределяется
        """Окно закрывается: дождаться своих фоновых потоков."""
        pass


class PlaceholderPage(BasePage):
    """Заглушка для вкладок, которые появятся на следующем шаге."""

    def __init__(self, title: str, subtitle: str, note: str, parent: QWidget | None = None) -> None:
        super().__init__(title, subtitle, parent)
        card = make_card()
        box = QVBoxLayout(card)
        box.setContentsMargins(40, 60, 40, 60)
        box.setSpacing(10)
        box.addStretch(1)
        for widget in (
            make_label("◇", "placeholderIcon"),
            make_label("Раздел в разработке", "sectionTitle"),
            make_label(note, "muted"),
        ):
            widget.setAlignment(Qt.AlignmentFlag.AlignCenter)
            box.addWidget(widget)
        box.addStretch(1)
        self.content.addWidget(card, 1)


# ===========================================================================
# Фоновые задачи
# ===========================================================================
class FunctionThread(QThread):
    """
    Выполняет fn() в отдельном потоке и возвращает результат сигналом.

    Важно: подключайте сигналы к МЕТОДАМ объектов главного потока (например, MainWindow),
    тогда Qt доставит их через очередь событий в главный поток — трогать виджеты там безопасно.
    """

    succeeded = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, fn: Callable[[], Any], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._fn = fn

    def run(self) -> None:
        try:
            result = self._fn()
        except Exception as exc:  # noqa: BLE001 — ошибку показываем в UI, поток не роняем
            log.exception("Ошибка в фоновой задаче")
            self.failed.emit(str(exc) or type(exc).__name__)
        else:
            self.succeeded.emit(result)


class HistoryLoaderThread(QThread):
    """
    Загружает историю курсов нескольких монет по очереди и отдаёт каждую сразу
    (сигнал loaded), чтобы график дорисовывался постепенно.

    Бережёт лимит CoinGecko: после каждого сетевого запроса делает паузу, а если
    клиент сообщает об ограничении (429 / лимит 60 с) — сначала пережидает его.
    Прерывается через requestInterruption() (например, при закрытии окна).
    """

    loaded = pyqtSignal(str, object)  # тикер, HistoryResult

    def __init__(
        self,
        client: CoinGeckoClient,
        symbols: list[str],
        days: int,
        *,
        pause: float = 8.0,
        max_wait: float = 90.0,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._client = client
        self._symbols = list(symbols)
        self._days = days
        self._pause = pause
        self._max_wait = max_wait

    def run(self) -> None:
        for number, symbol in enumerate(self._symbols, start=1):
            if self.isInterruptionRequested():
                return
            wait = self._client.seconds_until_next_request(self._client.history_key(symbol, self._days))
            if 0 < wait <= self._max_wait:
                self._sleep(wait)
            if self.isInterruptionRequested():
                return
            try:
                result = self._client.get_price_history(symbol, self._days)
                if result.source == SOURCE_DEMO:
                    # получили 429 / ошибку и настоящих данных нет — пережидаем паузу и пробуем ещё раз
                    wait = self._client.seconds_until_next_request(self._client.history_key(symbol, self._days))
                    if 0 < wait <= self._max_wait:
                        self._sleep(wait + 1)
                        if self.isInterruptionRequested():
                            return
                        result = self._client.get_price_history(symbol, self._days)
            except Exception:  # noqa: BLE001 — одна монета не должна останавливать остальные
                log.exception("Не удалось загрузить историю %s", symbol)
                continue
            self.loaded.emit(symbol, result)
            if result.source == SOURCE_LIVE and number < len(self._symbols):
                self._sleep(self._pause)

    def _sleep(self, seconds: float) -> None:
        """Сон, который можно прервать (проверка каждые 100 мс)."""
        deadline = time.monotonic() + seconds
        while not self.isInterruptionRequested() and time.monotonic() < deadline:
            self.msleep(100)
