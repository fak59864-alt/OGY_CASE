"""
ui_charts.py — графики matplotlib, встроенные в PyQt6, в стиле «жидкого стекла».

Фигура, оси и сам Qt-холст полностью прозрачные: график лежит прямо на
стеклянной карточке. Линии со свечением (glow), заливка — мягкий градиент.

* ChartCanvas     — базовый прозрачный холст, едва заметные оси, сообщение «нет данных»;
* HoverTooltip    — подсказка при наведении (дата и значение ближайшей точки);
* ValueChart      — накопительная стоимость портфеля + линия «вложено»;
* PriceChart      — курс монеты: цвет по итогу периода, средняя цена и линии алертов;
* AllocationChart — donut-диаграмма распределения активов (подпись итога в центре);
* AllocationLegend — легенда донута на Qt-виджетах (чёткий текст, ничего не слипается).

Пересчёт данных здесь не делается: на вход — готовые результаты analytics.py.
"""
from __future__ import annotations

import bisect
import logging
import math
from datetime import date, datetime
from typing import Callable

import matplotlib
import numpy as np
from matplotlib import dates as mdates
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.colors import to_rgb
from matplotlib.figure import Figure
from matplotlib.patches import Wedge
from matplotlib.ticker import FuncFormatter, MaxNLocator
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QPalette
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget

import analytics as A
import styles
from ui_common import coin_color, fmt_money, fmt_price, make_label

logging.getLogger("matplotlib.font_manager").setLevel(logging.ERROR)  # без предупреждений о шрифтах

matplotlib.rcParams.update({
    "font.family": "sans-serif",
    "font.sans-serif": styles.FONT_FAMILIES,
    "font.size": 9,
    "axes.unicode_minus": True,
    "text.color": styles.TEXT,
    "axes.labelcolor": styles.TEXT_MUTED,
    "xtick.color": styles.TEXT_MUTED,
    "ytick.color": styles.TEXT_MUTED,
})

# Цвета «на стекле» (RGBA для matplotlib)
FAINT = (1.0, 1.0, 1.0, styles.GRID_ALPHA)      # сетка и ось: белый 8%
CROSSHAIR = (1.0, 1.0, 1.0, 0.28)               # вертикаль подсказки
GLASS_DARK = "#0B1120"                          # обводка точек — «вырез» в стекле
TIP_BOX = {"boxstyle": "round,pad=0.6", "fc": (0.06, 0.09, 0.16, 0.92), "ec": (1.0, 1.0, 1.0, 0.18),
           "linewidth": 0.8}
LABEL_BOX = {"boxstyle": "round,pad=0.28", "fc": (0.04, 0.06, 0.12, 0.72), "ec": "none"}

RU_MONTHS = ("янв", "фев", "мар", "апр", "май", "июн", "июл", "авг", "сен", "окт", "ноя", "дек")


def fmt_money_short(value: float, _pos: int | None = None) -> str:
    """Подписи оси Y: $850, $8.2k, $12k, $1.3M."""
    absolute, sign = abs(value), "−" if value < 0 else ""
    if absolute >= 1_000_000:
        return f"{sign}${absolute / 1_000_000:.1f}M"
    if absolute >= 10_000:
        return f"{sign}${absolute / 1000:.0f}k"
    if absolute >= 1000:
        return f"{sign}${absolute / 1000:.1f}k"
    return f"{sign}${absolute:.0f}"


def fmt_price_axis(value: float, _pos: int | None = None) -> str:
    """Подписи оси Y для курса: $47k, $1.5k, $57, $2.35, $0.765."""
    absolute = abs(value)
    if absolute >= 10_000:
        return f"${value / 1000:,.0f}k"
    if absolute >= 1000:
        return f"${value / 1000:.1f}k"
    if absolute >= 10:
        return f"${value:,.0f}"
    if absolute >= 1:
        return f"${value:.2f}"
    return f"${value:.3f}" if absolute >= 0.1 else f"${value:.4f}"


def _as_date(moment: datetime | date) -> date:
    return moment.date() if isinstance(moment, datetime) else moment


def format_date_axis(ax, start: datetime | date, end: datetime | date, *, max_months: int = 8) -> None:
    """
    Подписи дат без наложения, месяцы по-русски:
    ≤ 45 дней — «05.12»; ≤ 120 дней — «1 окт», «15 окт»; дальше — «окт», у января с годом.
    """
    span = (_as_date(end) - _as_date(start)).days
    if span <= 45:
        ax.xaxis.set_major_locator(mdates.AutoDateLocator(minticks=4, maxticks=7))
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%d.%m"))
    elif span <= 120:
        ax.xaxis.set_major_locator(mdates.DayLocator(bymonthday=[1, 15]))
        ax.xaxis.set_major_formatter(FuncFormatter(
            lambda x, _p: f"{mdates.num2date(x).day} {RU_MONTHS[mdates.num2date(x).month - 1]}"
        ))
    else:
        months = span / 30.4
        ax.xaxis.set_major_locator(mdates.MonthLocator(interval=max(1, math.ceil(months / max_months))))
        ax.xaxis.set_major_formatter(FuncFormatter(_month_label))


def _month_label(x: float, _pos: int | None = None) -> str:
    moment = mdates.num2date(x)
    label = RU_MONTHS[moment.month - 1]
    return f"{label} {moment:%y}" if moment.month == 1 else label  # год — только у января


def style_axes(ax) -> None:
    """Прозрачные оси: только нижняя граница и горизонтальная сетка — белые 8%, без засечек."""
    ax.set_facecolor("none")
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(FAINT)
    ax.grid(axis="y", color=FAINT, linewidth=0.8)
    ax.set_axisbelow(True)
    ax.tick_params(length=0, pad=6, labelsize=8.5)


def glow_line(ax, xs, ys, color: str, *, linewidth: float = 2.0, label: str | None = None):
    """
    Линия со свечением: основная кривая + под ней та же кривая шире и полупрозрачнее
    (linewidth 6, alpha 0.14) и совсем мягкий внешний ореол. Основная линия добавляется
    первой — ax.get_lines()[0] остаётся самой кривой.
    """
    (line,) = ax.plot(xs, ys, color=color, linewidth=linewidth, label=label,
                      solid_capstyle="round", solid_joinstyle="round", zorder=3)
    ax.plot(xs, ys, color=color, linewidth=6, alpha=0.14, solid_capstyle="round", zorder=2.6)
    ax.plot(xs, ys, color=color, linewidth=12, alpha=0.05, solid_capstyle="round", zorder=2.5)
    return line


def gradient_fill(ax, xs, ys, color: str, base: float, *, alpha_top: float = 0.30) -> None:
    """
    Плавная заливка под кривой: вертикальный градиент цвета линии (alpha_top → 0),
    обрезанный по форме области под графиком.
    """
    area = ax.fill_between(xs, ys, base, color=color, alpha=0.0, linewidth=0)
    xnum = mdates.date2num(xs) if not isinstance(xs[0], (int, float)) else xs
    top = max(ys)
    rgb = to_rgb(color)
    ramp = np.zeros((256, 1, 4))
    ramp[:, 0, :3] = rgb
    ramp[:, 0, 3] = np.linspace(0.0, alpha_top, 256) ** 1.35 / alpha_top ** 0.35  # мягче у основания
    image = ax.imshow(ramp, extent=(float(xnum[0]), float(xnum[-1]), base, top), origin="lower",
                      aspect="auto", interpolation="bicubic", zorder=1.5)
    image.set_clip_path(area.get_paths()[0], transform=ax.transData)


def end_dot(ax, x, y, color: str) -> None:
    """Последняя точка: светящийся ореол + яркая точка."""
    # clip_on=False — точка на правом краю оси не обрезается пополам
    ax.scatter([x], [y], s=150, color=color, alpha=0.16, linewidth=0, zorder=4, clip_on=False)
    ax.scatter([x], [y], s=30, color=color, edgecolor=GLASS_DARK, linewidth=1.5, zorder=5, clip_on=False)


class HoverTooltip:
    """
    Подсказка при наведении: вертикальная линия, точка на кривой и плашка с текстом.
    Ищет ближайшую по X точку; у правого края плашка уходит влево, чтобы не обрезаться.
    """

    def __init__(self, ax, xs: list[float], ys: list[float], text_for: Callable[[int], str], color: str) -> None:
        self.ax, self.xs, self.ys, self.text_for = ax, xs, ys, text_for
        self.vline = ax.axvline(xs[0], color=CROSSHAIR, linewidth=1, linestyle=(0, (2, 2)),
                                visible=False, zorder=3)
        (self.dot,) = ax.plot([], [], "o", color=color, markersize=7, markeredgecolor=GLASS_DARK,
                              markeredgewidth=1.5, zorder=6, visible=False)
        self.tip = ax.annotate(
            "", xy=(0, 0), xytext=(12, 12), textcoords="offset points", fontsize=8.5, color=styles.TEXT,
            bbox=TIP_BOX, zorder=7, visible=False,
        )

    def move(self, event) -> bool:
        """True — нужно перерисовать холст."""
        if event.inaxes is not self.ax or event.xdata is None:
            return self.hide()
        i = bisect.bisect_left(self.xs, event.xdata)
        if i > 0 and (i == len(self.xs) or event.xdata - self.xs[i - 1] < self.xs[i] - event.xdata):
            i -= 1
        x, y = self.xs[i], self.ys[i]
        right_side = i > len(self.xs) * 0.6
        self.vline.set_xdata([x, x])
        self.dot.set_data([x], [y])
        self.tip.xy = (x, y)
        self.tip.set_position((-12, 12) if right_side else (12, 12))
        self.tip.set_horizontalalignment("right" if right_side else "left")
        self.tip.set_text(self.text_for(i))
        for artist in (self.vline, self.dot, self.tip):
            artist.set_visible(True)
        return True

    def hide(self) -> bool:
        if not self.tip.get_visible():
            return False
        for artist in (self.vline, self.dot, self.tip):
            artist.set_visible(False)
        return True


class ChartCanvas(FigureCanvasQTAgg):
    def __init__(self, parent: QWidget | None = None) -> None:
        figure = Figure(figsize=(3, 2), dpi=100, facecolor="none", layout="constrained")
        super().__init__(figure)
        self.setParent(parent)
        self._make_transparent()
        self.setMinimumSize(180, 160)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._hover: HoverTooltip | None = None
        self.mpl_connect("motion_notify_event", self._on_motion)
        self.mpl_connect("axes_leave_event", lambda _e: self._hide_tip())
        self.mpl_connect("figure_leave_event", lambda _e: self._hide_tip())

    def _make_transparent(self) -> None:
        """
        Прозрачный Qt-холст. matplotlib по умолчанию делает его непрозрачным:
        WA_OpaquePaintEvent + белая палитра (её цветом paintEvent стирает фон).
        Снимаем оба — сквозь холст видно стекло карточки.
        """
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, False)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAutoFillBackground(False)
        palette = self.palette()
        for role in (QPalette.ColorRole.Window, QPalette.ColorRole.Base):
            palette.setColor(role, Qt.GlobalColor.transparent)
        self.setPalette(palette)
        self.setStyleSheet("background: transparent;")

    def reset(self) -> None:
        """Очистить фигуру перед новым рисунком."""
        self.figure.clear()
        self._hover = None

    def show_message(self, text: str) -> None:
        self.reset()
        ax = self.figure.add_subplot()
        ax.set_facecolor("none")
        ax.axis("off")
        ax.text(0.5, 0.5, text, ha="center", va="center", color=styles.TEXT_MUTED, fontsize=10)
        self.draw_idle()

    def _on_motion(self, event) -> None:
        if self._hover is not None and self._hover.move(event):
            self.draw_idle()

    def _hide_tip(self) -> None:
        if self._hover is not None and self._hover.hide():
            self.draw_idle()

    def wheelEvent(self, event) -> None:  # noqa: N802
        # Колесо мыши над графиком прокручивает страницу, а не «застревает» в холсте.
        event.ignore()


class ValueChart(ChartCanvas):
    """Стоимость портфеля по дням (линия + мягкая заливка) и себестоимость (пунктир)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._ax = None
        self._points: list[A.ValuePoint] = []

    def plot(self, points: list[A.ValuePoint]) -> None:
        self.reset()
        self._ax = None
        if len(points) < 2:
            self.show_message("Недостаточно данных: нужна хотя бы одна сделка до сегодняшнего дня")
            return

        ax = self.figure.add_subplot()
        style_axes(ax)
        days: list[date] = [p.day for p in points]
        values = [p.value for p in points]
        basis = [p.cost_basis for p in points]

        top = max(max(values), max(basis))
        y_top = top * 1.15 if top > 0 else 1
        line_color = "#4F93FF"  # чуть светлее акцента — ярче светится на тёмном стекле
        glow_line(ax, days, values, line_color, linewidth=2.2, label="Стоимость")
        gradient_fill(ax, days, values, line_color, 0, alpha_top=0.32)
        ax.plot(days, basis, color=styles.TEXT_MUTED, linewidth=1.1, linestyle=(0, (4, 3)), label="Вложено",
                zorder=2.8)
        end_dot(ax, days[-1], values[-1], line_color)

        ax.set_ylim(0, y_top)
        ax.set_xlim(days[0], days[-1])
        ax.yaxis.set_major_locator(MaxNLocator(nbins=4))
        ax.yaxis.set_major_formatter(FuncFormatter(fmt_money_short))
        format_date_axis(ax, days[0], days[-1], max_months=8)

        legend = ax.legend(loc="upper left", frameon=False, fontsize=8.5, handlelength=1.8, ncols=2)
        for text in legend.get_texts():
            text.set_color(styles.TEXT_MUTED)

        self._ax = ax
        self._points = points
        self._hover = HoverTooltip(
            ax, [float(x) for x in mdates.date2num(days)], values,
            lambda i: (f"{points[i].day:%d.%m.%Y}\nСтоимость {fmt_money(points[i].value)}"
                       f"\nВложено {fmt_money(points[i].cost_basis)}"),
            line_color,
        )
        self.draw_idle()


class PriceChart(ChartCanvas):
    """
    Курс монеты за период: линия с заливкой — зелёная, если курс за период вырос,
    красная — если упал; пунктир средней цены и линии ценовых алертов.
    """

    MAX_ALERT_LINES = 6

    def plot(
        self,
        points: list[tuple[datetime, float]],
        *,
        average: float | None = None,
        alerts: list[dict] | tuple = (),
    ) -> None:
        self.reset()
        if len(points) < 2:
            self.show_message("Недостаточно данных для графика")
            return
        ax = self.figure.add_subplot()
        style_axes(ax)
        xs = [p[0] for p in points]
        ys = [p[1] for p in points]
        color = styles.PROFIT if ys[-1] >= ys[0] else styles.LOSS

        # Пороги алертов, которые не «сплющат» график, расширяют ось Y; дальние — подписью у края.
        low, high = min(ys), max(ys)
        near, far = [], []
        for alert in list(alerts)[: self.MAX_ALERT_LINES]:
            (near if low * 0.75 <= alert["threshold"] <= high * 1.25 else far).append(alert)
        lo = min([low] + [a["threshold"] for a in near])
        hi = max([high] + [a["threshold"] for a in near])
        pad = (hi - lo) * 0.12 or hi * 0.05
        y_min, y_max = lo - pad, hi + pad
        ax.set_ylim(y_min, y_max)
        ax.set_xlim(xs[0], xs[-1])

        glow_line(ax, xs, ys, color, linewidth=1.9)
        gradient_fill(ax, xs, ys, color, y_min, alpha_top=0.26)
        end_dot(ax, xs[-1], ys[-1], color)
        ax.set_ylim(y_min, y_max)   # imshow заливки не должен менять границы
        ax.set_xlim(xs[0], xs[-1])

        across = ax.get_yaxis_transform()  # x — в долях оси, y — в данных
        label_box = LABEL_BOX
        if average is not None:
            ax.axhline(average, color=styles.TEXT_MUTED, linewidth=1, linestyle=(0, (1, 2.5)), zorder=2)
            ax.text(0.995, average, f"Средняя {fmt_price(average)}", transform=across, ha="right",
                    va="bottom", fontsize=8, color=styles.TEXT_MUTED, bbox=label_box, zorder=4)
        span = y_max - y_min
        previous = None  # подписи близких порогов разводим: следующая — под своей линией
        for alert in sorted(near, key=lambda a: a["threshold"], reverse=True):  # сверху вниз
            close = previous is not None and (previous[0] - alert["threshold"]) / span < 0.07 and previous[1] == "bottom"
            va = "top" if close else "bottom"
            previous = (alert["threshold"], va)
            active = bool(alert.get("is_active", 1))
            line_color = styles.WARNING if active else styles.TEXT_DIM
            sign = "≥" if alert["direction"] == "above" else "≤"
            ax.axhline(alert["threshold"], color=line_color, linewidth=1.2, linestyle=(0, (5, 3)), zorder=2)
            ax.text(0.005, alert["threshold"],
                    f"Alert {sign} {fmt_price(alert['threshold'])}" + ("" if active else " · сработал"),
                    transform=across, ha="left", va=va, fontsize=8, fontweight="bold",
                    color=line_color, bbox=label_box, zorder=4)
        for k, alert in enumerate(far):  # порог далеко за пределами графика — стрелка у края
            sign, arrow = ("≥", "↑") if alert["direction"] == "above" else ("≤", "↓")
            above_chart = alert["threshold"] > high
            ax.text(0.995, (0.96 - k * 0.075) if above_chart else (0.04 + k * 0.075),
                    f"{arrow} Alert {sign} {fmt_price(alert['threshold'])} — за пределами графика",
                    transform=ax.transAxes, ha="right", va="top" if above_chart else "bottom", fontsize=8,
                    color=styles.WARNING if alert.get("is_active", 1) else styles.TEXT_DIM,
                    bbox=label_box, zorder=4)

        ax.yaxis.set_major_locator(MaxNLocator(nbins=5))
        ax.yaxis.set_major_formatter(FuncFormatter(fmt_price_axis))
        format_date_axis(ax, xs[0], xs[-1], max_months=13)

        self._hover = HoverTooltip(
            ax, [float(x) for x in mdates.date2num(xs)], ys,
            lambda i: f"{xs[i]:%d.%m.%Y}\n{fmt_price(ys[i])}",
            color,
        )
        self.draw_idle()


class AllocationChart(ChartCanvas):
    """Donut: доли активов по текущей стоимости, в центре — итог."""

    def plot(self, items: list[A.AllocationItem]) -> None:
        self.reset()
        if not items:
            self.show_message("Нет открытых позиций")
            return
        ax = self.figure.add_subplot()
        ax.set_facecolor("none")
        ax.axis("off")
        total = sum(item.value for item in items)
        # Сегменты рисуем сами (Wedge) с настоящими прозрачными зазорами между ними:
        # у прозрачного графика нельзя «разрезать» донут обводкой цвета фона.
        ax.add_patch(Wedge((0, 0), 1.0, 0, 360, width=0.30, facecolor=(1, 1, 1, 0.04), linewidth=0))
        angle = 90.0  # от 12 часов по часовой стрелке
        for item in items:
            span = 360.0 * item.value / total if total > 0 else 0.0
            gap = min(1.1, span / 4)
            color = coin_color(item.coin)
            ax.add_patch(Wedge((0, 0), 1.0, angle - span + gap, angle - gap, width=0.30,
                               facecolor=color, linewidth=0, zorder=2))
            # блик по внешней кромке сегмента — «стеклянный» объём
            ax.add_patch(Wedge((0, 0), 1.0, angle - span + gap, angle - gap, width=0.05,
                               facecolor=(1, 1, 1, 0.18), linewidth=0, zorder=3))
            angle -= span
        ax.set_xlim(-1.08, 1.08)
        ax.set_ylim(-1.08, 1.08)
        ax.text(0, 0.08, f"${total:,.0f}", ha="center", va="center", fontsize=13, fontweight="bold",
                color=styles.TEXT)
        ax.text(0, -0.17, "всего", ha="center", va="center", fontsize=8.5, color=styles.TEXT_MUTED)
        ax.set_aspect("equal")
        self.draw_idle()


class AllocationLegend(QWidget):
    """Легенда донута: ● BTC ........ 34.4%  $2,820"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("allocLegend")
        self.setFixedWidth(170)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(7)
        self._layout.addStretch(1)

    def set_items(self, items: list[A.AllocationItem]) -> None:
        while self._layout.count() > 1:  # последняя — растяжка
            child = self._layout.takeAt(0)
            widget = child.widget()
            if widget is not None:
                widget.hide()  # deleteLater() сработает позже — прячем сразу, чтобы не было «двойного» текста
                widget.deleteLater()
        for position, item in enumerate(items):
            self._layout.insertWidget(position, self._row(item))

    @staticmethod
    def _row(item: A.AllocationItem) -> QWidget:
        row = QWidget()
        line = QHBoxLayout(row)
        line.setContentsMargins(0, 0, 0, 0)
        line.setSpacing(8)

        dot = QLabel()
        dot.setFixedSize(10, 10)
        dot.setStyleSheet(f"background-color: {coin_color(item.coin)}; border-radius: 5px;")
        name = make_label(item.coin)
        bold = name.font()
        bold.setBold(True)
        name.setFont(bold)
        share = make_label(f"{item.share_pct:.1f}%")
        share.setFont(styles.numeric_font(share.font(), bold=True))
        value = make_label(f"${item.value:,.0f}", "hint")
        value.setFixedWidth(64)
        value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row.setToolTip(f"{item.coin}: {fmt_money(item.value)} ({item.share_pct:.1f}%)")

        line.addWidget(dot)
        line.addWidget(name)
        line.addStretch(1)
        line.addWidget(share)
        line.addWidget(value)
        return row
