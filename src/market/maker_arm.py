"""
Arm E: rest a limit order below fair value instead of paying the ask.

Arms A and B buy at the ask, and the ask is where the edge goes: across 1,356
priced markets the median Kalshi ask sat 2-4c worse than the de-vigged sharp
line. Bürgi, Deng & Whelan ("Makers and Takers", CEPR DP20631) find Kalshi
takers lose ~32% on average against ~10% for makers. Arm E tests whether
POSTING the price, rather than taking it, turns the same sharp-anchored view
into positive CLV.

E differs from B in exactly one variable. Same sharp fair value, same 2% net
bar, same flat 1% of the starting bankroll; only the execution changes:

  * the order rests at L = min(best bid + 1c, fair - maker fee - 2c), floored
    to the cent, and only if L is strictly below the ask (otherwise it would
    cross the spread and be a taker trade);
  * it lives until kickoff, holding its stake as collateral, as a real resting
    order would;
  * it fills only from trades on our side of the contract at a price STRICTLY
    BELOW L between posting and kickoff (agreed 2026-11-22), and only for as
    many contracts as those trades add up to. Someone dealing below our bid
    means our order, resting at a better price, would have been matched first,
    whatever our queue position, but only for the size that traded. Trades AT
    L are ignored (others may have been ahead of us), as are block trades and
    trades in the last FILL_CUTOFF before the estimated kickoff;
  * a filled order becomes an ordinary bet at price L and settles like any
    other; a partial fill becomes a smaller bet and refunds the rest; an
    unfilled order is refunded and excluded from every metric.

CLV caveat: a bet's closing_price is the closing ASK, and E enters at or below
the bid, so E's ask-based CLV builds in about half the spread. Compare E with
B on clv_mid_pts (against the closing midpoint) only; the dashboard marks E's
ask-based CLV as not comparable.

Fills are judged at settle time, after kickoff, from the tape, so they cost no
Odds API credits. Fees: Kalshi's maker coefficient is 0.0175 (a quarter of the
0.07 taker rate) on series listed with maker fees, which includes every *GAME
series; it is applied to every market here, which overstates E's cost on the
totals/BTTS series that charge makers nothing. Like every other arm, realised
P&L does not deduct fees; the estimate is recorded on each bet.

Arm F (joined 2026-12-22) is E with one change: its orders do not rest
untouched. E leaves an order at the price it was posted for up to a week, so it
tends to fill when the market has moved against it: E's first 135 orders filled
14 times at an average of a point worse than the closing midpoint, while the
unfilled ones closed about four points above the limit. F asks on every run
that has fresh sharp prices, "what would arm E post right now?", and moves,
keeps or cancels each order to match. Its rules, fixed before its first order:

  * same signal, bar, stake, one-order-per-market rule and fill rule as E, and
    it opens new orders only when E does, in a stake run;
  * reprice_orders runs in every stake run, every scheduled snapshot and every
    near-kickoff pricing run, over the fixtures that run has a sharp price for;
  * an order whose limit equals E's current price is left alone. If E's current
    price differs, the order is replaced at it. If E would post nothing, the
    order is cancelled when its limit no longer clears the 2% bar, and kept
    when it still does (the spread is just too tight for a new order to rest);
  * before an order is moved or cancelled the tape since posting is read, and
    whatever had already filled becomes a bet at the old price. A stale order
    that was hit cannot be un-hit;
  * nothing is touched without a fresh fair value, a readable tape and more than
    FILL_CUTOFF to kickoff. In those cases the order rests, exactly as E's does.

Compare F with E only on orders posted from F's start onward. One small asymmetry:
fills under $1 are ignored per order (MIN_FILL_DOLLARS), and each replacement is a
new order, so F can drop up to a dollar of fills per move where E would add them up.
"""
import math
from datetime import datetime, timedelta, timezone

from src.market.edge import build_opportunities
from src.market.fees import maker_fee_as_fraction_of_payout
from src.market.grading import Bet, is_no_side

MIN_EDGE = 0.02
FLAT_FRACTION = 0.01
MAX_ORDERS = 12
MIN_PRICE, MAX_PRICE = 0.05, 0.95          # same price bounds as filter_bettable

#: Trades in the last minutes before the ESTIMATED kickoff do not count. Kickoff
#: is derived from Kalshi's resolution time (kalshi_markets.kickoff_from); if
#: that estimate ever runs late, in-play trades on a position that has just gone
#: bad would otherwise read as fills — the most adverse trades there are.
FILL_CUTOFF = timedelta(minutes=10)

#: A partial fill smaller than this is treated as no fill and refunded.
MIN_FILL_DOLLARS = 1.0


def _floor_cent(x: float) -> float:
    return math.floor(x * 100.0 + 1e-9) / 100.0


def max_price(fair: float, penalty: float = 0.0) -> float:
    """
    The highest price that still clears the bar after the maker fee. The fee
    depends on the price, so step down a cent at a time from the naive cap.
    """
    cap = _floor_cent(fair - penalty - MIN_EDGE)
    while (cap >= MIN_PRICE
           and fair - cap - penalty - maker_fee_as_fraction_of_payout(cap) < MIN_EDGE):
        cap = round(cap - 0.01, 2)
    return cap


def limit_price(fair: float, bid, ask: float, penalty: float = 0.0):
    """
    The price E would rest at, or None when no price both clears the bar and rests.

    `penalty` is the opportunity's derivation penalty (edge.DERIVATION_PENALTY
    for BTTS solved from 1X2 + totals), so E clears exactly the bar arm B does.
    It was missing until review: E then rested BTTS orders B would refuse.
    """
    cap = max_price(fair, penalty)
    price = cap if not bid else min(cap, _floor_cent(bid + 0.01))
    if price < MIN_PRICE or price > MAX_PRICE or price >= ask - 1e-9:
        return None
    return round(price, 2)


def plan_orders(kalshi_markets: list, fair_by_fixture: dict, book: dict) -> list:
    """This run's orders for arm E or F: [{order: dict}]. Writes nothing."""
    opps = build_opportunities(kalshi_markets, fair_by_fixture, allow_model_priced=False)
    candidates = []
    for o in opps:
        # No ticker: no tape to judge a fill by. No kickoff: no end to the
        # order's life, so it would hold its stake forever.
        if not o.ticker or not _ts(o.kickoff):
            continue
        price = limit_price(o.fair_prob, o.bid, o.ask, o.derivation_penalty)
        if price is None:
            continue
        edge = (o.fair_prob - price - o.derivation_penalty
                - maker_fee_as_fraction_of_payout(price))
        candidates.append((edge, price, o))

    # One order per fixture and market, keeping the best edge, and never a
    # market this arm already holds as an order or as a filled bet.
    held = {(r.get("home"), r.get("away"), r.get("market"))
            for r in book.get("active_bets", []) + book.get("active_orders", [])}
    best = {}
    for edge, price, o in sorted(candidates, key=lambda c: c[0], reverse=True):
        key = (o.home, o.away, o.market)
        if key in held:
            continue
        best.setdefault(key, (edge, price, o))

    stake = round(book["starting_bankroll"] * FLAT_FRACTION, 2)
    plans, running = [], book["bankroll"]
    now = datetime.now(timezone.utc).isoformat()
    for edge, price, o in sorted(best.values(), key=lambda c: c[0], reverse=True)[:MAX_ORDERS]:
        if stake > running:
            break
        running = round(running - stake, 2)
        plans.append({"order": {
            "market": o.market, "selection": o.selection, "home": o.home, "away": o.away,
            "line": o.line, "league": o.league, "kickoff": o.kickoff, "ticker": o.ticker,
            "stake": stake, "limit": price, "contracts": round(stake / price, 4),
            "fair_prob": o.fair_prob, "fair_source": o.fair_source,
            "net_edge": round(edge, 5),
            "quoted_bid": o.bid, "quoted_ask": o.ask, "planned_utc": now,
            "label": Bet(market=o.market, selection=o.selection, home=o.home, away=o.away,
                         stake=stake, price=price, line=o.line).label,
        }})
    return plans


def _ts(raw):
    try:
        t = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def fill_from_tape(order: dict, trades: list, until: datetime = None):
    """
    How much of the order the tape proves filled: (first_fill_time, contracts), or None.

    Only trades on OUR side of the contract (the YES price for a YES order, the
    NO price for a NO order), STRICTLY below the limit, after posting and more
    than FILL_CUTOFF before kickoff, count. Their sizes are summed: a trade
    through our price proves our resting order was matched for at most the
    contracts that traded, not for all of it. Review found one 0.63-contract
    print being booked as a full 370-contract fill. Block trades are excluded;
    they are negotiated off the book and prove nothing about it.

    `until` ends the order's life early (arm F replacing it at that instant):
    trades from then on belong to the replacement, so each counts exactly once.
    A record that cannot be read raises rather than being skipped, because
    skipping it would report "no fill" for an order that may have been hit.
    """
    side_key = "no_price_dollars" if is_no_side(order["selection"]) else "yes_price_dollars"
    posted, kickoff = _ts(order.get("posted_utc")), _ts(order.get("kickoff"))
    if posted is None or kickoff is None:
        return None
    end = kickoff - FILL_CUTOFF
    if until is not None:
        end = min(end, until)
    first, size = None, 0.0
    for t in trades:
        if t.get("is_block_trade"):
            continue
        when = _ts(t.get("created_time"))
        try:
            px = float(t.get(side_key))
            n = float(t.get("count_fp") or t.get("count") or 0)
        except (TypeError, ValueError):
            when = None
        if when is None:
            raise ValueError(f"unreadable trade record: {str(t)[:120]}")
        if not (posted <= when < end) or px >= float(order["limit"]) - 1e-9:
            continue
        size += n
        first = when if first is None else min(first, when)
    if first is None or size <= 0:
        return None
    return first, min(size, float(order["contracts"]))


def _book_fill(book: dict, order: dict, fill: tuple) -> float:
    """Adds the proven part of an order to the book as a bet. Returns its stake."""
    limit, contracts = float(order["limit"]), round(fill[1], 4)
    stake = round(fill[1] * limit, 2)
    bet = Bet(market=order["market"], selection=order["selection"],
              home=order["home"], away=order["away"], stake=stake,
              price=limit, line=order.get("line"),
              league=order.get("league"), kickoff=order.get("kickoff"),
              fair_prob=order.get("fair_prob"),
              closing_price=order.get("closing_price"),
              quoted_ask=order.get("quoted_ask"),
              fill_contracts=contracts).to_dict()
    bet.update(placed_utc=order["posted_utc"], filled_utc=fill[0].isoformat(),
               order_type="maker", order_contracts=order["contracts"],
               closing_bid=order.get("closing_bid"),
               closing_seen_utc=order.get("closing_seen_utc"),
               maker_fee_est=round(maker_fee_as_fraction_of_payout(limit)
                                   * contracts, 4))
    book["active_bets"].append(bet)
    return stake


def _fill_dollars(order: dict, fill) -> float:
    """What a fill is worth in stake, or 0.0 when it is absent or a sliver."""
    if not fill:
        return 0.0
    dollars = round(fill[1] * float(order["limit"]), 2)
    return dollars if dollars >= MIN_FILL_DOLLARS else 0.0


def resolve_orders(book: dict, fetch_trades, now: datetime = None) -> dict:
    """
    Turns every order whose fixture has kicked off into a bet, a partial bet, or a refund.

    `fetch_trades(ticker, min_ts, max_ts)` returns the tape for one market. An
    order whose tape cannot be read stays open and is reported, never guessed.
    A partial fill becomes a bet for the filled contracts and refunds the rest.
    Returns {"filled": [...], "unfilled": [...], "errors": [...]}.
    """
    now = now or datetime.now(timezone.utc)
    out = {"filled": [], "unfilled": [], "errors": []}
    still = []
    for order in book.get("active_orders", []):
        ko = _ts(order.get("kickoff"))
        if ko is None or now < ko:
            still.append(order)
            continue
        try:
            trades = fetch_trades(order["ticker"], _ts(order["posted_utc"]), ko)
            fill = fill_from_tape(order, trades)
        except Exception as exc:                                  # noqa: BLE001
            out["errors"].append(f"{order.get('label')}: {type(exc).__name__}: {exc}")
            still.append(order)
            continue
        resolved = dict(order, resolved_utc=now.isoformat())
        if _fill_dollars(order, fill):
            filled_stake = _book_fill(book, order, fill)
            # Refund whatever the tape did not prove filled.
            refund = round(float(order["stake"]) - filled_stake, 2)
            if refund > 0:
                book["bankroll"] = round(book["bankroll"] + refund, 2)
            resolved.update(status="FILLED" if refund <= 0 else "PARTIAL",
                            filled_contracts=round(fill[1], 4), filled_stake=filled_stake)
            out["filled"].append(resolved)
        else:
            book["bankroll"] = round(book["bankroll"] + float(order["stake"]), 2)
            resolved["status"] = "UNFILLED"
            out["unfilled"].append(resolved)
        book.setdefault("order_history", []).append(resolved)
    book["active_orders"] = still
    return out


def reprice_orders(book: dict, kalshi_markets: list, fair_by_fixture: dict,
                   fetch_trades, now: datetime = None) -> dict:
    """
    Arm F only: moves, keeps or cancels each resting order against fresh prices.

    See the module docstring for the rule. Never opens a position in a market
    the arm was not already in, and never discards a fill: the tape from posting
    to now is read before an order is touched, and an order whose tape cannot be
    read is left resting and reported.

    Returns counts of what happened plus an `errors` list.
    """
    now = now or datetime.now(timezone.utc)
    out = {"kept": 0, "repriced": 0, "cancelled": 0, "filled": 0, "unpriced": 0, "errors": []}
    live = {_order_key(vars(o)): o for o in
            build_opportunities(kalshi_markets, fair_by_fixture, allow_model_priced=False)}
    still = []
    for order in book.get("active_orders", []):
        ko, o = _ts(order.get("kickoff")), live.get(_order_key(order))
        fresh_ko = _ts(o.kickoff) if o else None
        starts = min([k for k in (ko, fresh_ko) if k], default=None)
        if starts and ko and starts < ko:
            # Kept whatever happens next: settle reads the tape up to the stored
            # kickoff, and trades after the real one are in-play, not fills.
            order = dict(order, kickoff=starts.isoformat())
        if starts is None or now >= starts - FILL_CUTOFF:
            still.append(order)              # too late to touch: settle resolves it
            continue
        if o is None:
            out["unpriced"] += 1
            still.append(order)
            continue

        limit = float(order["limit"])
        target = limit_price(o.fair_prob, o.bid, o.ask, o.derivation_penalty)
        clears = limit <= max_price(o.fair_prob, o.derivation_penalty) + 1e-9
        if (target is None and clears) or (target is not None and abs(target - limit) < 1e-9):
            out["kept"] += 1
            still.append(order)
            continue

        try:
            trades = fetch_trades(order["ticker"], _ts(order["posted_utc"]), now)
            fill = fill_from_tape(order, trades, until=now)
        except Exception as exc:                                  # noqa: BLE001
            out["errors"].append(f"{order.get('label')}: {type(exc).__name__}: {exc}")
            still.append(order)
            continue
        closed = dict(order, resolved_utc=now.isoformat())
        left = float(order["stake"])
        if _fill_dollars(order, fill):
            filled_stake = _book_fill(book, order, fill)
            left = round(left - filled_stake, 2)
            closed.update(filled_contracts=round(fill[1], 4), filled_stake=filled_stake)
            out["filled"] += 1

        if target is None or left < MIN_FILL_DOLLARS:
            if left > 0:
                book["bankroll"] = round(book["bankroll"] + left, 2)
            if "filled_stake" in closed:
                closed["status"] = "FILLED" if left <= 0 else "PARTIAL"
            else:
                closed["status"] = "CANCELLED"
            if target is None:
                out["cancelled"] += 1
        else:
            # The collateral carries over, so the bankroll does not move.
            closed["status"] = "PARTIAL" if "filled_stake" in closed else "REPRICED"
            edge = (o.fair_prob - target - o.derivation_penalty
                    - maker_fee_as_fraction_of_payout(target))
            still.append(dict(
                order, limit=target, stake=left, contracts=round(left / target, 4),
                fair_prob=o.fair_prob, fair_source=o.fair_source, net_edge=round(edge, 5),
                quoted_bid=o.bid, quoted_ask=o.ask, kickoff=o.kickoff or order["kickoff"],
                posted_utc=now.isoformat(), reprices=int(order.get("reprices") or 0) + 1,
                first_posted_utc=order.get("first_posted_utc") or order["posted_utc"]))
            out["repriced"] += 1
        book.setdefault("order_history", []).append(closed)
    book["active_orders"] = still
    return out


def _order_key(r: dict) -> tuple:
    """One contract side: the ticker names the market and line, the selection the side."""
    return r.get("ticker"), r.get("selection")
