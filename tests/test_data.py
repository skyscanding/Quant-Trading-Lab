"""W0.2 market-data adapter tests — no live network (yfinance/httpx mocked).

Covers the three consumer contracts:
- W1-C signal engine: get_daily_bars + compute_atr (golden Wilder ATR case)
- W1-B ticker gate:   get_quote + validate_symbol (in-memory cache, hits AND misses)
- W2 monitor:         get_fx_rate

Every function is fail-open: None/False on any error, never an exception.
"""
from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from news_agent.data import daily, fx, quotes


# ---------------------------------------------------------------------------
# fixtures / helpers
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def isolated_env(monkeypatch):
    """No .env loading, no market-data keys, empty symbol cache."""
    monkeypatch.setattr(quotes, "_load_dotenv", lambda: None)
    for var in ("FINNHUB_API_KEY", "ALPACA_API_KEY", "ALPACA_SECRET_KEY",
                "ALPACA_API_SECRET"):
        monkeypatch.delenv(var, raising=False)
    quotes.clear_symbol_cache()
    yield
    quotes.clear_symbol_cache()


def make_bars(rows: list[list[float]]) -> pd.DataFrame:
    """OHLCV frame in the get_daily_bars output shape."""
    idx = pd.date_range("2026-08-01", periods=len(rows), freq="D")
    return pd.DataFrame(rows, index=idx,
                        columns=["open", "high", "low", "close", "volume"])


class _FakeResp:
    def __init__(self, status_code: int = 200, payload: dict | None = None):
        self.status_code = status_code
        self._payload = payload or {}

    def json(self) -> dict:
        return self._payload


def _fake_httpx(monkeypatch, responses: list[_FakeResp]) -> list[tuple]:
    """Replace quotes.httpx with a stub; returns the recorded (url, kwargs) calls."""
    calls: list[tuple] = []

    def fake_get(url, **kwargs):
        calls.append((url, kwargs))
        if not responses:
            raise AssertionError("unexpected extra HTTP call")
        return responses.pop(0)

    monkeypatch.setattr(quotes, "httpx", SimpleNamespace(get=fake_get))
    return calls


class _FakeTicker:
    """Stands in for yfinance.Ticker: canned frame or a raised exception."""

    def __init__(self, frame: pd.DataFrame | None = None,
                 exc: Exception | None = None):
        self._frame = frame
        self._exc = exc
        self.history_calls: list[dict] = []

    def history(self, **kwargs) -> pd.DataFrame:
        self.history_calls.append(kwargs)
        if self._exc is not None:
            raise self._exc
        return self._frame


def _fake_yf(monkeypatch, module, ticker: _FakeTicker) -> list[str]:
    """Replace `module.yf` with a stub Ticker factory; returns requested symbols."""
    symbols: list[str] = []

    def factory(symbol):
        symbols.append(symbol)
        return ticker

    monkeypatch.setattr(module, "yf", SimpleNamespace(Ticker=factory))
    return symbols


# ---------------------------------------------------------------------------
# compute_atr — the numeric core (Wilder's ATR)
# ---------------------------------------------------------------------------

def golden_bars() -> pd.DataFrame:
    """16 bars whose Wilder ATR(14) is 15/14 by hand.

    Bars 1-15 are quiet: H=100.5 L=99.5 C=100 -> TR = max(1.0, 0.5, 0.5) = 1.0
    (bar 1 itself yields no TR; it only supplies the first prev_close).
    Bar 16 gaps up: H=102 L=100.5 C=101 with prev_close=100
        TR = max(102-100.5, |102-100|, |100.5-100|) = max(1.5, 2.0, 0.5) = 2.0.
    Seed ATR = mean of the first 14 TRs (bars 2-15) = 1.0, then one Wilder step:
        ATR = (1.0 * 13 + 2.0) / 14 = 15/14 = 1.0714285714...
    """
    rows = [[100.0, 100.5, 99.5, 100.0, 1_000.0]] * 15
    rows.append([101.0, 102.0, 100.5, 101.0, 1_000.0])
    return make_bars(rows)


def test_compute_atr_golden_wilder():
    atr = daily.compute_atr(golden_bars(), period=14)
    assert atr == pytest.approx(15 / 14, rel=1e-12)


def test_compute_atr_constant_range_is_exact():
    # Exactly period+1 rows, every TR = 1.0 -> seed SMA = 1.0, no recursion steps.
    rows = [[100.0, 100.5, 99.5, 100.0, 1_000.0]] * 15
    assert daily.compute_atr(make_bars(rows), period=14) == pytest.approx(1.0)


def test_compute_atr_insufficient_rows_returns_none():
    rows = [[100.0, 100.5, 99.5, 100.0, 1_000.0]] * 14   # 13 TRs < period
    assert daily.compute_atr(make_bars(rows), period=14) is None
    assert daily.compute_atr(make_bars(rows).iloc[:0], period=14) is None
    assert daily.compute_atr(None, period=14) is None


def test_compute_atr_invalid_period_returns_none():
    assert daily.compute_atr(golden_bars(), period=0) is None
    assert daily.compute_atr(golden_bars(), period=-3) is None


def test_compute_atr_nan_rows_fail_open():
    bars = golden_bars().copy()
    bars.iloc[5, bars.columns.get_loc("high")] = np.nan
    assert daily.compute_atr(bars, period=14) is None


def test_compute_atr_missing_columns_fail_open():
    bad = golden_bars().rename(columns=str.upper)     # not the adapter contract
    assert daily.compute_atr(bad, period=14) is None


# ---------------------------------------------------------------------------
# get_daily_bars
# ---------------------------------------------------------------------------

def yahoo_frame(n: int = 20) -> pd.DataFrame:
    """A yfinance-shaped history() result: capitalized columns, tz-aware index."""
    idx = pd.date_range("2026-08-01", periods=n, freq="B", tz="America/New_York")
    close = np.linspace(100.0, 110.0, n)
    return pd.DataFrame({
        "Open": close - 0.5, "High": close + 1.0, "Low": close - 1.0,
        "Close": close, "Adj Close": close, "Volume": np.full(n, 1_000_000),
        "Dividends": np.zeros(n), "Stock Splits": np.zeros(n),
    }, index=idx)


def test_get_daily_bars_normalizes_shape(monkeypatch):
    ticker = _FakeTicker(frame=yahoo_frame(20))
    symbols = _fake_yf(monkeypatch, daily, ticker)

    bars = daily.get_daily_bars("aapl", lookback_days=30)

    assert symbols == ["AAPL"]
    assert ticker.history_calls[0]["interval"] == "1d"
    assert list(bars.columns) == ["open", "high", "low", "close", "volume"]
    assert isinstance(bars.index, pd.DatetimeIndex)
    assert bars.index.is_monotonic_increasing
    assert len(bars) == 20
    assert bars["close"].iloc[-1] == pytest.approx(110.0)


def test_get_daily_bars_empty_result_returns_none(monkeypatch):
    _fake_yf(monkeypatch, daily, _FakeTicker(frame=yahoo_frame(0)))
    assert daily.get_daily_bars("AAPL") is None


def test_get_daily_bars_network_error_fail_open(monkeypatch):
    _fake_yf(monkeypatch, daily, _FakeTicker(exc=ConnectionError("no route")))
    assert daily.get_daily_bars("AAPL") is None      # never raises


def test_get_daily_bars_rejects_blank_symbol(monkeypatch):
    symbols = _fake_yf(monkeypatch, daily, _FakeTicker(frame=yahoo_frame()))
    assert daily.get_daily_bars("") is None
    assert daily.get_daily_bars("  ") is None
    assert symbols == []                              # no network attempted


# ---------------------------------------------------------------------------
# get_quote / validate_symbol
# ---------------------------------------------------------------------------

def test_get_quote_finnhub_happy_path(monkeypatch):
    monkeypatch.setenv("FINNHUB_API_KEY", "fh-test")
    calls = _fake_httpx(monkeypatch, [_FakeResp(payload={"c": 123.45, "pc": 120.0})])

    assert quotes.get_quote("aapl") == pytest.approx(123.45)
    assert len(calls) == 1
    assert calls[0][1]["params"]["symbol"] == "AAPL"


def test_get_quote_unknown_symbol_zero_price(monkeypatch):
    # Finnhub answers c=0 for symbols it does not know; no Alpaca keys -> None.
    monkeypatch.setenv("FINNHUB_API_KEY", "fh-test")
    _fake_httpx(monkeypatch, [_FakeResp(payload={"c": 0, "pc": 0})])
    assert quotes.get_quote("ZZZZXQ") is None


def test_get_quote_no_keys_no_network(monkeypatch):
    calls = _fake_httpx(monkeypatch, [])
    assert quotes.get_quote("AAPL") is None
    assert calls == []                                # skipped, not attempted


def test_get_quote_alpaca_fallback(monkeypatch):
    # No Finnhub key; Alpaca snapshot supplies the latest trade price.
    monkeypatch.setenv("ALPACA_API_KEY", "ak")
    monkeypatch.setenv("ALPACA_SECRET_KEY", "as")
    calls = _fake_httpx(monkeypatch, [
        _FakeResp(payload={"latestTrade": {"p": 98.7, "t": "2026-08-28T20:00:00Z"}}),
    ])

    assert quotes.get_quote("msft") == pytest.approx(98.7)
    url, kwargs = calls[0]
    assert "MSFT" in url
    assert kwargs["headers"]["APCA-API-KEY-ID"] == "ak"


def test_get_quote_network_error_fail_open(monkeypatch):
    monkeypatch.setenv("FINNHUB_API_KEY", "fh-test")

    def exploding_get(url, **kwargs):
        raise ConnectionError("dns down")

    monkeypatch.setattr(quotes, "httpx", SimpleNamespace(get=exploding_get))
    assert quotes.get_quote("AAPL") is None           # never raises


def test_get_quote_http_error_fail_open(monkeypatch):
    monkeypatch.setenv("FINNHUB_API_KEY", "fh-test")
    _fake_httpx(monkeypatch, [_FakeResp(status_code=429)])
    assert quotes.get_quote("AAPL") is None


def test_validate_symbol_caches_hits(monkeypatch):
    monkeypatch.setenv("FINNHUB_API_KEY", "fh-test")
    calls = _fake_httpx(monkeypatch, [_FakeResp(payload={"c": 101.5})])

    assert quotes.validate_symbol("aapl") is True
    assert quotes.validate_symbol("AAPL") is True     # case-folded cache key
    assert quotes.validate_symbol(" aapl ") is True
    assert len(calls) == 1                            # exactly one network hit


def test_validate_symbol_caches_misses(monkeypatch):
    monkeypatch.setenv("FINNHUB_API_KEY", "fh-test")
    calls = _fake_httpx(monkeypatch, [_FakeResp(payload={"c": 0})])

    assert quotes.validate_symbol("FAKETICKER") is False
    assert quotes.validate_symbol("FAKETICKER") is False
    assert len(calls) == 1                            # miss cached too


def test_validate_symbol_blank_is_false(monkeypatch):
    calls = _fake_httpx(monkeypatch, [])
    assert quotes.validate_symbol("") is False
    assert quotes.validate_symbol("   ") is False
    assert calls == []


# ---------------------------------------------------------------------------
# get_fx_rate
# ---------------------------------------------------------------------------

def fx_frame(rate: float = 1.0865) -> pd.DataFrame:
    idx = pd.date_range("2026-08-25", periods=3, freq="D", tz="UTC")
    return pd.DataFrame({
        "Open": [rate - 0.01] * 3, "High": [rate + 0.01] * 3,
        "Low": [rate - 0.02] * 3, "Close": [rate - 0.005, rate - 0.002, rate],
        "Volume": [0, 0, 0],
    }, index=idx)


def test_get_fx_rate_maps_pair_to_yahoo_symbol(monkeypatch):
    symbols = _fake_yf(monkeypatch, fx, _FakeTicker(frame=fx_frame(1.0865)))
    assert fx.get_fx_rate("EURUSD") == pytest.approx(1.0865)
    assert symbols == ["EURUSD=X"]


def test_get_fx_rate_accepts_slash_and_lowercase(monkeypatch):
    symbols = _fake_yf(monkeypatch, fx, _FakeTicker(frame=fx_frame(147.25)))
    assert fx.get_fx_rate("usd/jpy") == pytest.approx(147.25)
    assert symbols == ["USDJPY=X"]


def test_get_fx_rate_invalid_pair_no_network(monkeypatch):
    symbols = _fake_yf(monkeypatch, fx, _FakeTicker(frame=fx_frame()))
    assert fx.get_fx_rate("EUR") is None
    assert fx.get_fx_rate("") is None
    assert fx.get_fx_rate("NOT A PAIR") is None
    assert symbols == []


def test_get_fx_rate_error_fail_open(monkeypatch):
    _fake_yf(monkeypatch, fx, _FakeTicker(exc=ConnectionError("offline")))
    assert fx.get_fx_rate("EURUSD") is None           # never raises


def test_get_fx_rate_empty_frame_returns_none(monkeypatch):
    _fake_yf(monkeypatch, fx, _FakeTicker(frame=fx_frame().iloc[:0]))
    assert fx.get_fx_rate("EURUSD") is None


# ---------------------------------------------------------------------------
# package surface + config keys
# ---------------------------------------------------------------------------

def test_data_package_reexports_public_api():
    import news_agent.data as data
    assert data.get_daily_bars is daily.get_daily_bars
    assert data.compute_atr is daily.compute_atr
    assert data.get_quote is quotes.get_quote
    assert data.validate_symbol is quotes.validate_symbol
    assert data.get_fx_rate is fx.get_fx_rate
    assert data.get_quote_result is quotes.get_quote_result
    assert data.get_fx_quote is fx.get_fx_quote


# ---------------------------------------------------------------------------
# get_quote_result — Quote with a cause, three axes (P2-2, D2)
# ---------------------------------------------------------------------------

def test_quote_result_distinguishes_causes(monkeypatch):
    # 1. no keys -> no_provider, and no network is touched.
    calls = _fake_httpx(monkeypatch, [])
    q = quotes.get_quote_result("AAPL")
    assert q.status == "no_provider" and q.price is None and q.source == ""
    assert calls == []

    # 2. Finnhub HTTP 429 -> provider_error (carries the code; not definitive).
    monkeypatch.setenv("FINNHUB_API_KEY", "fh")
    _fake_httpx(monkeypatch, [_FakeResp(status_code=429)])
    q = quotes.get_quote_result("AAPL")
    assert q.status == "provider_error" and q.source == "finnhub"
    assert q.detail == "HTTP 429" and q.definitive is False

    # 3. Finnhub c=0 -> not_found (a definitive answer about the symbol).
    _fake_httpx(monkeypatch, [_FakeResp(payload={"c": 0})])
    q = quotes.get_quote_result("ZZZZXQ")
    assert q.status == "not_found" and q.price is None and q.definitive is True

    # 4. Finnhub good payload -> ok, tick, delay 0, venue time carried into as_of.
    _fake_httpx(monkeypatch, [_FakeResp(payload={"c": 123.5, "t": 1_756_800_000})])
    q = quotes.get_quote_result("AAPL")
    assert q.status == "ok" and q.price == pytest.approx(123.5)
    assert q.source == "finnhub" and q.level == "tick" and q.delay_minutes == 0
    assert q.as_of == "2025-09-02T08:00:00+00:00"        # UNIX t -> ISO UTC


def test_quote_result_not_found_outranks_provider_error(monkeypatch):
    # A definitive not_found from Alpaca must outrank a Finnhub plumbing error.
    monkeypatch.setenv("FINNHUB_API_KEY", "fh")
    monkeypatch.setenv("ALPACA_API_KEY", "ak")
    monkeypatch.setenv("ALPACA_SECRET_KEY", "as")
    _fake_httpx(monkeypatch, [
        _FakeResp(status_code=429),                            # finnhub -> provider_error
        _FakeResp(payload={"latestTrade": {}, "dailyBar": {}}),  # alpaca -> not_found
    ])
    q = quotes.get_quote_result("ZZZZXQ")
    assert q.status == "not_found"


def test_get_quote_shim_returns_price_only(monkeypatch):
    monkeypatch.setenv("FINNHUB_API_KEY", "fh")
    _fake_httpx(monkeypatch, [_FakeResp(payload={"c": 55.5, "t": 1_756_800_000})])
    assert quotes.get_quote("aapl") == pytest.approx(55.5)


# ---------------------------------------------------------------------------
# get_fx_quote — venue bar date, close level, measured staleness (P2-2, D3)
# ---------------------------------------------------------------------------

def test_get_fx_quote_carries_bar_date(monkeypatch, caplog):
    from datetime import timedelta
    from news_agent.models import utcnow

    now = utcnow()                                 # tz-aware datetime
    last = now - timedelta(days=5)                 # 5 days > MAX_STALE_DAYS -> warns
    idx = pd.DatetimeIndex([last - timedelta(days=2), last - timedelta(days=1), last])
    frame = pd.DataFrame({"Open": [1.10] * 3, "High": [1.11] * 3, "Low": [1.09] * 3,
                          "Close": [1.100, 1.105, 1.108], "Volume": [0, 0, 0]}, index=idx)
    symbols = _fake_yf(monkeypatch, fx, _FakeTicker(frame=frame))

    with caplog.at_level("WARNING"):
        q = fx.get_fx_quote("EURUSD")

    assert symbols == ["EURUSD=X"]
    assert q is not None and q.status == "ok"
    assert q.level == "close" and q.delay_minutes is None and q.source == "yfinance"
    assert q.as_of == idx[-1].isoformat()          # venue bar date, not our fetch time
    assert q.price == pytest.approx(1.108)
    assert any("stale" in r.message.lower() for r in caplog.records)


def test_get_fx_quote_invalid_pair_returns_none(monkeypatch):
    symbols = _fake_yf(monkeypatch, fx, _FakeTicker(frame=fx_frame()))
    assert fx.get_fx_quote("EUR") is None
    assert fx.get_fx_quote("NOT A PAIR") is None
    assert symbols == []


def test_get_fx_rate_shim_returns_float(monkeypatch):
    symbols = _fake_yf(monkeypatch, fx, _FakeTicker(frame=fx_frame(1.2345)))
    assert fx.get_fx_rate("EURUSD") == pytest.approx(1.2345)
    assert symbols == ["EURUSD=X"]


def test_config_exposes_market_data_keys(monkeypatch):
    monkeypatch.setenv("FINNHUB_API_KEY", "fh")
    monkeypatch.setenv("ALPACA_API_KEY", "ak")
    monkeypatch.setenv("ALPACA_SECRET_KEY", "sk")
    from news_agent.config import Config
    cfg = Config()
    assert cfg.finnhub_api_key == "fh"
    assert cfg.alpaca_api_key == "ak"
    assert cfg.alpaca_secret_key == "sk"


# ---------------------------------------------------------------------------
# P2-3 / D1: definitive-only validate_symbol memo with TTL
# ---------------------------------------------------------------------------

def test_validate_symbol_does_not_cache_transient_failure(monkeypatch):
    """A 429 must never blacklist a real ticker for the process lifetime."""
    monkeypatch.setenv("FINNHUB_API_KEY", "t")
    _fake_httpx(monkeypatch, [_FakeResp(status_code=429),
                              _FakeResp(payload={"c": 101.5})])
    assert quotes.validate_symbol("AAPL") is False    # fail-open on the blip
    assert quotes.validate_symbol("AAPL") is True     # re-checked, recovered


def test_validate_symbol_caches_not_found(monkeypatch):
    """not_found is ABOUT the symbol -> definitive, stays memoized."""
    monkeypatch.setenv("FINNHUB_API_KEY", "t")
    calls = _fake_httpx(monkeypatch, [_FakeResp(payload={"c": 0})])
    assert quotes.validate_symbol("FAKETICK") is False
    assert quotes.validate_symbol("FAKETICK") is False
    assert len(calls) == 1                            # no second lookup


def test_validate_symbol_memo_expires_after_ttl(monkeypatch):
    """Even definitive answers get a bounded life (SYMBOL_CACHE_TTL_HOURS)."""
    from datetime import datetime, timedelta, timezone
    monkeypatch.setenv("FINNHUB_API_KEY", "t")
    calls = _fake_httpx(monkeypatch, [_FakeResp(payload={"c": 101.5}),
                                      _FakeResp(payload={"c": 102.5})])
    t = {"now": datetime(2026, 9, 4, 14, 0, tzinfo=timezone.utc)}
    monkeypatch.setattr(quotes, "utcnow", lambda: t["now"])
    assert quotes.validate_symbol("AAPL") is True
    assert len(calls) == 1
    t["now"] += timedelta(hours=quotes.SYMBOL_CACHE_TTL_HOURS, minutes=1)
    assert quotes.validate_symbol("AAPL") is True
    assert len(calls) == 2                            # memo expired, re-checked
