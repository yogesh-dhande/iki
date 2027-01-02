"""The sidebar (ADR 0176), the same on server-rendered pages and in the web app.

``navigation.json`` lists its sections, their items and their icons, and both render that
one file: the server's ``base.html`` through :func:`sidebar`, and the web app's
``sidebar.tsx``, which imports it. So the two sidebars can't drift apart. An item has:

- ``label`` and ``href``, and an ``icon``: one of ``icons``, each the paths of a 24-unit
  square drawn in strokes;
- ``requires``: the one of ``/me``'s ``can`` (:func:`iki_server.org.permissions.capabilities`)
  it needs, if any. Both read the same rules;
- ``current``: the paths it's the current item for, by prefix (its ``href`` if left out).
  Of the items a page shows, the one with the longest prefix of its path is current, so a
  project's page marks the project, not All projects;
- ``app``: the web app routes it, so its links there don't load a page.

``help`` is the account menu's Help: a guide in Iki's documentation, which opens in a new
tab.

The rest is the reader's own: their projects, their saved searches, and, fetched by
``iki.js`` as by the app, the types of entity they can read with their counts.
"""

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from functools import cache
from pathlib import Path
from typing import Any

from iki_server.entities import access
from iki_server.org import permissions
from iki_server.searches import services as saved_searches

SOURCE = Path(__file__).with_name("navigation.json")
#: Whether the sidebar's Entities section is open, as the reader left it: "open" or
#: "closed". A cookie, so a server-rendered page draws it that way from the start.
ENTITIES_COOKIE = "iki_entities"


@cache
def spec() -> dict[str, Any]:
    spec: dict[str, Any] = json.loads(SOURCE.read_text(encoding="utf-8"))
    return spec


@dataclass(frozen=True)
class Item:
    label: str
    href: str
    requires: str | None
    current: tuple[str, ...]
    app: bool
    icon: tuple[str, ...]


def _item(raw: dict[str, Any]) -> Item:
    return Item(
        label=raw["label"],
        href=raw["href"],
        requires=raw.get("requires"),
        current=tuple(raw.get("current", [raw["href"]])),
        app=bool(raw.get("app", False)),
        icon=icon(raw["icon"]) if "icon" in raw else (),
    )


def icon(name: str) -> tuple[str, ...]:
    return tuple(spec()["icons"][name])


def items() -> tuple[Item, ...]:
    """Every fixed item, in the sidebar's order: what tests check are pages, and routed by
    the app where they say. Admin's pages are the admin area's (``admin_area``)."""
    raw = spec()
    found = [
        *raw["top"],
        raw["entities"]["all"],
        *raw["work"],
        raw["projects"]["new"],
        raw["projects"]["all"],
        *raw["organization"]["items"],
        *raw["account"],
    ]
    return tuple(_item(i) for i in found)


@dataclass(frozen=True)
class Link:
    label: str
    href: str
    icon: tuple[str, ...] = ()
    #: The paths it's current for, by prefix.
    prefixes: tuple[str, ...] = ()
    current: bool = False
    #: The inbox's unread count, if it's the inbox.
    badge: int | None = None
    #: A project's color, one of the stylesheet's eight swatches (:func:`swatch_of`).
    swatch: int = 0

    @property
    def badge_text(self) -> str:
        return "99+" if self.badge is not None and self.badge > 99 else str(self.badge)


#: The stylesheet's project colors, ``--swatch-1`` to ``--swatch-8``.
SWATCHES = 8


def swatch_of(pk: str) -> int:
    """Which swatch an ID or a type's name takes, from 1 to :data:`SWATCHES`, as the app's
    ``project-color.ts`` works it out (FNV-1a over its characters, then MurmurHash3's
    finalizer): the same color on every page, server or app, and for everyone."""
    hashed = 0x811C9DC5
    for char in pk:
        hashed ^= ord(char)
        hashed = (hashed * 0x01000193) & 0xFFFFFFFF
    hashed ^= hashed >> 16
    hashed = (hashed * 0x85EBCA6B) & 0xFFFFFFFF
    hashed ^= hashed >> 13
    hashed = (hashed * 0xC2B2AE35) & 0xFFFFFFFF
    hashed ^= hashed >> 16
    return hashed % SWATCHES + 1


def initials(name: str) -> str:
    """A person's mark, as the app draws it: the first letters of their first two names."""
    return "".join(word[:1] for word in name.split()[:2]).upper()


@dataclass(frozen=True)
class AccountMenu:
    """The account at the foot of a sidebar, the main one's or the admin area's: who's
    signed in, on their swatch, and their pages, then Help and Sign out."""

    name: str
    email: str
    #: Their ID, which picks their mark's color.
    user_id: str
    links: list[Link]
    icon: tuple[str, ...]
    #: Help: a guide in Iki's documentation, opened in a new tab.
    help: Link

    @property
    def initials(self) -> str:
        return initials(self.name)

    @property
    def swatch(self) -> int:
        """Their mark's color, as the app's sidebar picks it: from their ID."""
        return swatch_of(self.user_id)


def account_menu(user: Any, path: str) -> AccountMenu:  # noqa: ANN401
    """The account menu of the person signed in, on the page at ``path``."""
    raw = spec()
    links = [_link(_item(i)) for i in raw["account"]]
    return AccountMenu(
        name=user.get_full_name() or user.email,
        email=user.email,
        user_id=str(user.pk),
        links=_mark(links, current_of(path, links)),
        icon=icon("account"),
        help=Link(raw["help"]["label"], raw["help"]["href"]),
    )


@dataclass(frozen=True)
class Sidebar:
    top: list[Link]
    unread: int
    entities_open: bool
    all_entities: Link
    work: list[Link]
    saved: list[Link]
    projects: list[Link]
    new_project: Link | None
    all_projects: Link
    organization: list[Link]
    #: Who's signed in, and their pages.
    account: AccountMenu
    labels: dict[str, str] = field(default_factory=dict)
    icons: dict[str, tuple[str, ...]] = field(default_factory=dict)


def _link(item: Item) -> Link:
    return Link(item.label, item.href, item.icon, item.current)


def admin_link(user: Any, path: str) -> Link | None:  # noqa: ANN401
    """Admin, to the admin area (ADR 0176), for whoever may open any page of it: its own
    frame and sidebar then take them through the rest. Its pages don't draw this sidebar."""
    from iki_server.web import admin_area

    if not admin_area.navigation(user, path):
        return None
    raw = spec()["admin"]
    return Link(
        raw["label"],
        raw["href"],
        icon(spec()["organization"]["admin"]["icon"]),
        prefixes=(raw["href"],),
    )


def current_of(path: str, links: Iterable[Link]) -> Link | None:
    """The link a page is in: the one with the longest prefix of its path, the first of
    those as long."""
    best: tuple[int, Link] | None = None
    for link in links:
        for prefix in link.prefixes:
            if path.startswith(prefix) and (best is None or len(prefix) > best[0]):
                best = (len(prefix), link)
    return best[1] if best else None


def _mark(links: Sequence[Link], current: Link | None) -> list[Link]:
    return [replace(link, current=link is current) for link in links]


def entities_open(path: str, left: str | None, entities: str) -> bool:
    """Whether Entities starts open, as the app's sidebar works it out: as the reader left it,
    once they've opened or closed it; until then, open on the entities' own pages (under
    ``entities``), where its types are the way on, and closed elsewhere, where they'd push
    the rest of the sidebar out of sight."""
    if left in ("open", "closed"):
        return left == "open"
    return path.startswith(entities)


def sidebar(user: Any, path: str, cookies: dict[str, str], unread: int = 0) -> Sidebar:  # noqa: ANN401
    """The sidebar of the person signed in, on the page at ``path``."""
    raw = spec()
    can = permissions.capabilities(user)
    top = [
        replace(_link(_item(i)), badge=unread if i.get("badge") == "unread" else None)
        for i in raw["top"]
    ]
    all_entities = _link(_item(raw["entities"]["all"]))
    work = [_link(_item(i)) for i in raw["work"]]
    saved_icon = icon(raw["saved"]["icon"])
    saved = [
        Link(s.name, f"{raw['saved']['href']}{s.pk}/", saved_icon)
        for s in saved_searches.mine(user).order_by("name", "pk")[: raw["projects"]["shown"]]
    ]
    projects = _projects(user, path, raw["projects"])
    new = _item(raw["projects"]["new"])
    new_project = _link(new) if new.requires is None or can[new.requires] else None
    all_projects = _link(_item(raw["projects"]["all"]))
    organization = [_link(_item(i)) for i in raw["organization"]["items"]]
    admin = admin_link(user, path)
    if admin is not None:
        organization.append(admin)
    account = account_menu(user, path)

    shown = [*top, all_entities, *work, *projects, all_projects, *organization, *account.links]
    if new_project is not None:
        shown.append(new_project)
    current = current_of(path, shown)
    return Sidebar(
        top=_mark(top, current),
        unread=unread,
        entities_open=entities_open(path, cookies.get(ENTITIES_COOKIE), all_entities.href),
        all_entities=_mark([all_entities], current)[0],
        work=_mark(work, current),
        saved=saved,
        projects=_mark(projects, current),
        new_project=_mark([new_project], current)[0] if new_project else None,
        all_projects=_mark([all_projects], current)[0],
        organization=_mark(organization, current),
        account=replace(account, links=_mark(account.links, current)),
        labels={
            "entities": raw["entities"]["label"],
            "saved": raw["saved"]["label"],
            "projects": raw["projects"]["label"],
            "organization": raw["organization"]["label"],
        },
        icons={name: icon(name) for name in raw["icons"]},
    )


def _projects(user: Any, path: str, raw: dict[str, Any]) -> list[Link]:  # noqa: ANN401
    """The active projects the person has a role in, in the order people browse them (by
    team, then name), the first few of them: and the one they're on, if it's further down."""
    found = (
        access.readable_projects(user)
        .filter(archived_at__isnull=True)
        .order_by("team__name", "name", "pk")
        .values_list("name", "slug", "pk")
    )
    shown = list(found[: raw["shown"]])
    here = path.removeprefix(raw["href"]).split("/", 1)[0] if path.startswith(raw["href"]) else ""
    if here and here not in {slug for _, slug, _ in shown}:
        shown.extend(found.filter(slug=here))
    return [
        Link(
            name,
            f"{raw['href']}{slug}/",
            prefixes=(f"{raw['href']}{slug}/",),
            swatch=swatch_of(str(pk)),
        )
        for name, slug, pk in shown
    ]
