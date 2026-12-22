"""Arm E: resting limit orders, filled only when the tape trades through them."""
import copy
import json
from datetime import datetime, timezone

import pytest

from src.market import ledger
from src.market import maker_arm as E
from src.market.fees import maker_fee_as_fraction_of_payout
from src.pipeline.closer import held_kickoffs


@pytest.fixture(autouse=True)
def _tmp_ledger(monkeypatch, tmp_path):
    monkeypatch.setattr(ledger, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(ledger, "LEDGER_PATH", str(tmp_path / "ledger.json"))


def _order(**kw):
    o = {"market": "1x2", "selection": "home", "home": "arsenal", "away": "chelsea",
         "line": None, "league": "epl", "kickoff": "2026-11-28T15:00:00Z",
         "ticker": "KXEPLGAME-26NOV28ARSCHE-ARS", "stake": 100.0, "limit": 0.48,
         "contracts": 208.3333, "fair_prob": 0.52, "net_edge": 0.0302,
         "quoted_bid": 0.47, "quoted_ask": 0.50, "label": "Arsenal vs Chelsea",
         "posted_utc": "2026-11-27T10:00:00+00:00"}
    o.update(kw)
    return o


def _trade(t, yes, taker="no"):
    return {"created_time": t, "yes_price_dollars": f"{yes:.4f}",
            "no_price_dollars": f"{1 - yes:.4f}", "taker_side": taker, "count_fp": "10"}


# --- limit price ----------------------------------------------------------------

def test_limit_improves_the_bid_by_a_cent_when_that_clears_the_bar():
    assert E.limit_price(fair=0.55, bid=0.47, ask=0.50) == 0.48


def test_limit_is_capped_so_the_edge_survives_the_maker_fee():
    price = E.limit_price(fair=0.52, bid=0.50, ask=0.53)
    assert price is not None
    assert 0.52 - price - maker_fee_as_fraction_of_payout(price) >= E.MIN_EDGE


def test_no_order_when_the_limit_would_cross_the_spread():
    # fair far above the market: bid+1c reaches the ask, which would be a taker trade
    assert E.limit_price(fair=0.90, bid=0.49, ask=0.50) is None


def test_no_order_outside_the_price_bounds():
    assert E.limit_price(fair=0.06, bid=0.02, ask=0.04) is None


# --- the fill rule (agreed 2026-11-22: strictly below our price, size-aware) ----

def test_a_trade_at_our_price_is_not_a_fill():
    assert E.fill_from_tape(_order(), [_trade("2026-11-27T12:00:00Z", 0.48)]) is None


def test_a_trade_below_our_price_fills_only_the_size_that_traded():
    """Review: one 0.63-contract print was booked as a full 370-contract fill."""
    tape = [_trade("2026-11-27T12:00:00Z", 0.47)]           # 10 contracts
    when, size = E.fill_from_tape(_order(), tape)
    assert size == 10.0


def test_size_is_summed_and_capped_at_the_order():
    tape = [dict(_trade("2026-11-27T12:00:00Z", 0.47), count_fp="150"),
            dict(_trade("2026-11-27T13:00:00Z", 0.46), count_fp="150")]
    assert E.fill_from_tape(_order(), tape)[1] == pytest.approx(208.3333)


def test_block_trades_and_trades_near_kickoff_do_not_count():
    tape = [dict(_trade("2026-11-27T12:00:00Z", 0.40), is_block_trade=True),
            _trade("2026-11-28T14:55:00Z", 0.40)]            # 5 min before kickoff
    assert E.fill_from_tape(_order(), tape) is None


def test_trades_before_posting_or_after_kickoff_do_not_count():
    trades = [_trade("2026-11-27T09:00:00Z", 0.40), _trade("2026-11-28T15:30:00Z", 0.30)]
    assert E.fill_from_tape(_order(), trades) is None


def test_a_no_order_reads_the_no_price():
    o = _order(selection="not_home", limit=0.50)
    assert E.fill_from_tape(o, [_trade("2026-11-27T12:00:00Z", yes=0.45)]) is None  # NO 0.55
    assert E.fill_from_tape(o, [_trade("2026-11-27T12:00:00Z", yes=0.52)]) is not None


def test_btts_derived_fair_carries_the_derivation_penalty_like_arm_b():
    """Review: E rested a BTTS order at 0.49 that B's 2% bar (with penalty) refuses."""
    from src.market.edge import DERIVATION_PENALTY
    assert E.limit_price(fair=0.52, bid=0.48, ask=0.53) == 0.49
    # With the penalty E rests a cent lower, where the edge net of penalty and
    # maker fee clears 2% again, exactly B's bar.
    price = E.limit_price(fair=0.52, bid=0.48, ask=0.53, penalty=DERIVATION_PENALTY)
    assert price == 0.48
    assert 0.52 - price - DERIVATION_PENALTY - maker_fee_as_fraction_of_payout(price) >= 0.02


# --- resolution -----------------------------------------------------------------

AFTER = datetime(2026, 11, 29, tzinfo=timezone.utc)


def test_filled_order_becomes_a_bet_at_the_limit_price():
    book = {"bankroll": 9900.0, "active_bets": [], "active_orders": [_order()]}
    tape = [dict(_trade("2026-11-27T12:00:00Z", 0.46), count_fp="500")]
    out = E.resolve_orders(book, lambda *a: tape, now=AFTER)
    assert len(out["filled"]) == 1 and book["active_orders"] == []
    [bet] = book["active_bets"]
    assert bet["price"] == 0.48 and bet["order_type"] == "maker" and bet["stake"] == 100.0
    assert book["bankroll"] == 9900.0          # the stake stays committed to the bet


def test_partial_fill_books_the_traded_size_and_refunds_the_rest():
    book = {"bankroll": 9900.0, "active_bets": [], "active_orders": [_order()]}
    tape = [dict(_trade("2026-11-27T12:00:00Z", 0.46), count_fp="50")]
    out = E.resolve_orders(book, lambda *a: tape, now=AFTER)
    [bet] = book["active_bets"]
    assert bet["stake"] == 24.0 and bet["fill_contracts"] == 50.0      # 50 x 0.48
    assert book["bankroll"] == 9976.0 and out["filled"][0]["status"] == "PARTIAL"


def test_a_sliver_of_a_fill_is_treated_as_unfilled():
    book = {"bankroll": 9900.0, "active_bets": [], "active_orders": [_order()]}
    tape = [dict(_trade("2026-11-27T12:00:00Z", 0.46), count_fp="0.63")]
    E.resolve_orders(book, lambda *a: tape, now=AFTER)
    assert book["active_bets"] == [] and book["bankroll"] == 10000.0


def test_postponed_fixture_refunds_a_resting_order():
    ledger.place_order("E_maker_flat", _order())
    out = ledger.void_fixture("arsenal", "chelsea", "postponed")
    s = ledger.load_state()["arms"]["E_maker_flat"]
    assert s["bankroll"] == 10_000.0 and s["active_orders"] == []
    assert out[0]["order"]["status"] == "VOID"


def test_order_without_a_kickoff_is_never_planned():
    mk = [{"home": "arsenal", "away": "chelsea", "market": "1x2", "selection": "home",
           "ask": 0.50, "bid": 0.47, "ticker": "T", "league": "epl", "kickoff": None}]
    fair = {("arsenal", "chelsea"): {"1x2": {"home": 0.55, "draw": 0.25, "away": 0.20}}}
    book = {"bankroll": 10000.0, "starting_bankroll": 10000.0, "active_bets": [],
            "active_orders": []}
    assert E.plan_orders(mk, fair, book) == []


def test_unfilled_order_is_refunded_and_recorded():
    book = {"bankroll": 9900.0, "active_bets": [], "active_orders": [_order()]}
    out = E.resolve_orders(book, lambda *a: [], now=AFTER)
    assert len(out["unfilled"]) == 1 and book["bankroll"] == 10000.0
    assert book["order_history"][0]["status"] == "UNFILLED" and book["active_bets"] == []


def test_order_before_kickoff_is_left_alone():
    book = {"bankroll": 9900.0, "active_bets": [], "active_orders": [_order()]}
    E.resolve_orders(book, lambda *a: pytest.fail("tape read early"),
                     now=datetime(2026, 11, 28, 14, tzinfo=timezone.utc))
    assert len(book["active_orders"]) == 1


def test_unreadable_tape_keeps_the_order_open():
    book = {"bankroll": 9900.0, "active_bets": [], "active_orders": [_order()]}

    def boom(*a):
        raise RuntimeError("503")
    out = E.resolve_orders(book, boom, now=AFTER)
    assert out["errors"] and len(book["active_orders"]) == 1 and book["bankroll"] == 9900.0


# --- ledger ---------------------------------------------------------------------

def test_v3_ledger_migrates_without_touching_existing_arms():
    s = ledger.new_state()
    v3 = copy.deepcopy(s)
    v3["schema_version"] = 3
    del v3["arms"]["E_maker_flat"], v3["arms"]["F_maker_reprice"]
    for book in v3["arms"].values():
        del book["active_orders"], book["order_history"]
    v3["arms"]["C_model_kelly"]["bankroll"] = 4307.99
    with open(ledger.LEDGER_PATH, "w") as f:
        json.dump(v3, f)
    s = ledger.load_state()
    assert s["schema_version"] == ledger.SCHEMA_VERSION
    assert s["arms"]["E_maker_flat"]["bankroll"] == 10_000.0
    assert s["arms"]["C_model_kelly"]["bankroll"] == 4307.99
    assert s["arms"]["F_maker_reprice"]["bankroll"] == 10_000.0
    assert [m["from"] for m in s["migrations"][-2:]] == [3, 4]


def test_place_order_holds_the_stake_and_counts_as_exposure():
    ledger.place_order("E_maker_flat", _order())
    s = ledger.arm_summary("E_maker_flat")
    assert s["bankroll"] == 9900.0 and s["exposure"] == 100.0 and s["open_orders"] == 1


def test_closing_price_is_stamped_on_a_resting_order():
    state = ledger.load_state()
    state["arms"]["E_maker_flat"]["active_orders"].append(_order())
    key = ledger.closing_price_key("arsenal", "chelsea", "1x2", "home")
    ledger.record_closing_prices({key: 0.51}, state=state, bids={key: 0.49},
                                 now=datetime(2026, 11, 28, 14, 40, tzinfo=timezone.utc))
    o = state["arms"]["E_maker_flat"]["active_orders"][0]
    assert o["closing_price"] == 0.51 and o["closing_bid"] == 0.49


def test_closer_watches_resting_orders():
    state = {"arms": {"E_maker_flat": {"active_orders": [_order()]}}}
    assert len(held_kickoffs(state)) == 1


def test_plan_skips_markets_already_held_as_orders():
    mk = [{"home": "arsenal", "away": "chelsea", "market": "1x2", "selection": "home",
           "ask": 0.50, "bid": 0.47, "ticker": "T", "league": "epl",
           "kickoff": "2026-11-28T15:00:00Z"}]
    fair = {("arsenal", "chelsea"): {"1x2": {"home": 0.55, "draw": 0.25, "away": 0.20}}}
    book = {"bankroll": 10000.0, "starting_bankroll": 10000.0, "active_bets": [],
            "active_orders": []}
    [plan] = E.plan_orders(mk, fair, book)
    assert plan["order"]["limit"] == 0.48 and plan["order"]["stake"] == 100.0
    book["active_orders"].append(plan["order"])
    assert E.plan_orders(mk, fair, book) == []


# --- arm F: repricing -----------------------------------------------------------

NOW = datetime(2026, 11, 27, 18, tzinfo=timezone.utc)
TICK = "KXEPLGAME-26NOV28ARSCHE-ARS"


def _live(fair, bid, ask, **kw):
    mk = {"home": "arsenal", "away": "chelsea", "market": "1x2", "selection": "home",
          "ask": ask, "bid": bid, "ticker": TICK, "league": "epl",
          "kickoff": "2026-11-28T15:00:00Z"}
    mk.update(kw)
    rest = (1 - fair) / 2
    return [mk], {("arsenal", "chelsea"): {"1x2": {"home": fair, "draw": rest, "away": rest}}}


def _book(**kw):
    return {"bankroll": 9900.0, "starting_bankroll": 10000.0, "active_bets": [],
            "active_orders": [_order(**kw)], "order_history": []}


def _equity(book):
    return round(book["bankroll"] + sum(b["stake"] for b in book["active_bets"])
                 + sum(o["stake"] for o in book["active_orders"]), 2)


def _no_tape(*a):
    pytest.fail("the tape should not be needed")


def test_an_order_still_at_the_right_price_is_left_alone():
    book = _book()
    before = copy.deepcopy(book)
    out = E.reprice_orders(book, *_live(0.52, 0.47, 0.50), _no_tape, now=NOW)
    assert out["kept"] == 1 and book == before


def test_an_order_moves_when_fair_value_falls():
    book = _book()
    out = E.reprice_orders(book, *_live(0.49, 0.45, 0.48), lambda *a: [], now=NOW)
    [o] = book["active_orders"]
    assert out["repriced"] == 1 and o["limit"] == E.limit_price(0.49, 0.45, 0.48) < 0.48
    assert o["posted_utc"] == NOW.isoformat() and o["contracts"] == round(100 / o["limit"], 4)
    assert o["first_posted_utc"] == "2026-11-27T10:00:00+00:00"
    assert book["order_history"][0]["status"] == "REPRICED" and _equity(book) == 10000.0


def test_an_order_is_cancelled_when_nothing_would_be_posted():
    book = _book()
    # Fair far below the limit, and no price inside the bounds clears the bar.
    out = E.reprice_orders(book, *_live(0.06, 0.03, 0.05), lambda *a: [], now=NOW)
    assert out["cancelled"] == 1 and book["active_orders"] == []
    assert book["bankroll"] == 10000.0 and book["order_history"][0]["status"] == "CANCELLED"


def test_a_tight_spread_alone_does_not_cancel_an_order_that_still_clears():
    book = _book()
    # bid+1c would cross the ask, so E would post nothing new, but 0.48 still clears.
    out = E.reprice_orders(book, *_live(0.60, 0.49, 0.50), _no_tape, now=NOW)
    assert out["kept"] == 1 and book["active_orders"][0]["limit"] == 0.48


def test_a_fill_before_the_reprice_is_kept_not_erased():
    """The point of reading the tape first: a stale order that was hit stays hit."""
    book = _book()
    tape = [dict(_trade("2026-11-27T12:00:00Z", 0.46), count_fp="500")]
    out = E.reprice_orders(book, *_live(0.44, 0.40, 0.43), lambda *a: tape, now=NOW)
    [bet] = book["active_bets"]
    assert out["filled"] == 1 and bet["price"] == 0.48 and bet["stake"] == 100.0
    assert book["active_orders"] == [] and _equity(book) == 10000.0
    assert book["order_history"][0]["status"] == "FILLED"


def test_a_partial_fill_is_booked_and_only_the_rest_moves():
    book = _book()
    tape = [dict(_trade("2026-11-27T12:00:00Z", 0.46), count_fp="50")]
    E.reprice_orders(book, *_live(0.49, 0.45, 0.48), lambda *a: tape, now=NOW)
    assert book["active_bets"][0]["stake"] == 24.0
    assert book["active_orders"][0]["stake"] == 76.0 and _equity(book) == 10000.0


def test_trades_from_before_a_reprice_cannot_fill_the_new_order():
    book = _book()
    E.reprice_orders(book, *_live(0.49, 0.45, 0.48), lambda *a: [], now=NOW)
    assert E.fill_from_tape(book["active_orders"][0], [_trade("2026-11-27T12:00:00Z", 0.30)]) is None


def test_no_fair_value_an_unreadable_tape_or_a_late_run_leaves_the_order_resting():
    def boom(*a):
        raise RuntimeError("503")
    book = _book()
    before = copy.deepcopy(book["active_orders"])
    assert E.reprice_orders(book, [], {}, _no_tape, now=NOW)["unpriced"] == 1
    assert E.reprice_orders(book, *_live(0.44, 0.40, 0.43), boom, now=NOW)["errors"]
    late = datetime(2026, 11, 28, 14, 55, tzinfo=timezone.utc)
    E.reprice_orders(book, *_live(0.44, 0.40, 0.43), _no_tape, now=late)
    assert book["active_orders"] == before and book["bankroll"] == 9900.0


def test_an_earlier_kickoff_in_the_feed_also_stops_a_reprice():
    book = _book()
    live = _live(0.44, 0.40, 0.43, kickoff="2026-11-27T17:30:00Z")
    E.reprice_orders(book, *live, _no_tape, now=NOW)
    assert book["active_orders"][0]["limit"] == 0.48
    # Review: the order went on filling from in-play trades up to the old kickoff.
    in_play = [dict(_trade("2026-11-27T17:45:00Z", 0.20), count_fp="500")]
    out = E.resolve_orders(book, lambda *a: in_play, now=AFTER)
    assert len(out["unfilled"]) == 1 and book["bankroll"] == 10000.0


def test_a_kept_order_still_learns_of_an_earlier_kickoff():
    book = _book()
    live = _live(0.52, 0.47, 0.50, kickoff="2026-11-28T14:00:00Z")
    assert E.reprice_orders(book, *live, _no_tape, now=NOW)["kept"] == 1
    assert book["active_orders"][0]["kickoff"].startswith("2026-11-28T14:00")


def test_every_trade_belongs_to_exactly_one_side_of_a_replacement():
    """Review: the tape was cut at whole seconds, so a print could count twice or never."""
    at = datetime(2026, 11, 27, 18, 0, 0, 500000, tzinfo=timezone.utc)
    tape = [dict(_trade("2026-11-27T18:00:00.300Z", 0.30), count_fp="10"),
            dict(_trade("2026-11-27T18:00:00.700Z", 0.30), count_fp="20")]
    book = _book()
    E.reprice_orders(book, *_live(0.49, 0.45, 0.48), lambda *a: tape, now=at)
    assert book["active_bets"][0]["fill_contracts"] == 10.0
    assert E.fill_from_tape(book["active_orders"][0], tape)[1] == 20.0


def test_an_unreadable_trade_leaves_the_order_open_rather_than_unfilled():
    bad = [{"created_time": "2026-11-27T12:00:00Z", "price": 46}]       # renamed fields
    book = _book()
    assert E.reprice_orders(book, *_live(0.44, 0.40, 0.43), lambda *a: bad, now=NOW)["errors"]
    assert E.resolve_orders(book, lambda *a: bad, now=AFTER)["errors"]
    assert len(book["active_orders"]) == 1 and book["bankroll"] == 9900.0


def test_partial_fills_count_as_fills_in_the_summary():
    state = ledger.load_state()
    state["arms"]["E_maker_flat"]["order_history"] = [{"status": s} for s in
                                                       ("FILLED", "PARTIAL", "UNFILLED")]
    s = ledger.arm_summary("E_maker_flat", state)
    assert s["orders_filled"] == 2 and s["orders_partial"] == 1 and s["orders_unfilled"] == 1
