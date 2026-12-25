"""Every ADR says whether it's in force, and the index says the same. A decision replaced
or changed by a later one points to it, and every pointer names an ADR that exists."""

import re
from pathlib import Path

ADRS = Path(__file__).resolve().parents[2] / "docs" / "adr"
STATUS = re.compile(r"^- Status: (.*)$", re.MULTILINE)
VALID = re.compile(r"^(Accepted|Proposed|Withdrawn)\b|^Superseded by \[(?:ADR )?(\d{4})\]")
#: Header lines that say how this ADR and another relate, with their indented continuations.
POINTER = re.compile(
    r"^- (?:Status|[^:\n]*?(?:supersede|amend|refine|revers|extend|replace|update))[^\n]*"
    r"(?:\n  [^\n]*)*",
    re.MULTILINE | re.IGNORECASE,
)
#: An ADR cited by number: a link's text or target, ``ADR NNNN``, or a bare number. A date's
#: year and a link's slug aren't citations.
CITED = re.compile(r"\[(?:ADR )?(\d{4})\]|\((\d{4})-[a-z0-9-]+\.md|(?<![\d./#-])(\d{4})(?![\d-])")
LINK = re.compile(r"\[(?:ADR )?(\d{4})\]\((\d{4})-[a-z0-9-]+\.md")


def header(text: str) -> str:
    """What comes before the first section: the title, status and the lines that relate it."""
    return text.split("\n## ", 1)[0]


def decisions() -> dict[str, str]:
    return {
        p.name[:4]: header(p.read_text(encoding="utf-8"))
        for p in sorted(ADRS.glob("[0-9][0-9][0-9][0-9]-*.md"))
        if p.name != "0000-template.md"
    }


def index() -> dict[str, str]:
    """Each decision's status as the index gives it."""
    text = (ADRS / "README.md").read_text(encoding="utf-8")
    return {
        m[1]: m[2].strip()
        for m in re.finditer(r"^\| \[(\d{4})\][^|]*\|[^|]*\|(.*)\|\s*$", text, re.MULTILINE)
    }


def problems(adrs: dict[str, str], listed: dict[str, str]) -> list[str]:
    found = []
    for number, head in adrs.items():
        statuses = STATUS.findall(head)
        if len(statuses) != 1:
            found.append(f"{number} needs one '- Status:' line under its title")
            continue
        status = VALID.match(statuses[0])
        if not status:
            found.append(f"{number}'s status isn't Accepted, Proposed, Superseded by or Withdrawn")
            continue
        if not listed.get(number, "").startswith(status[1] or "Superseded by"):
            found.append(f"{number}'s index row doesn't start with its status")
        if (successor := status[2]) and successor in adrs and number not in adrs[successor]:
            found.append(f"{successor} doesn't say it supersedes {number}")
        for pointer in POINTER.findall(head):
            for text, target in LINK.findall(pointer):
                if text != target:
                    found.append(f"{number} links ADR {text} to {target}'s file")
            cited = {n for m in CITED.findall(pointer) for n in m if n}
            found.extend(
                f"{number} points to ADR {n}, which doesn't exist"
                for n in sorted(cited - set(adrs) - {number})
            )
    return found


def test_each_adr_says_what_is_in_force() -> None:
    adrs = decisions()
    assert len(adrs) > 300
    assert problems(adrs, index()) == []


def test_status_problems_are_found() -> None:
    adrs = {
        "0001": "# 0001. A\n\n- Status: Accepted\n- Amended by [0004](0004-d.md): a part",
        "0002": "# 0002. B\n\n- Status: Superseded by [0003](0003-c.md)",
        "0003": "# 0003. C\n\n- Status: Accepted\n- Refines: [0001](0001-a.md)",
        "0005": "# 0005. E\n\nStatus: Accepted",
        "0006": "# 0006. F\n\n- Status: In force",
        "0007": (
            "# 0007. G\n\n- Status: Accepted\n- Date: 2026-11-27\n"
            "- Updated by: ADR 0009,\n  [0002](0003-c.md)"
        ),
    }
    listed = {
        "0001": "Accepted",
        "0002": "Superseded by 0003",
        "0003": "Proposed",
        "0007": "Accepted",
    }
    assert problems(adrs, listed) == [
        "0001 points to ADR 0004, which doesn't exist",
        "0003 doesn't say it supersedes 0002",
        "0003's index row doesn't start with its status",
        "0005 needs one '- Status:' line under its title",
        "0006's status isn't Accepted, Proposed, Superseded by or Withdrawn",
        "0007 links ADR 0002 to 0003's file",
        "0007 points to ADR 0009, which doesn't exist",
    ]
