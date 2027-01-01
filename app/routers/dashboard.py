from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import FileResponse

STATIC_DIR = Path(__file__).parent.parent / "static"

router = APIRouter(include_in_schema=False)


@router.get("/")
async def dashboard() -> FileResponse:
    """The page itself is public; it asks for the API key before it can load any data."""
    # The page sets its own Content-Security-Policy, but framing can only be denied by header.
    return FileResponse(
        STATIC_DIR / "index.html",
        headers={"Content-Security-Policy": "frame-ancestors 'none'", "Cache-Control": "no-cache"},
    )
