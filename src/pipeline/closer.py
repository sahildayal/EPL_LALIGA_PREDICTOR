"""
Triggers a snapshot shortly before every held bet's kickoff.

CLV is the metric this season is judged on, and it only exists if a price is
captured just before kickoff. The fixed-time snapshots could not do that:
GitHub starts scheduled jobs hours late (median 2.7h for snapshots this season,
up to 3.9h, and ~5h for settle), so the "Friday 18:00" run landed after
Friday-night kickoffs and Monday's after Monday-night games. By 2026-09-25 arms
A and B had a valid closing price on 0 of their 4 settled bets.

This job does not trust the clock. It wakes every few minutes, reads the
ledger as committed on main, and when a held bet's kickoff is LEAD away it
dispatches the snapshot workflow, whose start latency is seconds rather than
hours. The snapshot does the stamping, so there is exactly one code path that
writes closing prices, and it already refuses anything seen after kickoff.

**It also has to be running.** GitHub starts this job's two-hourly cron about
nine hours apart (25.5h at worst), and until 2026-12-22 a closer with no kickoff
inside its own ~6h budget exited, trusting the next start to come within a
couple of hours. It often did not: between 24 Nov and 13 Dec, 19 of 62 kickoff
slots had no price from the last hour, with every job green. So a closer now
stays up while any kickoff is within HORIZON, and hands over to a fresh one it
dispatches itself when its budget runs out. The cron is only the first spark.

Stdlib only, so the workflow needs no dependency install.

    python -m src.pipeline.closer [--budget-min 345] [--dry-run]
"""
from __future__ import annotations

import argparse
import json
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

LEDGER = "data/processed/season_ledger.json"

#: How long before kickoff to trigger the snapshot. Covers dispatch latency,
#: the runner's dependency install and a queue behind a running stake or
#: settle (they share a concurrency group) with room to spare.
LEAD = timedelta(minutes=20)

#: Stay alive while a kickoff is this close. It has to outlast the longest gap
#: between cron starts, or a closer that exits can leave a slot unwatched: 21 of
#: 176 gaps this season ran past 12h and the longest was 25.5h.
HORIZON = timedelta(hours=30)

#: Longest the loop sleeps without re-reading the ledger, so bets a stake run
#: adds while this job is alive are picked up.
POLL = timedelta(minutes=10)


def _ts(raw):
    if not raw:
        return None
    try:
        t = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def held_kickoffs(state: dict) -> set:
    """Every kickoff that an open single or an open parlay leg depends on."""
    out = set()
    for book in (state.get("arms") or {}).values():
        for bet in book.get("active_bets", []):
            k = _ts(bet.get("kickoff"))
            if k:
                out.add(k)
        for parlay in book.get("active_parlays", []):
            for leg in parlay.get("legs", []):
                k = _ts(leg.get("kickoff"))
                if k:
                    out.add(k)
        # A resting order needs its close too: if it fills, it becomes a bet.
        for order in book.get("active_orders", []):
            k = _ts(order.get("kickoff"))
            if k:
                out.add(k)
    return out


def plan(kickoffs: set, now: datetime, done: set, lead: timedelta = LEAD):
    """
    Returns (due, next_due).

    `due` are kickoffs whose snapshot should fire now: inside the lead window
    and not yet started. A kickoff whose window opened while no closer was
    running is still due, so a late start costs precision, never the close.
    `next_due` is when the soonest future window opens, or None.
    """
    due = sorted(k for k in kickoffs if k not in done and k - lead <= now < k)
    ahead = [k - lead for k in kickoffs if k not in done and k - lead > now]
    return due, (min(ahead) if ahead else None)


def _read_ledger() -> dict:
    """The ledger as committed on main right now, not as checked out."""
    try:
        subprocess.run(["git", "fetch", "-q", "origin", "main"], check=True, timeout=60)
        raw = subprocess.run(["git", "show", f"origin/main:{LEDGER}"],
                             check=True, capture_output=True, timeout=30).stdout
        return json.loads(raw)
    except Exception as exc:                                      # noqa: BLE001
        print(f"[closer] could not read origin/main ({exc}); using the local copy")
        return json.loads(Path(LEDGER).read_text(encoding="utf-8"))


def observed_kickoffs(now: datetime) -> set:
    """
    Kickoffs of every market the shadow ledger observed, from origin/main.

    The shadow ledger records closes only from snapshots in the 4h before a
    kickoff, and scheduled snapshots start 6-7h late, so without this the only
    slots that got a close were the ones an arm held: the selection effect the
    shadow ledger exists to avoid. Closing-only snapshots cost no Odds API credit.
    """
    out = set()
    for month in {now.strftime("%Y-%m"), (now - timedelta(days=8)).strftime("%Y-%m")}:
        path = f"data/processed/shadow/observations_{month}.jsonl"
        try:
            raw = subprocess.run(["git", "show", f"origin/main:{path}"], check=True,
                                 capture_output=True, timeout=30).stdout.decode("utf-8")
        except Exception:                                         # noqa: BLE001
            continue                    # no observations that month yet
        for line in raw.splitlines():
            try:
                k = _ts(json.loads(line).get("kickoff"))
            except ValueError:
                continue
            if k and k > now:
                out.add(k)
    return out


def _dispatch(dry_run: bool) -> bool:
    if dry_run:
        print("[closer] dry run: would dispatch snapshot.yml")
        return True
    # closing_only: these runs exist to stamp Kalshi closes, and pricing each one
    # against the Odds API is what spent October's credits. price_near lets the
    # snapshot spend 2-4 credits on this slot, but only out of what the scheduled
    # runs will not need this month (matchweek.near_credits_ok decides).
    return _gh_run("snapshot.yml", "-f", "closing_only=true", "-f", "price_near=true")


def _already_dispatched(kickoff: datetime, lead: timedelta = LEAD) -> bool:
    """
    True when a snapshot started inside this kickoff's window and has not failed.

    `done` lives in memory, so a closer replaced inside the window used to fire
    the slot twice. Harmless to the data, but every extra run queues for the
    ledger, where GitHub keeps one pending run and cancels the other: possibly a
    stake or a settle. If GitHub cannot be asked, dispatch: a duplicate costs
    less than a missed close.
    """
    try:
        raw = subprocess.run(
            ["gh", "run", "list", "--workflow", "snapshot.yml", "--limit", "20",
             "--json", "createdAt,conclusion"],
            check=True, capture_output=True, text=True, timeout=60).stdout
        runs = json.loads(raw)
    except Exception as exc:                                      # noqa: BLE001
        print(f"[closer] could not list snapshot runs ({exc})")
        return False
    return any((t := _ts(r.get("createdAt"))) and kickoff - lead <= t < kickoff
               and r.get("conclusion") in (None, "", "success") for r in runs)


def _gh_run(*args) -> bool:
    try:
        r = subprocess.run(["gh", "workflow", "run", *args],
                           capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"[closer] dispatch failed: {exc}")
        return False
    if r.returncode != 0:
        print(f"[closer] dispatch failed: {r.stderr.strip()}")
    return r.returncode == 0


def _hand_over(dry_run: bool, tries: int = 5) -> int:
    """Starts the next closer. It cancels this one through the concurrency group."""
    if dry_run:
        print("[closer] dry run: would dispatch the next closer")
        return 0
    for attempt in range(tries):
        if _gh_run("closer.yml"):
            print("[closer] budget spent; the next closer is starting")
            return 0
        if attempt < tries - 1:
            time.sleep(30)
    # Fail loudly: an unwatched kickoff is exactly what went unnoticed before.
    print("[closer] could not start the next closer; kickoffs may go unwatched")
    return 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--budget-min", type=int, default=330,
                    help="stop after this many minutes (the runner hard limit is 360)")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    deadline = datetime.now(timezone.utc) + timedelta(minutes=args.budget_min)
    done: set = set()
    while True:
        now = datetime.now(timezone.utc)
        kickoffs = held_kickoffs(_read_ledger()) | observed_kickoffs(now)
        due, next_due = plan(kickoffs, now, done)
        if now >= deadline and not due:
            if next_due is None or next_due > now + HORIZON:
                print("[closer] budget spent and nothing ahead; exiting")
                return 0
            return _hand_over(args.dry_run)
        if due and not args.dry_run:
            covered = {k for k in due if _already_dispatched(k)}
            if covered:
                done |= covered
                continue
        if due:
            names = ", ".join(k.strftime("%a %H:%M") for k in due)
            if _dispatch(args.dry_run):
                print(f"[closer] {now:%H:%M} snapshot dispatched for kickoff(s) {names}")
                done.update(due)
            else:
                if now >= deadline:
                    return _hand_over(args.dry_run)
                time.sleep(60)         # back off rather than spin on a failing API
            continue
        if next_due is None or next_due > now + HORIZON:
            # Nothing soon enough to be worth waiting for: the cron comes round
            # well inside HORIZON, and every stake run dispatches a closer.
            print(f"[closer] no kickoff within {HORIZON.total_seconds() / 3600:.0f}h; exiting")
            return 0
        wake = min(next_due, now + POLL, deadline)
        time.sleep(max(1.0, (wake - now).total_seconds()))


if __name__ == "__main__":
    raise SystemExit(main())
