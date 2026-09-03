"""W1-C1: signal engine — aggregation, SHORT path, FX, property invariants."""
from __future__ import annotations

import random

import pytest

from news_agent.contracts.schemas import Opportunity
from news_agent.signals import engine
from tests.factories import make_item


def run(items, **kw):
    """build_opportunities with network functions stubbed to fixed values."""
    kw.setdefault("quote_fn", lambda s: 100.0)
    kw.setdefault("bars_fn", lambda s: None)
    kw.setdefault("fx_fn", lambda s: 1.1)
    kw.setdefault("atr_fn", lambda bars: 2.0 if bars is not None else None)
    return engine.build_opportunities(items, **kw)


# --- aggregation -------------------------------------------------------------

def test_two_bullish_stories_aggregate_long():
    items = [
        make_item(url="https://x/1", score=8.0, sentiment=0.8, direction="long",
                  tickers=["NVDA"], asset_class="equity", thesis="AI demand"),
        make_item(url="https://x/2", score=6.0, sentiment=0.6, direction="long",
                  tickers=["NVDA"], asset_class="equity"),
    ]
    res = run(items, bars_fn=lambda s: object(),
              atr_fn=lambda bars: 2.0)
    assert len(res.opportunities) == 1
    o = res.opportunities[0]
    assert isinstance(o, Opportunity)
    assert o.symbol == "NVDA" and o.direction == "long"
    # D17: relevance scores (8, 6) no longer weight direction — untagged
    # items weigh uniformly: net = (.8+.6)/2 = 0.7; two stories -> x0.85
    assert o.score == pytest.approx(0.595, rel=1e-3)
    assert o.news_ids == ("https://x/1", "https://x/2")
    assert o.thesis == "AI demand"           # highest-weight story's thesis
    # ATR path: entry 100, atr 2, normal preset
    assert o.stop == pytest.approx(97.0)
    assert o.target == pytest.approx(105.0)
    assert o.atr == pytest.approx(2.0)


def test_short_path_end_to_end():
    items = [make_item(score=8.0, sentiment=-0.7, direction="short",
                       tickers=["INTC"], asset_class="equity")]
    res = run(items, bars_fn=lambda s: object(), atr_fn=lambda bars: 2.0)
    assert len(res.opportunities) == 1
    o = res.opportunities[0]
    assert o.direction == "short"
    assert o.target < o.entry_ref < o.stop   # short geometry
    assert o.stop == pytest.approx(103.0)
    assert o.target == pytest.approx(95.0)


def test_conflicting_stories_produce_no_signal():
    items = [
        make_item(url="https://x/1", score=7.0, sentiment=0.8, tickers=["TSLA"]),
        make_item(url="https://x/2", score=7.0, sentiment=-0.8, tickers=["TSLA"]),
    ]
    res = run(items)
    assert res.opportunities == ()
    assert "TSLA" in res.report["no_consensus"]


def test_direction_only_story_gets_default_sentiment():
    # direction long + sentiment None -> signed 0.5 -> score 0.5*0.7=0.35,
    # exactly the firewall long floor
    items = [make_item(direction="long", tickers=["MSFT"], asset_class="equity")]
    res = run(items)
    assert len(res.opportunities) == 1
    assert res.opportunities[0].score == pytest.approx(0.35)


def test_no_directional_evidence_no_candidate():
    items = [make_item(tickers=["AAPL"])]     # no sentiment, no direction
    res = run(items)
    assert res.opportunities == ()


def test_items_without_tickers_ignored():
    res = run([make_item(sentiment=0.9, direction="long")])
    assert res.opportunities == ()


# --- FX path -----------------------------------------------------------------

def test_fx_pair_uses_fx_feed_and_yahoo_bars():
    calls = {"fx": [], "bars": []}

    def fx_fn(sym):
        calls["fx"].append(sym)
        return 1.1

    def bars_fn(sym):
        calls["bars"].append(sym)
        return None

    items = [make_item(score=9.0, sentiment=0.8, direction="long",
                       tickers=["EURUSD"], asset_class="fx")]
    res = run(items, fx_fn=fx_fn, bars_fn=bars_fn)
    assert calls["fx"] == ["EURUSD"]
    assert calls["bars"] == ["EURUSD=X"]
    o = res.opportunities[0]
    assert o.asset == "fx"
    # fallback pct path (no bars): 0.5% of 1.1
    assert o.stop == pytest.approx(1.1 - 1.1 * 0.005)


def test_six_letter_equity_symbol_not_treated_as_fx():
    # GOOGL is 5 letters; use a fabricated 6-letter non-currency symbol
    items = [make_item(sentiment=0.8, direction="long", tickers=["ABCDEF"],
                       asset_class="equity")]
    quote_calls = []

    def quote_fn(sym):
        quote_calls.append(sym)
        return 50.0

    run(items, quote_fn=quote_fn)
    assert quote_calls == ["ABCDEF"]


# --- data failures / caps ----------------------------------------------------

def test_no_price_skips_and_reports():
    items = [make_item(sentiment=0.9, direction="long", tickers=["NVDA"])]
    res = run(items, quote_fn=lambda s: None)
    assert res.opportunities == ()
    assert "NVDA" in res.report["no_price"]


def test_max_candidates_cap_prices_only_top_scored():
    items = [
        make_item(url="https://x/1", score=9.0, sentiment=0.9, tickers=["AAA"]),
        make_item(url="https://x/2", score=9.0, sentiment=0.8, tickers=["BBB"]),
        make_item(url="https://x/3", score=9.0, sentiment=0.7, tickers=["CCC"]),
    ]
    priced = []

    def quote_fn(sym):
        priced.append(sym)
        return 100.0

    res = run(items, quote_fn=quote_fn, max_candidates=2)
    assert set(priced) == {"AAA", "BBB"}      # CCC never priced
    assert len(res.opportunities) == 2


def test_vetoed_candidates_recorded_not_returned():
    # score below firewall floor: sentiment 0.3 alone -> 0.3*0.7 = 0.21 < 0.35
    items = [make_item(sentiment=0.3, direction="long", tickers=["NVDA"])]
    res = run(items)
    assert res.opportunities == ()
    assert len(res.vetoes) == 1
    assert res.vetoes[0].verdict.startswith("veto:")
    assert "LOW_SCORE" in res.vetoes[0].codes


def test_mixed_case_tickers_merge_into_one_bucket():
    items = [
        make_item(url="https://x/1", score=8.0, sentiment=0.8, tickers=["nvda"]),
        make_item(url="https://x/2", score=6.0, sentiment=0.6, tickers=["NVDA"]),
    ]
    res = run(items)
    assert len(res.opportunities) == 1
    assert res.opportunities[0].symbol == "NVDA"
    assert res.opportunities[0].news_ids == ("https://x/1", "https://x/2")


def test_duplicate_ticker_in_one_item_counted_once():
    items = [make_item(sentiment=0.8, tickers=["NVDA", "NVDA"])]
    res = run(items)
    # one story: corroboration factor 0.70, not the 2-story 0.85
    assert res.opportunities[0].score == pytest.approx(0.8 * 0.70)


def test_no_direction_bucket_reported():
    # tickers but zero directional evidence -> visible in the report
    res = run([make_item(tickers=["AAPL"])])
    assert res.opportunities == ()
    assert "AAPL" in res.report["no_direction"]


def test_cap_drop_count_reported():
    items = [make_item(url=f"https://x/{i}", sentiment=0.9,
                       tickers=[f"SY{i}"]) for i in range(4)]
    res = run(items, max_candidates=2)
    assert res.report["dropped_by_cap"] == 2


def test_clamped_decisions_kept_in_report():
    # huge ATR -> stop distance 30% of entry -> clamped to the 10% cap
    items = [make_item(sentiment=0.9, direction="long", tickers=["NVDA"])]
    res = run(items, bars_fn=lambda s: object(), atr_fn=lambda b: 20.0)
    o = res.opportunities[0]
    assert o.firewall.startswith("clamped:")
    assert res.report["clamps"] and res.report["clamps"][0]["symbol"] == "NVDA"
    assert "STOP_CLAMPED" in res.report["clamps"][0]["codes"]


def test_option_votes_trade_the_underlying():
    items = [make_item(sentiment=0.9, direction="long", tickers=["NVDA"],
                       asset_class="option")]
    res = run(items, bars_fn=lambda s: object(), atr_fn=lambda b: 2.0)
    o = res.opportunities[0]
    assert o.asset == "equity"                  # underlying, not "option"
    assert o.option_hint is not None            # optionality via the hint


def test_invalid_preset_raises_before_any_lookup():
    with pytest.raises(ValueError):
        run([make_item(sentiment=0.9, tickers=["NVDA"])], preset="degen")


# --- property-based invariants (seeded) --------------------------------------

def test_classification_invariants_random_cases():
    rng = random.Random(20260829)
    symbols = ["NVDA", "AMD", "TSLA", "SPY", "EURUSD", "MSFT", "QQQ"]
    for _ in range(60):
        items = []
        for i in range(rng.randint(1, 12)):
            has_sent = rng.random() < 0.8
            items.append(make_item(
                url=f"https://x/{i}",
                score=rng.uniform(1, 10),
                sentiment=rng.uniform(-1, 1) if has_sent else None,
                direction=rng.choice(["long", "short", None]),
                tickers=[rng.choice(symbols)],
                asset_class=rng.choice(["equity", "etf", "fx", None]),
            ))
        res = run(items, bars_fn=lambda s: object(), atr_fn=lambda b: 1.5)

        in_tickers = {t for it in items for t in it.tickers}
        seen = set()
        for o in res.opportunities:
            assert o.symbol in in_tickers
            assert o.symbol not in seen, "duplicate symbol in output"
            seen.add(o.symbol)
            assert 0.0 <= o.score <= 1.0
            # direction must match the sign of the recomputed weighted net
            num = den = 0.0
            for it in items:
                if o.symbol not in it.tickers:
                    continue
                s = it.sentiment
                if s is None:
                    s = {"long": 0.5, "short": -0.5}.get(it.direction)
                if s is None:
                    continue
                w = it.score if it.score and it.score > 0 else 5.0
                num += w * s
                den += w
            net = num / den
            assert (net > 0) if o.direction == "long" else (net < 0)


# --- P2-4: entry provenance threads Quote -> Candidate -> record (D12 prep) --

def _prov_items():
    from news_agent.contracts.schemas import NewsItem

    def mk(u, s):
        return NewsItem(title=u, url=u, vendor="v", section="Markets",
                        published=None, age_hours=0.5, score=8.0,
                        sentiment=s, direction="long",
                        tickers=("NVDA",), asset_class="equity")

    return [mk("https://x/p1", 0.9), mk("https://x/p2", 0.9)]


def test_engine_threads_quote_provenance():
    from news_agent.contracts.schemas import Quote
    from news_agent.signals import engine
    q = Quote(symbol="NVDA", asset="equity", status="ok", level="tick",
              observed_at="2026-09-02T14:00:00+00:00", price=100.0,
              as_of="2026-09-02T13:59:58+00:00", delay_minutes=0,
              source="finnhub")
    result = engine.build_opportunities(
        _prov_items(), quote_fn=lambda s: q, bars_fn=lambda s: None,
        fx_fn=lambda s: None, atr_fn=lambda b: None)
    [opp] = result.opportunities
    assert opp.entry_ref == 100.0
    assert opp.entry_level == "tick" and opp.entry_source == "finnhub"
    assert opp.entry_as_of == "2026-09-02T13:59:58+00:00"
    assert opp.levels_source == "fallback_pct"    # atr None -> pct fallback


def test_engine_accepts_bare_float_quotes():
    """Injected float stubs (every existing test) still work — provenance
    just reads unknown."""
    from news_agent.signals import engine
    result = engine.build_opportunities(
        _prov_items(), quote_fn=lambda s: 100.0, bars_fn=lambda s: None,
        fx_fn=lambda s: None, atr_fn=lambda b: None)
    [opp] = result.opportunities
    assert opp.entry_level == "unknown" and opp.entry_source == ""


# --- P2-4c: relevance scores must not decide direction (D17) -----------------

def _w_item(url, sentiment, *, weight_source=None, evidence_weight=None,
            score=8.0):
    from news_agent.contracts.schemas import NewsItem
    return NewsItem(title=url, url=url, vendor="v", section="Markets",
                    published=None, age_hours=0.5, score=score,
                    sentiment=sentiment,
                    direction="long" if sentiment > 0 else "short",
                    tickers=("NVDA",), asset_class="equity",
                    weight_source=weight_source,
                    evidence_weight=evidence_weight)


def _run_engine(items):
    from news_agent.signals import engine
    return engine.build_opportunities(
        items, quote_fn=lambda s: 100.0, bars_fn=lambda s: None,
        fx_fn=lambda s: None, atr_fn=lambda b: None)


def test_keyword_weights_do_not_decide_direction():
    """Keyword-hit counts are relevance, not conviction — two opposing
    stories weighted 2.0 vs 10.0 by keyword hits must read as dissent."""
    items = [
        _w_item("https://x/k1", +0.8, weight_source="keyword",
                evidence_weight=2.0, score=2.0),
        _w_item("https://x/k2", -0.8, weight_source="keyword",
                evidence_weight=10.0, score=10.0),
    ]
    result = _run_engine(items)
    assert not result.opportunities            # emits a SHORT today (D17)
    assert "NVDA" in result.report["no_consensus"]


def test_zero_evidence_weight_is_respected():
    """evidence_weight 0.0 means "weightless", not "give it the default 5.0"
    — the truthiness inversion must not resurrect the story."""
    items = [
        _w_item("https://x/s1", -0.5, weight_source="llm_rank",
                evidence_weight=2.0),
        _w_item("https://x/s2", -0.5, weight_source="llm_rank",
                evidence_weight=2.0),
        _w_item("https://x/l1", +0.9, weight_source="llm_rank",
                evidence_weight=0.0),
    ]
    result = _run_engine(items)
    [opp] = result.opportunities
    assert opp.direction == "short"            # inverted guard flips this


def test_mixed_weight_sources_fall_back_to_uniform(caplog):
    import logging
    items = [
        _w_item("https://x/m1", +0.8, weight_source="llm_rank",
                evidence_weight=10.0),
        _w_item("https://x/m2", -0.8, weight_source="keyword",
                evidence_weight=2.0, score=2.0),
    ]
    with caplog.at_level(logging.WARNING, logger="news_agent.signals.engine"):
        result = _run_engine(items)
    assert not result.opportunities            # uniform weights -> dead heat
    assert result.report["weight_source"] == ["keyword", "llm_rank"]
    assert any("weight" in r.message for r in caplog.records)
