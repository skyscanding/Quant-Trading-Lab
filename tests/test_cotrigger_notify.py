"""W2-D3 + F2: co-trigger windowing/dedupe + notification throttling."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from news_agent.contracts.schemas import NewsItem
from news_agent.monitor.cotrigger import Alert, CoTrigger
from news_agent.monitor.feed import Move
from news_agent.monitor.notify import Notifier


def make_move(symbol="NVDA", pct=3.0, asset="equity") -> Move:
    return Move(symbol=symbol, asset=asset, from_price=100.0,
                to_price=100.0 * (1 + pct / 100), pct_change=pct)


def make_news(symbol="NVDA", age_hours=0.5, title="Chip news") -> NewsItem:
    return NewsItem(title=title, url=f"https://x/{symbol}/{age_hours}",
                    vendor="Reuters", section="Markets", published=None,
                    age_hours=age_hours, score=8.0, tickers=(symbol,))


class Clock:
    def __init__(self):
        self.now = datetime(2026, 9, 4, 12, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.now

    def advance(self, minutes: float):
        self.now += timedelta(minutes=minutes)


# --- co-trigger --------------------------------------------------------------

def test_move_plus_fresh_news_alerts():
    ct = CoTrigger(now_fn=Clock())
    alerts = ct.check([make_move()], [make_news()])
    assert len(alerts) == 1
    a = alerts[0]
    assert isinstance(a, Alert)
    assert a.symbol == "NVDA" and a.kind == "cotrigger"
    assert "3.0%" in a.title or "+3.0" in a.title


def test_move_without_related_news_is_silent():
    ct = CoTrigger(now_fn=Clock())
    assert ct.check([make_move("NVDA")], [make_news("AMD")]) == []


def test_stale_news_outside_window_ignored():
    ct = CoTrigger(window_minutes=90, now_fn=Clock())
    assert ct.check([make_move()], [make_news(age_hours=3.0)]) == []


def test_repeat_alert_throttled_then_refires():
    clock = Clock()
    ct = CoTrigger(throttle_minutes=60, now_fn=clock)
    assert len(ct.check([make_move()], [make_news()])) == 1
    assert ct.check([make_move()], [make_news()]) == []     # deduped
    clock.advance(61)
    assert len(ct.check([make_move()], [make_news()])) == 1  # window passed


def test_direction_flip_is_a_new_alert():
    clock = Clock()
    ct = CoTrigger(throttle_minutes=60, now_fn=clock)
    ct.check([make_move(pct=3.0)], [make_news()])
    alerts = ct.check([make_move(pct=-3.0)], [make_news()])
    assert len(alerts) == 1                                  # down != up


def test_symbols_throttle_independently():
    ct = CoTrigger(now_fn=Clock())
    ct.check([make_move("NVDA")], [make_news("NVDA")])
    alerts = ct.check([make_move("AMD")], [make_news("AMD")])
    assert [a.symbol for a in alerts] == ["AMD"]


# --- notifier ----------------------------------------------------------------

def make_alert(key="k1", **kw) -> Alert:
    base = dict(key=key, kind="cotrigger", symbol="NVDA", title="t",
                detail="d", at="2026-09-04T12:00:00+00:00")
    base.update(kw)
    return Alert(**base)


def test_notifier_sends_via_sink():
    sent = []
    n = Notifier(sink=lambda a: sent.append(a), now_fn=Clock())
    assert n.send(make_alert()) is True
    assert len(sent) == 1


def test_notifier_throttles_repeats_by_key():
    clock = Clock()
    sent = []
    n = Notifier(sink=lambda a: sent.append(a), throttle_minutes=30,
                 now_fn=clock)
    assert n.send(make_alert("a")) is True
    assert n.send(make_alert("a")) is False                  # throttled
    assert n.send(make_alert("b")) is True                   # other key ok
    clock.advance(31)
    assert n.send(make_alert("a")) is True


def test_notifier_fails_open_when_sink_raises():
    def bad_sink(alert):
        raise OSError("no toast backend")

    n = Notifier(sink=bad_sink, now_fn=Clock())
    assert n.send(make_alert()) is False                     # logged, no raise


def test_notifier_counts_consecutive_sink_failures():
    calls = {"fail": True}

    def sink(alert):
        if calls["fail"]:
            raise OSError("down")

    n = Notifier(sink=sink, throttle_minutes=0, now_fn=Clock())
    n.send(make_alert("a"))
    n.send(make_alert("b"))
    assert n.consecutive_sink_failures == 2
    calls["fail"] = False
    n.send(make_alert("c"))
    assert n.consecutive_sink_failures == 0                  # reset on success


def test_notifier_per_call_throttle_override():
    clock = Clock()
    sent = []
    n = Notifier(sink=sent.append, throttle_minutes=0, now_fn=clock)
    assert n.send(make_alert("m"), throttle_minutes=60 * 24) is True
    clock.advance(120)                                       # 2h < 24h window
    assert n.send(make_alert("m"), throttle_minutes=60 * 24) is False
    assert len(sent) == 1


def test_notifier_state_export_restore():
    clock = Clock()
    n1 = Notifier(sink=lambda a: None, throttle_minutes=60, now_fn=clock)
    n1.send(make_alert("k"))
    n2 = Notifier(sink=lambda a: None, throttle_minutes=60, now_fn=clock)
    n2.restore_state(n1.export_state())
    assert n2.send(make_alert("k")) is False                 # still throttled
    n3 = Notifier(sink=lambda a: None, throttle_minutes=60, now_fn=clock)
    n3.restore_state({"k": "not-a-date"})                    # tolerated
    assert n3.send(make_alert("k")) is True
