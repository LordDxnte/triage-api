"""Reads new email over IMAP and hands it to triage. It never changes anything in the mailbox."""

import asyncio
import contextlib
import email
import email.policy
import hashlib
import imaplib
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from email.message import EmailMessage
from html.parser import HTMLParser

from app.config import Settings
from app.db import SessionFactory
from app.models import MailboxCursor
from app.schemas import EventIngest
from app.services import events
from app.services.triage import TriageWorker

logger = logging.getLogger(__name__)

SOURCE = "mailbox"
BATCH_SIZE = 20
TIMEOUT_SECONDS = 30
MAX_DOWNLOAD_BYTES = 500_000  # enough for the text; large attachments are cut off
MAX_BODY_LENGTH = 4_000  # keeps LLM calls small
MAX_BACKLOG = 200

# Tracking links run to hundreds of characters. The site is what matters, to people and the LLM.
LONG_LINK = re.compile(r"(https?://[^\s/<>\"')\]]+)/[^\s<>\"')\]]{30,}")
# Newsletters pad their preview text with these.
INVISIBLE = re.compile(r"[\u00ad\u034f\u180e\u200b-\u200f\u2060-\u2064\ufeff]")


class MailLoginError(Exception):
    """The mail server rejected the address or password."""


@dataclass(frozen=True)
class RawEmail:
    uid: int
    content: bytes
    received_at: datetime | None = None


@dataclass(frozen=True)
class Position:
    """How far the mailbox has been read. UIDs only have meaning together with uid_validity."""

    uid_validity: int
    last_uid: int


class ImapMailbox:
    """Blocking IMAP access; MailWatcher runs it in a thread."""

    def __init__(self, address: str, password: str, connect: Callable[[], imaplib.IMAP4]) -> None:
        self.address = address
        self._password = password
        self._connect = connect

    def fetch_new(self, position: Position | None) -> tuple[list[RawEmail], Position]:
        """Return emails that arrived after `position`, and the position to continue from.

        Without a usable position, start from now rather than reading old mail.
        """
        imap = self._connect()
        try:
            self._login(imap)
            # readonly opens the folder with EXAMINE, so the server itself refuses any change.
            status, _ = imap.select("INBOX", readonly=True)
            if status != "OK":
                raise imaplib.IMAP4.error("could not open INBOX")
            validity = _number(imap, "UIDVALIDITY")
            if position is None or position.uid_validity != validity:
                return [], Position(validity, _number(imap, "UIDNEXT") - 1)

            _, found = imap.uid("SEARCH", f"UID {position.last_uid + 1}:*")
            # "n:*" always matches the newest email, even when its UID is below n.
            uids = sorted(u for u in map(int, (found[0] or b"").split()) if u > position.last_uid)
            if len(uids) > MAX_BACKLOG:
                logger.warning("Skipping %s older emails", len(uids) - MAX_BACKLOG)
                uids = uids[-MAX_BACKLOG:]
            emails = [self._download(imap, uid) for uid in uids[:BATCH_SIZE]]
            return emails, position
        finally:
            with contextlib.suppress(OSError, imaplib.IMAP4.error):
                imap.logout()

    def _login(self, imap: imaplib.IMAP4) -> None:
        try:
            imap.login(self.address, self._password)
        except imaplib.IMAP4.abort:
            raise
        except imaplib.IMAP4.error as exc:
            if "AUTHENTICATIONFAILED" in str(exc).upper():
                raise MailLoginError from None
            raise

    @staticmethod
    def _download(imap: imaplib.IMAP4, uid: int) -> RawEmail:
        # PEEK leaves the email unread.
        _, data = imap.uid("FETCH", str(uid), f"(INTERNALDATE BODY.PEEK[]<0.{MAX_DOWNLOAD_BYTES}>)")
        content = next((part[1] for part in data if isinstance(part, tuple)), b"")
        # When the server received it. Unlike the Date header, the sender cannot fake this.
        details = b" ".join(part[0] if isinstance(part, tuple) else part or b"" for part in data)
        received = imaplib.Internaldate2tuple(details)
        received_at = datetime.fromtimestamp(time.mktime(received), UTC) if received else None
        return RawEmail(uid, content, received_at)


def _number(imap: imaplib.IMAP4, name: str) -> int:
    _, values = imap.response(name)
    if not values or values[-1] is None:
        raise imaplib.IMAP4.error(f"the server did not report {name}")
    return int(values[-1])


class _TextExtractor(HTMLParser):
    HIDDEN = {"style", "script", "title"}  # not head: its end tag is often missing
    BREAKS = {"p", "br", "div", "tr", "li", "h1", "h2", "h3"}

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self._hidden_depth = 0

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag in self.HIDDEN:
            self._hidden_depth += 1
        elif tag in self.BREAKS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.HIDDEN and self._hidden_depth:
            self._hidden_depth -= 1

    def handle_data(self, data: str) -> None:
        if not self._hidden_depth:
            self.parts.append(data)


def parse_email(raw: RawEmail, uid_validity: int) -> EventIngest:
    message = email.message_from_bytes(raw.content, policy=email.policy.default)
    # Message-ID survives a mailbox being rebuilt, which UIDs do not.
    external_id = _clean(message["Message-ID"]) or f"{uid_validity}-{raw.uid}"
    if len(external_id) > 255:
        external_id = hashlib.sha256(external_id.encode()).hexdigest()
    return EventIngest(
        source=SOURCE,
        external_id=external_id,
        sender=_clean(message["From"])[:320] or "(unknown sender)",
        subject=_clean(message["Subject"])[:500],
        body=_body_text(message)[:MAX_BODY_LENGTH] or "(no text)",
    )


def _body_text(message: EmailMessage) -> str:
    part = message.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""
    try:
        text = part.get_content()
    except (LookupError, ValueError):  # unknown or wrongly declared character set
        text = (part.get_payload(decode=True) or b"").decode("utf-8", "replace")
    if part.get_content_type() == "text/html":
        extractor = _TextExtractor()
        extractor.feed(text)
        extractor.close()
        text = "".join(extractor.parts)
    text = INVISIBLE.sub("", _clean(text, one_line=False))
    text = LONG_LINK.sub(r"\1/…", text)
    text = re.sub(r"[^\S\n]+", " ", text)
    return re.sub(r"\s*\n\s*\n\s*", "\n\n", text).strip()


def _clean(value: object, *, one_line: bool = True) -> str:
    """Remove what the database cannot store: NUL characters and broken Unicode."""
    text = "" if value is None else str(value)
    text = text.replace("\x00", "").encode("utf-8", "replace").decode()
    return " ".join(text.split()) if one_line else text


class MailWatcher:
    def __init__(
        self,
        session_factory: SessionFactory,
        worker: TriageWorker,
        mailbox: ImapMailbox,
        *,
        skip_words: tuple[str, ...] = (),
    ) -> None:
        self._session_factory = session_factory
        self._worker = worker
        self._mailbox = mailbox
        self._skip_words = tuple(word.lower() for word in skip_words)

    async def watch_forever(self, interval_seconds: float) -> None:
        while True:
            try:
                count = await self.check()
                if count:
                    logger.info("Triaged %s new emails", count)
            except MailLoginError:
                # Trying again with the same password could get the account locked.
                logger.error(
                    "The mail server rejected MAIL_ADDRESS or MAIL_APP_PASSWORD. Email checking is "
                    "off until they are corrected and the service is restarted."
                )
                return
            except Exception as exc:
                logger.warning("Could not check email, will try again: %s", type(exc).__name__)
            await asyncio.sleep(interval_seconds)

    async def check(self) -> int:
        """Triage email that arrived since the last check. Returns how many were triaged."""
        position = await self._load_position()
        emails, start = await asyncio.to_thread(self._mailbox.fetch_new, position)
        if start != position:
            await self._save_position(start)
            logger.info("Connected to the mailbox; new email is triaged from now on")
        triaged = 0
        for raw in emails:
            if await self._handle(raw, start.uid_validity):
                triaged += 1
            # Moving on even after an unreadable email keeps one bad message from blocking the rest.
            await self._save_position(Position(start.uid_validity, raw.uid))
        return triaged

    async def _handle(self, raw: RawEmail, uid_validity: int) -> bool:
        try:
            payload = parse_email(raw, uid_validity)
        except Exception as exc:
            logger.warning("Skipped an unreadable email: %s", type(exc).__name__)
            return False
        text = f"{payload.sender}\n{payload.subject}\n{payload.body}".lower()
        if any(word in text for word in self._skip_words):
            logger.info("Skipped an email that matches MAIL_SKIP")
            return False
        async with self._session_factory() as session:
            event, created = await events.ingest(session, payload, raw.received_at)
        if created:
            await self._worker.run(event.id)
        return created

    async def _load_position(self) -> Position | None:
        async with self._session_factory() as session:
            cursor = await session.get(MailboxCursor, self._mailbox.address)
            return cursor and Position(cursor.uid_validity, cursor.last_uid)

    async def _save_position(self, position: Position) -> None:
        async with self._session_factory() as session:
            await session.merge(
                MailboxCursor(
                    address=self._mailbox.address,
                    uid_validity=position.uid_validity,
                    last_uid=position.last_uid,
                )
            )
            await session.commit()


def build_mail_watcher(
    settings: Settings, session_factory: SessionFactory, worker: TriageWorker
) -> MailWatcher | None:
    if settings.mail_address is None or settings.mail_app_password is None:
        return None
    mailbox = ImapMailbox(
        settings.mail_address,
        # Google displays app passwords in groups of four, but the spaces are not part of them.
        settings.mail_app_password.get_secret_value().replace(" ", ""),
        connect=lambda: imaplib.IMAP4_SSL(settings.mail_host, timeout=TIMEOUT_SECONDS),
    )
    words = tuple(word.strip() for word in settings.mail_skip.split(",") if word.strip())
    return MailWatcher(session_factory, worker, mailbox, skip_words=words)
