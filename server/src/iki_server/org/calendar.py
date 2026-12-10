"""The civil calendar used to judge dates in a project."""

import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from functools import cache, cached_property
from pathlib import Path
from typing import TYPE_CHECKING, TypedDict
from zoneinfo import ZoneInfo, available_timezones

from django.core.exceptions import ValidationError
from django.utils.timezone import now

if TYPE_CHECKING:
    from iki_server.org.models import Project

ZONE_LENGTH = 100
DEFAULT_ZONE = "UTC"
ZONE_ERROR = "Choose an IANA time zone, such as Asia/Tokyo or America/Los_Angeles."


@cache
def _zones() -> frozenset[str]:
    return frozenset(available_timezones())


#: The regions IANA names its zones by: "Asia/Tokyo". The rest of the database's names
#: (US/Pacific, EST5EDT, Etc/GMT+5, whose sign is the reverse of what it reads as) stay
#: valid, but pickers don't offer them.
_REGIONS = frozenset(
    {
        "Africa",
        "America",
        "Antarctica",
        "Arctic",
        "Asia",
        "Atlantic",
        "Australia",
        "Europe",
        "Indian",
        "Pacific",
    }
)


@cache
def zone_names() -> tuple[str, ...]:
    """The zones a picker offers, in order: UTC, then each region's, by name."""
    return (
        DEFAULT_ZONE,
        *sorted(name for name in _zones() if name.partition("/")[0] in _REGIONS),
    )


def zone_label(name: str, at: datetime | None = None) -> str:
    """A zone as people read it, with its offset from UTC at ``at`` (by default now), as
    the web app's zoneLabel shows it: "Asia/Tokyo (UTC+9)", "Asia/Kolkata (UTC+5:30)".
    UTC is just "UTC"."""
    if name == DEFAULT_ZONE:
        return name
    offset = (now() if at is None else at).astimezone(ZoneInfo(name)).utcoffset()
    minutes = int(offset.total_seconds() // 60) if offset is not None else 0
    sign = "-" if minutes < 0 else "+"
    hours, rest = divmod(abs(minutes), 60)
    return f"{name} (UTC{sign}{hours}{f':{rest:02d}' if rest else ''})"


def validate_zone(value: str) -> None:
    if len(value) > ZONE_LENGTH or value not in _zones():
        raise ValidationError(ZONE_ERROR)


def host_zone() -> str:
    """Suggest a zone for a setup running on this host."""
    from os import environ

    localtime = str(Path("/etc/localtime").resolve())
    candidate = environ.get("TZ") or localtime.partition("/zoneinfo/")[2] or DEFAULT_ZONE
    try:
        validate_zone(candidate)
    except ValidationError:
        return DEFAULT_ZONE
    return candidate


def deployment_zone() -> str:
    from iki_server.setup.models import Installation

    return (
        Installation.objects.filter(pk=1).values_list("time_zone", flat=True).first()
        or DEFAULT_ZONE
    )


@dataclass(frozen=True)
class CalendarDate:
    time_zone: str
    today: date
    instant: datetime

    def evidence(self) -> dict[str, str]:
        return {"time_zone": self.time_zone, "today": self.today.isoformat()}

    @cached_property
    def variables(self) -> dict[str, str]:
        # CEL dates use a timestamp solely as an encoding of the date label.
        return {
            "now": self.instant.astimezone(UTC).isoformat().replace("+00:00", "Z"),
            "today": f"{self.today.isoformat()}T00:00:00Z",
        }


def project_date(time_zone: str, at: datetime | None = None) -> CalendarDate:
    instant = now() if at is None else at
    return CalendarDate(time_zone, instant.astimezone(ZoneInfo(time_zone)).date(), instant)


class DateRule(TypedDict):
    rule: str
    time_zone: str
    today: str


@cache
def reads_today(*expressions: str | None) -> bool:
    return any(source and re.search(r"\btoday\b", source) for source in expressions)


@dataclass
class Evaluation:
    """One instant for an operation and the date inputs of its decisions."""

    instant: datetime = field(default_factory=lambda: now())
    date_rules: list[DateRule] = field(default_factory=list)
    _dates: dict[str, CalendarDate] = field(default_factory=dict, init=False)

    def date_for(self, project: "Project | None") -> CalendarDate:
        return self.date_in(project.time_zone if project is not None else None)

    def date_in(self, zone: str | None) -> CalendarDate:
        name = zone if zone is not None else self.default_zone
        found = self._dates.get(name)
        if found is None:
            found = self._dates[name] = project_date(name, self.instant)
        return found

    @cached_property
    def default_zone(self) -> str:
        return deployment_zone()

    def record(
        self, calendar: CalendarDate, rule: str, *expressions: str | None
    ) -> DateRule | None:
        if reads_today(*expressions):
            evidence: DateRule = {
                "rule": rule,
                "time_zone": calendar.time_zone,
                "today": calendar.today.isoformat(),
            }
            if evidence not in self.date_rules:
                self.date_rules.append(evidence)
            return evidence
        return None
