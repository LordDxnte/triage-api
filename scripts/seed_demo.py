"""Send the sample events to a running server: uv run python scripts/seed_demo.py

Uses the API key from .env. Running it again changes nothing, because ingestion is idempotent.
"""

import argparse
import json
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from app.config import get_settings  # noqa: E402

SAMPLES = ROOT / "app" / "static" / "sample-events.json"


def main() -> None:
    parser = argparse.ArgumentParser(description="Send the sample events to a running server.")
    parser.add_argument("--url", default="http://localhost:8000")
    url = parser.parse_args().url

    headers = {"X-API-Key": get_settings().api_key.get_secret_value()}
    samples = json.loads(SAMPLES.read_text(encoding="utf-8"))
    with httpx.Client(base_url=url, headers=headers, timeout=30) as client:
        for sample in reversed(samples):  # oldest first
            response = client.post("/v1/events/ingest", json=sample["event"])
            response.raise_for_status()
            outcome = "sent" if response.status_code == 202 else "already there"
            print(f"{outcome}: {sample['event']['subject']}")


if __name__ == "__main__":
    main()
