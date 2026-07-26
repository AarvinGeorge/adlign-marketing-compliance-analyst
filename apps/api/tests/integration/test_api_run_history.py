"""
meta:
  purpose: Run history. Every run is retained but only the latest was
           reachable, so a completed check vanished from view when the next
           one started. Adds GET /products/{id}/runs (the list) and an
           optional ?run_id= on the product detail to open a PAST run.
  contract: the list is newest-first with per-run counts; ?run_id= returns
            that run's flags/scores instead of the latest; an unknown or
            foreign run_id is a 404. Read-only: nothing is mutated.
  deps: docker Postgres (skipped when down); seeded test DB fixture.
"""

import pytest
from httpx import ASGITransport, AsyncClient

from adlign.db.models import Flag, Material, Run
from tests.integration.test_seed_db import TEST_URL, _postgres_available, seeded_session  # noqa: F401

pytestmark = pytest.mark.skipif(
    not _postgres_available(), reason="docker Postgres not running (make db-up)"
)


def _flag(run_id: str, material_id: str, quote: str) -> Flag:
    return Flag(run_id=run_id, material_id=material_id, check_id="R-01-REQ",
                axis_a=False, axis_b=False,
                intersection_tag="unapproved_violation",
                evidence_quote=quote, location="hero", reason="r",
                confidence=0.9, state="open", evidence_valid=True,
                ambiguous=False)


@pytest.fixture
async def client_two_runs(seeded_session):  # noqa: F811
    """An older run with 1 flag and a newer run with 2, so 'which run am I
    looking at' is unambiguous in the assertions."""
    from datetime import UTC, datetime

    older = Run(product_id="turbotax-free", mode="live", status="completed",
                started_at=datetime(2026, 7, 1, 10, 0, tzinfo=UTC),
                scores={"draft": 10.0, "verified": 11.0})
    newer = Run(product_id="turbotax-free", mode="live", status="completed",
                started_at=datetime(2026, 7, 2, 10, 0, tzinfo=UTC),
                scores={"draft": 20.0, "verified": 22.0})
    seeded_session.add_all([older, newer])
    await seeded_session.flush()

    material = Material(property_id="tt-website", ref="https://x/", kind="page",
                        content_hash="h-hist", extracted_text="File free.")
    seeded_session.add(material)
    await seeded_session.flush()

    seeded_session.add_all([
        _flag(older.id, material.id, "File free."),
        _flag(newer.id, material.id, "File free."),
        _flag(newer.id, material.id, "File free."),
    ])
    await seeded_session.commit()

    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from adlign.main import create_app

    app = create_app()
    engine = create_async_engine(TEST_URL)
    app.state.session_factory = async_sessionmaker(engine, expire_on_commit=False)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client, older, newer
    await engine.dispose()


async def test_runs_list_is_newest_first_with_counts(client_two_runs):
    client, older, newer = client_two_runs
    r = await client.get("/products/turbotax-free/runs")
    assert r.status_code == 200, r.text
    runs = r.json()
    assert [x["id"] for x in runs[:2]] == [newer.id, older.id]
    top = runs[0]
    assert top["flag_count"] == 2
    assert top["status"] == "completed" and top["mode"] == "live"
    assert top["started_at"] and top["verified_score"] == 22.0


async def test_product_detail_defaults_to_the_latest_run(client_two_runs):
    client, _older, newer = client_two_runs
    body = (await client.get("/products/turbotax-free")).json()
    assert body["run_id"] == newer.id
    assert len(body["flags"]) == 2
    assert body["is_latest_run"] is True


async def test_product_detail_can_open_a_past_run(client_two_runs):
    client, older, _newer = client_two_runs
    body = (await client.get(f"/products/turbotax-free?run_id={older.id}")).json()
    assert body["run_id"] == older.id
    assert len(body["flags"]) == 1          # the older run's own findings
    assert body["scores"]["verified"] == 11.0
    assert body["is_latest_run"] is False   # UI must be able to say so


async def test_unknown_run_id_is_404(client_two_runs):
    client, _older, _newer = client_two_runs
    r = await client.get("/products/turbotax-free?run_id=does-not-exist")
    assert r.status_code == 404
