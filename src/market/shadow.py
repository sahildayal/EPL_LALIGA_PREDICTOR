"""
The shadow ledger: every market the stake job prices, whether or not any arm bets.

Arms A and B have placed two bets all season. Across 1,356 priced markets from
25 Sep to 22 Nov only 4 cleared +0.5% net edge and none cleared 1.5%, so
lowering a threshold cannot buy volume, and the season's question ("does Kalshi
diverge from the sharp line by more than its fee?") cannot be answered from the
arms' bets alone. This records the evidence instead: every observed market with
its ask, bid, sharp fair value and model price, its closing price, and the
final score, so the edge can be measured at every threshold at once and the
favourite-longshot bias tested by price bucket.

Nothing here places, sizes or influences a bet.

Storage is APPEND-ONLY JSONL files, one set per month, under data/processed/shadow/:

    observations_YYYY-MM.jsonl   one row per market per stake run
    closes_YYYY-MM.jsonl         pre-kickoff asks/bids seen by snapshots
    results_YYYY-MM.jsonl        final scores seen by settle
    lines_YYYY-MM.jsonl          the goals lines no bookmaker price covers (from 2026-12-22)
    near_YYYY-MM.jsonl           markets priced ~20 min before kickoff (from 2026-12-22)

`lines` and `near` are kept out of `observations` so the season's main series
stays one consistent thing: directly priced markets, at stake time.

They are joined only when a report is built (`scripts/shadow_report.py`).
Append-only keeps the committed diffs small (the ledger is committed after
every run) and means no run can rewrite an earlier row.
"""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from src.market.edge import DERIVATION_PENALTY, build_opportunities
from src.market.fees import fee_as_fraction_of_payout
from src.market.grading import MARKET_TOTALS

SHADOW_DIR = Path("data/processed/shadow")

#: Snapshots record a close for a market only inside this window before its
#: kickoff. The last one recorded before kickoff is the close.
CLOSE_WINDOW_H = 4


def _append(kind: str, rows: list, now: datetime) -> int:
    if not rows:
        return 0
    SHADOW_DIR.mkdir(parents=True, exist_ok=True)
    path = SHADOW_DIR / f"{kind}_{now:%Y-%m}.jsonl"
    with path.open("a", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, separators=(",", ":"), default=str) + "\n")
    return len(rows)


def _key(m: dict) -> list:
    line = m.get("line")
    return [m.get("home"), m.get("away"), m.get("market"), m.get("selection"),
            None if line is None else round(float(line), 1)]


def _kickoff(raw):
    try:
        ko = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return ko if ko.tzinfo else ko.replace(tzinfo=timezone.utc)


def record_observations(markets: list, fair: dict, model: dict, job: str,
                        now: datetime = None, kind: str = "observations") -> int:
    """One row per bettable Kalshi market, priced both ways. Returns rows written."""
    now = now or datetime.now(timezone.utc)
    sharp = {tuple(_key(vars(o))): o for o in build_opportunities(markets, fair)}
    modelled = {tuple(_key(vars(o))): o
                for o in build_opportunities(markets, {}, model, allow_model_priced=True)}
    rows = []
    for m in markets:
        k = _key(m)
        s, md = sharp.get(tuple(_canon(k))), modelled.get(tuple(_canon(k)))
        if s is None and md is None:
            continue
        rows.append({
            "ts": now.isoformat(), "job": job, "league": m.get("league"),
            "key": _canon(k), "kickoff": m.get("kickoff"), "ticker": m.get("ticker"),
            "ask": m.get("ask"), "bid": m.get("bid"),
            "fair": None if s is None else round(s.fair_prob, 5),
            "fair_source": None if s is None else s.fair_source,
            "net_edge": None if s is None else round(s.net_edge, 5),
            "model": None if md is None else round(md.fair_prob, 5),
            "model_net_edge": None if md is None else round(md.net_edge, 5),
        })
    return _append(kind, rows, now)


def record_lines(markets: list, fair: dict, matrices: dict, job: str,
                 now: datetime = None) -> int:
    """
    Goals lines other than the one the bookmakers quote, priced off the fitted
    scoreline distribution. Returns rows written.

    Kalshi lists about six totals lines a match and the odds feed prices one, so
    the rest have never been measured. The distribution is solved to reproduce
    the sharp 1X2 and quoted total (models/implied_goals.py), which makes these
    interpolations, less certain the further a line sits from the quoted one.
    Whether they are accurate enough to bet is what this file exists to answer:
    no arm reads it. `net_edge` carries the same derivation penalty BTTS does.
    """
    from src.models.implied_goals import over_probability
    now = now or datetime.now(timezone.utc)
    rows = []
    for m in markets:
        line, ask = m.get("line"), m.get("ask")
        if m.get("market") != MARKET_TOTALS or line is None or not ask or not 0 < ask < 1:
            continue
        k = _canon(_key(m))
        fixture = (k[0], k[1])
        quoted = (fair.get(fixture, {}).get(MARKET_TOTALS) or {}).get("_line")
        if fixture not in matrices or quoted is None or abs(float(quoted) - float(line)) < 0.01:
            continue
        over = over_probability(matrices[fixture], float(line))
        p = over if m["selection"] == "over" else 1.0 - over
        rows.append({
            "ts": now.isoformat(), "job": job, "league": m.get("league"), "key": k,
            "kickoff": m.get("kickoff"), "ticker": m.get("ticker"),
            "ask": ask, "bid": m.get("bid"), "fair": round(p, 5),
            "fair_source": "sharp_matrix", "quoted_line": float(quoted),
            "net_edge": round(p - ask - fee_as_fraction_of_payout(ask) - DERIVATION_PENALTY, 5),
        })
    return _append("lines", rows, now)


def near_priced(since: datetime) -> set:
    """Kickoffs already priced near the off since `since`, so a restarted closer spends no credit twice."""
    return {_kickoff(r.get("kickoff")) for r in _read("near") if _kickoff(r["ts"]) >= since}


def close_times() -> dict:
    """{market key: [ts, ...]} of every recorded close, keyed like ledger.closing_price_key."""
    out = {}
    for c in _read("closes"):
        out.setdefault(tuple(c["key"]), []).append(c["ts"])
    return out


def missed_closes(since: datetime, until: datetime, max_age: timedelta) -> list:
    """
    Observed fixtures that kicked off in (since, until] with no price seen
    within `max_age` of kickoff: [[home, away, kickoff, minutes or None], ...].

    A miss is invisible otherwise. The market settles normally, every job is
    green, and the only trace is a stale number standing in for the close.
    """
    fixtures = {}
    for o in sorted(_read("observations"), key=lambda o: o["ts"]):
        ko = _kickoff(o.get("kickoff"))
        if ko:
            fixtures[(o["key"][0], o["key"][1])] = ko          # latest known kickoff wins
    last = {}
    for c in _read("closes"):
        f, ts = (c["key"][0], c["key"][1]), _kickoff(c["ts"])
        ko = fixtures.get(f)
        if ko and ts and ts < ko:
            last[f] = max(last.get(f, ts), ts)
    out = []
    for f, ko in sorted(fixtures.items(), key=lambda kv: kv[1]):
        if not since < ko <= until:
            continue
        gap = ko - last[f] if f in last else None
        if gap is None or gap > max_age:
            out.append([f[0], f[1], ko.isoformat(),
                        None if gap is None else round(gap.total_seconds() / 60)])
    return out


def _canon(k: list) -> list:
    """build_opportunities canonicalises club names; match its keys."""
    from src.data.canonical_teams import canonical
    return [canonical(k[0], strict=False), canonical(k[1], strict=False)] + k[2:]


def record_closes(markets: list, now: datetime = None) -> int:
    """Asks and bids of markets kicking off within CLOSE_WINDOW_H, never after kickoff."""
    now = now or datetime.now(timezone.utc)
    horizon = now + timedelta(hours=CLOSE_WINDOW_H)
    rows = []
    for m in markets:
        ko = _kickoff(m.get("kickoff"))
        if ko is None or not (now < ko <= horizon):
            continue
        rows.append({"ts": now.isoformat(), "key": _canon(_key(m)),
                     "ask": m.get("ask"), "bid": m.get("bid")})
    return _append("closes", rows, now)


def record_results(results: list, now: datetime = None) -> int:
    """Final scores from settle. Duplicates across runs are harmless; the join dedups."""
    now = now or datetime.now(timezone.utc)
    rows = [{"ts": now.isoformat(), "home": r.home, "away": r.away,
             "home_goals": r.home_goals, "away_goals": r.away_goals}
            for r in results or []]
    return _append("results", rows, now)


def _read(kind: str) -> list:
    out = []
    for path in sorted(SHADOW_DIR.glob(f"{kind}_*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                out.append(json.loads(line))
    return out


def joined(first_only: bool = True, kind: str = "observations") -> list:
    """
    Observations with their close and outcome attached.

    `first_only` keeps each market's FIRST observation (the earliest moment any
    arm could have bet it), so a market priced on Friday, Sunday and Tuesday
    counts once. Each row gains `close_ask`, `close_bid`, `won` (None until a
    result is recorded) and `close_mid`.
    """
    from src.market.grading import Bet, MatchResult, UngradeableBet, grade

    obs = _read(kind)
    if first_only:
        seen, kept = set(), []
        for o in sorted(obs, key=lambda o: o["ts"]):
            k = tuple(o["key"])
            if k not in seen:
                seen.add(k)
                kept.append(o)
        obs = kept

    closes = {}
    for c in sorted(_read("closes"), key=lambda c: c["ts"]):
        closes[tuple(c["key"])] = c           # latest pre-kickoff stamp wins
    results = {(r["home"], r["away"]): r for r in _read("results")}

    out = []
    for o in obs:
        row = dict(o)
        c = closes.get(tuple(o["key"]))
        row["close_ask"] = c.get("ask") if c else None
        row["close_bid"] = c.get("bid") if c else None
        row["close_mid"] = (round((c["ask"] + c["bid"]) / 2, 5)
                            if c and c.get("ask") and c.get("bid") else None)
        home, away, market, selection, line = o["key"]
        r = results.get((home, away))
        row["won"] = None
        if r:
            try:
                row["won"] = grade(
                    Bet(market=market, selection=selection, home=home, away=away,
                        stake=1.0, price=o["ask"], line=line),
                    MatchResult(home, away, r["home_goals"], r["away_goals"]))
            except UngradeableBet:
                pass
        out.append(row)
    return out
