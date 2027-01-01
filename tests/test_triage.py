import json
import logging
import uuid
from datetime import timedelta

import httpx
import pytest
from fastapi import FastAPI

from app.models import Event, EventStatus, Priority, utcnow
from app.schemas import EventUpdate, TriageResult
from app.services import events, preferences
from app.services.llm import NO_GUIDANCE, GroqClient, LLMError, RetryableLLMError
from app.services.preferences import Guidance
from app.services.profiles import PERSONAL, SUPPORT, Profile
from app.services.telegram import TelegramNotifier
from app.services.triage import TriageWorker
from tests.conftest import make_payload

RESULT = TriageResult(
    priority="high",
    category="billing",
    summary="Wants a refund",
    suggested_reply="Hi",
    confidence=0.8,
)


class FakeLLM:
    """Plays back a list of outcomes: exceptions are raised, results are returned."""

    def __init__(self, *outcomes: TriageResult | Exception) -> None:
        self.outcomes = list(outcomes)
        self.calls = 0
        self.guidance = NO_GUIDANCE

    async def triage(self, event: Event, guidance: Guidance = NO_GUIDANCE) -> TriageResult:
        self.calls += 1
        self.guidance = guidance
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    async def aclose(self) -> None:
        pass


class FakeNotifier:
    def __init__(self) -> None:
        self.alerts: list[Event] = []

    async def send_alert(self, event: Event) -> None:
        self.alerts.append(event)


class Harness:
    def __init__(self, app: FastAPI) -> None:
        self.sessions = app.state.session_factory
        self.notifier = FakeNotifier()

    def worker(self, llm) -> TriageWorker:
        return TriageWorker(
            self.sessions, llm, self.notifier, backoff_seconds=0, stale_after_seconds=60
        )

    async def add(self, **values) -> uuid.UUID:
        async with self.sessions() as session:
            event = Event(**make_payload(str(uuid.uuid4())), **values)
            session.add(event)
            await session.commit()
            return event.id

    async def get(self, event_id: uuid.UUID) -> Event:
        async with self.sessions() as session:
            return await session.get_one(Event, event_id)

    async def set_status(self, event_id: uuid.UUID, status: EventStatus) -> None:
        async with self.sessions() as session:
            (await session.get_one(Event, event_id)).status = status
            await session.commit()


@pytest.fixture
def harness(app: FastAPI) -> Harness:
    return Harness(app)


# Worker


async def test_retries_then_succeeds(harness: Harness) -> None:
    llm = FakeLLM(RetryableLLMError("busy"), RetryableLLMError("busy", retry_after=0), RESULT)
    event_id = await harness.add()
    await harness.worker(llm).run(event_id)
    event = await harness.get(event_id)
    assert llm.calls == 3
    assert (event.status, event.priority) == (EventStatus.TRIAGED, Priority.HIGH)
    assert event.error_message is None


@pytest.mark.parametrize(
    ("outcomes", "calls", "message"),
    [
        ([RetryableLLMError("busy")] * 3, 3, "busy"),
        ([LLMError("bad key")], 1, "bad key"),
        ([RuntimeError("surprise")], 1, "surprise"),
    ],
)
async def test_failure_is_stored(
    harness: Harness, outcomes: list, calls: int, message: str
) -> None:
    llm = FakeLLM(*outcomes)
    event_id = await harness.add()
    await harness.worker(llm).run(event_id)
    event = await harness.get(event_id)
    assert llm.calls == calls
    assert event.status is EventStatus.FAILED
    assert message in event.error_message
    assert event.triage is None
    assert harness.notifier.alerts == []


async def test_triage_learns_from_the_user(harness: Harness) -> None:
    llm = FakeLLM(RESULT, RESULT)
    worker = harness.worker(llm)
    first = await harness.add()
    await worker.run(first)
    assert llm.guidance == NO_GUIDANCE
    async with harness.sessions() as session:
        await preferences.set_about(session, "Junior developer")
        event = await session.get(Event, first)
        await events.apply_update(session, event, EventUpdate(priority="low"))

    await worker.run(await harness.add())
    assert llm.guidance.about == "Junior developer"
    assert [c["correct_priority"] for c in llm.guidance.corrections] == ["low"]


async def test_daily_limit_pauses_triage_without_losing_events(harness: Harness) -> None:
    llm = FakeLLM(RetryableLLMError("daily limit", retry_after=900), RESULT)
    worker = harness.worker(llm)
    first, second = await harness.add(), await harness.add()
    await worker.run(first)
    await worker.run(second)
    assert llm.calls == 1
    assert [(await harness.get(id)).status for id in (first, second)] == [EventStatus.QUEUED] * 2

    worker._paused_until = 0.0
    await worker.run(first)
    assert (await harness.get(first)).status is EventStatus.TRIAGED


@pytest.mark.parametrize(
    ("priority", "alerts"), [("low", 0), ("medium", 0), ("high", 1), ("urgent", 1)]
)
async def test_alerts_only_for_important_events(
    harness: Harness, priority: str, alerts: int
) -> None:
    llm = FakeLLM(RESULT.model_copy(update={"priority": Priority(priority)}))
    await harness.worker(llm).run(await harness.add())
    assert len(harness.notifier.alerts) == alerts


async def test_late_result_does_not_reopen_a_resolved_event(harness: Harness) -> None:
    event_id = await harness.add()

    class SlowLLM(FakeLLM):
        async def triage(self, event: Event, guidance: Guidance = NO_GUIDANCE) -> TriageResult:
            await harness.set_status(event_id, EventStatus.RESOLVED)
            return await super().triage(event, guidance)

    await harness.worker(SlowLLM(RESULT)).run(event_id)
    event = await harness.get(event_id)
    assert event.status is EventStatus.RESOLVED
    assert event.triage is None
    assert harness.notifier.alerts == []


async def test_event_is_triaged_once(harness: Harness) -> None:
    llm = FakeLLM(RESULT)
    event_id = await harness.add()
    await harness.worker(llm).run(event_id)
    await harness.worker(llm).run(event_id)
    assert llm.calls == 1


async def test_recovery_picks_up_only_stale_unfinished_events(harness: Harness) -> None:
    old = utcnow() - timedelta(minutes=5)
    lost = [
        await harness.add(status=EventStatus.QUEUED, updated_at=old),
        await harness.add(status=EventStatus.PROCESSING, updated_at=old),
    ]
    untouched = {
        await harness.add(status=EventStatus.PROCESSING): EventStatus.PROCESSING,
        await harness.add(status=EventStatus.FAILED, updated_at=old): EventStatus.FAILED,
    }
    assert await harness.worker(FakeLLM(RESULT, RESULT)).recover_stale() == 2
    for event_id in lost:
        assert (await harness.get(event_id)).status is EventStatus.TRIAGED
    for event_id, status in untouched.items():
        assert (await harness.get(event_id)).status is status


# Groq client


def groq_client(
    response: httpx.Response, requests: list | None = None, profile: Profile = SUPPORT
) -> GroqClient:
    def handle(request: httpx.Request) -> httpx.Response:
        if requests is not None:
            requests.append(json.loads(request.content))
        return response

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    return GroqClient("test-key", "test-model", timeout=5, profile=profile, http_client=http_client)


def completion(content: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": "1",
            "object": "chat.completion",
            "created": 0,
            "model": "test-model",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": content},
                }
            ],
        },
    )


async def test_groq_parses_valid_output() -> None:
    requests: list[dict] = []
    client = groq_client(completion(RESULT.model_dump_json()), requests)
    assert await client.triage(Event(**make_payload())) == RESULT
    assert requests[0]["model"] == "test-model"
    assert requests[0]["response_format"] == {"type": "json_object"}


@pytest.mark.parametrize(
    "content",
    ["", "not json", "{}", RESULT.model_dump_json().replace("high", "critical")],
)
async def test_groq_invalid_output_is_retryable(content: str) -> None:
    with pytest.raises(RetryableLLMError, match="invalid triage output"):
        await groq_client(completion(content)).triage(Event(**make_payload()))


@pytest.mark.parametrize(
    ("status", "code", "retryable"),
    [
        (429, "rate_limit_exceeded", True),
        (503, "unavailable", True),
        (400, "json_validate_failed", True),
        (400, "bad_request", False),
        (401, "invalid_api_key", False),
    ],
)
async def test_groq_http_errors(status: int, code: str, retryable: bool) -> None:
    response = httpx.Response(
        status, json={"error": {"message": "no", "code": code}}, headers={"retry-after": "7"}
    )
    with pytest.raises(LLMError) as caught:
        await groq_client(response).triage(Event(**make_payload()))
    assert isinstance(caught.value, RetryableLLMError) is retryable
    if retryable:
        assert caught.value.retry_after == 7


async def test_profile_limits_the_categories() -> None:
    requests: list[dict] = []
    client = groq_client(completion(RESULT.model_dump_json()), requests, profile=PERSONAL)
    with pytest.raises(RetryableLLMError, match="billing is not in use"):
        await client.triage(Event(**make_payload()))
    prompt = requests[0]["messages"][0]["content"]
    assert '"newsletters"' in prompt and '"billing"' not in prompt


async def test_guidance_reaches_the_llm() -> None:
    requests: list[dict] = []
    correction = {"sender": "jobs@example.com", "correct_priority": "low"}
    guidance = Guidance(about="Junior Python developer", corrections=(correction,))
    client = groq_client(completion(RESULT.model_dump_json()), requests)
    await client.triage(Event(**make_payload()), guidance)
    system, user = (message["content"] for message in requests[0]["messages"])
    assert "Junior Python developer" in system
    assert "jobs@example.com" not in system  # email content stays in the untrusted part
    assert json.loads(user)["past_corrections"] == [correction]


# Telegram


def triaged_event() -> Event:
    return Event(id=uuid.uuid4(), **make_payload(), **RESULT.model_dump())


async def test_telegram_sends_alert() -> None:
    requests: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"ok": True})

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    await TelegramNotifier("TOKEN", "42", http_client).send_alert(triaged_event())
    assert requests[0].url == "https://api.telegram.org/botTOKEN/sendMessage"
    body = json.loads(requests[0].content)
    assert body["chat_id"] == "42"
    assert "[HIGH] billing" in body["text"]


@pytest.mark.parametrize("network_error", [True, False])
async def test_telegram_failure_is_logged_without_the_token(
    caplog: pytest.LogCaptureFixture, network_error: bool
) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        if network_error:
            raise httpx.ConnectError(f"cannot reach {request.url}")
        return httpx.Response(401)

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    with caplog.at_level(logging.WARNING):
        await TelegramNotifier("SECRET", "42", http_client).send_alert(triaged_event())
    assert "failed" in caplog.text
    assert "SECRET" not in caplog.text
