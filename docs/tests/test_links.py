"""Every relative link in the repository's Markdown goes to a file that's there: ADRs,
READMEs and the spec cite each other by path, and a renamed file breaks them silently."""

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
#: Inline links, excluding images. Angle-bracket destinations can contain spaces and parentheses.
LINK = re.compile(r'(?<!!)\[[^\]\n]*\]\((?:<([^<>\r\n]*)>|([^)\s]+))(?:\s+"[^"]*")?\)')
CODE = re.compile(r"`[^`\n]*`")
FENCE = re.compile(r"^(```|~~~).*?^\1", re.S | re.M)


def markdown() -> list[Path]:
    """The Markdown files git tracks, or would: not dependencies' or build output."""
    listed = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "*.md"],  # noqa: S607 - git from the PATH
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    return [ROOT / name for name in listed if (ROOT / name).is_file()]


def broken(path: Path, *, root: Path = ROOT) -> list[str]:
    text = CODE.sub("", FENCE.sub("", path.read_text(encoding="utf-8")))
    found = []
    for bracketed, bare in LINK.findall(text):
        target = bracketed or bare
        if re.match(r"^[a-z][a-z0-9+.-]*:", target, re.I) or target.startswith(("#", "//")):
            continue  # a URL, or a place in this file
        file = target.split("#", 1)[0]
        resolved = root / file.lstrip("/") if file.startswith("/") else path.parent / file
        if not resolved.resolve().is_relative_to(root):
            continue  # GitHub's own pages, such as ../../issues/new from the root
        if not resolved.exists():
            found.append(target)
    return found


def test_angle_bracket_link_destinations(tmp_path: Path) -> None:
    page = tmp_path / "guide.md"
    (tmp_path / "Guide (v2).md").touch()
    page.write_text(
        "[Article](<https://doi.org/10.1016/0076-6879(89)80108-9>)\n"
        "[Elsewhere](<//example.com/path>)\n"
        '[Guide](<Guide (v2).md#example> "Guide")\n'
        "[Missing](<Missing guide (v2).md>)\n"
    )
    assert broken(page, root=tmp_path) == ["Missing guide (v2).md"]


def test_relative_links_go_to_files_that_are_there() -> None:
    files = markdown()
    assert len(files) > 50  # ADRs, READMEs, the spec
    problems = {str(p.relative_to(ROOT)): links for p in files if (links := broken(p))}
    assert problems == {}


def test_every_adr_is_in_the_index() -> None:
    adrs = ROOT / "docs" / "adr"
    index = (adrs / "README.md").read_text(encoding="utf-8")
    missing = [
        p.name
        for p in sorted(adrs.glob("[0-9][0-9][0-9][0-9]-*.md"))
        if p.name != "0000-template.md" and f"]({p.name})" not in index
    ]
    assert not missing, f"Add these to docs/adr/README.md: {missing}"


def test_the_adr_index_lists_each_decision_once() -> None:
    index = (ROOT / "docs" / "adr" / "README.md").read_text(encoding="utf-8")
    numbers = re.findall(r"^\| \[(\d{4})\]", index, re.MULTILINE)
    repeated = sorted({n for n in numbers if numbers.count(n) > 1})
    assert not repeated, f"docs/adr/README.md lists these more than once: {repeated}"
    assert numbers == sorted(numbers), "docs/adr/README.md lists decisions out of order"
    separators = re.findall(r"^\| -+ +\|", index, re.MULTILINE)
    assert len(separators) == 1, "docs/adr/README.md's index needs exactly one header row"


#: A link from Iki itself into this repository's docs, as the app and the server's pages
#: give them: Help, and the guides beside the settings they explain.
REPOSITORY_DOC = re.compile(
    r"https://github\.com/yogesh-dhande/iki/blob/main/([^\s\"'`#)]+)(?:#([\w-]+))?"
)


def anchors(path: Path) -> set[str]:
    """The places GitHub gives a Markdown file's headings: lower case, with spaces as
    hyphens and other punctuation dropped."""
    text = FENCE.sub("", path.read_text(encoding="utf-8"))
    found = set()
    for heading in re.findall(r"^#{1,6} +(.+?) *#*$", text, re.MULTILINE):
        plain = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", heading).replace("`", "").replace("*", "")
        found.add(re.sub(r"[^\w\- ]", "", plain.strip().lower()).replace(" ", "-"))
    return found


def test_the_app_links_to_docs_that_are_there() -> None:
    listed = subprocess.run(
        [  # noqa: S607 - git from the PATH
            "git",
            "ls-files",
            "--cached",
            "--others",
            "--exclude-standard",
            "server/src",
            "web/app/src",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    kinds = (".py", ".html", ".json", ".ts", ".tsx")
    sources = [ROOT / name for name in listed if name.endswith(kinds)]
    links = {
        (source.relative_to(ROOT).as_posix(), target, anchor)
        for source in sources
        if source.is_file()
        for target, anchor in REPOSITORY_DOC.findall(source.read_text(encoding="utf-8"))
    }
    assert any(target == "docs/guides/record-an-experiment.md" for _, target, _ in links)
    broken = sorted(
        f"{source}: {target}{'#' + anchor if anchor else ''}"
        for source, target, anchor in links
        if not (ROOT / target).is_file() or (anchor and anchor not in anchors(ROOT / target))
    )
    assert broken == []


def test_a_heading_gets_githubs_anchor(tmp_path: Path) -> None:
    page = tmp_path / "guide.md"
    page.write_text("# Set it up\n\n## Choose file scanning for your data\n\n### How `iki` runs\n")
    assert anchors(page) == {"set-it-up", "choose-file-scanning-for-your-data", "how-iki-runs"}
