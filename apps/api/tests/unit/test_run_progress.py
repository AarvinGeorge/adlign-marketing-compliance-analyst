"""
meta:
  purpose: Unit tests for the pure run-progress derivation: turn a run's event
           list into a phase, a counter, an overall percent, and a rate-based
           ETA. No I/O. Observability only.
  deps: pytest; adlign.services.run_progress.
"""

from datetime import UTC, datetime, timedelta

from adlign.services.run_progress import derive_progress

T0 = datetime(2026, 7, 24, 12, 0, 0, tzinfo=UTC)


def ev(type_, node, payload=None, at=0):
    return {"type": type_, "node": node, "payload": payload or {},
            "ts": T0 + timedelta(seconds=at)}


def test_no_events_returns_none():
    assert derive_progress([], cap=20, now=T0) is None


def test_starting_before_any_work():
    p = derive_progress([ev("run_started", "graph", at=0)], cap=20,
                        now=T0 + timedelta(seconds=1))
    assert p["phase"] == "starting"
    assert p["pct"] == 0


def test_fetching_counts_materials():
    evs = [ev("run_started", "graph", at=0),
           ev("pages_discovered", "ingest", {"candidates": 20}, at=2),
           ev("material_fetched", "ingest", at=3),
           ev("material_fetched", "ingest", at=4)]
    p = derive_progress(evs, cap=20, now=T0 + timedelta(seconds=5))
    assert p["phase"] == "fetching"
    assert p["done"] == 2 and p["total"] == 20
    assert "Fetching" in p["label"]
    assert 0 < p["pct"] < 40


def test_analyzing_uses_material_checked():
    evs = [ev("run_started", "graph", at=0),
           ev("material_fetched", "ingest", at=1),
           ev("node_started", "check", {"materials": 20}, at=2),
           ev("material_checked", "check", {"checked": 5, "materials": 20}, at=30)]
    p = derive_progress(evs, cap=20, now=T0 + timedelta(seconds=31))
    assert p["phase"] == "analyzing"
    assert p["done"] == 5 and p["total"] == 20
    assert "Analyzing" in p["label"]
    assert 40 <= p["pct"] < 95


def test_analyzing_starts_at_zero_checked():
    evs = [ev("run_started", "graph", at=0),
           ev("node_started", "check", {"materials": 12}, at=5)]
    p = derive_progress(evs, cap=12, now=T0 + timedelta(seconds=6))
    assert p["phase"] == "analyzing"
    assert p["done"] == 0 and p["total"] == 12


def test_grouping_phase():
    evs = [ev("run_started", "graph", at=0),
           ev("node_started", "check", {"materials": 3}, at=1),
           ev("material_checked", "check", {"checked": 3, "materials": 3}, at=9),
           ev("node_started", "cluster", {"flags": 7}, at=10)]
    p = derive_progress(evs, cap=3, now=T0 + timedelta(seconds=11))
    assert p["phase"] == "grouping"
    assert p["pct"] >= 95


def test_finished_is_complete_with_no_eta():
    evs = [ev("run_started", "graph", at=0),
           ev("run_finished", "graph", {"status": "completed"}, at=60)]
    p = derive_progress(evs, cap=20, now=T0 + timedelta(seconds=61))
    assert p["phase"] == "done"
    assert p["pct"] == 100
    assert p["eta_seconds"] is None


def test_eta_is_none_while_signal_is_thin():
    # 1 second in, barely any progress: refuse to guess
    evs = [ev("run_started", "graph", at=0),
           ev("material_fetched", "ingest", at=1)]
    p = derive_progress(evs, cap=20, now=T0 + timedelta(seconds=1))
    assert p["eta_seconds"] is None


def test_eta_extrapolates_from_observed_rate():
    # halfway through analysis after 100s -> roughly another 100s to go
    evs = [ev("run_started", "graph", at=0),
           ev("node_started", "check", {"materials": 20}, at=1),
           ev("material_checked", "check", {"checked": 10, "materials": 20}, at=99)]
    p = derive_progress(evs, cap=20, now=T0 + timedelta(seconds=100))
    assert p["eta_seconds"] is not None
    # f ~= 0.675 -> total ~148s -> eta ~48s. Assert a sane band, not a point.
    assert 20 <= p["eta_seconds"] <= 120


def test_elapsed_tracks_wall_clock():
    evs = [ev("run_started", "graph", at=0),
           ev("material_fetched", "ingest", at=5)]
    p = derive_progress(evs, cap=20, now=T0 + timedelta(seconds=42))
    assert p["elapsed_seconds"] == 42


def test_pct_never_exceeds_100_when_counts_overshoot():
    evs = [ev("run_started", "graph", at=0),
           ev("node_started", "check", {"materials": 2}, at=1),
           ev("material_checked", "check", {"checked": 5, "materials": 2}, at=9)]
    p = derive_progress(evs, cap=2, now=T0 + timedelta(seconds=10))
    assert p["pct"] <= 100


def test_ingest_start_reads_as_discovering_not_starting():
    # sitemap harvest + URL ranking can run for minutes with only this event
    evs = [ev("run_started", "graph", at=0),
           ev("node_started", "ingest", at=1)]
    p = derive_progress(evs, cap=20, now=T0 + timedelta(seconds=90))
    assert p["phase"] == "discovering"
    assert p["label"] == "Finding relevant pages"


def test_no_eta_during_discovery_where_there_is_nothing_to_count():
    """Observed on a real run: extrapolating from the discovery phase, which
    has no counter, produced a growing 35-minute estimate on a 3-minute run."""
    evs = [ev("run_started", "graph", at=0),
           ev("node_started", "ingest", at=1),
           ev("pages_discovered", "ingest", {"candidates": 0}, at=50)]
    p = derive_progress(evs, cap=10, now=T0 + timedelta(seconds=112))
    assert p["phase"] == "discovering"
    assert p["eta_seconds"] is None


def test_long_discovery_does_not_inflate_the_estimate():
    """Regression: a run whose discovery dominated the wall clock reported
    ~83 minutes left while fetching, because the old estimator divided total
    elapsed by an assumed 5% discovery weight. The estimate must come from the
    fetch rate this run actually demonstrated, not from elapsed time."""
    evs = [ev("run_started", "graph", at=0),
           ev("node_started", "ingest", at=0),
           ev("pages_discovered", "ingest", {"candidates": 9}, at=43),   # 43s of discovery
           ev("material_fetched", "ingest", at=52),
           ev("material_fetched", "ingest", at=61),
           ev("material_fetched", "ingest", at=70)]
    p = derive_progress(evs, cap=10, now=T0 + timedelta(seconds=70))
    assert p["phase"] == "fetching"
    # 3 pages in 27s -> 9s each; 6 left to fetch + 9 to analyse ~= 135s.
    # The bug produced ~5000s here.
    assert p["eta_seconds"] is not None
    assert p["eta_seconds"] < 400


def test_analysis_estimate_uses_the_analysis_rate_only():
    """Analysis has its own measured pace; discovery/fetch time must not leak
    into it."""
    evs = [ev("run_started", "graph", at=0),
           ev("pages_discovered", "ingest", {"candidates": 9}, at=43),
           ev("material_fetched", "ingest", at=52),
           ev("node_started", "check", {"materials": 9}, at=126),
           ev("material_checked", "check", {"checked": 6, "materials": 9}, at=156)]
    p = derive_progress(evs, cap=10, now=T0 + timedelta(seconds=156))
    # 6 materials in 30s -> 5s each; 3 left -> ~15s. Real run finished in 14s.
    assert 5 <= p["eta_seconds"] <= 40
