"""Pipeline tests: market parsing and the fail-closed guarantee."""
from datetime import datetime, timedelta, timezone

import pytest


def _soon(days=2):
    """A kickoff inside the bet window, for mocks that predate it."""
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()

from src.market import ledger
from src.market.grading import MARKET_1X2, MARKET_TOTALS, MARKET_BTTS, MatchResult
from src.pipeline import kalshi_markets as km
from src.pipeline import matchweek


def test_unpriced_kalshi_fixture_is_warned_not_silently_dropped(monkeypatch, tmp_path):
    """
    A Kalshi fixture with no sharp price is skipped by build_opportunities with
    no error, so a broken team-name mapping looks exactly like a quiet week.
    The run must complete (the bets we could price are still good) but must not
    pass as clean.
    """
    from src.market import ledger as _ledger
    from src.pipeline import matchweek as mw
    monkeypatch.setattr(_ledger, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(_ledger, "LEDGER_PATH", str(tmp_path / "l.json"))
    monkeypatch.setattr(mw, "LOG_DIR", tmp_path / "logs")

    monkeypatch.setattr(mw, "collect_kalshi", lambda: [
        {"home": "arsenal", "away": "chelsea", "market": "1x2", "selection": "home",
         "ask": 0.40, "league": "epl", "kickoff": _soon()},
        {"home": "liverpool", "away": "everton", "market": "1x2", "selection": "home",
         "ask": 0.40, "league": "epl", "kickoff": _soon()},
    ])
    # Only one of the two fixtures has a sharp price.
    monkeypatch.setattr(mw, "collect_fair_values", lambda: {
        ("arsenal", "chelsea"): {"1x2": {"home": 0.55, "draw": 0.25, "away": 0.20}},
    })
    monkeypatch.setattr(mw, "collect_model_probs", lambda fx, **kw: {})

    report = mw.run_stake(dry_run=True)
    assert report.ok                                   # the priced fixture still runs
    assert report.details["unpriced_fixtures"] == [["liverpool", "everton"]]
    assert any("no sharp price" in e for e in report.errors)


def _synthetic_matches(proc):
    """
    Two leagues, disjoint clubs, lopsided records — so a model that knows a
    fixture's clubs must separate them, and one that doesn't cannot.
    """
    import pandas as pd
    base = datetime(2026, 5, 1, tzinfo=timezone.utc)
    clubs = {"epl": ("ehigh", "emid", "elow"), "laliga": ("lhigh", "lmid", "llow")}
    rows = []
    for week in range(40):
        day = base - timedelta(days=week * 7)
        for league, (high, mid, low) in clubs.items():
            rows += [
                {"league": league, "date": day, "home": high, "away": low,
                 "home_goals": 3, "away_goals": 0},
                {"league": league, "date": day, "home": low, "away": high,
                 "home_goals": 0, "away_goals": 2},
                {"league": league, "date": day, "home": mid, "away": low,
                 "home_goals": 2, "away_goals": 1},
                {"league": league, "date": day, "home": high, "away": mid,
                 "home_goals": 2, "away_goals": 1},
            ]
    proc.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_csv(proc / "matches.csv", index=False)


def test_fixture_is_never_priced_by_another_leagues_model(monkeypatch, tmp_path):
    """
    Every fixture must be priced by the model for ITS OWN league.

    Regression, found live the night before the EPL's opening weekend:
    collect_model_probs looped over every league and, inside each pass, wrote a
    probability for every fixture regardless of league. La Liga is last in
    LEAGUES, so its pass overwrote all EPL fixtures with a single
    attack/defence fallback — five EPL fixtures priced identically to sixteen
    decimal places, turning a roughly-fair Kalshi ask into an apparent
    35-point edge for arm C. Latent for as long as only one league had
    fixtures in the betting window.
    """
    from src.pipeline import matchweek as mw

    _synthetic_matches(tmp_path / "data" / "processed")
    monkeypatch.chdir(tmp_path)

    probs = mw.collect_model_probs({
        ("ehigh", "elow"): "epl",
        ("elow", "ehigh"): "epl",
        ("lhigh", "llow"): "laliga",
    })

    strong = probs[("ehigh", "elow")][MARKET_1X2]["home"]
    weak = probs[("elow", "ehigh")][MARKET_1X2]["home"]

    # Under the bug both EPL fixtures carried the La Liga model's fallback and
    # were byte-identical. The strong side at home must dominate the weak one.
    assert strong != weak
    assert strong > weak + 0.25, f"EPL fixtures priced alike: {strong} vs {weak}"

    # And the La Liga fixture in the same call is still priced by its own model.
    assert probs[("lhigh", "llow")][MARKET_1X2]["home"] > 0.5


def test_model_probs_skips_leagues_with_no_fixtures(monkeypatch, tmp_path):
    """Only leagues actually in the window are fitted — no wasted Dixon-Coles fit."""
    from src.pipeline import matchweek as mw

    _synthetic_matches(tmp_path / "data" / "processed")
    monkeypatch.chdir(tmp_path)

    probs = mw.collect_model_probs({("ehigh", "elow"): "epl"})
    assert set(probs) == {("ehigh", "elow")}


def _just_promoted(proc):
    """
    A settled league plus one club that has only just come up and has played
    three matches, winning each 1-0 — so it has conceded nothing at all. That
    is the exact shape that broke the fit live on 2026-09-11: the MLE for the
    club's defence is minus infinity, so the optimiser pins it at its bound.
    """
    import pandas as pd
    base = datetime(2026, 9, 1, tzinfo=timezone.utc)
    rows = []
    for week in range(60):
        day = base - timedelta(days=week * 7)
        rows += [
            {"league": "epl", "date": day, "home": "ehigh", "away": "elow",
             "home_goals": 3, "away_goals": 1},
            {"league": "epl", "date": day, "home": "elow", "away": "ehigh",
             "home_goals": 1, "away_goals": 2},
            {"league": "epl", "date": day, "home": "emid", "away": "elow",
             "home_goals": 2, "away_goals": 1},
            {"league": "epl", "date": day, "home": "ehigh", "away": "emid",
             "home_goals": 2, "away_goals": 1},
        ]
    for i, opp in enumerate(("emid", "elow", "emid")):
        rows.append({"league": "epl", "date": base - timedelta(days=3 + i * 7),
                     "home": "newclub", "away": opp,
                     "home_goals": 1, "away_goals": 0})
    proc.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_csv(proc / "matches.csv", index=False)


def _fit_promoted(tmp_path):
    import numpy as np
    import pandas as pd
    from src.models.dixon_coles import DixonColes

    _just_promoted(tmp_path / "data" / "processed")
    df = pd.read_csv(tmp_path / "data" / "processed" / "matches.csv",
                     parse_dates=["date"])
    sub = df[df.league == "epl"]
    days = (sub.date.max() - sub.date).dt.days.to_numpy()
    model = DixonColes(halflife_days=365).fit(
        sub.home.tolist(), sub.away.tolist(),
        sub.home_goals.to_numpy(), sub.away_goals.to_numpy(), days)
    fallback = (float(np.percentile(model.attack, 20)),
                float(np.percentile(model.defence, 80)))
    return model, sub, days, fallback


def test_a_just_promoted_club_cannot_pin_the_fit_to_its_bounds(tmp_path):
    """
    Regression, 2026-09-11. The 365-day decay leaves a promoted club identified
    by its current season alone. With three matches the likelihood is flat and
    L-BFGS-B walks the parameter to the edge of its box: Hull came out of the
    live fit with defence EXACTLY -3.000 and Coventry with attack EXACTLY
    -3.000. That priced Chelsea to score 0.088 goals at home — Under 2.5 at 92%
    and Hull to WIN at Stamford Bridge at 55% against a 7% market ask. Arm C
    staked $3,168 across eleven bets built on those numbers.

    The old promoted-club fallback only covered clubs missing from the index, so
    it protected a club for exactly as long as it had played zero matches.
    """
    from src.pipeline import matchweek as mw

    model, sub, days, fallback = _fit_promoted(tmp_path)
    i = model.index["newclub"]

    # The raw fit pins the promoted club's defence at the bound and, with it,
    # prices the established home side almost out of scoring.
    assert abs(float(model.defence[i])) > 2.99, float(model.defence[i])
    raw = model.market_probs("ehigh", "newclub")
    assert raw["away"] > raw["home"], raw        # the signature: promoted side favoured

    mw._shrink_to_prior(model, sub, days, fallback)

    assert abs(float(model.defence[i])) < 2.99, float(model.defence[i])
    fixed = model.market_probs("ehigh", "newclub")
    assert fixed["home"] > fixed["away"], fixed
    assert fixed["over_2.5"] > raw["over_2.5"] * 2, (raw, fixed)
    assert fixed["btts_yes"] > raw["btts_yes"] * 2, (raw, fixed)


def test_shrinkage_spares_established_clubs(tmp_path):
    """
    The prior must rescue the three-match club without repricing the league:
    a club with a full record keeps essentially its own fitted parameters.
    """
    from src.pipeline import matchweek as mw

    model, sub, days, fallback = _fit_promoted(tmp_path)
    before = {t: (float(model.attack[i]), float(model.defence[i]))
              for t, i in model.index.items()}
    eff = mw._shrink_to_prior(model, sub, days, fallback)
    after = {t: (float(model.attack[i]), float(model.defence[i]))
             for t, i in model.index.items()}

    assert eff["newclub"] < 5 and eff["ehigh"] > 40, eff

    def moved(team):
        return max(abs(after[team][j] - before[team][j]) for j in (0, 1))

    assert moved("newclub") > moved("ehigh") * 3, (moved("newclub"), moved("ehigh"))
    # Nothing is left sitting on the optimiser's box bound.
    assert all(abs(v) < 2.99 for pair in after.values() for v in pair), after


def test_a_degenerate_fit_is_skipped_not_bet(monkeypatch, tmp_path):
    """
    Backstop independent of the shrinkage. If the model ever again implies a
    scoring rate that is not football, the fixture is skipped and the run is
    flagged rather than staked — the 2026-09-11 fit had Chelsea v Hull at 0.97
    expected goals between them and arm C bet it twice.
    """
    from src.pipeline import matchweek as mw

    _synthetic_matches(tmp_path / "data" / "processed")
    monkeypatch.chdir(tmp_path)

    monkeypatch.setattr(mw, "PLAUSIBLE_TOTAL_GOALS", (99.0, 100.0))
    flagged = []
    probs = mw.collect_model_probs({("ehigh", "elow"): "epl"}, implausible=flagged)

    assert probs == {}
    assert len(flagged) == 1
    home, away, total = flagged[0]
    assert (home, away) == ("ehigh", "elow") and total > 0


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(ledger, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(ledger, "LEDGER_PATH", str(tmp_path / "season_ledger.json"))
    monkeypatch.setattr(matchweek, "LOG_DIR", tmp_path / "logs")
    yield


def raw(ticker, series, title, yes_ask=0.45, sub=None, **kw):
    return {"ticker": ticker, "series_ticker": series, "title": title,
            "yes_sub_title": sub, "yes_ask_dollars": yes_ask,
            "status": "open", **kw}


# --- Real Kalshi payload shapes ---------------------------------------------
#
# Every fixture below is copied from a live 2026-08-07 API response. The tests
# that already existed used titles like "Arsenal vs Chelsea", which Kalshi never
# sends — the real format carries a trailing question ("Winner?"). That is
# precisely why the suite was green while production parsed nothing.

def live(ticker, series, title, sub, yes_ask):
    """A market shaped exactly as Kalshi returns it, prices as decimal strings."""
    return {"ticker": ticker, "series_ticker": series, "title": title,
            "yes_sub_title": sub, "no_sub_title": sub,
            "yes_ask_dollars": yes_ask, "status": "active",
            "event_ticker": ticker.rsplit("-", 1)[0]}


ARS_COV = [
    live("KXEPLGAME-26AUG21ARSCOV-ARS", "KXEPLGAME", "Arsenal vs Coventry Winner?", "Arsenal", "0.8100"),
    live("KXEPLGAME-26AUG21ARSCOV-COV", "KXEPLGAME", "Arsenal vs Coventry Winner?", "Coventry", "0.0800"),
    live("KXEPLGAME-26AUG21ARSCOV-TIE", "KXEPLGAME", "Arsenal vs Coventry Winner?", "Tie", "0.1400"),
]


def test_real_kalshi_title_parses():
    """
    Regression. The away capture group is greedy over letters, so
    "Arsenal vs Coventry Winner?" yielded "Coventry Winner", canonical() raised,
    and parse_teams returned (None, None). Every 1X2 market on the exchange was
    dropped, and the pipeline reported "Kalshi listed no in-scope markets" —
    indistinguishable from the season not having started.
    """
    assert km.parse_teams(ARS_COV[0]) == ("arsenal", "coventry")


def test_real_fixture_yields_three_distinct_selections():
    out = km.normalise(ARS_COV)
    assert len(out) == 3
    assert {o["selection"] for o in out} == {"home", "draw", "away"}
    by_sel = {o["selection"]: o["ask"] for o in out}
    assert by_sel["home"] == pytest.approx(0.81)
    assert by_sel["away"] == pytest.approx(0.08)
    assert by_sel["draw"] == pytest.approx(0.14)


def test_decimal_string_prices_are_not_scaled():
    """yes_ask_dollars arrives as a STRING in dollars. 0.81 must not become 81."""
    out = km.normalise([ARS_COV[0]])
    assert 0.0 < out[0]["ask"] < 1.0


def test_shared_first_word_does_not_flip_the_side():
    """
    'Real Betis vs Real Sociedad': both clubs begin "Real". A removed fallback
    matched on the first word of a club's name, so the AWAY contract resolved to
    "home" — staking against the very team the contract pays on.
    """
    fixture = [
        live("KXLALIGAGAME-26AUG21RBBRSO-RBB", "KXLALIGAGAME",
             "Real Betis vs Real Sociedad Winner?", "Real Betis", "0.4900"),
        live("KXLALIGAGAME-26AUG21RBBRSO-RSO", "KXLALIGAGAME",
             "Real Betis vs Real Sociedad Winner?", "Real Sociedad", "0.3400"),
    ]
    out = {o["selection"]: o for o in km.normalise(fixture)}
    assert out["home"]["ask"] == pytest.approx(0.49)
    assert out["away"]["ask"] == pytest.approx(0.34)


def test_title_alone_cannot_decide_the_side():
    """
    The title names BOTH clubs, so falling back to it would resolve all three
    contracts of a fixture to the same side. No subtitle means no bet.
    """
    m = live("KXEPLGAME-X-ARS", "KXEPLGAME", "Arsenal vs Coventry Winner?", None, "0.8100")
    assert km.normalise([m]) == []


def test_alias_resolves_through_the_trailing_trim():
    """Kalshi says 'Vallecano'; the canonical club is 'rayo vallecano'."""
    m = live("KXLALIGAGAME-X-RAY", "KXLALIGAGAME",
             "Sevilla vs Vallecano Winner?", "Vallecano", "0.2900")
    out = km.normalise([m])
    assert len(out) == 1
    assert out[0]["away"] == "rayo vallecano" and out[0]["selection"] == "away"


def test_longest_match_wins_so_a_club_is_never_truncated():
    """
    Trimming tries LONGEST first. "Manchester United Winner" must resolve at
    "Manchester United" and never reach a bare "Manchester".
    """
    assert km._resolve_trailing("Manchester United Winner") == "manchester united"
    assert km._resolve_trailing("Real Sociedad Winner") == "real sociedad"


def test_unresolvable_trailing_text_returns_none():
    assert km._resolve_trailing("Definitely Not A Club") is None


def test_resolves_a_name_with_junk_on_both_sides():
    """
    Regression, 2026-09-04. Kalshi's rules_primary sentence changed template
    with no warning: "If Tie is the result of the Brentford vs Chelsea
    professional EPL soccer game originally scheduled for Sep 18, 2026...".
    The home capture ("If Tie is the result of the Brentford") has the club
    at the END behind five junk words; the old trailing-only trim only ever
    dropped words off the end, so it could isolate "Chelsea" (junk trails it)
    but never "Brentford" (junk leads it) — every 1X2 market's home side
    resolved to None and the whole exchange looked empty.
    """
    assert km._resolve_trailing("If Tie is the result of the Brentford") == "brentford"
    assert (km._resolve_trailing(
        "Chelsea professional EPL soccer game originally scheduled for Sep")
        == "chelsea")


def _rules_primary(outcome_clause: str) -> dict:
    return {
        "title": "irrelevant, no vs here",
        "rules_primary": (
            f"If {outcome_clause} the Brentford vs Chelsea professional EPL "
            "soccer game originally scheduled for Sep 18, 2026 after 90 "
            "minutes plus stoppage time (does not include extra time or "
            "penalties), then the market resolves to Yes."
        ),
    }


def test_parse_teams_survives_the_rules_primary_only_template():
    """
    Kalshi's current per-outcome title carries no "vs" at all ("Chelsea
    wins", "Tie is the result"), so parse_teams must resolve every one of a
    fixture's three contracts via rules_primary alone. The away-team-wins
    contract is the sharp case: its own outcome clause ("Chelsea wins")
    repeats the AWAY club's name as one of the junk words ahead of the real
    home club, which a plain word-window search over the whole loose capture
    would resolve to "chelsea" before ever reaching "brentford" — a real
    club, just the wrong one. The anchored "the X vs Y professional" pattern
    sidesteps that by capturing the fixture itself, not the sentence around
    it.
    """
    assert km.parse_teams(_rules_primary("Tie is the result of")) == ("brentford", "chelsea")
    assert km.parse_teams(_rules_primary("Brentford wins")) == ("brentford", "chelsea")
    assert km.parse_teams(_rules_primary("Chelsea wins")) == ("brentford", "chelsea")


# --- Fill realism ------------------------------------------------------------
#
# Levels below are the real KXLALIGAGAME-26AUG17DEPELC-ELC book on 2026-08-07.
# Kalshi quotes the YES ask from the resting NO side, so buying YES at p matches
# a NO order at (1 - p).

ELC_BOOK = {"orderbook_fp": {"no_dollars": [
    ["0.7000", "490.00"],    # -> buy YES @ 0.30
    ["0.6900", "201.00"],    # -> 0.31
    ["0.6800", "1552.00"],   # -> 0.32
    ["0.6700", "6776.00"],   # -> 0.33
]}}


def test_ask_ladder_reads_the_no_side():
    """
    Reading yes_dollars would give the resting BIDS — what someone would pay us,
    the wrong side of the spread — making every bet look cheaper than it is.
    """
    ladder = km.ask_ladder(ELC_BOOK)
    assert ladder[0] == (0.30, 490.0)
    assert [p for p, _ in ladder] == sorted(p for p, _ in ladder)


# A lopsided two-sided book: YES ~0.42 ask, NO ~0.62 ask. Resting orders are
# BIDS, so buying YES matches a resting NO bid at (1 - price) and buying NO
# matches a resting YES bid at (1 - price).
TWO_SIDED_BOOK = {"orderbook_fp": {
    "no_dollars": [["0.5800", "500.00"], ["0.5700", "9000.00"]],   # -> YES asks 0.42, 0.43
    "yes_dollars": [["0.3800", "500.00"], ["0.3700", "9000.00"]],  # -> NO asks 0.62, 0.63
}}


def test_ask_ladder_prices_the_side_actually_being_bought():
    """
    reprice_at_fill walks this for every bet, including BTTS NO and totals
    UNDER. Defaulting to the YES ladder for a NO bet reads the opposite
    contract — on a lopsided market that is the full width of the two sides,
    not slippage.
    """
    assert km.ask_ladder(TWO_SIDED_BOOK)[0] == (0.42, 500.0)            # default: yes
    assert km.ask_ladder(TWO_SIDED_BOOK, side="yes")[0] == (0.42, 500.0)
    assert km.ask_ladder(TWO_SIDED_BOOK, side="no")[0] == (0.62, 500.0)


def test_small_order_fills_at_the_quote():
    fill = km.vwap_fill(km.ask_ladder(ELC_BOOK), 100.0)
    assert fill["vwap"] == pytest.approx(0.30)


def test_large_order_walks_the_book():
    """
    The live case: a $293.76 stake at a quoted $0.30 against only 490 contracts
    resting there. The true fill is $0.3076 — 0.76 cents of slippage, which is
    over a third of the entire 2% edge budget. Booking it at the quote would
    record a price that was never obtainable.
    """
    fill = km.vwap_fill(km.ask_ladder(ELC_BOOK), 293.76)
    assert fill["vwap"] == pytest.approx(0.307632, abs=1e-5)
    assert fill["contracts"] == pytest.approx(954.9, abs=0.5)
    assert fill["spent"] == pytest.approx(293.76, abs=0.01)


def test_book_too_thin_returns_none():
    """
    A partial fill is a different bet from the one Kelly sized. Quietly shrinking
    the stake would override the staking rule without saying so.
    """
    thin = {"orderbook_fp": {"no_dollars": [["0.7000", "10.00"]]}}
    assert km.vwap_fill(km.ask_ladder(thin), 500.0) is None


def test_empty_book_returns_none():
    assert km.vwap_fill([], 100.0) is None
    assert km.vwap_fill(km.ask_ladder({"orderbook_fp": {}}), 100.0) is None


def test_reprice_drops_a_bet_whose_edge_dies_in_the_slippage(monkeypatch):
    """
    A bet sized on a 2.1% quoted edge that fills 1c worse is no longer a bet the
    arm would have taken. It must be dropped, not booked at the quote.
    """
    from src.market.arms import ARM_A
    from src.market.edge import Opportunity
    from src.market.grading import Bet

    opp = Opportunity(home="a", away="b", market=MARKET_1X2, selection="home",
                      fair_prob=0.55, ask=0.50, fair_source="sharp_consensus",
                      ticker="TKR")
    bet = Bet(market=MARKET_1X2, selection="home", home="arsenal", away="chelsea",
              stake=300.0, price=0.50)
    monkeypatch.setattr(matchweek, "fetch_orderbook",
                        lambda c, t: {"orderbook_fp": {"no_dollars": [
                            ["0.5000", "100.00"], ["0.4000", "100000.00"]]}})
    plans, notes = matchweek.reprice_at_fill(
        {ARM_A: [{"bet": bet, "opportunity": opp, "stake_plan": None}]}, client=object())
    assert plans[ARM_A] == []
    assert notes and "did not survive slippage" in notes[0]["reason"]


def test_reprice_records_the_fill_price_on_the_bet(monkeypatch):
    from src.market.arms import ARM_A
    from src.market.edge import Opportunity
    from src.market.grading import Bet

    opp = Opportunity(home="a", away="b", market=MARKET_1X2, selection="home",
                      fair_prob=0.70, ask=0.40, fair_source="sharp_consensus",
                      ticker="TKR")
    bet = Bet(market=MARKET_1X2, selection="home", home="arsenal", away="chelsea",
              stake=100.0, price=0.40)
    monkeypatch.setattr(matchweek, "fetch_orderbook",
                        lambda c, t: {"orderbook_fp": {"no_dollars": [
                            ["0.6000", "100.00"], ["0.5900", "100000.00"]]}})
    plans, notes = matchweek.reprice_at_fill(
        {ARM_A: [{"bet": bet, "opportunity": opp, "stake_plan": None}]}, client=object())
    kept = plans[ARM_A][0]["bet"]
    assert kept.price > 0.40                    # true fill, worse than the quote
    assert kept.quoted_ask == 0.40              # and the quote is preserved
    assert kept.fill_contracts > 0


def test_reprice_walks_the_no_side_for_a_no_bet(monkeypatch):
    """
    Regression, 2026-09-09. A BTTS NO bet was priced off the YES ask ladder,
    booking a lopsided market's opposite side (Valencia–Barcelona BTTS NO
    quoted 0.59, booked 0.41). The fill for a NO bet must come from yes_dollars.
    """
    from src.market.arms import ARM_A
    from src.market.edge import Opportunity
    from src.market.grading import Bet

    opp = Opportunity(home="a", away="b", market=MARKET_BTTS, selection="no",
                      fair_prob=0.70, ask=0.59, fair_source="sharp_derived",
                      ticker="TKR")
    bet = Bet(market=MARKET_BTTS, selection="no", home="valencia", away="barcelona",
              stake=100.0, price=0.59)
    monkeypatch.setattr(matchweek, "fetch_orderbook",
                        lambda c, t: {"orderbook_fp": {
                            "no_dollars": [["0.5800", "1.00"]],           # YES ask 0.42 — must be ignored
                            "yes_dollars": [["0.4000", "100000.00"]]}})   # NO ask 0.60
    plans, notes = matchweek.reprice_at_fill(
        {ARM_A: [{"bet": bet, "opportunity": opp, "stake_plan": None}]}, client=object())
    kept = plans[ARM_A][0]["bet"]
    assert kept.price == pytest.approx(0.60)          # NO ask, not the 0.42 YES ask
    assert kept.quoted_ask == 0.59


def test_unreadable_book_drops_the_bet_rather_than_booking_the_quote(monkeypatch):
    from src.market.arms import ARM_A
    from src.market.edge import Opportunity
    from src.market.grading import Bet

    opp = Opportunity(home="a", away="b", market=MARKET_1X2, selection="home",
                      fair_prob=0.70, ask=0.40, fair_source="sharp_consensus",
                      ticker="TKR")
    bet = Bet(market=MARKET_1X2, selection="home", home="arsenal", away="chelsea",
              stake=100.0, price=0.40)
    def boom(c, t):
        raise RuntimeError("503")
    monkeypatch.setattr(matchweek, "fetch_orderbook", boom)
    plans, notes = matchweek.reprice_at_fill(
        {ARM_A: [{"bet": bet, "opportunity": opp, "stake_plan": None}]}, client=object())
    assert plans[ARM_A] == []
    assert "orderbook unavailable" in notes[0]["reason"]


# --- Bet window --------------------------------------------------------------

from datetime import datetime, timedelta, timezone


def _mk(days_ahead, **kw):
    ko = (datetime(2026, 8, 14, 9, tzinfo=timezone.utc)
          + timedelta(days=days_ahead)).isoformat().replace("+00:00", "Z")
    return {"home": "arsenal", "away": "chelsea", "market": MARKET_1X2,
            "selection": "home", "ask": 0.4, "kickoff": ko, **kw}


NOW = datetime(2026, 8, 14, 9, tzinfo=timezone.utc)


def test_window_keeps_the_coming_week_and_drops_the_rest():
    keep, far, undated = matchweek.within_bet_window(
        [_mk(1), _mk(6), _mk(9), _mk(14)], now=NOW)
    assert len(keep) == 2 and len(far) == 2 and undated == []


def test_consecutive_runs_never_overlap():
    """
    The whole point of the window. Kalshi lists ~14 days ahead, so without this
    a Friday run stakes fixtures the NEXT Friday run would stake again --
    double exposure on one outcome, silently doubling the per-fixture cap.

    Eight days would not be safe: Friday + 8 reaches into the next Friday's
    window, so the fixtures in the overlap get bet twice.
    """
    fixtures = [_mk(d) for d in range(0, 15)]
    week1, _, _ = matchweek.within_bet_window(fixtures, now=NOW)
    week2, _, _ = matchweek.within_bet_window(fixtures, now=NOW + timedelta(days=7))
    assert week1 and week2
    assert not ({m["kickoff"] for m in week1} & {m["kickoff"] for m in week2})


def test_undated_market_is_never_bet():
    """No kickoff means we cannot prove it falls in exactly one window."""
    keep, far, undated = matchweek.within_bet_window(
        [_mk(1), {"home": "a", "away": "b", "market": MARKET_1X2, "ask": 0.4}], now=NOW)
    assert len(keep) == 1 and len(undated) == 1


def test_pre_kickoff_drops_in_play_markets():
    """
    Kalshi leaves a market listed after kickoff, but an in-play ask reflects
    the live score, not the pre-match line the model priced against. Snapshot
    telemetry must not let that masquerade as a real divergence.
    """
    started = _mk(-1)
    upcoming = _mk(1)
    far_out = _mk(30)
    kept = matchweek._pre_kickoff([started, upcoming, far_out], now=NOW)
    assert kept == [upcoming, far_out]


def test_pre_kickoff_drops_undated_markets():
    kept = matchweek._pre_kickoff(
        [{"home": "a", "away": "b", "market": MARKET_1X2, "ask": 0.4}], now=NOW)
    assert kept == []


def test_quiet_week_is_a_warning_not_a_failure(monkeypatch):
    """
    Markets listed but all kicking off later is a normal week during an
    international break — about five a season. Failing would fire an alert each
    time and train us to ignore them. Zero markets listed at all IS still a
    failure: that is the signature of the parsing bug that silently dropped
    every market on the exchange.
    """
    far = dict(_mk(0), kickoff=(datetime.now(timezone.utc) + timedelta(days=30)).isoformat())
    monkeypatch.setattr(matchweek, "collect_kalshi", lambda: [far])
    rep = matchweek.run_stake(dry_run=True)
    assert rep.ok                                        # not a failure
    assert any("none kick off within" in e for e in rep.errors)   # but still visible
    assert rep.details["markets_listed"] == 1 and rep.details["markets"] == 0


def test_nothing_listed_anywhere_is_a_quiet_week_not_a_failure(monkeypatch):
    """
    During an international break Kalshi lists nothing at all. That used to
    hard-fail the stake run, because empty looked identical to the parser
    dropping every market; the two are now told apart in collect_kalshi.
    """
    monkeypatch.setattr(matchweek, "collect_kalshi", lambda: [])
    rep = matchweek.run_stake(dry_run=True)
    assert rep.ok                                              # not a failure
    assert any("Normal during an international break" in e for e in rep.errors)
    assert rep.details["markets_listed"] == 0


def test_markets_arriving_but_none_parsing_still_aborts(monkeypatch):
    """The 2026-09-04 signature: Kalshi returned markets and every one was
    dropped by the parser. That must stay a hard failure."""
    monkeypatch.setattr(matchweek, "KalshiClient", lambda: object())
    monkeypatch.setattr(matchweek, "_fetch_kalshi_once",
                        lambda c: ([{"ticker": "KXEPLGAME-X-Y", "series_ticker": "KXEPLGAME",
                                     "title": "gibberish", "status": "active",
                                     "yes_ask_dollars": "0.40"}], {"KXEPLGAME": 1}))
    with pytest.raises(matchweek.PipelineAborted, match="none parsed"):
        matchweek.collect_kalshi()


def test_unparseable_kickoff_is_undated_not_kept():
    keep, _, undated = matchweek.within_bet_window([_mk(1, kickoff="not a date")], now=NOW)
    assert keep == [] and len(undated) == 1


# --- Series safety ----------------------------------------------------------

def test_laliga2_is_excluded():
    """KXLALIGA2* is the Spanish SECOND division. Betting it would be a real loss."""
    assert km.is_excluded("KXLALIGA2GAME-ABC")
    assert km.is_excluded("KXLALIGA2TOTAL-ABC")
    assert not km.is_excluded("KXLALIGAGAME-ABC")


def test_halves_are_excluded():
    assert km.is_excluded("KXEPL1HTOTAL-X") and km.is_excluded("KXEPL2H-X")


def test_series_lookup_is_exact_not_prefix():
    lookup = km.series_lookup()
    assert lookup["KXLALIGAGAME"] == ("laliga", MARKET_1X2)
    assert "KXLALIGA2GAME" not in lookup


def test_all_six_in_scope_series_present():
    assert len(km.all_series_tickers()) == 6


# --- Parsing ----------------------------------------------------------------

def test_parses_1x2_home_selection():
    out = km.normalise([raw("KXEPLGAME-ARSCHE", "KXEPLGAME",
                            "Arsenal vs Chelsea", sub="Arsenal")])
    assert len(out) == 1
    assert out[0]["home"] == "arsenal" and out[0]["away"] == "chelsea"
    assert out[0]["selection"] == "home" and out[0]["market"] == MARKET_1X2


def test_parses_draw_and_away():
    draw = km.normalise([raw("KXEPLGAME-1", "KXEPLGAME", "Arsenal vs Chelsea", sub="Draw")])
    away = km.normalise([raw("KXEPLGAME-2", "KXEPLGAME", "Arsenal vs Chelsea", sub="Chelsea")])
    assert draw[0]["selection"] == "draw"
    assert away[0]["selection"] == "away"


def test_canonicalises_team_names_from_kalshi():
    out = km.normalise([raw("KXEPLGAME-X", "KXEPLGAME",
                            "Man United vs Nott'm Forest", sub="Man United")])
    assert out[0]["home"] == "manchester united"
    assert out[0]["away"] == "nottingham forest"


def test_totals_produces_both_sides_when_no_ask_present():
    out = km.normalise([raw("KXEPLTOTAL-X", "KXEPLTOTAL", "Arsenal vs Chelsea",
                            yes_ask=0.55, sub="Over 2.5", no_ask_dollars=0.47)])
    sels = {(o["selection"], o["line"], o["ask"]) for o in out}
    assert ("over", 2.5, 0.55) in sels
    assert ("under", 2.5, 0.47) in sels


def test_btts_produces_yes_and_no():
    out = km.normalise([raw("KXEPLBTTS-X", "KXEPLBTTS", "Arsenal vs Chelsea",
                            yes_ask=0.60, no_ask_dollars=0.42)])
    assert {o["selection"] for o in out} == {"yes", "no"}


def test_cents_prices_are_converted():
    out = km.normalise([raw("KXEPLGAME-X", "KXEPLGAME", "Arsenal vs Chelsea",
                            sub="Arsenal", yes_ask=45.0)])
    assert out[0]["ask"] == pytest.approx(0.45)


def test_unparseable_rows_are_dropped_not_guessed():
    assert km.normalise([raw("KXEPLGAME-X", "KXEPLGAME", "some nonsense title")]) == []
    assert km.normalise([raw("KXEPLGAME-X", "KXEPLGAME", "Arsenal vs Chelsea", sub="???")]) == []


def test_unknown_team_is_dropped():
    assert km.normalise([raw("KXEPLGAME-X", "KXEPLGAME",
                             "Wednesfield FC vs Chelsea", sub="Chelsea")]) == []


def test_closed_markets_skipped():
    assert km.normalise([raw("KXEPLGAME-X", "KXEPLGAME", "Arsenal vs Chelsea",
                             sub="Arsenal", status="closed")]) == []


def test_out_of_scope_series_ignored():
    assert km.normalise([raw("KXEPLCORNERS-X", "KXEPLCORNERS",
                             "Arsenal vs Chelsea", sub="Over 9.5")]) == []


# --- Fail-closed ------------------------------------------------------------

def test_stake_places_nothing_when_kalshi_unavailable(monkeypatch):
    from src.market.kalshi_client import KalshiUnavailable
    monkeypatch.setattr(matchweek, "collect_kalshi",
                        lambda: (_ for _ in ()).throw(KalshiUnavailable("down")))
    rep = matchweek.run_stake()
    assert not rep.ok and rep.errors
    assert all(a["bankroll"] == 10_000.0 for a in ledger.load_state()["arms"].values())


def test_stake_places_nothing_when_odds_unavailable(monkeypatch):
    from src.data.odds_api import OddsUnavailable
    monkeypatch.setattr(matchweek, "collect_kalshi",
                        lambda: [{"home": "arsenal", "away": "chelsea", "league": "epl",
                                  "market": MARKET_1X2, "selection": "home",
                                  "ask": 0.40, "kickoff": _soon()}])
    monkeypatch.setattr(matchweek, "collect_fair_values",
                        lambda: (_ for _ in ()).throw(OddsUnavailable("no odds")))
    rep = matchweek.run_stake()
    assert not rep.ok
    assert all(a["bankroll"] == 10_000.0 for a in ledger.load_state()["arms"].values())


def test_stake_with_nothing_listed_places_nothing(monkeypatch):
    monkeypatch.setattr(matchweek, "collect_kalshi", lambda: [])
    rep = matchweek.run_stake()
    assert rep.ok and rep.details["markets"] == 0
    assert all(a["bankroll"] == 10_000.0 for a in ledger.load_state()["arms"].values())


# --- Kickoff: Kalshi publishes a resolution time, not a kickoff ---------------
#
# Regression, 2026-09-22. occurrence_datetime is kickoff +3h on GAME series and
# +4h on TOTAL/BTTS, verified against football-data on 13 fixtures. Read as
# kickoff, it let the Sunday stake run (drifting to ~15:30 UTC) bet Atletico v
# Real Madrid 78 minutes in and Valencia v Barcelona 46 minutes in, and let
# snapshots stamp mid-match prices as closing prices.

def test_kickoff_is_derived_from_the_resolution_time_per_series():
    game = {"occurrence_datetime": "2026-09-20T17:15:00Z"}
    total = {"occurrence_datetime": "2026-09-20T18:15:00Z"}
    assert km.kickoff_from(game, MARKET_1X2) == "2026-09-20T14:15:00Z"
    assert km.kickoff_from(total, MARKET_TOTALS) == "2026-09-20T14:15:00Z"
    assert km.kickoff_from(total, MARKET_BTTS) == "2026-09-20T14:15:00Z"


def test_a_market_with_no_occurrence_time_is_undated_not_close_time():
    """close_time is days after the match; standing it in for kickoff would
    reopen the in-play hole far wider than before."""
    m = {"close_time": "2026-09-23T01:00:00Z"}
    assert km.kickoff_from(m, MARKET_1X2) is None


def test_a_match_already_underway_is_outside_the_window():
    """The Atletico v Real Madrid case: resolution 17:15, stake at 15:32."""
    ko = km.kickoff_from({"occurrence_datetime": "2026-09-20T17:15:00Z"}, MARKET_1X2)
    stake_run = datetime(2026, 9, 20, 15, 32, tzinfo=timezone.utc)
    keep, started, _ = matchweek.within_bet_window(
        [{"home": "atletico madrid", "away": "real madrid", "kickoff": ko}], now=stake_run)
    assert keep == [] and len(started) == 1


def test_bookmaker_kickoff_wins_when_earlier_and_drift_is_flagged():
    fair = {("atletico madrid", "real madrid"): {"_commence": "2026-09-20T14:15:00Z"}}
    late = [{"home": "atletico madrid", "away": "real madrid",
             "kickoff": "2026-09-20T17:15:00Z"}]          # the old, raw reading
    fixed, drift = matchweek.reconcile_kickoffs(late, fair)
    assert fixed[0]["kickoff"] == "2026-09-20T14:15:00Z"
    assert drift == [["atletico madrid", "real madrid", 180]]


def test_agreeing_kickoffs_raise_no_flag():
    fair = {("atletico madrid", "real madrid"): {"_commence": "2026-09-20T14:15:00Z"}}
    ok = [{"home": "atletico madrid", "away": "real madrid",
           "kickoff": "2026-09-20T14:15:00Z"}]
    fixed, drift = matchweek.reconcile_kickoffs(ok, fair)
    assert drift == [] and fixed[0]["kickoff"] == "2026-09-20T14:15:00Z"


def test_dry_run_plans_without_placing(monkeypatch):
    # A dry run still walks the order book: showing what WOULD be bet is only
    # useful if the prices shown are ones we could actually have got.
    monkeypatch.setattr(matchweek, "fetch_orderbook",
                        lambda c, t: {"orderbook_fp": {"no_dollars": [["0.6000", "1000000.00"]]}})
    monkeypatch.setattr(matchweek, "collect_kalshi",
                        lambda: [{"home": "arsenal", "away": "chelsea", "league": "epl",
                                  "market": MARKET_1X2, "selection": "home",
                                  "ask": 0.40, "kickoff": _soon(), "ticker": "TKR"}])
    monkeypatch.setattr(matchweek, "collect_fair_values",
                        lambda: {("arsenal", "chelsea"): {MARKET_1X2: {"home": 0.55}}})
    monkeypatch.setattr(matchweek, "collect_model_probs", lambda fx, **kw: {})
    rep = matchweek.run_stake(dry_run=True)
    assert rep.ok and rep.details["planned"]["A_divergence_kelly"] == 1
    assert all(a["bankroll"] == 10_000.0 for a in ledger.load_state()["arms"].values())


def test_report_is_written_to_disk(monkeypatch):
    monkeypatch.setattr(matchweek, "collect_kalshi", lambda: [])
    matchweek.run_stake()
    assert list((matchweek.LOG_DIR).glob("*_stake.json"))


# --- Settle -----------------------------------------------------------------

def test_settle_records_results_and_voids():
    from src.market.grading import Bet
    ledger.place_bet("A_divergence_kelly",
                     Bet(market=MARKET_1X2, selection="home", home="arsenal",
                         away="chelsea", stake=100.0, price=0.5))
    ledger.place_bet("B_divergence_flat",
                     Bet(market=MARKET_1X2, selection="home", home="everton",
                         away="fulham", stake=100.0, price=0.5))
    rep = matchweek.run_settle(
        results=[MatchResult("arsenal", "chelsea", 2, 0)],
        voids=[("everton", "fulham", "postponed")])
    assert rep.ok
    assert rep.details["settled"] == 1 and rep.details["voided"] == 1
    st = ledger.load_state()
    assert st["arms"]["B_divergence_flat"]["bankroll"] == 10_000.0     # refunded


def test_stake_records_edge_distribution_at_decision_time(monkeypatch, tmp_path):
    """
    The Friday run must record how far the market sat from the arms' bar.

    Arms A and B decline most weeks. Recording only that they planned nothing
    cannot distinguish "nowhere near the bar" from "missed it by a basis
    point", and that distinction is the entire evidence base for the season's
    A-versus-B conclusion. The snapshots sample near kickoff; this samples the
    moment the decision is actually made.
    """
    from src.market import ledger as _ledger
    from src.pipeline import matchweek as mw
    monkeypatch.setattr(_ledger, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(_ledger, "LEDGER_PATH", str(tmp_path / "l.json"))
    monkeypatch.setattr(mw, "LOG_DIR", tmp_path / "logs")

    monkeypatch.setattr(mw, "collect_kalshi", lambda: [
        {"home": "arsenal", "away": "chelsea", "market": "1x2", "selection": "home",
         "ask": 0.40, "league": "epl", "kickoff": _soon()},
    ])
    monkeypatch.setattr(mw, "collect_fair_values", lambda: {
        ("arsenal", "chelsea"): {"1x2": {"home": 0.55, "draw": 0.25, "away": 0.20}},
    })
    monkeypatch.setattr(mw, "collect_model_probs", lambda fx, **kw: {})

    report = mw.run_stake(dry_run=True)
    dist = report.details["edge_distribution"]
    assert dist["n"] >= 1
    assert "max" in dist and "median" in dist and "count_over" in dist


def test_stake_edge_distribution_costs_no_extra_odds_call(monkeypatch, tmp_path):
    """It must reuse the fair values already built, not fetch them again."""
    from src.market import ledger as _ledger
    from src.pipeline import matchweek as mw
    monkeypatch.setattr(_ledger, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(_ledger, "LEDGER_PATH", str(tmp_path / "l.json"))
    monkeypatch.setattr(mw, "LOG_DIR", tmp_path / "logs")

    calls = []
    monkeypatch.setattr(mw, "collect_kalshi", lambda: [
        {"home": "arsenal", "away": "chelsea", "market": "1x2", "selection": "home",
         "ask": 0.40, "league": "epl", "kickoff": _soon()},
    ])

    def _fair():
        calls.append(1)
        return {("arsenal", "chelsea"): {"1x2": {"home": 0.55, "draw": 0.25, "away": 0.20}}}

    monkeypatch.setattr(mw, "collect_fair_values", _fair)
    monkeypatch.setattr(mw, "collect_model_probs", lambda fx, **kw: {})

    mw.run_stake(dry_run=True)
    assert len(calls) == 1, f"collect_fair_values called {len(calls)}x; must be reused"


def test_snapshot_edge_distribution_excludes_in_play_markets(monkeypatch, tmp_path):
    """
    A goal scored after kickoff can blow a live Kalshi ask miles from the
    static pre-match fair value the model priced. That is not a missed edge,
    and it must not appear in the telemetry the season's A/B/D conclusion
    rests on.
    """
    from src.market import ledger as _ledger
    from src.pipeline import matchweek as mw
    monkeypatch.setattr(_ledger, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(_ledger, "LEDGER_PATH", str(tmp_path / "l.json"))
    monkeypatch.setattr(mw, "LOG_DIR", tmp_path / "logs")

    monkeypatch.setattr(mw, "collect_kalshi", lambda: [
        {"home": "arsenal", "away": "chelsea", "market": "1x2", "selection": "home",
         "ask": 0.90, "league": "epl", "kickoff": _soon(days=-1)},   # already started
        {"home": "liverpool", "away": "everton", "market": "1x2", "selection": "home",
         "ask": 0.40, "league": "epl", "kickoff": _soon(days=2)},
    ])
    monkeypatch.setattr(mw, "collect_fair_values", lambda: {
        ("arsenal", "chelsea"): {"1x2": {"home": 0.20, "draw": 0.30, "away": 0.50}},
        ("liverpool", "everton"): {"1x2": {"home": 0.55, "draw": 0.25, "away": 0.20}},
    })

    report = mw.run_snapshot()
    dist = report.details["edge_distribution"]
    assert dist["n"] == 1


def _snapshot_env(monkeypatch, tmp_path):
    from src.market import ledger as _ledger
    from src.pipeline import matchweek as mw
    monkeypatch.setattr(_ledger, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(_ledger, "LEDGER_PATH", str(tmp_path / "l.json"))
    monkeypatch.setattr(mw, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(mw, "collect_kalshi", lambda: [
        {"home": "liverpool", "away": "everton", "market": "1x2", "selection": "home",
         "ask": 0.40, "league": "epl", "kickoff": _soon(days=2)},
    ])
    return mw


def test_closing_only_snapshot_never_calls_the_odds_api(monkeypatch, tmp_path):
    """The closer fires one of these per kickoff slot; pricing each spent October's credits."""
    mw = _snapshot_env(monkeypatch, tmp_path)
    monkeypatch.setattr(mw, "collect_fair_values",
                        lambda: (_ for _ in ()).throw(AssertionError("Odds API called")))
    report = mw.run_snapshot(closing_only=True)
    assert report.ok and not report.errors
    assert "edge_distribution" not in report.details


def test_snapshot_warns_when_the_odds_api_is_down(monkeypatch, tmp_path):
    """A dead key used to sit inside the details with ok=True and exit 0, for two days."""
    from src.data.odds_api import OddsUnavailable
    mw = _snapshot_env(monkeypatch, tmp_path)

    def dead():
        raise OddsUnavailable("Odds API returned 401: OUT_OF_USAGE_CREDITS")
    monkeypatch.setattr(mw, "collect_fair_values", dead)
    report = mw.run_snapshot()
    assert report.ok                       # the closes were still stamped
    assert any("OUT_OF_USAGE_CREDITS" in e for e in report.errors)   # -> exit 2


def test_low_quota_is_a_warning(monkeypatch, tmp_path):
    from src.data import odds_api
    mw = _snapshot_env(monkeypatch, tmp_path)
    monkeypatch.setattr(mw, "collect_fair_values", lambda: {})
    monkeypatch.setattr(odds_api, "LAST_QUOTA", mw.QUOTA_WARN - 1)
    report = mw.run_snapshot()
    assert any("credits left" in e for e in report.errors)


def test_preflight_projects_credits_to_the_monthly_reset():
    from src.pipeline.run import _odds_credits_until_reset
    # 15 Oct 2026 13:53, when preflight read 152: 16.42 days to 1 Nov at 36 a week.
    assert _odds_credits_until_reset(datetime(2026, 10, 15, 13, 53, tzinfo=timezone.utc)) == 85
    # December rolls over into January.
    assert _odds_credits_until_reset(datetime(2026, 12, 31, tzinfo=timezone.utc)) <= 6


def test_overdue_bets_are_flagged_and_fresh_ones_are_not():
    """A bet the results feed never returns would otherwise sit open forever, silently."""
    from src.pipeline import matchweek as mw
    now = datetime(2026, 11, 24, 9, tzinfo=timezone.utc)
    state = {"arms": {"C_model_kelly": {"active_bets": [
        {"home": "getafe", "away": "rayo vallecano", "market": "1x2", "selection": "home",
         "kickoff": "2026-11-10T19:00:00Z"},                       # 14 days ago
        {"home": "arsenal", "away": "everton", "market": "1x2", "selection": "home",
         "kickoff": "2026-11-22T14:00:00Z"},                       # two days ago
    ], "active_parlays": []}}}
    out = mw.overdue_bets(state, now=now)
    assert [o[1] for o in out] == ["getafe"]


def test_bare_cent_fields_are_always_cents():
    """Review: a 1-cent quote in a bare field was read as $1.00."""
    assert km._price({"yes_ask": 1}) == pytest.approx(0.01)
    assert km._bid({"yes_bid": 1}) == pytest.approx(0.01)
    assert km._price({"yes_ask_dollars": "0.4500"}) == pytest.approx(0.45)


def test_overdue_ignores_graded_parlay_legs_and_catches_stuck_orders():
    from src.pipeline import matchweek as mw
    now = datetime(2026, 11, 24, 9, tzinfo=timezone.utc)
    state = {"arms": {
        "D_parlay": {"active_bets": [], "active_parlays": [{"legs": [
            {"home": "a", "away": "b", "kickoff": "2026-11-17T15:00:00Z", "result": "WIN"},
            {"home": "c", "away": "d", "kickoff": "2026-11-25T15:00:00Z"}]}]},
        "E_maker_flat": {"active_bets": [], "active_parlays": [], "active_orders": [
            {"home": "e", "away": "f", "market": "1x2", "selection": "home",
             "kickoff": "2026-11-10T15:00:00Z"}]},
    }}
    out = mw.overdue_bets(state, now=now)
    assert [o[1] for o in out] == ["order"]


def test_snapshot_with_nothing_pre_kickoff_spends_no_odds_credit(monkeypatch, tmp_path):
    mw = _snapshot_env(monkeypatch, tmp_path)
    monkeypatch.setattr(mw, "collect_kalshi", lambda: [
        {"home": "liverpool", "away": "everton", "market": "1x2", "selection": "home",
         "ask": 0.40, "league": "epl", "kickoff": _soon(days=-1)}])
    monkeypatch.setattr(mw, "collect_fair_values",
                        lambda: (_ for _ in ()).throw(AssertionError("Odds API called")))
    report = mw.run_snapshot()
    assert report.ok and report.details["edge_distribution"]["n"] == 0
    assert "shadow" in report.details           # the close count is no longer overwritten


def test_settle_resolves_an_arm_e_order_then_grades_the_fill(monkeypatch):
    """The settle wiring for arm E: tape read, fill booked, then graded in one run."""
    order = {"market": "1x2", "selection": "home", "home": "arsenal", "away": "chelsea",
             "line": None, "league": "epl", "kickoff": "2026-11-21T15:00:00Z",
             "ticker": "T", "stake": 100.0, "limit": 0.48, "contracts": 208.3333,
             "fair_prob": 0.52, "label": "Arsenal vs Chelsea"}
    ledger.place_order("E_maker_flat", order)
    st = ledger.load_state()
    st["arms"]["E_maker_flat"]["active_orders"][0]["posted_utc"] = "2026-11-20T10:00:00+00:00"
    ledger.save_state(st)
    monkeypatch.setattr(matchweek, "KalshiClient", lambda: object())
    monkeypatch.setattr(matchweek, "fetch_trades", lambda c, t, a, b: [
        {"created_time": "2026-11-20T12:00:00Z", "yes_price_dollars": "0.4600",
         "no_price_dollars": "0.5400", "count_fp": "500"}])
    rep = matchweek.run_settle(results=[MatchResult("arsenal", "chelsea", 2, 0)], voids=[])
    assert rep.ok and rep.details["orders"]["filled"] == 1 and rep.details["settled"] == 1
    book = ledger.load_state()["arms"]["E_maker_flat"]
    assert book["history"][0]["result"] == "WIN"
    assert book["bankroll"] == pytest.approx(9900.0 + 100.0 / 0.48, abs=0.01)


def test_fetch_trades_follows_the_cursor_and_fails_on_errors():
    class _Resp:
        def __init__(self, code, body):
            self.status_code, self._b = code, body

        def json(self):
            return self._b

    class _Client:
        def __init__(self, pages):
            self.pages = pages

        def _request(self, method, path, params=None):
            return self.pages.pop(0)

    t0 = datetime(2026, 11, 20, tzinfo=timezone.utc)
    t1 = datetime(2026, 11, 21, tzinfo=timezone.utc)
    pages = [_Resp(200, {"trades": [1, 2], "cursor": "c"}), _Resp(200, {"trades": [3], "cursor": ""})]
    assert matchweek.fetch_trades(_Client(pages), "T", t0, t1) == [1, 2, 3]
    with pytest.raises(Exception):
        matchweek.fetch_trades(_Client([_Resp(429, {})]), "T", t0, t1)


# --- near-kickoff pricing, named markets, missed closes (2026-12-22) ------------

def _near_env(monkeypatch, tmp_path, credits):
    from src.data import odds_api
    from src.market import shadow
    mw = _snapshot_env(monkeypatch, tmp_path)
    monkeypatch.setattr(shadow, "SHADOW_DIR", tmp_path / "shadow")
    soon = (datetime.now(timezone.utc) + timedelta(minutes=20)).isoformat()
    monkeypatch.setattr(mw, "collect_kalshi", lambda: [
        {"home": "liverpool", "away": "everton", "market": "1x2", "selection": "home",
         "ask": 0.50, "bid": 0.48, "ticker": "T1", "league": "epl", "kickoff": soon},
        {"home": "getafe", "away": "elche", "market": "1x2", "selection": "home",
         "ask": 0.50, "bid": 0.48, "ticker": "T2", "league": "laliga", "kickoff": _soon(days=2)}])
    monkeypatch.setattr(odds_api, "quota_remaining", lambda: credits)
    monkeypatch.setattr(mw, "KalshiClient", lambda: object())
    monkeypatch.setattr(mw, "fetch_orderbook", lambda c, t: {"no_dollars": [["0.50", "300"]]})
    calls = []

    def fair(leagues=("epl", "laliga"), force=False):
        calls.append((list(leagues), force))
        return {("liverpool", "everton"): {"1x2": {"home": 0.56, "draw": 0.24, "away": 0.20}}}
    monkeypatch.setattr(mw, "collect_fair_values", fair)
    return mw, calls


def test_near_kickoff_prices_only_the_league_about_to_start_and_names_the_market(monkeypatch, tmp_path):
    from src.market import shadow
    mw, calls = _near_env(monkeypatch, tmp_path, credits=490)
    report = mw.run_snapshot(closing_only=True, price_near=True)
    assert not report.errors and calls == [(["epl"], True)]
    [top] = report.details["near_kickoff"]["edge_distribution"]["top"]
    assert top["home"] == "liverpool" and top["net_edge"] > 0.02
    assert top["depth"] == {"best_ask": 0.5, "contracts_at_best": 300.0, "fill_100": 0.5}
    assert len(shadow._read("near")) == 1 and shadow._read("observations") == []
    mw.run_snapshot(closing_only=True, price_near=True)       # a restarted closer fires again
    assert len(calls) == 1                                    # and spends nothing


def test_near_kickoff_never_touches_credits_the_scheduled_runs_need(monkeypatch, tmp_path):
    mw, calls = _near_env(monkeypatch, tmp_path, credits=45)
    monkeypatch.setattr(mw, "odds_credits_until_reset", lambda now: 40)
    report = mw.run_snapshot(closing_only=True, price_near=True)
    assert calls == [] and report.ok and not report.errors
    assert "skipped" in report.details["near_kickoff"]


def test_near_credit_rule():
    from src.pipeline import matchweek as mw
    first = datetime(2027, 1, 1, tzinfo=timezone.utc)
    need = mw.odds_credits_until_reset(first)
    assert mw.near_credits_ok(need + mw.CREDIT_RESERVE + 4, 2, first)
    assert not mw.near_credits_ok(need + mw.CREDIT_RESERVE + 3, 2, first)
    assert not mw.near_credits_ok(None, 1, first)
    last = datetime(2027, 1, 31, 20, tzinfo=timezone.utc)
    assert not mw.near_credits_ok(mw.QUOTA_WARN + 1, 1, last)     # never trips the low-quota alert


def test_a_near_pricing_failure_warns_but_keeps_the_close(monkeypatch, tmp_path):
    from src.data.odds_api import OddsUnavailable
    mw, _ = _near_env(monkeypatch, tmp_path, credits=490)

    def dead(*a, **k):
        raise OddsUnavailable("503")
    monkeypatch.setattr(mw, "collect_fair_values", dead)
    report = mw.run_snapshot(closing_only=True, price_near=True)
    assert report.ok and any("near-kickoff" in e for e in report.errors)
    assert report.details["shadow"]["closes"] == 1


def test_scheduled_snapshot_reprices_arm_f_and_leaves_arm_e_alone(monkeypatch, tmp_path):
    mw = _snapshot_env(monkeypatch, tmp_path)
    ko = _soon(days=2)
    monkeypatch.setattr(mw, "collect_kalshi", lambda: [
        {"home": "liverpool", "away": "everton", "market": "1x2", "selection": "home",
         "ask": 0.44, "bid": 0.40, "ticker": "T", "league": "epl", "kickoff": ko}])
    monkeypatch.setattr(mw, "collect_fair_values", lambda: {
        ("liverpool", "everton"): {"1x2": {"home": 0.44, "draw": 0.30, "away": 0.26}}})
    monkeypatch.setattr(mw, "KalshiClient", lambda: object())
    monkeypatch.setattr(mw, "fetch_trades", lambda c, t, a, b: [])
    order = {"market": "1x2", "selection": "home", "home": "liverpool", "away": "everton",
             "line": None, "league": "epl", "kickoff": ko, "ticker": "T", "stake": 100.0,
             "limit": 0.48, "contracts": 208.3333, "fair_prob": 0.52, "label": "L v E"}
    ledger.place_order("E_maker_flat", dict(order))
    ledger.place_order("F_maker_reprice", dict(order))
    report = mw.run_snapshot()
    arms = ledger.load_state()["arms"]
    assert report.details["arm_f_orders"]["repriced"] == 1
    assert arms["F_maker_reprice"]["active_orders"][0]["limit"] == 0.41
    assert arms["E_maker_flat"]["active_orders"][0]["limit"] == 0.48


def test_stake_reports_a_missed_close_once_even_in_a_quiet_week(monkeypatch, tmp_path):
    from src.market import shadow
    mw = _snapshot_env(monkeypatch, tmp_path)
    monkeypatch.setattr(shadow, "SHADOW_DIR", tmp_path / "shadow")
    monkeypatch.setattr(mw, "collect_kalshi", lambda: [])
    now = datetime.now(timezone.utc)
    mk = [{"home": "liverpool", "away": "everton", "market": "1x2", "selection": "home",
           "ask": 0.40, "league": "epl", "kickoff": (now - timedelta(hours=5)).isoformat()}]
    fair = {("liverpool", "everton"): {"1x2": {"home": 0.4, "draw": 0.3, "away": 0.3}}}
    shadow.record_observations(mk, fair, {}, "stake", now=now - timedelta(days=1))
    first = mw.run_stake()
    assert any("no closing price" in e for e in first.errors)
    assert first.details["missed_closes"][0][:2] == ["liverpool", "everton"]
    monkeypatch.setattr(mw, "_last_stake_run", lambda before: now)
    assert not any("no closing price" in e for e in mw.run_stake().errors)


def test_a_response_without_a_trades_list_is_not_an_empty_tape():
    class _Resp:
        status_code = 200

        def json(self):
            return {"cursor": ""}

    class _Client:
        def _request(self, *a, **k):
            return _Resp()
    t = datetime(2026, 11, 20, tzinfo=timezone.utc)
    with pytest.raises(Exception, match="no trades list"):
        matchweek.fetch_trades(_Client(), "T", t, t)


def test_near_kickoff_drops_a_match_the_bookmakers_say_has_started(monkeypatch, tmp_path):
    from src.market import shadow
    mw, _ = _near_env(monkeypatch, tmp_path, credits=490)
    began = (datetime.now(timezone.utc) - timedelta(minutes=40)).isoformat()
    monkeypatch.setattr(mw, "collect_fair_values", lambda *a, **k: {
        ("liverpool", "everton"): {"1x2": {"home": 0.56, "draw": 0.24, "away": 0.20},
                                   "_commence": began}})
    report = mw.run_snapshot(closing_only=True, price_near=True)
    assert report.details["near_kickoff"]["edge_distribution"] == {"n": 0}
    assert shadow._read("near") == []


def test_arm_f_stores_an_earlier_kickoff_even_when_the_market_is_gone(monkeypatch, tmp_path):
    from src.pipeline import matchweek as mw
    monkeypatch.setattr(mw, "KalshiClient", lambda: object())
    order = {"market": "1x2", "selection": "home", "home": "liverpool", "away": "everton",
             "ticker": "T", "stake": 100.0, "limit": 0.48, "contracts": 208.0,
             "kickoff": "2026-12-26T15:00:00Z", "posted_utc": "2026-12-25T10:00:00+00:00"}
    state = {"arms": {"F_maker_reprice": {"bankroll": 9900.0, "active_bets": [],
                                          "active_orders": [order], "order_history": []}}}
    fair = {("liverpool", "everton"): {"_commence": "2026-12-26T14:00:00Z"}}
    assert mw._reprice_arm_f(mw.RunReport("stake", "x"), state, [], fair)      # changed: save it
    assert state["arms"]["F_maker_reprice"]["active_orders"][0]["kickoff"].startswith(
        "2026-12-26T14:00")
