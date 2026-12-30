from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

from ..indicators import macd, moving_average, rsi
from .theme import COLORS, MONO_FAMILY

_MAX_CANDLES = 140


class PriceVolumeChart(QWidget):
    """Candles, volume and indicators share one time axis."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.symbol = ""
        self.bars = []
        self.lines = []
        self.setMinimumHeight(205)
        self.setAutoFillBackground(False)

    def set_data(self, symbol, bars, lines):
        self.symbol, self.bars, self.lines = symbol, bars, lines
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt override)
        painter = QPainter(self)
        rect = QRectF(self.rect())
        painter.fillRect(rect, QColor(COLORS["window_bg"]))

        if not self.bars:
            painter.setPen(QColor(COLORS["text_secondary"]))
            msg = (
                f"No chart data for {self.symbol}"
                if self.symbol
                else "Select a watchlist symbol to load its chart"
            )
            painter.drawText(rect, Qt.AlignCenter, msg)
            painter.end()
            return

        bars = self.bars[-_MAX_CANDLES:]
        n = len(bars)
        opens = [float(b.open) for b in bars]
        highs = [float(b.high) for b in bars]
        lows = [float(b.low) for b in bars]
        history = [float(b.close) for b in self.bars]
        closes = history[-n:]
        average = moving_average(history)[-n:]
        volumes = [float(b.volume) for b in bars]
        lines = [(float(p), label) for p, label in self.lines]
        axis_w = 73.0
        top_m, bottom_m, left_m = 14.0, 24.0, 8.0
        pane_h = max(62, rect.height() * 0.18) if rect.height() >= 330 else 0
        vol_h = rect.height() * (0.11 if pane_h else 0.18)
        gap = 4.0
        price_rect = QRectF(
            left_m,
            top_m,
            rect.width() - left_m - axis_w,
            rect.height() - top_m - bottom_m - vol_h - gap - 2 * pane_h,
        )
        vol_rect = QRectF(left_m, price_rect.bottom() + gap, price_rect.width(), vol_h)

        pmax = max(highs + average + [p for p, _ in lines])
        pmin = min(lows + average + [p for p, _ in lines])
        if pmax <= pmin:
            pmax, pmin = pmax + 1.0, pmin - 1.0
        pad = (pmax - pmin) * 0.06
        pmax, pmin = pmax + pad, pmin - pad

        def y_for(price: float) -> float:
            return price_rect.bottom() - (price - pmin) / (pmax - pmin) * price_rect.height()

        if lines:
            price_rect.setLeft(56)
            vol_rect.setLeft(56)
        candle_w = price_rect.width() / max(n, 1)
        body_w = max(1.5, candle_w * 0.62)

        self._paint_price_gridlines(painter, price_rect, axis_w, pmax, pmin)
        label_bottom = -1
        painter.setFont(QFont(MONO_FAMILY, 9))
        for price, label in sorted(lines, reverse=True):
            y = y_for(price)
            color = QColor(
                COLORS[
                    {"Buy": "positive", "Sell": "negative", "Floor": "negative"}.get(
                        label, "text_secondary"
                    )
                ]
            )
            painter.setPen(
                QPen(color, 2.5 if label == "Floor" else 1, Qt.SolidLine if label else Qt.DashLine)
            )
            painter.drawLine(QPointF(price_rect.left(), y), QPointF(price_rect.right(), y))
            if label and y > label_bottom:
                box = QRectF(7, y - 8, 46, 16)
                painter.fillRect(box, QColor(COLORS["window_bg"]))
                painter.drawText(box, Qt.AlignCenter, label)
                label_bottom = y + 16

        painter.setPen(QColor(COLORS["text_secondary"]))
        count = min(n, 5, max(1, int(price_rect.width() / 84)))
        for i in range(count):
            fraction = i / max(1, count - 1)
            index = int((n - 1) * fraction)
            x = price_rect.left() + fraction * (price_rect.width() - 80)
            painter.drawText(
                QRectF(x, rect.bottom() - bottom_m + 3, 80, 18),
                Qt.AlignCenter,
                bars[index].time.strftime("%m-%d %H:%M"),
            )
        self._paint_candles(
            painter, price_rect, candle_w, body_w, opens, highs, lows, closes, y_for
        )
        self._paint_line(painter, price_rect, candle_w, average, y_for, COLORS["accent"])
        self._paint_volume(painter, vol_rect, candle_w, body_w, opens, closes, volumes)
        if pane_h:
            self._paint_indicators(painter, vol_rect, pane_h, candle_w, body_w, history, n)

        painter.setPen(QColor(COLORS["border"]))
        painter.drawLine(
            QPointF(price_rect.left(), price_rect.bottom() + gap / 2),
            QPointF(price_rect.right(), price_rect.bottom() + gap / 2),
        )
        painter.end()

    def _paint_price_gridlines(
        self, painter: QPainter, price_rect: QRectF, axis_w: float, pmax: float, pmin: float
    ) -> None:
        painter.setFont(QFont(MONO_FAMILY, 8))
        levels = 4
        for i in range(levels + 1):
            y = price_rect.top() + price_rect.height() * i / levels
            painter.setPen(QPen(QColor(COLORS["border"]), 1))
            painter.drawLine(QPointF(price_rect.left(), y), QPointF(price_rect.right(), y))
            price = pmax - (pmax - pmin) * i / levels
            painter.setPen(QColor(COLORS["text_secondary"]))
            painter.drawText(
                QRectF(price_rect.right() + 4, y - 7, axis_w - 6, 14),
                Qt.AlignLeft | Qt.AlignVCenter,
                f"{price:,.2f}",
            )

    def _paint_candles(
        self,
        painter: QPainter,
        price_rect: QRectF,
        candle_w: float,
        body_w: float,
        opens,
        highs,
        lows,
        closes,
        y_for,
    ) -> None:
        pos = QColor(COLORS["positive"])
        neg = QColor(COLORS["negative"])
        for i in range(len(opens)):
            cx = price_rect.left() + candle_w * i + candle_w / 2
            o, h, lo, c = opens[i], highs[i], lows[i], closes[i]
            color = pos if c >= o else neg
            painter.setPen(QPen(color, 1))
            painter.drawLine(QPointF(cx, y_for(h)), QPointF(cx, y_for(lo)))
            top, bot = y_for(max(o, c)), y_for(min(o, c))
            painter.setBrush(color)
            painter.setPen(Qt.NoPen)
            painter.drawRect(QRectF(cx - body_w / 2, top, body_w, max(1.0, bot - top)))

    def _paint_line(self, painter, rect, candle_w, values, y_for, color):
        path = QPainterPath()
        for i, value in enumerate(values):
            if value is None:
                continue
            x = rect.left() + candle_w * (i + 0.5)
            if not path.elementCount():
                path.moveTo(x, y_for(value))
            else:
                path.lineTo(x, y_for(value))
        painter.setPen(QPen(QColor(color), 1.4))
        painter.setBrush(Qt.NoBrush)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.drawPath(path)
        painter.setRenderHint(QPainter.Antialiasing, False)

    def _paint_indicators(self, painter, volume, height, candle_w, body_w, closes, n):
        painter.setFont(QFont(MONO_FAMILY, 9))
        text = QColor(COLORS["text_secondary"])
        border = QColor(COLORS["border"])
        accent = COLORS["accent"]
        signal_color = "#A95400"

        def pane(top, caption):
            box = QRectF(volume.left(), top, volume.width(), height)
            painter.setPen(border)
            painter.drawLine(box.topLeft(), box.topRight())
            painter.setPen(text)
            # The buy/sell and axis gutters are empty at caption height.
            painter.drawText(QRectF(8, top + 1, self.width() - 8, 18), Qt.AlignLeft, caption)
            return box.adjusted(0, 19, 0, -5)

        def tick(rect, y, label, style):
            if style:
                painter.setPen(QPen(border, 1, style))
                painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
            painter.setPen(text)
            painter.drawText(
                QRectF(rect.right() + 4, y - 7, 67, 14), Qt.AlignLeft | Qt.AlignVCenter, label
            )

        line, signal, hist = (series[-n:] for series in macd(closes))
        m = pane(
            volume.bottom() + 4,
            f"MACD (12,26,9) {line[-1]:+.3f}  Signal {signal[-1]:+.3f}  Histogram {hist[-1]:+.3f}",
        )
        limit = max(map(abs, line + signal + hist)) or 1
        zero = m.center().y()

        def y_macd(value):
            return zero - value / limit * m.height() / 2

        tick(m, m.top(), f"{limit:.3f}", None)
        tick(m, zero, "0", Qt.SolidLine)
        tick(m, m.bottom(), f"{-limit:.3f}", None)
        for i, value in enumerate(hist):
            x = m.left() + (i + 0.5) * candle_w
            color = QColor(COLORS["positive" if value >= 0 else "negative"])
            bar = QRectF(x - body_w / 2, zero, body_w, y_macd(value) - zero)
            painter.fillRect(bar.normalized(), color)
        self._paint_line(painter, m, candle_w, line, y_macd, accent)
        self._paint_line(painter, m, candle_w, signal, y_macd, signal_color)

        values = rsi(closes)[-n:]
        latest = "—" if values[-1] is None else f"{values[-1]:.2f}"
        r = pane(volume.bottom() + 4 + height, f"RSI (14)  {latest}")

        def y_rsi(value):
            return r.bottom() - value / 100 * r.height()

        for level in (30, 70):
            tick(r, y_rsi(level), str(level), Qt.DashLine)
        self._paint_line(painter, r, candle_w, values, y_rsi, accent)

    def _paint_volume(
        self,
        painter: QPainter,
        vol_rect: QRectF,
        candle_w: float,
        body_w: float,
        opens,
        closes,
        volumes,
    ) -> None:
        vmax = max(volumes) if volumes else 0.0
        pos = QColor(COLORS["positive"])
        neg = QColor(COLORS["negative"])
        painter.setPen(Qt.NoPen)
        for i, v in enumerate(volumes):
            cx = vol_rect.left() + candle_w * i + candle_w / 2
            h = (v / vmax) * vol_rect.height() if vmax > 0 else 0.0
            color = pos if closes[i] >= opens[i] else neg
            color.setAlpha(170)
            painter.setBrush(color)
            painter.drawRect(QRectF(cx - body_w / 2, vol_rect.bottom() - h, body_w, h))
