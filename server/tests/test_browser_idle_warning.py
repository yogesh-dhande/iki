# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""The warning before the idle timeout signs someone out (ADR 0153), in real browsers.

The page's clock jumps ahead as a laptop's does when its lid opens, and the server's
session is moved to the same point: the page asks whether the timeout moved, warns in a
dialog that takes focus, and "Stay signed in", pressed from the keyboard, moves the idle
timeout on the server. The session's absolute lifetime is only said, in a notice."""

import re
import time
from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone
from org_world import World
from playwright.sync_api import Page, expect
from test_browser import (  # noqa: F401 - fixtures
    _orm_beside_playwright,
    assert_clean,
    browser,
    browser_name,
    open_as,
    playwright,
    server,
    world,
)

from iki_server.accounts import session_policy
from iki_server.accounts.models import UserSession
from iki_server.accounts.sessions import SessionStore

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

#: What the page asks for by itself, which leaves the idle timeout where it was.
DEADLINES = """() => fetch("/api/v1/me", { headers: { "Iki-Background": "1" } })
  .then((r) => r.json()).then((me) => me.session)"""


def opened(open_as: Any, world: World) -> tuple[Page, str, dict[str, int]]:
    """A project's page on a clock the test moves, its session's key, and its deadlines."""
    page: Page = open_as("editor", f"/projects/{world.project.slug}/")
    page.clock.install()
    page.reload()
    page.get_by_role("heading", level=1, name=world.project.name).wait_for()
    key = next(c["value"] for c in page.context.cookies() if c["name"] == "iki_session")
    return page, key, page.evaluate(DEADLINES)


def moved(key: str, name: str, ago: float, expires_in: float) -> None:
    """Sets when the session was last used, or signed in to, this many seconds ago, and
    when it expires, as the server would have them then."""
    session = SessionStore(session_key=key)
    session[name] = time.time() - ago
    session.save()
    UserSession.objects.filter(session_key=key).update(
        expire_date=timezone.now() + timedelta(seconds=expires_in)
    )


def test_the_page_warns_before_the_idle_timeout_and_stays_signed_in(
    open_as: Any, world: World
) -> None:
    page, key, deadlines = opened(open_as, world)
    idle = deadlines["idle_timeout_seconds"]
    signed_in_at = SessionStore(session_key=key)[session_policy.AUTHENTICATED_AT]
    # Nobody touched the page: on the server, 90 seconds are left.
    moved(key, session_policy.LAST_SEEN, idle - 90, expires_in=90)
    page.clock.fast_forward((idle - 110) * 1000)

    dialog = page.get_by_role("alertdialog", name="You’re about to be signed out")
    expect(dialog).to_be_visible()
    expect(dialog).to_have_accessible_description(
        re.compile(r"^You’ll be signed out at \d\d:\d\d unless you stay signed in\.$")
    )
    stay = dialog.get_by_role("button", name="Stay signed in")
    expect(stay).to_be_focused()
    assert_clean(page)

    with page.expect_response("**/api/v1/me") as answered:
        page.keyboard.press("Enter")
    assert answered.value.request.headers.get("iki-background") is None
    expect(dialog).to_be_hidden()
    # The idle timeout moved; the session's lifetime didn't.
    expiry = UserSession.objects.get(session_key=key).expire_date
    assert expiry.timestamp() > time.time() + idle - 60
    assert SessionStore(session_key=key)[session_policy.AUTHENTICATED_AT] == signed_in_at
    assert page.evaluate(DEADLINES)["idle_ends_in_seconds"] > idle - 60


def test_the_sessions_time_limit_is_only_said(open_as: Any, world: World) -> None:
    page, key, deadlines = opened(open_as, world)
    idle = deadlines["idle_timeout_seconds"]
    signed_in_at = SessionStore(session_key=key)[session_policy.AUTHENTICATED_AT]
    lifetime = deadlines["ends_in_seconds"] + round(time.time() - signed_in_at)
    # On the server, 90 seconds are left before the session reaches its time limit.
    moved(key, session_policy.AUTHENTICATED_AT, lifetime - 90, expires_in=idle)
    page.clock.fast_forward((idle - 110) * 1000)

    notice = page.get_by_role("status").filter(has_text="when this session reaches its time")
    expect(notice).to_have_text(
        re.compile(
            r"^You’ll be signed out at \d\d:\d\d, when this session reaches its time limit\. "
            r"Save what you’re working on, then sign in again\.$"
        )
    )
    assert page.get_by_role("alertdialog").count() == 0
    assert_clean(page)
