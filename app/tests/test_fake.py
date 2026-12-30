from datetime import UTC, datetime
from decimal import Decimal as D

import pytest

from gridapp.fake import FakeBroker, Refused, Unclear
from gridapp.grid import Order

NOW = datetime(2026, 12, 21, 16, tzinfo=UTC)
BUY = Order("a", "KO", "BUY", 3, D(10))


@pytest.fixture
def broker():
    return FakeBroker(lambda: NOW)


def test_limit_and_market_cash_positions_and_detail(broker):
    broker.set_price("KO", D(11))
    start = broker.cash()
    assert "30" in broker.preview(BUY)
    broker.place(BUY)
    assert broker.open_orders()["a"].status == "SUBMITTED"
    broker.set_price("KO", D(10))
    assert broker.positions()["KO"].qty == 3
    assert broker.cash() == start - 30
    assert broker.detail("a").filled == 3
    broker.place(Order("b", "KO", "SELL", 2, None))
    broker.set_price("KO", D(11))
    assert broker.positions()["KO"].qty == 1
    assert broker.cash() == start - 8
    assert not broker.open_orders()


def test_order_life_6_delayed_cancel(broker):
    broker.delay_cancel = True
    broker.place(BUY)
    broker.cancel("a")
    broker.fill("a", 1)
    assert broker.detail("a").status == "PARTIAL_FILLED"
    broker.delay_cancel = False
    broker.cancel("a")
    assert broker.detail("a").filled == 1
    assert not broker.open_orders()


@pytest.mark.parametrize(
    "mode,error,arrived",
    [("lost", Unclear, False), ("unclear", Unclear, True), ("refused", Refused, False)],
)
def test_next_send_can_fail(broker, mode, error, arrived):
    broker.fail = mode
    with pytest.raises(error):
        broker.place(BUY)
    assert bool(broker.detail("a")) == arrived
    assert broker.fail is None


def test_demo_clock_quotes_and_bars(broker):
    assert broker.calendar(NOW.date()) == "FULL_DAY"
    prices = set()
    for _ in range(20):
        broker.advance(["AAPL", "KO"])
        q = broker.quotes(["AAPL"])["AAPL"]
        assert q.time == NOW and q.bid < q.last < q.ask
        prices.add(q.last)
    assert min(prices) < 98 and max(prices) > 102
    for interval in ("M5", "M60", "D"):
        bars = broker.bars("AAPL", interval)
        assert len(bars) == 200 and bars[-1].time > bars[0].time
        assert isinstance(bars[-1].close, D) and bars[-1].volume > 0


def test_s6_demo_rejects_short_sale_and_excess_fill(broker):
    broker.place(Order("b", "KO", "SELL", 1, D(12)))
    with pytest.raises(ValueError, match="shares"):
        broker.fill("b", 1)
    with pytest.raises(ValueError, match="fill"):
        broker.fill("b", 2)


def test_independent_lag_and_true_fills(broker):
    broker.place(BUY)
    broker.delay("positions", "cash", "list", "detail")
    broker.set_price("KO", D(9))
    assert broker.stock["KO"].qty == 3 and broker.balance == 99973
    assert not broker.positions() and broker.cash() == 100000
    assert "a" in broker.open_orders() and broker.detail("a").filled == 0
    broker.release("positions", "detail")
    assert broker.positions()["KO"].qty == 3 and broker.detail("a").filled == 3
    assert broker.cash() == 100000 and "a" in broker.open_orders()
    broker.release("cash", "list")
    assert not broker.open_orders() and broker.cash() == 99973


@pytest.mark.parametrize("kind,hour", [("FULL_DAY", 21), ("HALF_DAY", 18)])
def test_day_expires_at_close_before_price_move(broker, kind, hour):
    broker.days = {NOW.date(): kind}
    broker.place(BUY)
    broker.fill("a", 1)
    broker.clock = lambda: NOW.replace(hour=hour)
    broker.set_price("KO", D(9))
    assert broker.detail("a").status == "CANCELED" and broker.detail("a").filled == 1
