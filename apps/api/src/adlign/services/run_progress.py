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

# Where each phase ends on the PROGRESS BAR. These are display positions, not
# time predictions: they keep the bar moving monotonically through the run.
# The ETA deliberately does NOT use them (see _estimate_remaining) because the
# real proportions swing with sitemap size, page count and site speed.
_DISCOVER_END = 0.05
_FETCH_END = 0.40
_ANALYZE_END = 0.95

# Refuse to show an ETA below these: a guess from 1 second of data is noise.
_MIN_UNITS = 2  # rate from one unit is noise; wait for a second


def _count(events: list[dict], type_: str) -> int:
    return sum(1 for e in events if e.get("type") == type_)


def _last(events: list[dict], type_: str, node: str | None = None) -> dict | None:
    for e in reversed(events):
        if e.get("type") == type_ and (node is None or e.get("node") == node):
            return e
    return None


def _first(events: list[dict], type_: str, node: str | None = None) -> dict | None:
    for e in events:
        if e.get("type") == type_ and (node is None or e.get("node") == node):
            return e
    return None


def _estimate_remaining(
    events: list[dict], phase: str, done: int, total: int, now: datetime | None,
) -> int | None:
    """Seconds left, measured from THIS run's own pace.

    An earlier version extrapolated `elapsed / assumed_phase_fraction`, which
    needs the phase weights to be right. They are not, and cannot be: on one
    measured run discovery took 25% of the wall clock against an assumed 5%,
    and those proportions shift with sitemap size, page count and site speed.
    Dividing a discovery-dominated elapsed time by a 5% fraction is what
    produced an 83-minute estimate on a three-minute run.

    So estimate from what this run has actually demonstrated:
      analyzing - time spent analysing per material, applied to the rest.
      fetching  - time spent fetching per page, applied to the pages left,
                  plus the same per-page cost for the analysis still to come
                  (a prior, until analysis reports a rate of its own).
    Anything without countable units returns None and the UI says
    "estimating" rather than showing a number it cannot stand behind.
    """
    if now is None or total <= 0 or done < _MIN_UNITS or phase not in ("fetching", "analyzing"):
        return None

    marker = ({"analyzing": _first(events, "node_started", "check")}
              .get(phase)
              or _first(events, "pages_discovered")
              or _first(events, "material_fetched"))
    started = (marker or {}).get("ts")
    if started is None:
        return None

    in_phase = (now - started).total_seconds()
    if in_phase <= 0:
        return None

    per_unit = in_phase / done
    remaining = (total - done) * per_unit
    if phase == "fetching":
        remaining += total * per_unit  # analysis still to come
    return max(0, int(round(remaining)))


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

    eta = _estimate_remaining(events, phase, done, total, now)

    return {
        "phase": phase,
        "label": label,
        "done": done,
        "total": total,
        "pct": int(round(fraction * 100)),
        "eta_seconds": eta,
        "elapsed_seconds": int(round(elapsed)),
    }
