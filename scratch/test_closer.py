"""Closer: trigger a snapshot shortly before each held bet's kickoff."""
from datetime import datetime, timedelta, timezone

from src.pipeline import closer

KO = datetime(2026, 10, 10, 14, 0, tzinfo=timezone.utc)


def _state(*kickoffs, parlay_legs=()):
    bets = [{"kickoff": k.isoformat().replace("+00:00", "Z")} for k in kickoffs]
    parlays = [{"legs": [{"kickoff": k.isoformat().replace("+00:00", "Z")} for k in parlay_legs]}] \
        if parlay_legs else []
    return {"arms": {"A": {"active_bets": bets, "active_parlays": parlays}}}


def test_held_kickoffs_include_parlay_legs_and_dedupe():
    later = KO + timedelta(hours=2)
    got = closer.held_kickoffs(_state(KO, KO, parlay_legs=(KO, later)))
    assert got == {KO, later}


def test_nothing_is_due_before_the_lead_window():
    due, nxt = closer.plan({KO}, KO - timedelta(hours=1), set())
    assert due == [] and nxt == KO - closer.LEAD


def test_due_inside_the_lead_window():
    due, _ = closer.plan({KO}, KO - timedelta(minutes=10), set())
    assert due == [KO]


def test_a_late_start_still_closes_a_fixture_that_has_not_kicked_off():
    """A closer that starts after the window opened must still fire: the
    snapshot is later than ideal but the close is not lost."""
    due, _ = closer.plan({KO}, KO - timedelta(minutes=1), set())
    assert due == [KO]


def test_never_fires_once_the_match_has_started():
    """A price seen after kickoff is in-play, not a close."""
    due, nxt = closer.plan({KO}, KO, set())
    assert due == [] and nxt is None


def test_a_dispatched_kickoff_is_not_repeated():
    due, nxt = closer.plan({KO}, KO - timedelta(minutes=10), {KO})
    assert due == [] and nxt is None


def test_next_due_is_the_soonest_window():
    early, late = KO, KO + timedelta(hours=3)
    _, nxt = closer.plan({late, early}, KO - timedelta(hours=2), set())
    assert nxt == early - closer.LEAD


def test_undated_bets_are_ignored():
    state = {"arms": {"A": {"active_bets": [{"kickoff": None}, {"kickoff": "garbage"}],
                            "active_parlays": []}}}
    assert closer.held_kickoffs(state) == set()


def test_exits_when_nothing_is_held(monkeypatch):
    monkeypatch.setattr(closer, "_read_ledger", lambda: {"arms": {}})
    monkeypatch.setattr(closer, "_dispatch", lambda dry: (_ for _ in ()).throw(AssertionError))
    assert closer.main(["--budget-min", "5"]) == 0


def test_dispatches_then_exits_when_the_last_close_is_done(monkeypatch):
    now = datetime.now(timezone.utc)
    soon = now + timedelta(minutes=5)                  # already inside the lead window
    monkeypatch.setattr(closer, "_read_ledger", lambda: _state(soon))
    calls = []
    monkeypatch.setattr(closer, "_dispatch", lambda dry: calls.append(1) or True)
    monkeypatch.setattr(closer, "_already_dispatched", lambda k: False)
    assert closer.main(["--budget-min", "5"]) == 0
    assert calls == [1]


def test_dispatch_asks_for_a_closing_only_snapshot(monkeypatch):
    """Closer snapshots must not spend Odds API credits."""
    seen = {}

    class _R:
        returncode, stderr = 0, ""
    monkeypatch.setattr(closer.subprocess, "run", lambda cmd, **kw: seen.update(cmd=cmd) or _R())
    assert closer._dispatch(dry_run=False)
    assert "closing_only=true" in seen["cmd"] and "price_near=true" in seen["cmd"]


def test_observed_kickoffs_reads_future_shadow_kickoffs(monkeypatch):
    """Closes for every observed market, not only held ones (review)."""
    import json as _json
    now = datetime(2026, 11, 27, 10, tzinfo=timezone.utc)
    rows = "\n".join(_json.dumps({"kickoff": k}) for k in
                      ("2026-11-28T15:00:00Z", "2026-11-20T15:00:00Z", None))

    class _R:
        def __init__(self, out):
            self.stdout = out.encode()
    monkeypatch.setattr(closer.subprocess, "run", lambda cmd, **kw: _R(rows))
    assert closer.observed_kickoffs(now) == {datetime(2026, 11, 28, 15, tzinfo=timezone.utc)}


def _clock(monkeypatch, start):
    """A clock that only moves when the closer sleeps."""
    t = {"now": start}

    class _DT(datetime):
        @classmethod
        def now(cls, tz=None):
            return t["now"]
    monkeypatch.setattr(closer, "datetime", _DT)
    monkeypatch.setattr(closer.time, "sleep",
                        lambda s: t.update(now=t["now"] + timedelta(seconds=s)))
    monkeypatch.setattr(closer, "observed_kickoffs", lambda now: set())
    monkeypatch.setattr(closer, "_already_dispatched", lambda k: False)
    return t


def test_stays_up_and_hands_over_when_a_kickoff_is_beyond_its_budget(monkeypatch):
    """The 2026-12 bug: it exited here and the next cron start came up to 25h later."""
    _clock(monkeypatch, KO - timedelta(hours=10))
    monkeypatch.setattr(closer, "_read_ledger", lambda: _state(KO))
    ran = []
    monkeypatch.setattr(closer, "_gh_run", lambda *a: ran.append(a[0]) or True)
    assert closer.main(["--budget-min", "345"]) == 0
    assert ran == ["closer.yml"]


def test_a_chain_of_closers_catches_the_kickoff_with_no_cron_at_all(monkeypatch):
    clock = _clock(monkeypatch, KO - timedelta(hours=28))
    monkeypatch.setattr(closer, "_read_ledger", lambda: _state(KO))
    ran = []
    monkeypatch.setattr(closer, "_gh_run", lambda *a: ran.append((a[0], clock["now"])) or True)
    for _ in range(10):
        n = len(ran)
        closer.main(["--budget-min", "345"])
        if not any(r[0] == "closer.yml" for r in ran[n:]):
            break
    snaps = [at for name, at in ran if name == "snapshot.yml"]
    assert len(snaps) == 1 and timedelta(0) < KO - snaps[0] <= closer.LEAD


def test_the_chain_ends_when_nothing_is_ahead(monkeypatch):
    _clock(monkeypatch, KO - closer.HORIZON - timedelta(hours=1))
    monkeypatch.setattr(closer, "_read_ledger", lambda: _state(KO))
    monkeypatch.setattr(closer, "_gh_run", lambda *a: (_ for _ in ()).throw(AssertionError))
    assert closer.main(["--budget-min", "345"]) == 0


def test_a_failed_hand_over_exits_nonzero(monkeypatch):
    _clock(monkeypatch, KO - timedelta(hours=10))
    monkeypatch.setattr(closer, "_read_ledger", lambda: _state(KO))
    monkeypatch.setattr(closer, "_gh_run", lambda *a: False)
    assert closer.main(["--budget-min", "345"]) == 1


def test_a_replacement_closer_does_not_fire_the_same_slot_again(monkeypatch):
    import json as _json
    runs = [{"createdAt": "2026-10-10T13:41:00Z", "conclusion": ""}]

    class _R:
        @property
        def stdout(self):
            return _json.dumps(runs)
    monkeypatch.setattr(closer.subprocess, "run", lambda cmd, **kw: _R())
    assert closer._already_dispatched(KO)
    assert not closer._already_dispatched(KO + timedelta(hours=2))     # another slot
    runs[0]["conclusion"] = "failure"
    assert not closer._already_dispatched(KO)                          # try again

    def down(*a, **k):
        raise OSError("gh missing")
    monkeypatch.setattr(closer.subprocess, "run", down)
    assert not closer._already_dispatched(KO)                          # never miss a close over it
