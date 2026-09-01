"""Dense candlestick + volume chart widget (custom QPainter, no charting lib).

``PySide6.QtCharts`` is importable in this venv, but a hand-rolled
``QWidget.paintEvent`` gives tighter control over the terminal density this
UI targets (thin candles, right-axis price ticks, a shared price/volume
x-scale) without pulling in QtCharts' own default styling to fight against.
Pure rendering: the widget owns no data source and no callbacks, it just
paints whatever :meth:`set_data` last gave it.
"""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

from .theme import COLORS, MONO_FAMILY

_MA_PERIOD = 20
_MAX_CANDLES = 140


class PriceVolumeChart(QWidget):
    """Candles on top, a volume strip underneath, one shared x-axis."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._symbol = ""
        self._df = None
        self.setMinimumHeight(260)
        self.setAutoFillBackground(False)

    def set_data(self, symbol: str, df) -> None:
        self._symbol = symbol
        self._df = df
        self.update()

    # --- painting --------------------------------------------------------
    def paintEvent(self, event) -> None:  # noqa: N802 (Qt override)
        painter = QPainter(self)
        rect = QRectF(self.rect())
        painter.fillRect(rect, QColor(COLORS["window_bg"]))

        if self._df is None or self._df.empty:
            painter.setPen(QColor(COLORS["text_secondary"]))
            msg = (f"No chart data for {self._symbol}" if self._symbol
                   else "Select a watchlist symbol to load its chart")
            painter.drawText(rect, Qt.AlignCenter, msg)
            painter.end()
            return

        df = self._df.tail(_MAX_CANDLES)
        n = len(df)
        opens = df["open"].astype(float).tolist()
        highs = df["high"].astype(float).tolist()
        lows = df["low"].astype(float).tolist()
        closes = df["close"].astype(float).tolist()
        volumes = (df["volume"].astype(float).tolist()
                   if "volume" in df.columns else [0.0] * n)

        axis_w = 54.0
        top_m, bottom_m, left_m = 6.0, 4.0, 4.0
        vol_h = max(36.0, rect.height() * 0.18)
        gap = 4.0
        price_rect = QRectF(left_m, top_m,
                            rect.width() - left_m - axis_w,
                            rect.height() - top_m - bottom_m - vol_h - gap)
        vol_rect = QRectF(left_m, price_rect.bottom() + gap,
                          price_rect.width(), vol_h)

        pmax = max(highs) if highs else 1.0
        pmin = min(lows) if lows else 0.0
        if pmax <= pmin:
            pmax, pmin = pmax + 1.0, pmin - 1.0
        pad = (pmax - pmin) * 0.06
        pmax, pmin = pmax + pad, pmin - pad

        def y_for(price: float) -> float:
            return price_rect.bottom() - (price - pmin) / (pmax - pmin) * price_rect.height()

        candle_w = price_rect.width() / max(n, 1)
        body_w = max(1.5, candle_w * 0.62)

        self._paint_price_gridlines(painter, price_rect, axis_w, pmax, pmin)
        self._paint_candles(painter, price_rect, candle_w, body_w,
                            opens, highs, lows, closes, y_for)
        self._paint_moving_average(painter, price_rect, candle_w, closes, y_for)
        self._paint_volume(painter, vol_rect, candle_w, body_w,
                           opens, closes, volumes)

        painter.setPen(QColor(COLORS["border"]))
        painter.drawLine(QPointF(price_rect.left(), price_rect.bottom() + gap / 2),
                         QPointF(price_rect.right(), price_rect.bottom() + gap / 2))
        painter.end()

    def _paint_price_gridlines(self, painter: QPainter, price_rect: QRectF,
                               axis_w: float, pmax: float, pmin: float) -> None:
        painter.setFont(QFont(MONO_FAMILY, 8))
        levels = 4
        for i in range(levels + 1):
            y = price_rect.top() + price_rect.height() * i / levels
            painter.setPen(QPen(QColor(COLORS["border"]), 1))
            painter.drawLine(QPointF(price_rect.left(), y), QPointF(price_rect.right(), y))
            price = pmax - (pmax - pmin) * i / levels
            painter.setPen(QColor(COLORS["text_secondary"]))
            painter.drawText(QRectF(price_rect.right() + 4, y - 7, axis_w - 6, 14),
                             Qt.AlignLeft | Qt.AlignVCenter, f"{price:,.2f}")

    def _paint_candles(self, painter: QPainter, price_rect: QRectF,
                       candle_w: float, body_w: float, opens, highs, lows,
                       closes, y_for) -> None:
        pos = QColor(COLORS["positive"])
        neg = QColor(COLORS["negative"])
        for i in range(len(opens)):
            cx = price_rect.left() + candle_w * i + candle_w / 2
            o, h, l, c = opens[i], highs[i], lows[i], closes[i]
            color = pos if c >= o else neg
            painter.setPen(QPen(color, 1))
            painter.drawLine(QPointF(cx, y_for(h)), QPointF(cx, y_for(l)))
            top, bot = y_for(max(o, c)), y_for(min(o, c))
            painter.setBrush(color)
            painter.setPen(Qt.NoPen)
            painter.drawRect(QRectF(cx - body_w / 2, top, body_w, max(1.0, bot - top)))

    def _paint_moving_average(self, painter: QPainter, price_rect: QRectF,
                              candle_w: float, closes, y_for) -> None:
        n = len(closes)
        if n < 2:
            return
        window = min(_MA_PERIOD, n)
        ma = []
        running = 0.0
        for i, val in enumerate(closes):
            running += val
            if i >= window:
                running -= closes[i - window]
            count = min(i + 1, window)
            ma.append(running / count)
        path = QPainterPath()
        for i, val in enumerate(ma):
            x = price_rect.left() + candle_w * i + candle_w / 2
            y = y_for(val)
            if i == 0:
                path.moveTo(x, y)
            else:
                path.lineTo(x, y)
        painter.setPen(QPen(QColor(COLORS["accent"]), 1.4))
        painter.setBrush(Qt.NoBrush)
        painter.drawPath(path)

    def _paint_volume(self, painter: QPainter, vol_rect: QRectF,
                      candle_w: float, body_w: float, opens, closes,
                      volumes) -> None:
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
            painter.drawRect(QRectF(cx - body_w / 2, vol_rect.bottom() - h,
                                    body_w, h))
