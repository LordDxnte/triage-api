import json

from httpx import AsyncClient

from app.models import EventStatus
from app.routers.dashboard import STATIC_DIR
from app.schemas import EventIngest, TriageResult


async def test_dashboard_loads_without_a_key(anonymous: AsyncClient) -> None:
    page = await anonymous.get("/")
    assert page.status_code == 200
    assert "text/html" in page.headers["content-type"]
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
    for asset in ("style.css", "app.js"):
        assert f'"static/{asset}"' in page.text
        assert (await anonymous.get(f"/static/{asset}")).status_code == 200


def test_sample_events_match_the_api() -> None:
    samples = json.loads((STATIC_DIR / "sample-events.json").read_text(encoding="utf-8"))
    for sample in samples:
        EventIngest.model_validate(sample["event"])
        status = EventStatus(sample["status"])
        assert (sample["triage"] is None) == (status is EventStatus.FAILED)
        if sample["triage"]:
            TriageResult.model_validate(sample["triage"])
