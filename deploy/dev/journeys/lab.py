"""What every lab journey shares: the dev cluster, its people at their browsers, and steps.

A journey is a whole piece of lab work, done the way a scientist, QA or an admin does it:
in Chromium, through Keycloak's sign-in and Iki's pages, against the real deployment
(workers, object storage, the task runners). Each one reads as a story of what the person
does (``step``), and waits on what the person would see, never on time.

The API is used only to arrange what the job itself doesn't include (a project to work in,
a colleague's membership), with the same helpers the seed uses (deploy/dev/sso.py).
"""

import json
import os
import re
import secrets
import sys
import time
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit

import pytest
import requests
from deploy.dev import sso
from playwright.sync_api import (
    Browser,
    BrowserContext,
    ConsoleMessage,
    FilePayload,
    FrameLocator,
    Locator,
    Page,
    Playwright,
    Request,
    expect,
    sync_playwright,
)

ROOT = Path(__file__).resolve().parents[3]
#: Public data the journeys use, each file's source in its own header or README.
DATA = Path(__file__).with_name("data")
#: Where a failed journey leaves its screenshot and Playwright trace.
EVIDENCE = Path(os.environ.get("IKI_JOURNEYS_EVIDENCE", ROOT / "build" / "dev" / "journeys"))
IKI = sso.IKI
#: How long a person waits for a page or an answer before calling it broken. Generous: the
#: nightly's cluster shares a small runner with its own image builds' leftovers.
PATIENCE_MS = 30_000
#: How long a person waits for a run on a worker: it pulls an environment and starts a pod.
RUN_PATIENCE_MS = 6 * 60_000
expect.set_options(timeout=PATIENCE_MS)
USERS = {"alice": "Alice Scientist", "bob": "Bob Admin", "carol": "Carol Quality"}


def stamp() -> str:
    """A suffix that keeps this run's names apart from earlier runs' on the same cluster."""
    return f"{datetime.now(UTC):%Y%m%d-%H%M%S}-{secrets.token_hex(3)}"


def _port(name: str, default: int) -> int:
    return int(os.environ.get(f"IKI_JOURNEY_{name}_PORT", default))


@dataclass(frozen=True)
class Cluster:
    """The dev cluster, through local ports (deploy/dev/journeys.sh's or Tilt's)."""

    iki_port: int
    keycloak_port: int

    @property
    def ports(self) -> tuple[int, int]:
        return self.iki_port, self.keycloak_port


#: The API requests people's pages have made, which each step reports: Iki limits each
#: person's (api.rateLimitPerMinute), and a page that asks for much more than it shows is
#: slow on a lab's network.
_API_REQUESTS = [0]
#: The same requests by path, with IDs folded, to name what a busy step asked for most.
_API_PATHS: Counter[str] = Counter()
_ID = re.compile(r"/(?:[0-9a-f-]{32,36}|[A-Z]{2,5}-\d{6}|\d+)(?=/|$)")


@contextmanager
def step(what: str) -> Iterator[None]:
    """One thing the person does, named for it; a failure says which step it was in."""
    started = time.monotonic()
    requests_before = _API_REQUESTS[0]
    _API_PATHS.clear()
    sys.stdout.write(f"  - {what}\n")
    sys.stdout.flush()
    try:
        yield
    except BaseException as error:
        error.add_note(f"in the step: {what}")
        raise
    finally:
        took = time.monotonic() - started
        asked = _API_REQUESTS[0] - requests_before
        sys.stdout.write(f"    ({took:.1f} s, {asked} API requests)\n")
        if asked >= 60:  # about three pages: name what it asked for most
            most = ", ".join(f"{n}× {path}" for path, n in _API_PATHS.most_common(6))
            sys.stdout.write(f"    (most asked: {most})\n")


@dataclass
class Person:
    """Someone at their own browser, signed in to Iki through Keycloak."""

    username: str
    page: Page
    errors: list[str] = field(default_factory=list)
    #: Where their browser went, for the story a failure tells.
    visited: list[str] = field(default_factory=list)
    #: The project they're working in. A registered sequence, protein or compound is an
    #: entry other projects may hold too, so its HRID alone asks which project's record.
    project: dict[str, Any] | None = None

    @property
    def name(self) -> str:
        return USERS.get(self.username, self.username)

    def open(self, path: str) -> Page:
        self.page.goto(f"{IKI}{path}")
        return self.page

    def record(self, hrid: str, project: dict[str, Any] | None = None) -> Page:
        """A record's page: the record in ``project``, or the project they work in."""
        working = project or self.project
        return self.open(f"/entities/{hrid}/" + (f"?project={working['slug']}" if working else ""))


@dataclass
class Lab:
    """The lab the journeys work in: its admin's and members' API sessions, and a team."""

    cluster: Cluster
    admin: requests.Session
    team: str
    sessions: dict[str, requests.Session] = field(default_factory=dict)

    def api(self, username: str) -> requests.Session:
        """That person's own signed-in session, for arranging what a journey doesn't do."""
        if username not in self.sessions:
            self.sessions[username] = sso.sign_in_as(username)
        return self.sessions[username]

    def project(self, name: str, *, members: dict[str, str] | None = None) -> dict[str, Any]:
        """A new project in the lab's team, which alice creates and so administers; then
        each of ``members`` (username: project role) is given their role in it."""
        alice = self.api("alice")
        made = sso.api_call(
            alice, "POST", "/projects", {"team": self.team, "name": f"{name} {stamp()}"}
        )
        assert made.status_code == 201, made.text[:300]
        project: dict[str, Any] = made.json()
        for username, role in (members or {}).items():
            person = sso.api_call(self.api(username), "GET", "/me").json()["id"]
            granted = sso.api_call(
                alice, "PUT", f"/projects/{project['id']}/members/users/{person}", {"role": role}
            )
            assert granted.status_code == 200, granted.text[:300]
        return project


def _signed_up(cluster: Cluster) -> bool:
    page = requests.get(f"{IKI}/login/", timeout=30)
    return "Continue with Keycloak" in page.text


@pytest.fixture(scope="session")
def cluster() -> Cluster:
    found = Cluster(_port("IKI", 8000), _port("KEYCLOAK", 8080))
    sso.route(*found.ports)
    sso.MAILPIT["url"] = f"http://127.0.0.1:{_port('MAILPIT', 8025)}"
    sso.WEB["target"] = os.environ.get("IKI_JOURNEY_WEB", sso.WEB["target"])
    sso.OPS["target"] = os.environ.get("IKI_JOURNEY_OPS", sso.OPS["target"])
    if not _signed_up(found):
        # A cluster nobody has set up yet (make dev-up, then straight here): as make dev-sso.
        sso.set_up("bob")
    return found


@pytest.fixture(scope="session")
def lab(cluster: Cluster) -> Lab:
    """bob, the Org Admin, makes a team for tonight's journeys and adds alice and carol."""
    admin = sso.sign_in_as("bob")
    # Electronic signatures are binding once the organisation has certified them (21 CFR
    # 11.100(c)); the seed does it too, so this is a no-op after it.
    sso.certify_dev_signatures(admin)
    name = f"Lab journeys {stamp()}"
    sso.made_team(admin, name, ["alice@iki.test", "carol@iki.test"])
    found = sso.every(sso.sign_in_as("alice"), "/teams?can_create_projects=true")
    team = next(t for t in found if t["name"] == name)
    return Lab(cluster, admin, team["id"])


@pytest.fixture(scope="session")
def playwright() -> Iterator[Playwright]:
    with sync_playwright() as started:
        yield started


@pytest.fixture(scope="session")
def chromium(playwright: Playwright, cluster: Cluster) -> Iterator[Browser]:
    browser = playwright.chromium.launch(args=[sso.browser_hosts(cluster.ports)])
    yield browser
    browser.close()


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[None]) -> Any:  # noqa: ANN401
    report = yield
    item.stash.setdefault(_REPORTS, {})[report.when] = report
    return report


_REPORTS = pytest.StashKey[dict[str, pytest.TestReport]]()


def _failed(item: pytest.Item) -> bool:
    return any(r.failed for r in item.stash.get(_REPORTS, {}).values())


def _describe(person: Person, folder: Path) -> None:
    """What the person had in front of them when the journey failed: for the log, the page's
    address and what a screen reader would read; for the evidence, a screenshot."""
    page = person.page
    out = [f"\n--- {person.username} went to", *(f"    {url}" for url in person.visited[-12:])]
    out.append(f"--- {person.username} was on {page.url}")
    try:
        # The page's main content, past the navigation every page repeats.
        main = page.get_by_role("main")
        shown = main if main.count() == 1 else page.locator("body")
        snapshot = shown.aria_snapshot(timeout=5_000).splitlines()
        out += snapshot[:250] + ([f"... {len(snapshot) - 250} more lines"] * (len(snapshot) > 250))
        page.screenshot(path=folder / f"{person.username}.png", full_page=True, timeout=10_000)
    except Exception as error:
        out.append(f"(couldn't read the page: {error})")
    if person.errors:
        out.append(f"--- errors in {person.username}'s browser: {json.dumps(person.errors)}")
    sys.stdout.write("\n".join(out) + "\n")


#: Chromium's own line for a response with an error status: a 4xx is an answer the page
#: reads and shows (a 409 asking which project's record, say), a 5xx is a failure.
_ANSWERED = re.compile(r"^Failed to load resource: the server responded with a status of 4\d\d ")


def _count_api_request(request: Request) -> None:
    path = urlsplit(request.url).path
    if path.startswith("/api/v1/"):
        _API_REQUESTS[0] += 1
        _API_PATHS[f"{request.method} {_ID.sub('/:id', path)}"] += 1


def _console(person: Person, message: ConsoleMessage) -> None:
    if message.type == "error" and not _ANSWERED.match(message.text):
        person.errors.append(message.text)


class SignIn(Protocol):
    def __call__(self, username: str, project: dict[str, Any] | None = None) -> Person: ...


@pytest.fixture
def sign_in(
    chromium: Browser, cluster: Cluster, request: pytest.FixtureRequest
) -> Iterator[SignIn]:
    """Opens a fresh browser for someone and signs them in through Keycloak's page.

    Any error the page logs, and any Content Security Policy violation, fails the journey:
    a person would see the page break.
    """
    opened: list[tuple[Person, BrowserContext]] = []
    folder = EVIDENCE / re.sub(r"[^\w.-]+", "_", request.node.name)

    def open_browser(username: str, project: dict[str, Any] | None = None) -> Person:
        context = chromium.new_context(viewport={"width": 1440, "height": 900})
        context.set_default_timeout(PATIENCE_MS)
        context.tracing.start(screenshots=True, snapshots=True)
        page = context.new_page()
        person = Person(username, page, project=project)
        page.on("pageerror", lambda error: person.errors.append(str(error)))
        page.on("console", lambda m: _console(person, m))
        context.on("request", _count_api_request)
        page.on(
            "framenavigated",
            lambda frame: person.visited.append(frame.url) if frame == page.main_frame else None,
        )
        opened.append((person, context))
        page.goto(f"{IKI}/")
        page.get_by_role("button", name="Continue with Keycloak").click()
        page.locator("#username").fill(username)
        page.locator("#password").fill(sso.secret("keycloak-dev", "IKI_DEV_USER_PASSWORD"))
        page.locator("#kc-login").click()
        page.wait_for_url(f"{IKI}/")
        return person

    yield open_browser

    failed = _failed(request.node)
    if failed:
        folder.mkdir(parents=True, exist_ok=True)
    for person, context in opened:
        if failed:
            _describe(person, folder)
            context.tracing.stop(path=folder / f"{person.username}-trace.zip")
        else:
            context.tracing.stop()
        context.close()
    if not failed:
        errors = {p.username: p.errors for p, _ in opened if p.errors}
        assert not errors, f"the pages logged errors: {errors}"


def totp(username: str) -> str:
    """The code the person's authenticator app shows (a second within the same 30 seconds
    waits for the next: Keycloak takes each code once)."""
    return sso.totp(username)


def password() -> str:
    return sso.secret("keycloak-dev", "IKI_DEV_USER_PASSWORD")


def checkpoint_notebook(
    author: requests.Session,
    url: str,
    draft: dict[str, Any],
    *,
    kind: str,
    reason: str = "",
) -> dict[str, Any]:
    pinned = sso.api_call(
        author,
        "POST",
        url + "/checkpoints",
        {"edit": draft["edit"], "kind": kind, "reason": reason},
        extra=sso.seen(draft["revision"]),
    )
    assert pinned.status_code == 200, pinned.text
    result: dict[str, Any] = pinned.json()
    return result


# --- What people do on many pages --------------------------------------------------------


def toast(page: Page, text: str | re.Pattern[str]) -> None:
    """Waits for the confirmation Iki shows after something is done."""
    expect(page.get_by_role("status").get_by_text(text).first).to_be_visible()


def hrid_of(page: Page) -> str:
    """The HRID of the record whose page this is."""
    page.wait_for_url(re.compile(r"/entities/[A-Z0-9]+-[^/]+/"))
    found = re.search(r"/entities/([A-Z0-9]+-[^/]+)/", page.url)
    assert found, page.url
    return found.group(1)


def new_record(person: Person, project: dict[str, Any], kind: str) -> Page:
    """The project's form for a new record of a type, as "New in <project>" opens it."""
    page = person.open(f"/projects/{project['slug']}/entities/new/?type={kind}")
    page.get_by_role("heading", name=re.compile(r"^New ")).wait_for()
    return page


def pick(
    field: Locator,
    query: str,
    option: str | re.Pattern[str] | None = None,
    *,
    here: bool = False,
) -> None:
    """Types into a record picker and chooses what it offers; ``here``, the project's own
    record of it (a registered compound, say, has a record in each project that uses it),
    which the picker lists under "In this project" when there are others."""
    field.fill(query)
    page = field.page
    wanted = option if option is not None else re.compile(re.escape(query))
    offered = page.get_by_role("option", name=wanted)
    expect(offered.first).to_be_visible()
    mine = page.get_by_role("group", name="In this project")
    scope = mine if here and mine.count() else page
    scope.get_by_role("option", name=wanted).first.click()


def tab(person: Person, hrid: str, label: str) -> FrameLocator:
    """Opens a record's plugin tab, from its "Record" tabs, and returns what it draws (a
    plugin's view, in a sandboxed frame named for the tab)."""
    page = person.record(hrid)
    page.get_by_role("navigation", name="Record").get_by_role(
        "link", name=label, exact=True
    ).click()
    return page.frame_locator(f'iframe[title="{label}"]')


def upload(scope: Page | Locator, field: str, *files: Path | FilePayload) -> None:
    """Attaches files (all paths, or all made in the test) to a file field, a group named by
    its label, as a person picks them from their computer; waits for each to be taken."""
    group = scope.get_by_role("group", name=field, exact=True)
    several = group.get_by_label("Or upload several at once")
    target = several if several.count() else group.get_by_label("Upload a file")
    paths = [f for f in files if isinstance(f, Path)]
    payloads = [f for f in files if not isinstance(f, Path)]
    target.set_input_files(paths if paths else payloads)
    for chosen in files:
        name = chosen.name if isinstance(chosen, Path) else chosen["name"]
        # A list's item has its own Remove beside its file's.
        expect(group.get_by_role("button", name=f"Remove {name}").first).to_be_visible()


def start_run(page: Page) -> str:
    """Presses Start run on the run form, and follows the run on its own page, live, as it
    goes from queued to its end; returns its HRID once it has succeeded."""
    page.get_by_role("button", name="Start run").click()
    page.wait_for_url(re.compile(r"/runs/RUN-[^/]+/"))
    found = re.search(r"/runs/(RUN-[^/]+)/", page.url)
    assert found, page.url
    heading = page.get_by_role("heading", level=1)
    expect(heading).to_contain_text(
        re.compile(r"Succeeded|Failed|Timed out|Cancelled"), timeout=RUN_PATIENCE_MS
    )
    if "Succeeded" not in heading.inner_text():
        alerts = page.get_by_role("alert").all_inner_texts()
        raise AssertionError(f"{found.group(1)} ended as {heading.inner_text()!r}: {alerts}")
    return found.group(1)


def created(page: Page, prefix: str) -> list[str]:
    """The HRIDs, starting with ``prefix``, that the run on this page lists as Created."""
    effects = page.get_by_role("list", name="Entities it changed")
    expect(effects).to_be_visible()
    found = []
    for line in effects.get_by_role("listitem").all_inner_texts():
        made = re.match(rf"Created ({re.escape(prefix)}-\S+)", line.strip())
        if made:
            found.append(made.group(1))
    assert found, f"the run created no {prefix}-: {effects.inner_text()}"
    return found


def run_action(person: Person, hrid: str, action: str) -> Page:
    """From a record's page, "Run action", and chooses the action, the record already given."""
    page = person.record(hrid)
    page.get_by_role("link", name="Run action").click()
    page.get_by_role("heading", name="Run an action").wait_for()
    page.get_by_role("combobox", name="Action").select_option(label=action)
    return page


def set_state(page: Page, hrid: str, field: str, state: str) -> None:
    """Sets a record's state (its Status, say) from its States card."""
    page.get_by_role("button", name=f"Set {field}", exact=True).click()
    dialog = page.get_by_role("alertdialog", name=f"Set {field} of {hrid}")
    dialog.get_by_role("group", name="Set it to").get_by_role(
        "radio", name=re.compile(f"^{re.escape(state)}")
    ).check()
    dialog.get_by_role("button", name=f"Set {field}", exact=True).click()
    toast(page, f"{hrid}’s {field} is {state} now.")


def sign(person: Person, hrid: str, slot: str, field: str, state: str) -> None:
    """Signs a record (Part 11): the meaning's button, the statement, and signing in again
    at the identity provider with a password and an authenticator code."""
    page = person.record(hrid)
    page.get_by_role("button", name=f"Sign: {slot}", exact=True).click()
    dialog = page.get_by_role("alertdialog", name=f"Sign {hrid}: {slot}")
    go = dialog.get_by_role("button", name="Sign in again to sign")
    go.wait_for()
    expect(dialog).to_contain_text("Iki requires a second factor for this signature")
    agree = dialog.get_by_role("checkbox", name="I agree", exact=True)
    if agree.count():
        agree.check()
    go.click()
    page.locator("#password").fill(password())
    page.locator("#kc-login").click()
    form = page.locator("#kc-otp-login-form")
    form.locator("#otp").fill(totp(person.username))
    form.locator("#kc-login").click()
    page.wait_for_url(re.compile(r"[?&]signing="))
    page.get_by_text(f"You signed {hrid}. Its {field} is {state} now.").wait_for()


def give_lab_roles(lab: Lab, project: dict[str, Any], username: str, *roles: str) -> None:
    """Arranges a member's lab roles (``iki/lab_roles.analyst``, say), as the project's
    Admin does on its Members page."""
    alice = lab.api("alice")
    me = sso.api_call(lab.api(username), "GET", "/me").json()["id"]
    members = sso.every(alice, f"/projects/{project['id']}/members")
    grant = next(m for m in members if (m["user"] or {}).get("id") == me)
    held = {r["role"] for r in grant["lab_roles"]}
    given = sso.api_call(
        alice,
        "PUT",
        f"/projects/{project['id']}/members/{grant['id']}/lab-roles",
        {"roles": sorted(held.union(roles))},
    )
    assert given.status_code == 200, given.text[:300]
