import imaplib
import logging
import re
import socketserver
import threading
from collections.abc import Iterator
from datetime import UTC, datetime
from email.message import EmailMessage

import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.models import Event, EventStatus
from app.services.llm import MockLLMClient
from app.services.mailbox import (
    MAX_BODY_LENGTH,
    ImapMailbox,
    MailLoginError,
    MailWatcher,
    Position,
    RawEmail,
    parse_email,
)
from app.services.profiles import PERSONAL
from app.services.triage import TriageWorker

PASSWORD = "app-password"


class FakeImapServer(socketserver.ThreadingTCPServer):
    """Just enough IMAP for the real imaplib client, over a local socket."""

    allow_reuse_address = True
    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), FakeImapHandler)
        self.emails: dict[int, bytes] = {}
        self.uid_validity = 7
        self.commands: list[str] = []

    def connect(self) -> imaplib.IMAP4:
        return imaplib.IMAP4("127.0.0.1", self.server_address[1], timeout=5)


class FakeImapHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        server: FakeImapServer = self.server
        self.send("* OK ready")
        while line := self.rfile.readline().decode().strip():
            tag, command = line.split(" ", 1)
            server.commands.append(command)
            if command.startswith("CAPABILITY"):
                self.send("* CAPABILITY IMAP4rev1")
            elif command.startswith("LOGIN") and PASSWORD not in command:
                self.send(f"{tag} NO [AUTHENTICATIONFAILED] Invalid credentials (Failure)")
                continue
            elif command.startswith("EXAMINE"):
                self.send(f"* {len(server.emails)} EXISTS")
                self.send(f"* OK [UIDVALIDITY {server.uid_validity}] UIDs valid")
                self.send(f"* OK [UIDNEXT {max(server.emails, default=0) + 1}] Predicted next UID")
            elif command.startswith("UID SEARCH"):
                first = int(re.search(r"UID (\d+):\*", command)[1])
                newest = max(server.emails, default=0)
                found = [uid for uid in server.emails if uid >= first or uid == newest]
                self.send("* SEARCH " + " ".join(map(str, found)))
            elif command.startswith("UID FETCH"):
                uid = int(command.split()[2])
                content = server.emails[uid]
                self.send(
                    f'* 1 FETCH (UID {uid} INTERNALDATE "31-Dec-2026 10:30:00 +0200" '
                    f"BODY[]<0> {{{len(content)}}}"
                )
                self.wfile.write(content)
                self.send(")")
            self.send(f"{tag} OK done")

    def send(self, line: str) -> None:
        self.wfile.write(line.encode() + b"\r\n")


@pytest.fixture
def server() -> Iterator[FakeImapServer]:
    with FakeImapServer() as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield server
        server.shutdown()


@pytest.fixture
def watcher(app: FastAPI, server: FakeImapServer) -> MailWatcher:
    sessions = app.state.session_factory
    return MailWatcher(
        sessions,
        TriageWorker(sessions, MockLLMClient(PERSONAL)),
        ImapMailbox("me@example.com", PASSWORD, server.connect),
        skip_words=("Verification Code", "mybank"),
    )


async def stored(app: FastAPI) -> list[Event]:
    async with app.state.session_factory() as session:
        return list(await session.scalars(select(Event).order_by(Event.created_at)))


def make_email(subject: str = "Hi", body: str = "See you soon?", **headers: str) -> bytes:
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = "Ana <ana@example.com>"
    for name, value in headers.items():
        message[name.replace("_", "-")] = value
    message.set_content(body)
    return message.as_bytes()


# Watching a mailbox


async def test_only_new_email_is_triaged(
    app: FastAPI, server: FakeImapServer, watcher: MailWatcher
) -> None:
    server.emails[3] = make_email("Old email")
    assert await watcher.check() == 0
    assert await watcher.check() == 0

    server.emails[4] = make_email("Project meeting", Message_ID="<new@example.com>")
    assert await watcher.check() == 1
    assert await watcher.check() == 0

    [event] = await stored(app)
    assert (event.source, event.external_id) == ("mailbox", "<new@example.com>")
    assert (event.sender, event.subject) == ("Ana <ana@example.com>", "Project meeting")
    assert (event.status, event.category) == (EventStatus.TRIAGED, "work")
    assert event.created_at == datetime(2026, 12, 31, 8, 30, tzinfo=UTC)


async def test_mailbox_is_never_modified(server: FakeImapServer, watcher: MailWatcher) -> None:
    await watcher.check()
    server.emails[1] = make_email()
    await watcher.check()
    allowed = ("CAPABILITY", "LOGIN", "EXAMINE", "UID SEARCH", "UID FETCH", "LOGOUT")
    assert all(command.startswith(allowed) for command in server.commands)
    fetches = [command for command in server.commands if "FETCH" in command]
    assert fetches and all("BODY.PEEK[]" in command for command in fetches)


async def test_skipped_email_is_not_stored(
    app: FastAPI, server: FakeImapServer, watcher: MailWatcher
) -> None:
    await watcher.check()
    server.emails[1] = make_email("Your verification code is 123456")
    server.emails[2] = make_email("Statement", "Sent by MyBank")
    server.emails[3] = make_email("Lunch")
    assert await watcher.check() == 1
    assert [event.subject for event in await stored(app)] == ["Lunch"]


async def test_rebuilt_mailbox_starts_from_now(
    app: FastAPI, server: FakeImapServer, watcher: MailWatcher
) -> None:
    await watcher.check()
    server.uid_validity = 8
    server.emails[1] = make_email("Seen before the rebuild")
    assert await watcher.check() == 0
    server.emails[2] = make_email("After")
    assert await watcher.check() == 1


async def test_wrong_password_stops_checking(
    server: FakeImapServer, watcher: MailWatcher, caplog: pytest.LogCaptureFixture
) -> None:
    mailbox = ImapMailbox("me@example.com", "wrong-secret", server.connect)
    with pytest.raises(MailLoginError):
        mailbox.fetch_new(Position(7, 0))
    watcher._mailbox = mailbox
    with caplog.at_level(logging.INFO):
        await watcher.watch_forever(0)  # returns instead of retrying
    assert "MAIL_APP_PASSWORD" in caplog.text
    assert "wrong-secret" not in caplog.text


# Reading an email


def parse(content: bytes):
    return parse_email(RawEmail(5, content), uid_validity=7)


def test_plain_text_is_preferred_over_html() -> None:
    message = EmailMessage()
    message.set_content("plain version")
    message.add_alternative("<p>html version</p>", subtype="html")
    message.add_attachment(b"data", maintype="image", subtype="png", filename="a.png")
    assert parse(message.as_bytes()).body == "plain version"


def test_html_is_reduced_to_its_text() -> None:
    message = EmailMessage()
    message.set_content(
        "<head><title>T</title><style>p {color: red}</style><p>Hello&nbsp;Ana,</p>"
        "<p>your   parcel</p>"
        "<script>alert(1)</script>",
        subtype="html",
    )
    assert parse(message.as_bytes()).body == "Hello Ana,\nyour parcel"


def test_links_and_padding_are_tidied() -> None:
    link = "https://click.shop.example/track/" + "a1B2" * 50
    body = parse(
        make_email(body=f"Sale\u200b\u034f now ({link}) or https://shop.example/help")
    ).body
    assert body == "Sale now (https://click.shop.example/…) or https://shop.example/help"


def test_encoded_headers_are_decoded() -> None:
    parsed = parse(b"Subject: =?utf-8?q?Caf=C3=A9?=\r\nFrom: a@b.c\r\n\r\nhi")
    assert parsed.subject == "Café"


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"\xff\xfe\x00 not an email",
        b"Subject: \xff\xfe\r\n\r\nbad \x00 bytes \xff",
        b'Content-Type: text/plain; charset="no-such-charset"\r\n\r\nhello',
        b"Content-Type: multipart/mixed; boundary=x\r\n\r\n--x\r\n\r\ncut off",
    ],
)
def test_odd_email_is_still_readable(content: bytes) -> None:
    parsed = parse(content)
    assert parsed.external_id == "7-5"
    assert parsed.body
    parsed.model_dump_json().encode()


def test_long_email_is_shortened() -> None:
    parsed = parse(make_email("s" * 900, "b " * 9000, Message_ID=f"<{'i' * 400}@x>"))
    assert len(parsed.body) <= MAX_BODY_LENGTH
    assert len(parsed.subject) <= 500
    assert len(parsed.external_id) == 64
