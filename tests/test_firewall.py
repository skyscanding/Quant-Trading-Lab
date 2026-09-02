"""W1-C3: risk firewall — veto matrix, clamp behavior, no-path-around-it."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from news_agent.contracts.schemas import Opportunity
from news_agent.risk.firewall import Candidate, Firewall

PKG_ROOT = Path(__file__).resolve().parent.parent / "news_agent"


def make_candidate(**overrides) -> Candidate:
    base = dict(symbol="NVDA", asset="equity", direction="long",
                entry_ref=100.0, stop=97.0, target=105.0, atr=2.0,
                score=0.6, thesis="AI demand accelerating",
                news_ids=("https://x/1",), preset="normal")
    base.update(overrides)
    return Candidate(**base)


@pytest.fixture
def fw() -> Firewall:
    return Firewall()


# --- pass path ---------------------------------------------------------------

def test_clean_candidate_passes(fw):
    d = fw.vet(make_candidate())
    assert d.verdict == "pass"
    assert isinstance(d.opportunity, Opportunity)
    assert d.opportunity.firewall == "pass"
    assert d.opportunity.symbol == "NVDA"
    assert d.opportunity.stop == pytest.approx(97.0)
    assert d.opportunity.target == pytest.approx(105.0)
    assert d.opportunity.preset == "normal"
    assert d.opportunity.news_ids == ("https://x/1",)


def test_id_is_deterministic(fw):
    a = fw.vet(make_candidate()).opportunity
    b = fw.vet(make_candidate()).opportunity
    assert a.id == b.id
    c = fw.vet(make_candidate(news_ids=("https://x/2",))).opportunity
    assert c.id != a.id


def test_short_pass(fw):
    d = fw.vet(make_candidate(direction="short", stop=103.0, target=95.0,
                              score=0.6))
    assert d.verdict == "pass"
    assert d.opportunity.direction == "short"


# --- veto matrix -------------------------------------------------------------

@pytest.mark.parametrize("overrides,code", [
    ({"entry_ref": 0.0}, "BAD_PRICE"),
    ({"entry_ref": -3.0}, "BAD_PRICE"),
    ({"entry_ref": float("nan")}, "BAD_PRICE"),
    ({"stop": 101.0}, "BAD_LEVELS"),                  # long stop above entry
    ({"target": 99.0}, "BAD_LEVELS"),                 # long target below entry
    ({"stop": float("inf")}, "BAD_LEVELS"),
    ({"score": 0.2}, "LOW_SCORE"),
    ({"news_ids": ()}, "NO_EVIDENCE"),
    ({"symbol": "  "}, "BAD_SYMBOL"),
])
def test_veto_matrix(fw, overrides, code):
    d = fw.vet(make_candidate(**overrides))
    assert d.opportunity is None
    assert d.verdict.startswith("veto:")
    assert code in d.codes


def test_short_has_higher_score_floor(fw):
    # 0.40 passes long but not short (contrarian/short discipline)
    long_d = fw.vet(make_candidate(score=0.40))
    short_d = fw.vet(make_candidate(direction="short", stop=103.0, target=95.0,
                                    score=0.40))
    assert long_d.verdict == "pass"
    assert short_d.opportunity is None
    assert "LOW_SCORE" in short_d.codes


def test_short_bad_levels_vetoed(fw):
    d = fw.vet(make_candidate(direction="short", stop=95.0, target=103.0,
                              score=0.6))
    assert d.opportunity is None
    assert "BAD_LEVELS" in d.codes


# --- clamp behavior ----------------------------------------------------------

def test_tiny_stop_clamped_then_rr_clamped(fw):
    # 0.1% stop < 0.5% floor -> stop widened to 99.5; then RR 5.0/0.5=10 > 5
    # -> target pulled in to 100 + 5*0.5 = 102.5
    d = fw.vet(make_candidate(stop=99.9, target=105.0))
    assert d.opportunity is not None
    assert d.opportunity.stop == pytest.approx(99.5)
    assert d.opportunity.target == pytest.approx(102.5)
    assert d.verdict.startswith("clamped:")
    assert d.codes == ("STOP_CLAMPED", "RR_CLAMPED")
    assert d.opportunity.firewall == "clamped:STOP_CLAMPED+RR_CLAMPED"


def test_huge_stop_clamped_target_kept(fw):
    # 20% stop > 10% cap -> stop 90; RR then 30/10=3, in bounds -> target kept
    d = fw.vet(make_candidate(stop=80.0, target=130.0))
    assert d.opportunity.stop == pytest.approx(90.0)
    assert d.opportunity.target == pytest.approx(130.0)
    assert d.codes == ("STOP_CLAMPED",)


def test_low_rr_target_pushed_out(fw):
    # RR 1.0 floor: stop 3% (ok), target distance 1.0 -> RR 0.33 -> target 103
    d = fw.vet(make_candidate(stop=97.0, target=101.0))
    assert d.opportunity.target == pytest.approx(103.0)
    assert d.codes == ("RR_CLAMPED",)


def test_fx_uses_tighter_stop_bounds(fw):
    # 4.5% fx stop > 3% cap -> clamped to 1.1 * 0.97
    d = fw.vet(make_candidate(symbol="EURUSD", asset="fx", entry_ref=1.1,
                              stop=1.0505, target=1.16))
    assert d.opportunity is not None
    assert d.opportunity.stop == pytest.approx(1.1 * 0.97)
    assert "STOP_CLAMPED" in d.codes


def test_short_clamp_mirrors_long(fw):
    # short 0.1% stop widened to 100.5; RR clamp pulls target up to 97.5
    d = fw.vet(make_candidate(direction="short", stop=100.1, target=95.0))
    assert d.opportunity.stop == pytest.approx(100.5)
    assert d.opportunity.target == pytest.approx(97.5)


def test_clamped_output_still_satisfies_contract(fw):
    d = fw.vet(make_candidate(stop=99.9, target=100.2))
    o = d.opportunity
    assert o is not None and o.stop < o.entry_ref < o.target


def test_option_hint_passthrough(fw):
    hint = {"class": "call", "expiry_bucket": "2-6w", "moneyness": "ATM"}
    d = fw.vet(make_candidate(option_hint=hint))
    assert d.opportunity.option_hint == hint


def test_nonfinite_atr_normalized_to_none(fw):
    d = fw.vet(make_candidate(atr=float("nan")))
    assert d.verdict == "pass"
    assert d.opportunity.atr is None            # NaN must never reach JSON


def test_score_above_one_vetoed(fw):
    d = fw.vet(make_candidate(score=7.0))
    assert d.opportunity is None
    assert "BAD_SCORE" in d.codes


def test_denormal_entry_never_raises(fw):
    # float underflow can zero the clamp bounds; vet must decide, not crash
    d = fw.vet(make_candidate(entry_ref=1e-322, stop=5e-323, target=2e-322))
    assert d.verdict.startswith(("pass", "clamped", "veto"))
    if d.opportunity is not None:
        o = d.opportunity
        assert o.stop < o.entry_ref < o.target


def test_candidate_vocabulary_validated():
    with pytest.raises(ValueError):
        make_candidate(direction="up")
    with pytest.raises(ValueError):
        make_candidate(asset="crypto")
    with pytest.raises(ValueError):
        make_candidate(preset="yolo")


# --- no path around the firewall --------------------------------------------

def test_nothing_else_constructs_opportunity():
    """Grep-level: Opportunity(...) is constructed only in contracts/schemas.py
    (the definition) and risk/firewall.py (the sole factory)."""
    allowed = {PKG_ROOT / "contracts" / "schemas.py",
               PKG_ROOT / "risk" / "firewall.py"}
    pattern = re.compile(r"\bOpportunity\(")
    offenders = []
    for path in PKG_ROOT.rglob("*.py"):
        if path in allowed:
            continue
        if pattern.search(path.read_text(encoding="utf-8")):
            offenders.append(str(path))
    assert not offenders, f"Opportunity constructed outside firewall: {offenders}"


# --- P2-4: codes + provenance reach the record (D18/D25) ---------------------

def test_codes_reach_the_record(fw):
    d = fw.vet(make_candidate(stop=82.0, target=190.0))   # 18% stop -> clamp
    assert d.opportunity is not None
    assert d.codes                                        # something clamped
    assert d.opportunity.firewall_codes == d.codes        # copied, not dropped


def test_levels_source_survives_vet(fw):
    d = fw.vet(make_candidate(levels_source="fallback_pct"))
    assert d.opportunity.levels_source == "fallback_pct"


def test_entry_provenance_survives_vet(fw):
    d = fw.vet(make_candidate(entry_as_of="2026-09-02T14:00:00+00:00",
                              entry_level="close", entry_source="alpaca"))
    o = d.opportunity
    assert (o.entry_as_of, o.entry_level, o.entry_source) == \
        ("2026-09-02T14:00:00+00:00", "close", "alpaca")
