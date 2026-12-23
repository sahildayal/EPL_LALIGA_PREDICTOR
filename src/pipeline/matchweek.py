"""
The three matchweek jobs.

    Friday   collect -> price -> stake -> log
    Sat/Sun  read-only price snapshot (CLV capture)
    Monday   settle -> void -> score -> report

**Fail closed.** If any required data source is unavailable, we place zero bets,
log the reason and exit non-zero. A missed matchweek costs a little sample size;
betting on stale or partial prices costs money and corrupts the experiment that
the whole season exists to run. There is no "bet the half we could price" path.
"""
import copy
import json
import math
import os
import re
import time
import traceback
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from src.data.canonical_teams import canonical
from src.data import odds_api
from src.data.odds_api import fetch_fair_prices, OddsUnavailable
from src.market import arms as arms_mod
from src.market import ledger
from src.market import shadow
from src.market.maker_arm import reprice_orders, resolve_orders
from src.market.grading import MARKET_1X2, MARKET_TOTALS, MARKET_BTTS, is_no_side
from src.market.edge import Opportunity
from src.market.kalshi_client import KalshiClient, KalshiUnavailable
from src.models.implied_goals import derive_markets
from src.pipeline import kalshi_markets as km

LOG_DIR = Path("data/processed/matchweek_logs")
LEAGUES = ("epl", "laliga")

# Only bet fixtures kicking off before the NEXT stake run.
#
# Kalshi lists fixtures roughly two weeks ahead, so without this a Friday run
# stakes matches up to 14 days out and the following Friday stakes several of
# them again — double exposure on one outcome, silently doubling the per-fixture
# cap. Seven days is exactly the gap between scheduled runs, so each fixture
# falls inside exactly one window.
#
# Eight days would NOT be safe: Friday + 8 reaches into the next Friday's
# window, and the Friday/Saturday fixtures in the overlap would be bet twice.
#
# It also keeps CLV meaningful. Closing prices are captured by the weekend
# snapshot jobs, so a bet placed 14 days early would be compared against a
# "closing" price a fortnight later, measuring something quite different from a
# bet placed two days out.
BET_WINDOW_DAYS = 7


class PipelineAborted(RuntimeError):
    """Raised when required data is missing. No bets are placed."""


@dataclass
class RunReport:
    job: str
    started_utc: str
    ok: bool = False
    errors: list = field(default_factory=list)
    details: dict = field(default_factory=dict)

    def write(self):
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        stamp = self.started_utc.replace(":", "").replace("-", "")[:15]
        path = LOG_DIR / f"{stamp}_{self.job}.json"
        path.write_text(json.dumps(self.__dict__, indent=2, default=str))
        return path


def _now():
    return datetime.now(timezone.utc).isoformat()


# --- Data collection ---------------------------------------------------------

def _fetch_kalshi_once(client) -> tuple:
    """One pass over every series ticker. Returns (raw_markets, per_ticker_counts)."""
    raw, per_ticker = [], {}
    for ticker in km.all_series_tickers():
        try:
            resp = client._request(
                "GET", "/trade-api/v2/markets",
                params={"series_ticker": ticker, "status": "open", "limit": 200})
        except Exception as exc:
            raise KalshiUnavailable(f"Kalshi market fetch failed for {ticker}: {exc}") from exc
        if resp.status_code != 200:
            raise KalshiUnavailable(f"Kalshi returned {resp.status_code} for {ticker}")
        markets = resp.json().get("markets", [])
        per_ticker[ticker] = len(markets)
        for m in markets:
            m.setdefault("series_ticker", ticker)
            raw.append(m)
    return raw, per_ticker


def collect_kalshi() -> list:
    """Fetches and normalises every in-scope Kalshi market. Raises if unavailable."""
    client = KalshiClient()
    raw, per_ticker = _fetch_kalshi_once(client)
    if not raw:
        # 2026-09-04: a scheduled run aborted here with every ticker reporting
        # zero, while an unauthenticated curl of the same tickers moments
        # later returned that week's fixtures fine — a transient blip on
        # Kalshi's side (or their rate limiting), not a code or credential
        # problem, since a same-day retry succeeded cleanly. One retry after a
        # short backoff absorbs that without weakening the fail-closed
        # guarantee: a real outage or broken parser still empties the retry
        # too, and still aborts the matchweek.
        print(f"[kalshi] every series returned zero open markets on first try: "
              f"{per_ticker}. Retrying once after a short backoff.")
        time.sleep(5)
        raw, per_ticker = _fetch_kalshi_once(client)
        if not raw:
            print(f"[kalshi] still zero on retry: {per_ticker}")
    listed = km.normalise(raw)
    # Markets arrived and every one failed to parse: the signature of the
    # 2026-09-04 rules-text template change, which looked exactly like "Kalshi
    # listed no in-scope markets". Nothing arriving at all is different — that
    # is an international break or the gap between seasons — and is handled by
    # the caller as a quiet week.
    if raw and not listed:
        raise PipelineAborted(
            f"Kalshi returned {len(raw)} open market(s) ({per_ticker}) but none "
            "parsed. That is a parsing failure, not a quiet week — check the "
            "market titles/rules_primary against kalshi_markets.parse_teams.")
    return listed


def within_bet_window(markets: list, now=None, days: int = BET_WINDOW_DAYS) -> tuple:
    """
    Splits markets into (in_window, outside, undated).

    The window is half-open: `now <= kickoff < now + days`.

    Both bounds matter. The lower one excludes fixtures that have already kicked
    off — Kalshi can leave a market open into the match, and betting a game in
    progress is not the experiment we are running. The upper one is EXCLUSIVE so
    that consecutive runs cannot both claim a fixture landing exactly on the
    boundary; an inclusive bound would double-stake it.

    A market with no parseable kickoff is UNDATED and not bet. We cannot show it
    falls in exactly one window, so betting it risks the double exposure this
    window exists to prevent, and the standing rule is that an unverifiable
    input means no bet rather than a guess.
    """
    now = now or datetime.now(timezone.utc)
    horizon = now + timedelta(days=days)
    keep, outside, undated = [], [], []

    for m in markets:
        raw = m.get("kickoff")
        if not raw:
            undated.append(m)
            continue
        try:
            ko = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        except (ValueError, TypeError):
            undated.append(m)
            continue
        if ko.tzinfo is None:
            ko = ko.replace(tzinfo=timezone.utc)
        (keep if now <= ko < horizon else outside).append(m)

    return keep, outside, undated


def _ts(raw):
    if not raw:
        return None
    try:
        t = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


#: Minutes by which Kalshi-derived and bookmaker kickoffs may differ before the
#: run is flagged. Real drift should be zero; this only absorbs rounding.
KICKOFF_TOLERANCE_MIN = 30


def reconcile_kickoffs(markets: list, fair: dict) -> tuple:
    """
    Cross-checks each market's kickoff against the sharp feed's commence_time.

    Kalshi publishes a resolution time, and kickoff is derived from it by a
    fixed per-series lag (kalshi_markets.RESOLUTION_LAG_H). That lag is a
    Kalshi convention nobody promised to keep. Reading the raw resolution time
    as kickoff is how the pipeline bet on matches 46-78 minutes in, so if the
    convention ever shifts, the stake run must say so rather than quietly go
    back to betting in-play. Where the bookmakers give an earlier kickoff it
    wins — erring early only ever costs a market, erring late costs a live bet.

    Returns (markets, disagreements) where disagreements lists
    [home, away, minutes Kalshi-minus-bookmakers] for fixtures past tolerance.
    """
    out, flagged = [], {}
    for m in markets:
        key = (canonical(m["home"], strict=False), canonical(m["away"], strict=False))
        sharp = _ts((fair.get(key) or {}).get("_commence"))
        derived = _ts(m.get("kickoff"))
        if sharp and derived:
            gap = round((derived - sharp).total_seconds() / 60)
            if abs(gap) > KICKOFF_TOLERANCE_MIN:
                flagged[key] = gap
            if sharp < derived:
                m = {**m, "kickoff": sharp.isoformat().replace("+00:00", "Z")}
        out.append(m)
    return out, [[h, a, g] for (h, a), g in sorted(flagged.items())]


def _pre_kickoff(markets: list, now=None) -> list:
    """
    Markets whose fixture hasn't started, keeping only those with a parseable
    kickoff.

    Kalshi leaves a market listed after kickoff, and an in-play ask reflects
    the live score rather than the pre-match line the model priced. Mixed into
    telemetry, one goal can produce a double-digit "edge" against a stale fair
    value that has nothing to do with a real pre-kickoff mispricing.
    `_edge_distribution` on the snapshot job must only see markets this filter
    keeps, or the season's evidence on whether Kalshi ever offers 2%+
    divergence gets contaminated by in-play noise.
    """
    now = now or datetime.now(timezone.utc)
    keep = []
    for m in markets:
        raw = m.get("kickoff")
        if not raw:
            continue
        try:
            ko = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        except (ValueError, TypeError):
            continue
        if ko.tzinfo is None:
            ko = ko.replace(tzinfo=timezone.utc)
        if now <= ko:
            keep.append(m)
    return keep


def fetch_trades(client, ticker: str, min_ts, max_ts) -> list:
    """Kalshi's public trade tape for one market between two datetimes (arm E and F fills)."""
    trades, cursor = [], None
    for _ in range(50):                       # 50 pages x 1000: far beyond any market
        params = {"ticker": ticker, "limit": 1000,
                  "min_ts": int(min_ts.timestamp()), "max_ts": math.ceil(max_ts.timestamp())}
        if cursor:
            params["cursor"] = cursor
        resp = client._request("GET", "/trade-api/v2/markets/trades", params=params)
        if resp.status_code != 200:
            raise KalshiUnavailable(f"trades {ticker} returned {resp.status_code}")
        body = resp.json()
        # A 200 without the list is not an empty tape. Read as one, it would
        # turn every fill into a refund.
        if not isinstance(body.get("trades"), list):
            raise KalshiUnavailable(f"trades {ticker}: no trades list in the response")
        trades.extend(body["trades"])
        cursor = body.get("cursor")
        if not cursor:
            return trades
    raise KalshiUnavailable(f"trades {ticker}: more than 50 pages, refusing a partial tape")


def fetch_orderbook(client, ticker: str) -> dict:
    """Raw order book for one market. Raises so the caller can fail that bet closed."""
    resp = client._request("GET", f"/trade-api/v2/markets/{ticker}/orderbook",
                           params={"depth": 50})
    if resp.status_code != 200:
        raise KalshiUnavailable(f"orderbook {ticker} returned {resp.status_code}")
    return resp.json()


def reprice_at_fill(plans: dict, client=None) -> tuple:
    """
    Re-prices every planned bet at the price it could ACTUALLY have been filled
    at, and drops those that no longer clear their arm's threshold.

    The quoted ask is the price of the first contract only. Sizing at the ask and
    then recording the ask assumes infinite depth there, which is false: a live
    example wanted 979 contracts of Elche at $0.30 against 490 resting, filling
    at ~$0.3105. Booking that at $0.30 would put an unobtainable price in the
    ledger and overstate the edge by about a cent — half the 2% edge budget.

    Bets whose book cannot be read, or cannot absorb the stake, are dropped
    rather than booked at an optimistic price. Returns (plans, adjustments).
    """
    from src.market.arms import ARM_CONFIGS
    client = client or KalshiClient()
    out, notes = {}, []

    for arm, ps in plans.items():
        cfg = ARM_CONFIGS[arm]
        kept = []
        for p in ps:
            # Parlays are priced off their legs' quoted asks; walking several
            # books for one synthetic combined price is not meaningful, and the
            # combined ask is already flagged synthetic and penalised.
            if "parlay" in p:
                kept.append(p)
                continue
            # Arms E and F rest at their own limit price; nothing fills at stake time.
            if "order" in p:
                kept.append(p)
                continue

            bet, opp = p["bet"], p["opportunity"]
            if not opp.ticker:
                notes.append({"arm": arm, "bet": bet.label, "action": "dropped",
                              "reason": "no ticker, cannot verify fill price"})
                continue
            # BTTS NO, totals UNDER and the 1X2 not_* selections are NO
            # contracts; their fill is walked from the NO side of the book.
            side = "no" if is_no_side(opp.selection) else "yes"
            try:
                ladder = km.ask_ladder(fetch_orderbook(client, opp.ticker), side=side)
                fill = km.vwap_fill(ladder, bet.stake)
            except Exception as exc:
                notes.append({"arm": arm, "bet": bet.label, "action": "dropped",
                              "reason": f"orderbook unavailable: {exc}"})
                continue
            if fill is None:
                notes.append({"arm": arm, "bet": bet.label, "action": "dropped",
                              "reason": f"book too thin to fill ${bet.stake:.2f}"})
                continue

            filled = Opportunity(
                home=opp.home, away=opp.away, market=opp.market,
                selection=opp.selection, fair_prob=opp.fair_prob,
                ask=fill["vwap"], fair_source=opp.fair_source,
                league=opp.league, kickoff=opp.kickoff, line=opp.line,
                ticker=opp.ticker, sharp_book=opp.sharp_book,
                model_prob=opp.model_prob,
            )
            if filled.net_edge < cfg.min_edge:
                notes.append({
                    "arm": arm, "bet": bet.label, "action": "dropped",
                    "reason": f"edge did not survive slippage: quoted {opp.ask:.4f} "
                              f"-> fill {fill['vwap']:.4f}, net edge "
                              f"{opp.net_edge:.4f} -> {filled.net_edge:.4f}"})
                continue

            if abs(fill["vwap"] - opp.ask) > 1e-9:
                notes.append({
                    "arm": arm, "bet": bet.label, "action": "repriced",
                    "quoted": opp.ask, "fill": fill["vwap"],
                    "contracts": fill["contracts"]})
            bet.price = fill["vwap"]
            bet.fill_contracts = fill["contracts"]
            bet.quoted_ask = opp.ask
            kept.append({**p, "opportunity": filled, "fill": fill})
        out[arm] = kept

    return out, notes


def collect_fair_values(leagues=LEAGUES, force: bool = False) -> dict:
    """
    De-vigged sharp consensus per fixture, keyed (home, away).

    Raises if ANY requested league fails. Betting only the league that priced would be
    a silent partial week that looks identical to a normal one in the results.
    """
    fair = {}
    for league in leagues:
        # 'btts' is NOT a valid market on the bulk odds endpoint — requesting it
        # returns 422 and fails the entire run. It is derived below instead.
        data = fetch_fair_prices(league, markets="h2h,totals", force=force)
        for fx in data["fixtures"]:
            key = (canonical(fx["home"], strict=False), canonical(fx["away"], strict=False))
            entry = fair.setdefault(key, {})
            # The bookmakers' own kickoff — used to cross-check the one derived
            # from Kalshi's resolution time (see reconcile_kickoffs).
            if fx.get("commence_time"):
                entry["_commence"] = fx["commence_time"]
            h2h = fx["fair"].get("h2h", {})
            if h2h:
                mapped = {}
                for name, p in h2h.items():
                    if name.lower() == "draw":
                        mapped["draw"] = p
                    elif canonical(name, strict=False) == key[0]:
                        mapped["home"] = p
                    elif canonical(name, strict=False) == key[1]:
                        mapped["away"] = p
                if len(mapped) == 3:
                    entry[MARKET_1X2] = mapped
            totals_line = None
            totals = fx["fair"].get("totals", {})
            if totals:
                entry[MARKET_TOTALS] = {
                    ("over" if k.lower().startswith("over") else "under"): v
                    for k, v in totals.items()
                }
                for k in totals:
                    m = re.search(r"(\d+(?:\.\d+)?)", k)
                    if m:
                        totals_line = float(m.group(1))
                        break
                # The odds feed quotes exactly one goals line (almost always
                # 2.5). Kalshi lists several as separate markets (Over 4.5,
                # Over 5.5, ...), so build_opportunities must know which line
                # this probability is FOR — without it, a 2026-09-04 bug
                # compared Kalshi's real Over-5.5 price against the Over-2.5
                # fair probability and saw a fake 40+ point "edge".
                if totals_line is not None:
                    entry[MARKET_TOTALS]["_line"] = totals_line

            # BTTS is not served by the bulk odds endpoint, so derive it from the
            # sharp 1X2 and totals rather than falling back on our own model.
            # derive_markets returns {} unless the fit reproduces the sharp prices,
            # so a fixture we cannot price coherently is simply not bet.
            if MARKET_1X2 in entry and entry.get(MARKET_TOTALS) and totals_line:
                derived = derive_markets(entry[MARKET_1X2], entry[MARKET_TOTALS],
                                         totals_line=totals_line)
                if derived:
                    entry[MARKET_BTTS] = {"yes": derived["btts_yes"],
                                          "no": derived["btts_no"]}
                    entry["_btts_derived"] = True
                    entry["_implied_lambdas"] = (derived["lambda_home"],
                                                 derived["lambda_away"])
                    # Kept so arm D can rebuild this fixture's scoreline
                    # distribution and price same-game legs jointly rather than
                    # multiplying correlated probabilities together.
                    entry["_implied_rho"] = derived["rho"]
            entry["_book"] = fx.get("source", {}).get("h2h")
    if not fair:
        raise OddsUnavailable("No fair values could be built for any requested league.")
    return fair


def build_score_matrices(fair: dict) -> dict:
    """
    Rebuilds each fixture's fitted scoreline distribution, keyed (home, away).

    Only fixtures whose sharp 1X2 and totals were solved coherently appear here.
    Arm D refuses to price a same-game parlay without one, which is the intended
    behaviour: no matrix means no honest joint probability.
    """
    from src.models.implied_goals import score_matrix
    out = {}
    for key, entry in fair.items():
        lambdas = entry.get("_implied_lambdas")
        if not lambdas:
            continue
        out[key] = score_matrix(lambdas[0], lambdas[1],
                                entry.get("_implied_rho", -0.05))
    return out


#: Effective weighted matches at which a club's own record carries half the
#: weight against the promoted-club prior. Roughly a third of a season.
SHRINK_K = 12.0


def _shrink_to_prior(model, sub, days, fallback, k: float = SHRINK_K) -> dict:
    """
    Pulls every club's fitted attack/defence toward the promoted-club prior in
    proportion to how much evidence actually stands behind it. Returns the
    effective weighted sample per club (for logging).

    Without this the fit is unusable for a club that has just come up. The decay
    is a 365-day halflife, so a promoted side's last top-flight season — often
    years old — carries essentially no weight, and its parameters are identified
    by that season's handful of matches alone. With three matches the likelihood
    is flat and L-BFGS-B walks the parameter to the edge of its own box: on
    2026-09-11 Hull came out of the fit with defence EXACTLY -3.000 and Coventry
    with attack EXACTLY -3.000, the bounds in DixonColes.fit. That is not an
    estimate, it is the optimiser hitting a wall, and it priced Chelsea to score
    0.088 goals at home (Under 2.5 at 92%, Hull to win at 55% against a 7% ask).

    The existing `fallback` only guarded clubs ABSENT from the index, so it
    protected a promoted club for exactly as long as it had played zero matches
    and abandoned it from the first whistle — precisely when the estimate is
    least identified. Shrinking on effective sample closes that gap with no
    cliff: at ~3 weighted matches a club sits ~80% on the prior, by ~50 (a full
    season) ~80% on its own record, so established clubs are barely touched.
    """
    import numpy as np

    w = np.exp(-model.xi * days)
    eff = {}
    for col in ("home", "away"):
        for team, weight in zip(sub[col].tolist(), w):
            eff[team] = eff.get(team, 0.0) + float(weight)

    fair_attack, fair_defence = fallback
    for team, i in model.index.items():
        n = eff.get(team, 0.0)
        lam = n / (n + k)
        model.attack[i] = lam * float(model.attack[i]) + (1.0 - lam) * fair_attack
        model.defence[i] = lam * float(model.defence[i]) + (1.0 - lam) * fair_defence
    return eff


#: A top-flight fixture's expected total goals sits near 2.7. This band is a
#: backstop for a DEGENERATE fit, not a calibration check — it only has to be
#: tight enough to catch a model that has stopped describing football at all.
#: The 2026-09-11 fit put Chelsea v Hull at 0.97 expected goals between them.
PLAUSIBLE_TOTAL_GOALS = (1.2, 5.5)


def collect_model_probs(fixture_leagues, implausible: list = None) -> dict:
    """
    Dixon-Coles probabilities for arm C, keyed (home, away).

    Takes {(home, away): league} and prices each fixture with ITS OWN league's
    model. That pairing is load-bearing, not incidental.

    An earlier version took a bare set of fixtures and, inside each league's
    pass, wrote a probability for every fixture regardless of which league it
    belonged to. La Liga is last in LEAGUES, so its pass overwrote every EPL
    fixture with an identical attack/defence fallback: five different EPL
    fixtures came out with the same home-win probability to sixteen decimal
    places. That is not a prediction, it is a league-average prior wearing the
    shape of one — and it turned a roughly-fair Kalshi ask into an apparent
    35-point edge (Hull v Manchester United: real model 0.125, overwritten
    0.466, ask 0.11). It was invisible for as long as only one league had
    fixtures in the betting window, and would have fired on the first week both
    did, which was the EPL's opening weekend.

    Arm C is a control expected to lose — walk-forward CV found no model beating
    the market in any of 32 fold-league combinations — but it must actually place
    bets for that negative result to mean anything, and they have to be the bets
    the model actually implies.
    """
    import numpy as np
    import pandas as pd
    from src.models.dixon_coles import DixonColes

    csv = Path("data/processed/matches.csv")
    if not csv.exists():
        raise PipelineAborted(f"{csv} missing; run the Phase 1 dataset build first.")
    df = pd.read_csv(csv, parse_dates=["date"])

    out = {}
    for league in LEAGUES:
        wanted = [f for f, lg in fixture_leagues.items() if lg == league]
        if not wanted:
            continue
        sub = df[df.league == league]
        if sub.empty:
            continue
        ref = sub.date.max()
        days = (ref - sub.date).dt.days.to_numpy()
        model = DixonColes(halflife_days=365).fit(
            sub.home.tolist(), sub.away.tolist(),
            sub.home_goals.to_numpy(), sub.away_goals.to_numpy(), days)

        # A promoted club with no top-flight history is priced as a weak side —
        # bottom-quintile attack, bottom-quintile defence — rather than as an
        # average one. Applied per missing team, never to a whole fixture.
        fallback = (float(np.percentile(model.attack, 20)),
                    float(np.percentile(model.defence, 80)))
        _shrink_to_prior(model, sub, days, fallback)
        for home, away in wanted:
            priors = {t: fallback for t in (home, away) if t not in model.index}
            try:
                lam, mu = model.lambdas(home, away, priors=priors)
                mk = model.market_probs(home, away, priors=priors)
            except Exception:
                continue
            # Refuse to price a fixture the model no longer describes. Shrinkage
            # above is the real defence; this catches whatever it does not.
            lo, hi = PLAUSIBLE_TOTAL_GOALS
            if not lo <= lam + mu <= hi:
                if implausible is not None:
                    implausible.append([home, away, round(float(lam + mu), 3)])
                continue
            out[(home, away)] = {
                MARKET_1X2: {"home": mk["home"], "draw": mk["draw"], "away": mk["away"]},
                # "_line": the model is only asked for the 2.5 line (see
                # DixonColes.market_probs); build_opportunities needs this to
                # refuse matching it against a Kalshi market for any other line.
                MARKET_TOTALS: {"over": mk["over_2.5"], "under": 1 - mk["over_2.5"],
                                "_line": 2.5},
                MARKET_BTTS: {"yes": mk["btts_yes"], "no": mk["btts_no"]},
            }
    return out


# --- Jobs --------------------------------------------------------------------

def _describe_plan(plan: dict) -> dict:
    """One planned wager, flattened for the run log. Singles and parlays differ."""
    if "order" in plan:
        o = plan["order"]
        return {"label": o["label"], "stake": o["stake"], "limit": o["limit"],
                "quoted_bid": o["quoted_bid"], "quoted_ask": o["quoted_ask"],
                "fair": o["fair_prob"], "net_edge": o["net_edge"], "order": True}
    if "parlay" in plan:
        p = plan["parlay"]
        return {"label": p.label, "stake": p.stake, "ask": round(p.ask, 4),
                "fair": round(p.fair_prob, 4), "net_edge": round(p.net_edge, 4),
                "legs": len(p.legs), "is_sgp": p.is_sgp,
                "joint_method": p.joint_method}
    bet, opp = plan["bet"], plan["opportunity"]
    return {"label": bet.label, "stake": bet.stake, "ask": bet.price,
            "quoted_ask": bet.quoted_ask, "fill_contracts": bet.fill_contracts,
            "fair": opp.fair_prob, "net_edge": round(opp.net_edge, 4),
            "fair_source": opp.fair_source}


def run_stake(dry_run: bool = False) -> RunReport:
    """Friday: collect, price, stake, log."""
    report = RunReport(job="stake", started_utc=_now())
    try:
        # First, and before the quiet-week return below: a week with no fixtures
        # ahead can still have missed the closes of the week behind.
        _warn_missed_closes(report)
        listed = collect_kalshi()
        markets, outside, undated = within_bet_window(listed)
        if not markets:
            # Not a failure. Either markets are listed but kick off later, or
            # Kalshi lists nothing at all yet — an international break looks
            # like one or the other, and there are about five a season.
            # Treating a legitimately quiet week as a failure fires an alert
            # each time and trains us to ignore them. It is still raised as a
            # warning so a human confirms there really are no games this week.
            #
            # The parsing failure that once looked identical — markets arriving
            # and every one being dropped — is caught in collect_kalshi and
            # still aborts. That is what "Kalshi listed no in-scope markets"
            # used to guard against, and it no longer needs zero-listed to fail
            # to do it: on 2026-09-22 that rule would have hard-failed all four
            # stake runs of the international break.
            report.details = {
                **report.details,
                "markets_listed": len(listed),
                "markets": 0,
                "bet_window_days": BET_WINDOW_DAYS,
                "skipped_outside_window": len(outside),
                "skipped_undated": len(undated),
                "dry_run": dry_run,
            }
            report.errors.append(
                f"No bets: Kalshi listed {len(listed)} market(s) and none kick off "
                f"within {BET_WINDOW_DAYS} days. Normal during an international "
                "break or out of season; if fixtures ARE scheduled this week, "
                "something upstream is wrong.")
            report.ok = True
            report.write()
            return report
        fair = collect_fair_values()
        # Re-window on the bookmakers' kickoff where it is earlier, so nothing
        # the sharp feed says has already started can be bet.
        markets, kickoff_drift = reconcile_kickoffs(markets, fair)
        markets, started, _ = within_bet_window(markets)
        # Carry each fixture's league through to the model step, so a fixture is
        # only ever priced by the model that has ratings for its clubs.
        fixture_leagues = {(m["home"], m["away"]): m["league"] for m in markets}
        fixtures = set(fixture_leagues)
        implausible_model = []
        model = collect_model_probs(fixture_leagues, implausible=implausible_model)
        matrices = build_score_matrices(fair)

        # Kalshi listed a fixture we could not attach a sharp price to.
        #
        # build_opportunities drops these silently — it looks up (home, away) in
        # the fair-value map and moves on if it misses — so a broken team-name
        # mapping produces exactly the same output as a genuinely quiet week:
        # fewer bets, no error. That is the single most plausible way this
        # pipeline could underperform all season without anyone noticing.
        unpriced = sorted(f for f in fixtures if f not in fair)
        no_matrix = sorted(f for f in fixtures if f in fair and f not in matrices)

        state = ledger.load_state()
        # Before planning, so a market arm F leaves can be re-entered this run.
        _reprice_arm_f(report, state, markets, fair)
        plans = arms_mod.plan_all(markets, fair, model, state=state,
                                  score_matrices=matrices)
        # Book every bet at the price it could actually have been filled at, not
        # at the top-of-book quote it was sized against.
        plans, fill_notes = reprice_at_fill(plans)

        report.details = {
            **report.details,
            "markets_listed": len(listed),
            "markets": len(markets),
            "bet_window_days": BET_WINDOW_DAYS,
            "skipped_outside_window": len(outside),
            "skipped_undated": len(undated),
            "fixtures": len(fixtures),
            "fair_fixtures": len(fair),
            "score_matrices": len(matrices),
            "unpriced_fixtures": [list(f) for f in unpriced],
            "fixtures_without_score_matrix": [list(f) for f in no_matrix],
            "implausible_model_fixtures": implausible_model,
            "kickoff_disagreements": kickoff_drift,
            "dropped_as_started": len(started),
            "planned": {a: len(p) for a, p in plans.items()},
            "fill_adjustments": fill_notes,
            # Reuses the fair values already built above — no extra Odds API call.
            "edge_distribution": _edge_distribution(markets, fair),
            "odds_quota_remaining": odds_api.LAST_QUOTA,
            "dry_run": dry_run,
            "bets": {a: [_describe_plan(p) for p in ps] for a, ps in plans.items()},
        }

        _record_depth(report.details["edge_distribution"].get("top", []))

        # Surfaced as warnings (exit 2), not failures: the bets we COULD price
        # are still good, and refusing the whole week over one unmappable club
        # would cost more than it saves. But it must never pass as a clean run.
        _warn_low_quota(report)
        if undated:
            report.errors.append(
                f"{len(undated)} market(s) had no parseable kickoff and were NOT bet. "
                "Without a kickoff we cannot show a fixture falls in exactly one "
                "weekly window, so betting it risks double exposure.")
        if kickoff_drift:
            report.errors.append(
                f"{len(kickoff_drift)} fixture(s) where the kickoff derived from "
                f"Kalshi's resolution time disagrees with the bookmakers' by more "
                f"than {KICKOFF_TOLERANCE_MIN} min: {kickoff_drift} "
                "([home, away, minutes Kalshi minus bookmakers]). The earlier "
                "time was used, but kalshi_markets.RESOLUTION_LAG_H may no "
                "longer match Kalshi's convention — check before the next run.")
        if implausible_model:
            report.errors.append(
                f"{len(implausible_model)} fixture(s) were NOT model-priced because the "
                f"model implied an implausible scoring rate: {implausible_model}. "
                f"A top-flight fixture sits near 2.7 expected goals; outside "
                f"{PLAUSIBLE_TOTAL_GOALS} the fit has stopped describing football — "
                "usually a club identified by too few matches. Arm C skipped them.")
        if unpriced:
            report.errors.append(
                f"{len(unpriced)} Kalshi fixture(s) had no sharp price and were "
                f"NOT bet: {[list(f) for f in unpriced]}. Usually a team-name "
                "mapping gap in canonical_teams, or an odds feed missing the fixture.")
        if no_matrix:
            report.errors.append(
                f"{len(no_matrix)} fixture(s) priced but with no score matrix, so "
                f"BTTS and same-game parlays were skipped: {[list(f) for f in no_matrix]}. "
                "Usually a missing totals line, or a solve that did not reproduce "
                "the sharp 1X2.")

        if not dry_run:
            _shadow(report, "observations",
                    lambda: shadow.record_observations(markets, fair, model, "stake"))
            _shadow(report, "lines",
                    lambda: shadow.record_lines(markets, fair, matrices, "stake"))
            placed = {a: arms_mod.place_arm(a, ps, state=state) for a, ps in plans.items()}
            ledger.save_state(state)
            report.details["placed"] = {a: len(r["placed"]) for a, r in placed.items()}

        report.ok = True
    except (KalshiUnavailable, OddsUnavailable, PipelineAborted) as exc:
        report.errors.append(f"{type(exc).__name__}: {exc}")
    except Exception as exc:
        report.errors.append(f"UNEXPECTED {type(exc).__name__}: {exc}")
        report.errors.append(traceback.format_exc())
    report.write()
    return report


def _edge_distribution(markets: list, fair: dict = None) -> dict:
    """
    Where Kalshi sits versus the sharp line right now, whether or not we bet.

    Arms A and B require a 2% net edge and the first live snapshot showed a
    maximum of 1.63% across every listed market, so they may bet rarely. The
    threshold is NOT being tuned to fix that — tuning a threshold until an arm
    starts betting measures the threshold, not the strategy. Instead the
    distribution is recorded on every run, so the question can eventually be
    answered with a month of evidence rather than one far-out reading.

    Recorded at BOTH ends of the week, because they answer different questions.
    The snapshots sample close to kickoff, where divergence is most likely. The
    Friday `stake` run samples the exact moment arms A and B decline to bet —
    without it the ledger records that they planned nothing and gives no way to
    tell "nowhere near the bar" from "missed it by a basis point", which is the
    evidence the season's A-versus-B conclusion has to rest on.

    `fair` may be passed in by a caller that has already built it, so adding
    this to `stake` costs no extra Odds API calls.

    Purely observational. Nothing here influences a bet.
    """
    try:
        from src.market.edge import build_opportunities
        fair = collect_fair_values() if fair is None else fair
        opps = build_opportunities(markets, fair)
        if not opps:
            return {"n": 0}
        edges = sorted((o.net_edge for o in opps), reverse=True)
        mid = len(edges) // 2
        best = sorted(opps, key=lambda o: o.net_edge, reverse=True)[:TOP_MARKETS]
        return {
            "n": len(edges),
            "max": round(edges[0], 4),
            "median": round(edges[mid], 4),
            "min": round(edges[-1], 4),
            "count_over": {f"{t:.3f}": sum(1 for e in edges if e >= t)
                           for t in (0.005, 0.01, 0.015, 0.02, 0.03, 0.04)},
            # Which markets, not only how far. Two snapshots read over the 2% bar
            # (2.3% on 28 Nov, 5.1% on 6 Dec 2026) and nothing recorded what they were, so
            # nobody could tell an edge from a bad quote.
            "top": [{"home": o.home, "away": o.away, "market": o.market,
                     "selection": o.selection, "line": o.line, "ticker": o.ticker,
                     "kickoff": o.kickoff, "ask": o.ask, "bid": o.bid,
                     "fair": round(o.fair_prob, 4), "fair_source": o.fair_source,
                     "book": o.sharp_book, "net_edge": round(o.net_edge, 4)} for o in best],
        }
    except Exception as exc:
        # Observational only — it must never take down the CLV capture, which is
        # the job's actual purpose.
        return {"error": f"{type(exc).__name__}: {exc}"}


#: How many of the best-priced markets each divergence reading names.
TOP_MARKETS = 5

#: A named market at or above this net edge also gets its order book read.
DEPTH_EDGE = 0.01


def _record_depth(rows: list, client=None) -> None:
    """
    Adds how much could really have been bought to each named market worth a look:
    contracts at the best ask, and the average price of a $100 fill. An edge on
    three contracts is not an edge. Never raises; an unreadable book says so.
    """
    for r in rows:
        if r["net_edge"] < DEPTH_EDGE or not r.get("ticker"):
            continue
        try:
            client = client or KalshiClient()
            ladder = km.ask_ladder(fetch_orderbook(client, r["ticker"]),
                                   side="no" if is_no_side(r["selection"]) else "yes")
            fill = km.vwap_fill(ladder, 100.0)
            r["depth"] = {"best_ask": ladder[0][0] if ladder else None,
                          "contracts_at_best": ladder[0][1] if ladder else 0,
                          "fill_100": fill["vwap"] if fill else None}
        except Exception as exc:                               # noqa: BLE001
            r["depth"] = {"error": f"{type(exc).__name__}: {exc}"}


def _reprice_arm_f(report: RunReport, state: dict, markets: list, fair: dict) -> bool:
    """
    Moves or cancels arm F's resting orders on this run's prices. True if any changed.

    Works on a copy of F's book and swaps it in only when it finishes, so a
    failure leaves F's orders resting as they were and never touches another arm.
    """
    book = state["arms"].get(arms_mod.ARM_F) or {}
    if not book.get("active_orders"):
        return False
    try:
        # The bookmakers' kickoff wins where it is earlier: a quote taken after
        # the whistle must never move an order.
        markets = reconcile_kickoffs(markets, fair)[0]
        client, trial = KalshiClient(), copy.deepcopy(book)
        # Also for orders whose market is missing here because it has already
        # started by that clock: the order must not go on filling in play.
        for order in trial["active_orders"]:
            sharp = _ts((fair.get((order["home"], order["away"])) or {}).get("_commence"))
            ko = _ts(order.get("kickoff"))
            if sharp and ko and sharp < ko:
                order["kickoff"] = sharp.isoformat()
        out = reprice_orders(trial, markets, fair, lambda t, a, b: fetch_trades(client, t, a, b))
        state["arms"][arms_mod.ARM_F] = trial
    except Exception as exc:                                   # noqa: BLE001
        report.errors.append(f"arm F orders not repriced, left resting: {type(exc).__name__}: {exc}")
        return False
    report.details["arm_f_orders"] = out
    if out["errors"]:
        report.errors.append(f"{len(out['errors'])} arm F order(s) could not be checked against "
                             f"the trade tape and were left resting: {out['errors']}")
    return trial != book


def _last_stake_run(before: datetime):
    """When the previous real stake run started, from its log."""
    for path in sorted(LOG_DIR.glob("*_stake.json"), reverse=True):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        started = _ts(data.get("started_utc"))
        if started and started < before and data.get("ok") \
                and not (data.get("details") or {}).get("dry_run"):
            return started
    return None


def _warn_missed_closes(report: RunReport) -> None:
    """
    Flags every fixture since the last stake run whose close was not captured.

    Each kickoff falls between exactly two stake runs, so it is reported once.
    """
    now = datetime.now(timezone.utc)
    since = _last_stake_run(now) or now - timedelta(days=4)
    try:
        missed = shadow.missed_closes(since, now, ledger.CLOSE_MAX_AGE)
    except Exception as exc:                                   # noqa: BLE001
        report.errors.append(f"closing-price check failed: {type(exc).__name__}: {exc}")
        return
    report.details["missed_closes"] = missed
    if missed:
        report.errors.append(
            f"{len(missed)} fixture(s) kicked off since the last stake run with no closing "
            f"price from the final hour: {missed} ([home, away, kickoff, minutes early or null]). "
            "Bets on them get no CLV. Either the closer was not running, or the fixture moved.")


def odds_credits_until_reset(now) -> int:
    """Credits the scheduled runs will spend between now and the 1st of next month."""
    first = (now.replace(day=1) + timedelta(days=32)).replace(
        day=1, hour=0, minute=0, second=0, microsecond=0)
    days = (first - now).total_seconds() / 86400
    return int(ODDS_CREDITS_PER_WEEK * days / 7 + 0.999)


#: Odds API credits a week of scheduled runs spends: 3 stakes + 6 scheduled
#: snapshots, each pricing two leagues at h2h+totals for one bookmaker group.
#: Closer-dispatched snapshots spend only what near_credits_ok calls spare.
ODDS_CREDITS_PER_WEEK = (3 + 6) * 2 * 2
CREDITS_PER_LEAGUE = 2

#: Near-kickoff pricing leaves this many credits beyond the scheduled runs' needs,
#: for the odd manual run.
CREDIT_RESERVE = 20

#: Matches kicking off within this long are "near". The closer fires at 20 min.
NEAR_WINDOW = timedelta(minutes=60)


def near_credits_ok(remaining, leagues: int, now: datetime) -> bool:
    """True when pricing this slot leaves the month's scheduled runs fully funded."""
    if remaining is None:
        return False
    floor = max(odds_credits_until_reset(now) + CREDIT_RESERVE, QUOTA_WARN)
    return remaining - CREDITS_PER_LEAGUE * leagues >= floor


def _price_near_kickoff(report: RunReport, markets: list) -> None:
    """
    Prices the leagues about to kick off and records what the arms cannot see.

    The arms look three times a week, usually days out. Whether Kalshi strays
    from the sharp line in the last hour, when both are sharpest and most
    traded, had never been measured. Measurement only: no arm bets on it. The
    same response covers those leagues' later fixtures, so arm F's orders on
    them are repriced for free.
    """
    now = datetime.now(timezone.utc)
    near = [m for m in markets if (k := _ts(m.get("kickoff"))) and now < k <= now + NEAR_WINDOW]
    already = shadow.near_priced(now - NEAR_WINDOW)
    leagues = sorted({m["league"] for m in near if _ts(m["kickoff"]) not in already})
    note = report.details["near_kickoff"] = {"markets": len(near), "leagues": leagues}
    if not leagues:
        note["skipped"] = "nothing new inside the window"
        return
    remaining = odds_api.quota_remaining()          # free endpoint
    if not near_credits_ok(remaining, len(leagues), now):
        note["skipped"] = f"{remaining} credits left, all needed by scheduled runs"
        return
    fair = collect_fair_values(leagues, force=True)
    report.details["odds_quota_remaining"] = odds_api.LAST_QUOTA
    matrices = build_score_matrices(fair)
    # The bookmakers may say one of these has already started. If so, its price
    # is in-play and does not belong here.
    mine = _pre_kickoff(reconcile_kickoffs([m for m in near if m["league"] in leagues], fair)[0])
    dist = _edge_distribution(mine, fair)
    _record_depth(dist.get("top", []))
    note["edge_distribution"] = dist
    if "error" in dist:
        report.errors.append(f"near-kickoff pricing failed: {dist['error']}")
    _shadow(report, "near", lambda: shadow.record_observations(mine, fair, {}, "near", kind="near"))
    _shadow(report, "near_lines", lambda: shadow.record_lines(mine, fair, matrices, "near"))
    state = ledger.load_state()
    if _reprice_arm_f(report, state, [m for m in markets if m["league"] in leagues], fair):
        ledger.save_state(state)


def _shadow(report: RunReport, kind: str, write) -> None:
    """
    Writes to the shadow ledger (src/market/shadow.py). It is measurement only,
    so a failure never stops the run, but it is a warning: a silent gap in the
    evidence is the failure this whole repo is built to avoid.
    """
    try:
        report.details.setdefault("shadow", {})[kind] = write()
    except Exception as exc:                                   # noqa: BLE001
        report.errors.append(f"shadow ledger ({kind}) not written: "
                             f"{type(exc).__name__}: {exc}")


#: Below this many Odds API credits a stake or snapshot run warns (exit 2). A
#: week of scheduled runs costs ~36, so this is roughly one week's notice.
QUOTA_WARN = 40


def _warn_low_quota(report: RunReport) -> None:
    left = odds_api.LAST_QUOTA
    if left is not None and left < QUOTA_WARN:
        report.errors.append(
            f"Odds API has {left} credits left this month (a week of scheduled "
            "runs uses ~36). When it reaches zero, stake cannot price anything.")


def run_snapshot(closing_only: bool = False, price_near: bool = False) -> RunReport:
    """
    Price capture for CLV. Opens no position; a run with fresh sharp prices moves
    or cancels arm F's resting orders (see maker_arm), and touches no other arm.

    `closing_only` is how the closer dispatches it: stamp Kalshi closing prices
    and skip the divergence telemetry, which is the run's only Odds API cost.
    The closer fires one per kickoff slot, and pricing every one of them is
    what spent October's credits. The scheduled snapshots still record it.
    `price_near` prices only the leagues kicking off within the hour, and only
    from credits the month's scheduled runs will not need.
    """
    report = RunReport(job="snapshot", started_utc=_now())
    try:
        markets = collect_kalshi()
        # Keyed through ledger.closing_price_key so the map the snapshot builds
        # and the lookup record_closing_prices does cannot drift apart — they
        # did, and every totals bet got another goals line's closing price.
        prices = {ledger.closing_price_key(m["home"], m["away"], m["market"],
                                           m["selection"], m.get("line")): m["ask"]
                  for m in markets}
        bids = {ledger.closing_price_key(m["home"], m["away"], m["market"],
                                         m["selection"], m.get("line")): m.get("bid")
                for m in markets if m.get("bid")}
        stamped = ledger.record_closing_prices(prices, bids=bids)
        report.details = {"markets": len(markets), "stamped": stamped,
                          "closing_only": closing_only}
        _shadow(report, "closes", lambda: shadow.record_closes(markets))
        pre = _pre_kickoff(markets)
        if not closing_only and not pre:
            # Nothing left to measure: a late-starting scheduled snapshot, or a
            # break. Pricing it would spend Odds API credits on an empty set.
            report.details["edge_distribution"] = {"n": 0, "note": "no pre-kickoff markets"}
        elif not closing_only:
            fair, dist = None, None
            try:
                fair = collect_fair_values()
            except Exception as exc:                           # noqa: BLE001
                dist = {"error": f"{type(exc).__name__}: {exc}"}
            if fair is not None:
                pre = _pre_kickoff(reconcile_kickoffs(pre, fair)[0])
                dist = _edge_distribution(pre, fair)
                _record_depth(dist.get("top", []))
                state = ledger.load_state()
                if _reprice_arm_f(report, state, pre, fair):
                    ledger.save_state(state)
            report.details["edge_distribution"] = dist
            report.details["odds_quota_remaining"] = odds_api.LAST_QUOTA
            # Still never fatal (the closes above are already stamped), but a
            # warning: tucked inside the details, a dead Odds API key went two
            # days and nine snapshots without anyone hearing about it.
            if "error" in dist:
                report.errors.append(f"edge_distribution unavailable: {dist['error']}")
            _warn_low_quota(report)
        if price_near:
            try:
                _price_near_kickoff(report, pre)
            except Exception as exc:                           # noqa: BLE001
                # The closes above are stamped; this is a bonus reading.
                report.errors.append(f"near-kickoff pricing failed: {type(exc).__name__}: {exc}")
        report.ok = True
    except Exception as exc:
        report.errors.append(f"{type(exc).__name__}: {exc}")
    report.write()
    return report


def run_settle(results: list = None, voids: list = None) -> RunReport:
    """
    Tuesday: settle finished fixtures, void postponements, score the season.

    Tuesday rather than Monday because a Monday-morning job runs BEFORE Monday
    Night Football, which would leave every MNF bet pending for a full week.

    `results` (a list of MatchResult) and `voids` ((home, away, reason) tuples)
    may be supplied by the caller, which keeps this testable without the network.
    When they are not, they are collected live.
    """
    report = RunReport(job="settle", started_utc=_now())
    try:
        collected = None
        if results is None and voids is None:
            from src.pipeline import results as results_mod
            collected = results_mod.collect()
            results, voids = collected["results"], collected["voids"]

        state = ledger.load_state()
        # Resting orders (arms E and F) resolve first: a fill becomes an active bet,
        # which the loop below then settles like any other.
        orders = {"filled": [], "unfilled": [], "errors": []}
        if any(b.get("active_orders") for b in state["arms"].values()):
            client = KalshiClient()
            for book in state["arms"].values():
                if book.get("active_orders"):
                    r = resolve_orders(book, lambda t, a, b: fetch_trades(client, t, a, b))
                    for k in orders:
                        orders[k].extend(r[k])
        settled_total, pending_total, parlays_settled = 0, 0, 0
        for r in results or []:
            out = ledger.settle_match(r, state=state)
            settled_total += len(out["settled"])
            pending_total += len(out["pending"])
            parlays_settled += len(out.get("parlays_settled", []))
        voided = []
        for home, away, reason in voids or []:
            voided.extend(ledger.void_fixture(home, away, reason, state=state))
        ledger.save_state(state)

        report.details = {
            "results_seen": len(results or []),
            "settled": settled_total,
            "parlays_settled": parlays_settled,
            "still_pending": pending_total,
            "voided": len(voided),
            "void_fixtures": [list(v) for v in (voids or [])],
            "season": ledger.season_summary(state),
            "orders": {"filled": len(orders["filled"]),
                       "unfilled": len(orders["unfilled"]),
                       "unresolved": orders["errors"]},
        }
        if orders["errors"]:
            report.errors.append(
                f"{len(orders['errors'])} resting order(s) could not be checked against "
                f"the trade tape and stay open: {orders['errors']}")
        if collected:
            recon = collected["reconciliation"]
            report.details["reconciliation"] = recon
            report.details["unknown_teams"] = collected["unknown_teams"]
            # A score that changed after we graded it is not a warning to bury in
            # a log file. It means a settled bet may carry the wrong result.
            if recon.get("mismatches"):
                report.errors.append(
                    f"SCORE MISMATCH on {len(recon['mismatches'])} fixture(s) between "
                    f"ESPN and football-data.co.uk: {recon['mismatches']}. "
                    "Settlement completed on the ESPN score; review before trusting these rows.")
            if collected["unknown_teams"]:
                report.errors.append(
                    f"{len(collected['unknown_teams'])} fixture(s) had unrecognised team "
                    f"names and were NOT settled: {collected['unknown_teams']}")

        _shadow(report, "results", lambda: shadow.record_results(results))
        overdue = overdue_bets(state)
        report.details["overdue"] = overdue
        if overdue:
            report.errors.append(
                f"{len(overdue)} open bet(s)/parlay(s) kicked off more than "
                f"{OVERDUE_DAYS} days ago and are still unsettled: {overdue}. Results are "
                f"only looked up {results_lookback_days()} days back, so these will never "
                "settle on their own. Usually a postponement the feed did not flag, or a "
                "club name it spells differently. Settle or void them by hand.")

        # Errors here are advisory: settlement itself succeeded. The run is only
        # marked failed if it raised.
        report.ok = True
    except Exception as exc:
        report.errors.append(f"{type(exc).__name__}: {exc}")
        report.errors.append(traceback.format_exc())
    report.write()
    return report


#: Days after kickoff that an open bet counts as stuck. Tuesday's settle sees
#: Friday's fixtures four days on; anything older should have a result.
OVERDUE_DAYS = 5


def results_lookback_days() -> int:
    from src.pipeline.results import LOOKBACK_DAYS
    return LOOKBACK_DAYS


def overdue_bets(state: dict, now=None) -> list:
    """
    Open wagers whose fixture kicked off more than OVERDUE_DAYS ago.

    Nothing else notices them. A bet the results feed never returns stays
    active indefinitely, holding its stake out of the bankroll, and once its
    kickoff falls outside the lookback window it can never settle by itself.
    """
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=OVERDUE_DAYS)
    out = []

    def _ko(raw):
        try:
            ko = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return None
        return ko if ko.tzinfo else ko.replace(tzinfo=timezone.utc)

    for arm, book in state["arms"].items():
        for b in book.get("active_bets", []):
            ko = _ko(b.get("kickoff"))
            if ko and ko < cutoff:
                out.append([arm, b.get("home"), b.get("away"), b.get("market"),
                            b.get("selection"), str(b.get("kickoff"))])
        for p in book.get("active_parlays", []):
            # A leg already graded is not stuck; only an ungraded old leg is.
            kos = [_ko(l.get("kickoff")) for l in p.get("legs", []) if not l.get("result")]
            if any(k and k < cutoff for k in kos):
                out.append([arm, "parlay",
                            [[l.get("home"), l.get("away")] for l in p.get("legs", [])]])
        for o in book.get("active_orders", []):
            ko = _ko(o.get("kickoff"))
            # An order with no kickoff never resolves; one long past kickoff
            # has a tape that keeps failing. Either way it holds its stake.
            if ko is None or ko < cutoff:
                out.append([arm, "order", o.get("home"), o.get("away"), o.get("market"),
                            o.get("selection"), str(o.get("kickoff"))])
    return out
