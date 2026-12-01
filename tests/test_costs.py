"""Transaction-cost model audit tests: effective-date boundaries, buy/sell differences, GST, hand-calculated trades,
verification status and evidence integrity. Rates come from PRIMARY documents archived in docs/evidence/cost_sources/."""

from __future__ import annotations

import hashlib
import re
from datetime import date
from pathlib import Path

import pytest

from india_algo.costs import ChargeStatus, CostModel, PendingChargeError, load_cost_schedule
from india_algo.costs.schedule import ChargePeriod, Component, CostSchedule

ROOT = Path(__file__).resolve().parents[1]
SCH = load_cost_schedule(ROOT / "config/costs/india_equity.yaml")
D = date


def leg(day, side="BUY", qty=100, px=2000.0, product="delivery", **kw):
    return CostModel(SCH, **kw).leg(day, side, qty, px, product)        # turnover 200,000 by default


# ---- hand-calculated round numbers (turnover Rs200,000 = 0.02 crore) -------------------------
def test_buy_2021_by_hand_nse_3_45_per_lakh_no_gst_on_sebi_yet():
    c = leg(D(2021, 6, 1))
    assert c.brokerage == 20.0                   # min(20, 0.3% * 200000 = 600)
    assert c.stt == 200.0                        # 0.1% of 200000 (purchaser)
    assert c.exchange_txn == 6.90                # 3.45/lakh * 2 lakh
    assert c.ipft == 0.0                         # Rs0.01/crore * 0.02 crore = 0.0002
    assert c.sebi == 0.20                        # Rs10/crore * 0.02 crore
    assert c.stamp == 30.0                       # 0.015% of 200000 (buyer)
    assert c.gst == 4.84                         # 18% * (20 + 6.90 + 0.00): SEBI fee NOT in GST base before 18-Jul-2022
    assert c.dp == 0.0 and c.clearing == 0.0
    assert c.total == 261.94                     # 20+200+6.90+0+0.20+30+4.84


def test_buy_2023_by_hand_nse_3_25_and_ipft_10_per_crore():
    c = leg(D(2023, 6, 1))
    assert (c.exchange_txn, c.ipft, c.sebi) == (6.50, 0.20, 0.20)
    assert c.gst == 4.84                         # 18% * (20 + 6.50 + 0.20 + 0.20) = 4.842
    assert c.total == 261.74


def test_buy_2025_by_hand_flat_2_97_per_lakh():
    c = leg(D(2025, 6, 2))
    assert (c.exchange_txn, c.ipft, c.sebi, c.gst) == (5.94, 0.20, 0.20, 4.74)    # 18% * 26.34 = 4.7412
    assert c.total == 261.08


def test_buy_2026_by_hand_306_99_per_crore_plus_ipft_0_01():
    c = leg(D(2026, 12, 1))
    assert (c.exchange_txn, c.ipft, c.sebi, c.gst) == (6.14, 0.0, 0.2, 4.74)      # 200000*0.000030699 = 6.1398
    assert c.total == 261.08                                                      # NSE: outflow unchanged at Rs307/crore


def test_sell_delivery_by_hand_has_dp_and_no_stamp():
    c = leg(D(2026, 12, 1), "SELL")
    assert c.stamp == 0.0 and c.stt == 200.0     # STT 0.1% on the SELLER too
    assert c.dp == 14.75                         # (CDSL 3.5 + FYERS 9) * 1.18
    assert c.total == pytest.approx(20 + 200 + 6.14 + 0.2 + 4.74 + 14.75)           # 245.83


def test_intraday_sell_stt_stamp_and_no_dp():
    b, s = leg(D(2026, 12, 1), "BUY", 1000, 100.0, "intraday"), leg(D(2026, 12, 1), "SELL", 1000, 100.0, "intraday")
    assert (b.stt, s.stt) == (0.0, 25.0)         # 0.025% seller only
    assert (b.stamp, s.stamp) == (3.0, 0.0)      # 0.003% buyer only
    assert b.brokerage == 20.0 and s.dp == 0.0   # min(20, 0.03% * 100000 = 30)


def test_small_order_brokerage_uses_percentage_cap():
    assert leg(D(2026, 12, 1), qty=1, px=100.0).brokerage == 0.3                    # 0.3% of 100 < 20


# ---- effective-date boundaries ----------------------------------------------------------------
@pytest.mark.parametrize("day,expected_txn", [
    (D(2020, 12, 31), 6.50), (D(2021, 1, 1), 6.90),       # NSE/FA/46730: 3.25 -> 3.45 per lakh w.e.f. 1-Jan-2021
    (D(2023, 3, 31), 6.90), (D(2023, 4, 1), 6.50),        # NSE/FA/56129: -> 3.25 w.e.f. 1-Apr-2023
    (D(2024, 9, 30), 6.50), (D(2024, 10, 1), 5.94),       # NSE/FA/64232: flat 2.97 w.e.f. 1-Oct-2024
    (D(2026, 2, 28), 5.94), (D(2026, 3, 1), 6.14),        # NSE/FA/73061: 306.99/crore w.e.f. 1-Mar-2026
])
def test_nse_transaction_charge_boundaries(day, expected_txn):
    assert leg(day).exchange_txn == expected_txn


@pytest.mark.parametrize("day,expected_ipft", [
    (D(2023, 3, 31), 0.0), (D(2023, 4, 1), 0.20),         # Rs0.01 -> Rs10 per crore (NSE/FA/56129)
    (D(2026, 2, 28), 0.20), (D(2026, 3, 1), 0.0),         # back to Rs0.01 (NSE/FA/73061)
])
def test_ipft_boundaries_and_combined_outflow_is_conserved(day, expected_ipft):
    c = leg(day)
    assert c.ipft == expected_ipft
    if day >= D(2024, 10, 1):
        assert c.exchange_txn + c.ipft == pytest.approx(6.14, abs=0.011)           # Rs307/crore each side, before and after


@pytest.mark.parametrize("day,expected_sebi", [
    (D(2019, 4, 1), 0.20), (D(2020, 5, 31), 0.20),
    (D(2020, 6, 1), 0.10), (D(2021, 3, 31), 0.10),        # statutory 50% concession (gazette 2020/011)
    (D(2021, 4, 1), 0.20),
])
def test_sebi_turnover_fee_boundaries(day, expected_sebi):
    assert leg(day).sebi == expected_sebi


def test_gst_on_sebi_fee_starts_18_july_2022_by_hand():
    before, after = leg(D(2022, 7, 17)), leg(D(2022, 7, 18))
    assert before.sebi == after.sebi == 0.20
    assert before.gst == 4.84                    # 18% * (20 + 6.90)            = 4.842
    assert after.gst == 4.88                     # 18% * (20 + 6.90 + 0.20)     = 4.878


def test_stamp_duty_starts_1_july_2020_and_earlier_dates_are_flagged_not_guessed():
    m = CostModel(SCH)
    assert m.leg(D(2020, 7, 1), "BUY", 100, 2000.0, "delivery").stamp == 30.0
    assert not any("stamp" in w for w in m.warnings)
    m.leg(D(2020, 6, 30), "BUY", 100, 2000.0, "delivery")
    assert any(w.startswith("stamp") and "outside any confirmed" in w for w in m.warnings)


def test_dp_charge_starts_1_oct_2024_and_earlier_is_flagged():
    m = CostModel(SCH)
    m.leg(D(2024, 10, 1), "SELL", 100, 2000.0, "delivery")
    assert not any(w.startswith("dp") and "outside" in w for w in m.warnings)
    m.leg(D(2024, 9, 30), "SELL", 100, 2000.0, "delivery")
    assert any(w.startswith("dp") and "outside any confirmed" in w for w in m.warnings)


def test_stt_unchanged_for_delivery_across_the_whole_window():
    for day in (D(2020, 12, 1), D(2023, 4, 1), D(2024, 9, 9), D(2026, 3, 31), D(2026, 4, 1)):
        assert leg(day).stt == 200.0 and leg(day, "SELL").stt == 200.0


# ---- hand-calculated round trips ----------------------------------------------------------------
@pytest.mark.parametrize("buy_day,sell_day,total", [
    (D(2026, 12, 1), D(2026, 12, 4), 261.08 + 245.83),
    (D(2025, 6, 2), D(2025, 6, 9), 261.08 + 245.83),
    (D(2023, 6, 1), D(2023, 6, 9), 261.74 + 246.49),
])
def test_round_trip_totals_by_hand(buy_day, sell_day, total):
    m = CostModel(SCH)
    t = m.leg(buy_day, "BUY", 100, 2000.0, "delivery") + m.leg(sell_day, "SELL", 100, 2000.0, "delivery")
    assert t.total == pytest.approx(total, abs=0.011)


# ---- modes, status, strictness ------------------------------------------------------------------
def test_forward_looking_mode_applies_todays_schedule_to_every_date_and_says_so():
    cur = CostModel(SCH, as_of=D(2026, 12, 1))
    old = cur.leg(D(2021, 6, 1), "BUY", 100, 2000.0, "delivery")
    assert old.total == 261.08 == leg(D(2026, 12, 1)).total                     # 2021 trade priced at today's rates
    assert not [w for w in cur.warnings if "outside any confirmed" in w]
    assert cur.mode.startswith("FORWARD-LOOKING") and CostModel(SCH).mode.startswith("HISTORICAL")


def test_schedule_is_never_fully_verified_while_pending_or_open_issues_exist():
    m = CostModel(SCH, as_of=D(2026, 12, 1))
    m.leg(D(2026, 12, 1), "SELL", 100, 2000.0, "delivery")
    assert m.overall_status() == "partial"
    text = " ".join(m.unresolved())
    assert "clearing" in text and "sebi" in text and "gst" in text               # exactly the audit's open items
    assert all(CostModel(SCH).overall_status() == "unused" for _ in range(1))


def test_strict_mode_refuses_pending_open_issue_and_extrapolated_rates():
    with pytest.raises(PendingChargeError):
        CostModel(SCH, strict=True, as_of=D(2026, 12, 1)).leg(D(2026, 12, 1), "BUY", 100, 2000.0, "delivery")
    with pytest.raises(PendingChargeError):
        CostModel(SCH, strict=True).leg(D(2019, 1, 3), "BUY", 100, 2000.0, "delivery")


def _periods(**over):
    base = dict(values={"rate": 0.0}, status=ChargeStatus.VERIFIED_OFFICIAL, source="t", retrieved=D(2026, 12, 1))
    return [ChargePeriod(**{**base, **o}) for o in over.get("rows", [{}])]


def test_fully_verified_schedule_reports_verified_and_pending_is_surfaced():
    comps = {k: Component(description="x", periods=_periods(rows=[{"values": v}])) for k, v in {
        "brokerage": {"flat_per_order": 20.0, "delivery_pct": 1.0, "intraday_pct": 1.0},
        "stt": {"delivery_buy": 0.001}, "exchange_txn": {"rate": 0.00003}, "ipft": {"per_crore": 0.0},
        "sebi": {"per_crore": 0.0}, "stamp": {"delivery_buy": 0.0}, "gst": {"rate": 0.0},
        "dp": {"flat_per_scrip": 0.0}, "clearing": {"rate": 0.0}}.items()}
    ok = CostSchedule(name="t", components=comps)
    m = CostModel(ok, strict=True)
    m.leg(D(2026, 12, 1), "BUY", 10, 100.0, "delivery")
    assert m.overall_status() == "verified" and m.unresolved() == []
    comps["exchange_txn"] = Component(description="x", periods=_periods(rows=[{
        "values": {"rate": 0.00003}, "status": ChargeStatus.PENDING, "source": "unverified guess"}]))
    bad = CostModel(CostSchedule(name="t", components=comps))
    bad.leg(D(2026, 12, 1), "BUY", 10, 100.0, "delivery")
    assert bad.overall_status() == "partial" and any("PENDING" in u for u in bad.unresolved())


def test_warnings_are_aggregated_per_component_not_per_trade():
    m = CostModel(SCH)
    for i in range(500):
        m.leg(D(2019, 1, 3 + i % 20), "BUY", 10, 100.0, "delivery")
    assert 0 < len(m.warnings) <= 12
    w = next(x for x in m.warnings if x.startswith("stamp"))
    assert "500 charge calculations" in w and "2019-01-03" in w


# ---- schema validation -------------------------------------------------------------------------
def test_schedule_validation_rejects_overlaps_bad_ranges_and_missing_components():
    p = dict(values={"a": 1.0}, status="verified_official", source="s")
    with pytest.raises(ValueError, match="overlap"):
        Component.model_validate({"description": "d", "periods": [
            dict(p, effective_from="2024-01-01", effective_to="2024-12-31"), dict(p, effective_from="2024-06-01")]})
    with pytest.raises(ValueError, match="starts after"):
        Component.model_validate({"description": "d", "periods": [dict(p, effective_from="2025-01-01", effective_to="2024-01-01")]})
    with pytest.raises(ValueError, match="unknown start"):
        Component.model_validate({"description": "d", "periods": [dict(p, effective_to="2020-01-01"),
                                                                  dict(p, effective_from=None, effective_to="2021-01-01")]})
    with pytest.raises(ValueError):
        CostSchedule(name="x", components={})
    with pytest.raises(ValueError):
        CostModel(SCH).leg(D(2026, 12, 1), "BUY", 0, 100.0, "delivery")


def test_shipped_schedule_periods_are_contiguous_per_component_where_dated():
    for name in ("exchange_txn", "ipft", "sebi", "gst"):
        ps = SCH.components[name].periods
        for a, b in zip(ps, ps[1:], strict=False):
            assert a.effective_to is not None and b.effective_from is not None
            assert (b.effective_from - a.effective_to).days == 1, (name, a.effective_to, b.effective_from)


# ---- provenance / evidence ----------------------------------------------------------------------
def test_every_period_has_source_retrieval_date_and_verified_official_names_a_document():
    doc = re.compile(r"(NSE/FA/\d+|NSE/FATAX/\d+|SEBI|PIB|CDSL|GST Council|Notification|NCL/CMPL/\d+)")
    for name, comp in SCH.components.items():
        for p in comp.periods:
            assert p.source.strip() and p.retrieved == D(2026, 12, 1), name
            if p.status is ChargeStatus.VERIFIED_OFFICIAL:
                assert doc.search(p.source), (name, p.source[:60])
            if p.open_issue or p.status is ChargeStatus.PENDING:
                assert p.ambiguity.strip(), (name, "open items must say why")


def test_evidence_archive_matches_its_sha256_manifest():
    d = ROOT / "docs/evidence/cost_sources"
    lines = (d / "SHA256SUMS.txt").read_text().strip().splitlines()
    assert len(lines) >= 15
    for line in lines:
        digest, fname = line.split(None, 1)
        assert hashlib.sha256((d / fname.strip()).read_bytes()).hexdigest() == digest, fname
