"""
meta:
  purpose: Turn a run's event list into user-facing progress: which phase it is
           in, a counter for that phase, an overall percent, and a rate-based
           ETA. Pure, no I/O. Observability only: never reads or affects a
           verdict, score, or state.
  contract: derive_progress(events, cap, now) -> dict | None. Events are dicts
            {type, node, payload, ts} ordered by ts (as GET /runs/{id}/events
            returns them). None when there is nothing to report.
            ETA is deliberately None until there is enough signal to be honest
            (the UI shows "estimating" rather than a wrong number).
  deps: stdlib only.
"""

from __future__ import annotations

from datetime import datetime

# Fraction of a run's wall clock each phase typically owns. Ordering matters
# more than precision: the ETA self-corrects from observed elapsed time, these
# weights just stop the bar from stalling in the long analysis phase.
_DISCOVER_END = 0.05
_FETCH_END = 0.40
_ANALYZE_END = 0.95

# Refuse to show an ETA below these: a guess from 1 second of data is noise.
_MIN_ELAPSED_S = 5
_MIN_FRACTION = 0.05


def _count(events: list[dict], type_: str) -> int:
    return sum(1 for e in events if e.get("type") == type_)


def _last(events: list[dict], type_: str, node: str | None = None) -> dict | None:
    for e in reversed(events):
        if e.get("type") == type_ and (node is None or e.get("node") == node):
            return e
    return None


def derive_progress(
    events: list[dict],
    cap: int | None = None,
    now: datetime | None = None,
) -> dict | None:
    if not events:
        return None

    start = events[0].get("ts")
    now = now or datetime.now(start.tzinfo) if start else None
    elapsed = max(0.0, (now - start).total_seconds()) if (start and now) else 0.0

    phase, label, done, total, fraction = "starting", "Starting", 0, 0, 0.0

    if _last(events, "run_finished"):
        phase, label, fraction = "done", "Finishing up", 1.0
    elif _last(events, "node_started", "cluster"):
        phase, label, fraction = "grouping", "Grouping findings", _ANALYZE_END
    elif (check_started := _last(events, "node_started", "check")) is not None:
        last_checked = _last(events, "material_checked")
        total = int((last_checked or check_started).get("payload", {})
                    .get("materials", 0) or 0)
        done = int(last_checked.get("payload", {}).get("checked", 0)) if last_checked else 0
        share = min(1.0, done / total) if total else 0.0
        phase, label = "analyzing", "Analyzing pages"
        fraction = _FETCH_END + (_ANALYZE_END - _FETCH_END) * share
    elif (fetched := _count(events, "material_fetched")) > 0:
        discovered = _last(events, "pages_discovered")
        total = int((discovered or {}).get("payload", {}).get("candidates", 0) or cap or 0)
        done = fetched
        share = min(1.0, done / total) if total else 0.0
        phase, label = "fetching", "Fetching pages"
        fraction = _DISCOVER_END + (_FETCH_END - _DISCOVER_END) * share
    elif _last(events, "pages_discovered"):
        phase, label, fraction = "discovering", "Finding relevant pages", _DISCOVER_END
    elif _last(events, "node_started", "ingest"):
        # sitemap harvest + LLM URL ranking: minutes on a big site, and the
        # only event until pages_discovered. Name it rather than say "Starting".
        phase, label, fraction = "discovering", "Finding relevant pages", 0.01

    fraction = max(0.0, min(1.0, fraction))

    # An ETA needs a MEASURABLE unit of work. During discovery there is no
    # counter (done/total is 0/0) and the elapsed time is dominated by an
    # unbounded sitemap+ranking step, so extrapolating produced numbers that
    # grew as the run progressed (observed: "35 min left" on a 3 min run).
    # No countable work -> no rate -> say "estimating" instead of guessing.
    eta: int | None = None
    if total > 0 and phase != "done" and elapsed >= _MIN_ELAPSED_S and fraction >= _MIN_FRACTION:
        remaining = elapsed * (1.0 - fraction) / fraction
        eta = int(round(remaining))

    return {
        "phase": phase,
        "label": label,
        "done": done,
        "total": total,
        "pct": int(round(fraction * 100)),
        "eta_seconds": eta,
        "elapsed_seconds": int(round(elapsed)),
    }
