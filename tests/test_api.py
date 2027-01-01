import asyncio
import uuid

import pytest
from fastapi import FastAPI
from httpx import AsyncClient

from app.models import Event
from tests.conftest import make_payload

SAMPLES = {
    "outage": {"subject": "Checkout is down", "body": "Nobody can pay"},  # urgent bug
    "refund": {"subject": "Refund please", "body": "I was billed twice"},  # high billing
    "export": {"subject": "Question", "body": "How do I export data?"},  # medium support
    "fyi": {"subject": "FYI", "body": "Closed on Monday"},  # low other
}


async def ingest(client: AsyncClient, external_id: str = "msg-1", **overrides: str) -> dict:
    response = await client.post("/v1/events/ingest", json=make_payload(external_id, **overrides))
    assert response.status_code == 202, response.text
    return response.json()


@pytest.fixture
async def samples(client: AsyncClient) -> dict[str, str]:
    """Ingest the sample events and return their ids by name."""
    return {name: (await ingest(client, name, **text))["id"] for name, text in SAMPLES.items()}


# Health


async def test_health_needs_no_key(anonymous: AsyncClient) -> None:
    response = await anonymous.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}


async def test_health_reports_database_failure(
    app: FastAPI, anonymous: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken_session():
        raise ConnectionError("database is gone")

    monkeypatch.setattr(app.state, "session_factory", broken_session)
    response = await anonymous.get("/health")
    assert response.status_code == 503
    assert response.json() == {"status": "degraded", "database": "unavailable"}


# Auth


@pytest.mark.parametrize("headers", [{}, {"X-API-Key": "wrong"}, {"X-API-Key": "é".encode()}])
@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/v1/events/ingest"),
        ("GET", "/v1/events"),
        ("GET", f"/v1/events/{uuid.uuid4()}"),
        ("PATCH", f"/v1/events/{uuid.uuid4()}"),
        ("GET", "/v1/stats"),
    ],
)
async def test_v1_rejects_bad_keys(
    anonymous: AsyncClient, method: str, path: str, headers: dict
) -> None:
    response = await anonymous.request(method, path, headers=headers)
    assert response.status_code == 401


async def test_rejected_ingest_stores_nothing(anonymous: AsyncClient, client: AsyncClient) -> None:
    response = await anonymous.post("/v1/events/ingest", json=make_payload())
    assert response.status_code == 401
    assert (await client.get("/v1/events")).json()["total"] == 0


# Ingest and triage


async def test_ingest_queues_then_triages(client: AsyncClient) -> None:
    created = await ingest(client, subject="Checkout is down")
    assert created["status"] == "queued"
    assert created["triage"] is None

    event = (await client.get(f"/v1/events/{created['id']}")).json()
    assert event["status"] == "triaged"
    assert event["error_message"] is None
    triage = event["triage"]
    assert (triage["priority"], triage["category"]) == ("urgent", "bug")
    assert triage["summary"] and triage["suggested_reply"]
    assert 0 <= triage["confidence"] <= 1
    assert triage["latency_ms"] >= 0


async def test_duplicate_returns_the_existing_event(client: AsyncClient) -> None:
    created = await ingest(client)
    duplicate = await client.post("/v1/events/ingest", json=make_payload(subject="Changed"))
    assert duplicate.status_code == 200
    assert duplicate.json()["id"] == created["id"]
    assert duplicate.json()["subject"] == created["subject"]
    assert (await client.get("/v1/events")).json()["total"] == 1


async def test_simultaneous_duplicates_create_one_event(client: AsyncClient) -> None:
    responses = await asyncio.gather(
        *(client.post("/v1/events/ingest", json=make_payload()) for _ in range(8))
    )
    assert sorted(r.status_code for r in responses) == [200] * 7 + [202]
    assert len({r.json()["id"] for r in responses}) == 1


async def test_external_id_is_unique_per_source(client: AsyncClient) -> None:
    first = await ingest(client, "123", source="zendesk")
    second = await ingest(client, "123", source="stripe")
    assert first["id"] != second["id"]


async def test_identifiers_are_trimmed(client: AsyncClient) -> None:
    created = await ingest(client, " msg-1 ")
    assert created["external_id"] == "msg-1"
    response = await client.post("/v1/events/ingest", json=make_payload("msg-1"))
    assert response.json()["id"] == created["id"]


@pytest.mark.parametrize(
    "override",
    [
        {"external_id": "x" * 256},
        {"external_id": "  "},
        {"source": ""},
        {"body": ""},
        {"body": "a\x00b"},
        {"sender": None},
    ],
)
async def test_ingest_validates_input(client: AsyncClient, override: dict) -> None:
    response = await client.post("/v1/events/ingest", json=make_payload() | override)
    assert response.status_code == 422


# List, detail and stats


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({}, ["fyi", "export", "refund", "outage"]),
        ({"priority": "urgent"}, ["outage"]),
        ({"category": "billing"}, ["refund"]),
        ({"status": "triaged", "priority": "medium"}, ["export"]),
        ({"status": "failed"}, []),
        ({"status": ["failed", "triaged"], "priority": "high"}, ["refund"]),
        ({"priority": "low", "category": "bug"}, []),
    ],
)
async def test_list_filters(
    client: AsyncClient, samples: dict, params: dict, expected: list[str]
) -> None:
    page = (await client.get("/v1/events", params=params)).json()
    assert [item["external_id"] for item in page["items"]] == expected
    assert page["total"] == len(expected)


async def test_list_paginates(client: AsyncClient, samples: dict) -> None:
    page = (await client.get("/v1/events", params={"limit": 2, "offset": 1})).json()
    assert [item["external_id"] for item in page["items"]] == ["export", "refund"]
    assert (page["total"], page["limit"], page["offset"]) == (4, 2, 1)


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 101}, {"offset": -1}, {"status": "x"}])
async def test_list_validates_params(client: AsyncClient, params: dict) -> None:
    assert (await client.get("/v1/events", params=params)).status_code == 422


async def test_unknown_event_is_404(client: AsyncClient) -> None:
    path = f"/v1/events/{uuid.uuid4()}"
    assert (await client.get(path)).status_code == 404
    assert (await client.patch(path, json={"status": "resolved"})).status_code == 404


async def test_stats(client: AsyncClient, samples: dict) -> None:
    await client.patch(f"/v1/events/{samples['fyi']}", json={"status": "archived"})
    stats = (await client.get("/v1/stats")).json()
    assert stats["total"] == 4
    assert stats["by_priority"] == {"low": 1, "medium": 1, "high": 1, "urgent": 1}
    assert {k: v for k, v in stats["by_status"].items() if v} == {"triaged": 3, "archived": 1}
    assert {k: v for k, v in stats["by_category"].items() if v} == {
        "bug": 1,
        "billing": 1,
        "support": 1,
        "other": 1,
    }


async def test_stats_when_empty(client: AsyncClient) -> None:
    stats = (await client.get("/v1/stats")).json()
    assert stats["total"] == 0
    assert set(stats["by_priority"].values()) == {0}


# Updates


@pytest.mark.parametrize("status", ["resolved", "archived"])
async def test_update_status_keeps_triage(client: AsyncClient, status: str) -> None:
    path = f"/v1/events/{(await ingest(client))['id']}"
    before = (await client.get(path)).json()
    response = await client.patch(path, json={"status": status})
    assert response.status_code == 200
    after = (await client.get(path)).json()
    assert response.json() == after
    assert after["status"] == status
    assert after["triage"] == before["triage"]
    assert after["updated_at"] > before["updated_at"]


async def test_close_and_reopen_many(client: AsyncClient) -> None:
    ids = [(await ingest(client, external_id=name))["id"] for name in ("a", "b")]
    closed = await client.post("/v1/events/close", json={"ids": ids[:1]})
    assert closed.json() == {"ids": ids[:1]}
    # Only what this call closed comes back, so undoing it cannot reopen anything else.
    closed = await client.post("/v1/events/close", json={"ids": ids})
    assert closed.json() == {"ids": ids[1:]}

    reopened = await client.post("/v1/events/reopen", json={"ids": ids})
    assert sorted(reopened.json()["ids"]) == sorted(ids)
    page = (await client.get("/v1/events", params={"status": "triaged"})).json()
    assert page["total"] == 2
    assert (await client.post("/v1/events/close", json={"ids": []})).status_code == 422


async def test_corrected_events_are_not_retriaged(client: AsyncClient) -> None:
    events = [await ingest(client, external_id=name) for name in ("a", "b")]
    ids = [event["id"] for event in events]
    corrected = (await client.patch(f"/v1/events/{ids[0]}", json={"priority": "urgent"})).json()
    assert corrected["triage"]["priority"] == "urgent"
    assert corrected["corrected_at"]

    response = await client.post("/v1/events/retriage", json={"ids": ids})
    assert response.json() == {"ids": ids[1:]}
    after = [(await client.get(f"/v1/events/{id}")).json() for id in ids]
    assert after[0]["triage"]["priority"] == "urgent"
    assert after[1]["status"] == "triaged"


async def test_untriaged_event_cannot_be_corrected(app: FastAPI, client: AsyncClient) -> None:
    async with app.state.session_factory() as session:
        event = Event(**make_payload())
        session.add(event)
        await session.commit()
    response = await client.patch(f"/v1/events/{event.id}", json={"priority": "low"})
    assert response.status_code == 409


async def test_preferences(client: AsyncClient) -> None:
    assert (await client.get("/v1/preferences")).json() == {"about": ""}
    for about in ("Junior developer", "Senior developer"):
        saved = await client.put("/v1/preferences", json={"about": f" {about} "})
        assert saved.json() == {"about": about}
    assert (await client.get("/v1/preferences")).json() == {"about": "Senior developer"}


async def test_update_notes(client: AsyncClient) -> None:
    path = f"/v1/events/{(await ingest(client))['id']}"
    updated = (await client.patch(path, json={"notes": "Called back"})).json()
    assert (updated["notes"], updated["status"]) == ("Called back", "triaged")
    assert (await client.patch(path, json={"notes": None})).json()["notes"] is None


@pytest.mark.parametrize(
    "body", [{}, {"status": "queued"}, {"status": None}, {"priority": None}, {"notes": "a\x00"}]
)
async def test_update_validates_input(client: AsyncClient, body: dict) -> None:
    path = f"/v1/events/{(await ingest(client))['id']}"
    assert (await client.patch(path, json=body)).status_code == 422
