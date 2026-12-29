"""What a person does on the large seed's key pages, measured (ADR 0381): each flow opens
its page and does that page's everyday interactions, in any engine. The checks in
test_browser_performance hold what they measure to the budgets."""

from collections.abc import Callable
from urllib.parse import urlsplit

from browser_performance import Watched
from playwright.sync_api import Frame, Response

#: The tube searched for: one of the archive's 12,000, by its HRID.
TUBE = "TUB-9003001234"
#: How many rows a virtualised grid or a paged list may render, whatever it holds.
GRID_ROWS = 60
PAGE_ROWS = 100

#: The grid has drawn its first records.
GRID_READY = "() => !!document.querySelector('[role=row][aria-rowindex=\"2\"] a.grid-id')"
#: The grid shows what a search for the whole of TUBE found: the address has it, and the
#: rows are its results, not an earlier search's kept until they came (aria-busy). The tube
#: is among an earlier, shorter search's results too.
FOUND = f"""() => new URL(location.href).searchParams.get('q') === '{TUBE}'
  && !!document.querySelector('[role=table]:not([aria-busy])')
  && [...document.querySelectorAll('[role=row] a.grid-id')]
    .some((a) => a.textContent === '{TUBE}')"""
PAST_ROW_250 = """() => [...document.querySelectorAll('[role=row][aria-rowindex]')]
  .some((row) => Number(row.getAttribute('aria-rowindex')) >= 250)"""
HEADING_IS = "(text) => () => document.querySelector('h1')?.textContent.includes(text)"
NOTEBOOK_READY = """() => {
  const blocks = document.querySelectorAll('[role=textbox][aria-label=Text][contenteditable]');
  return blocks.length >= 100 && blocks[blocks.length - 1].textContent.includes('Batch 100:');
}"""
HISTORY_READY = "() => !!document.querySelector('ol.nb-diff > li')"
AUDIT_READY = "() => !!document.querySelector('ol.trail > li')"
PLATE_READY = "() => document.querySelectorAll('table.value-rows tr').length > 384"
PLATE_MAP_READY = """() => {
  const map = [...document.querySelectorAll('*')].find((e) => e.shadowRoot);
  return (map?.shadowRoot.querySelectorAll('[aria-label="Well positions"] td').length ?? 0) >= 384;
}"""
LINES_READY = "() => document.querySelectorAll('table.request-lines tbody tr').length >= 100"
RUNS_READY = "() => document.querySelectorAll('table.list-table tbody tr').length > 0"
SEQUENCE_READY = "() => document.querySelectorAll('.sequence-rows .sequence-row').length > 0"
DIALOG_OPEN = "() => !!document.querySelector('[role=dialog]')"
DIALOG_CLOSED = "() => !document.querySelector('[role=dialog]')"


def heading(text: str) -> str:
    return f"({HEADING_IS})({text!r})"


def records(w: Watched, pages: dict[str, str]) -> None:
    """The archive's records: 33,000 of them, 12,000 tubes. Scroll the grid through its
    first pages, search it by a tube's ID, then open that tube."""
    page = w.page
    w.open("Record list (33,000 records)", pages["records"], GRID_READY)
    page.locator(".data-grid").hover()

    def scroll() -> None:
        # A screenful at a time, as a wheel goes, until its third page of records is drawn.
        for _ in range(60):
            if page.evaluate(PAST_ROW_250):
                return
            page.mouse.wheel(0, 800)
            page.wait_for_timeout(50)
        raise AssertionError("The record list never drew its 250th row.")

    w.act("Scrolling the record list", scroll)
    w.count("Record list rows rendered after scrolling 250 rows", ".data-grid-row", GRID_ROWS)

    search = page.get_by_placeholder("Search by ID or name")
    w.act("Clicking into the record search", search.click)
    w.act("Typing in the record search", lambda: search.press_sequentially(TUBE[:-1], delay=60))
    w.act(
        "Typing in the record search",
        lambda: search.press("4"),
        ready=FOUND,
        loaded="Record search results",
    )
    w.act(
        "Opening a record from the list",
        lambda: page.locator("[role=row] a.grid-id", has_text=TUBE).click(),
        ready=heading("Development retain 01234"),
        loaded="A record opened from the list",
    )
    # Only a viewer tab or a saved view needs this viewer's module.
    assert page.evaluate("customElements.get('iki-sequence-viewer') === undefined")


def first_visit(w: Watched, pages: dict[str, str]) -> None:
    """The archive's record list, opened by someone new to Iki, with nothing cached."""
    w.open(
        "Record list (33,000 records), first visit over a slow link", pages["records"], GRID_READY
    )


def edit_notebook(w: Watched, pages: dict[str, str]) -> None:
    """The archive's long notebook entry: 200 blocks at its 121st revision. Write in one of
    its blocks and wait for the draft to save."""
    page = w.page
    w.open("Long notebook entry (200 blocks)", pages["notebook entry"], NOTEBOOK_READY)
    block = page.get_by_role("textbox", name="Text").nth(49)
    block.scroll_into_view_if_needed()
    # Pressed where it's drawn, as a person does. A locator's click finds the block by its
    # role and name first, inside the page, over all 200 blocks: that work is Playwright's,
    # not the app's, but it runs on the page's slowed main thread, where it would be timed
    # with the click as a task no script of the app's ran in.
    box = block.bounding_box()
    assert box is not None
    w.act(
        "Clicking into a notebook block",
        lambda: page.mouse.click(box["x"] + 20, box["y"] + box["height"] / 2),
    )
    assert block.evaluate("(el) => el === document.activeElement")
    w.act("Pressing End in a notebook block", lambda: page.keyboard.press("End"))
    phrase = "Replicates agreed."
    before = block.text_content() or ""

    def write() -> Response:
        # As a person writes, till the draft it saves as they go is saved.
        with page.expect_response(
            lambda r: urlsplit(r.url).path.endswith("/draft") and r.request.method == "PUT",
            timeout=15_000,
        ) as draft:
            page.keyboard.type(f" {phrase}", delay=60)
        saved = draft.value
        assert saved.ok, saved.status
        return saved

    receipt = w.act("Typing in a notebook block", write).json()
    assert receipt["block_count"] == 200
    assert receipt["changes"] == []
    assert "body" not in receipt
    after = block.text_content() or ""
    assert len(after) >= len(before) + len(phrase), (before, after)
    assert phrase in after.replace("\N{NO-BREAK SPACE}", " "), after


def notebook(w: Watched, pages: dict[str, str]) -> None:
    """Write in the long entry, then switch to its History and Audit trail tabs."""
    edit_notebook(w, pages)
    page = w.page
    w.act(
        "Switching to a record's History tab",
        lambda: page.get_by_role("link", name="History", exact=True).click(),
        ready=HISTORY_READY,
        loaded="History tab of a record with 121 revisions",
    )
    w.act(
        "Switching to a record's Audit trail tab",
        lambda: page.get_by_role("link", name="Audit trail").first.click(),
        ready=AUDIT_READY,
        loaded="Audit trail tab of a record with 121 revisions",
    )
    w.count("Audit trail entries rendered", "ol.trail > li", PAGE_ROWS)


def history(w: Watched, pages: dict[str, str]) -> None:
    """The long entry's history and audit trail, each opened as a page of its own."""
    w.open("Record history (121 revisions)", pages["record history"], HISTORY_READY)
    w.open("Audit trail (121 revisions)", pages["audit trail"], AUDIT_READY)


def plate(w: Watched, pages: dict[str, str]) -> None:
    """A 384-well plate with every well assigned: its values, then its plate map."""
    page = w.page
    w.open("384-well plate", pages["plate"], PLATE_READY)

    def map_frame() -> Frame:
        page.locator("iframe").first.wait_for()
        frame = page.locator("iframe").first.element_handle().content_frame()
        assert frame is not None
        return frame

    w.act(
        "Switching to a plate's Plate map tab",
        lambda: page.get_by_role("link", name="Plate map").click(),
        ready=PLATE_MAP_READY,
        frame=map_frame,
        loaded="Plate map tab of a 384-well plate",
    )


def request_lines(w: Watched, pages: dict[str, str]) -> None:
    """A request that sent 1,000 samples in ten boxes: check five of its sample rows, as a
    core does to mark them received."""
    page = w.page
    w.open("Request with 1,000 sample lines", pages["request lines"], LINES_READY)
    w.count("Request sample lines rendered", "table.request-lines tbody tr", PAGE_ROWS)
    boxes = page.locator("table.request-lines input[type=checkbox]")
    for index in (0, 1, 2, 10, 50):
        box = boxes.nth(index)
        box.scroll_into_view_if_needed()
        w.act("Checking a sample row", box.check)
    for index in (0, 1, 2, 10, 50):
        w.act("Unchecking a sample row", boxes.nth(index).uncheck)


def runs(w: Watched, pages: dict[str, str]) -> None:
    """The archive's 12,000 runs: the list, then its next page."""
    page = w.page
    w.open("Run list (12,000 runs)", pages["runs"], RUNS_READY)
    rows = page.locator("table.list-table tbody tr")
    shown = rows.count()
    w.act(
        "Showing older runs",
        lambda: page.get_by_role("button", name="Show older").click(),
        ready=f"() => document.querySelectorAll('table.list-table tbody tr').length > {shown}",
        loaded="Older runs",
    )
    w.count("Run list rows rendered after one more page", "table.list-table tbody tr", PAGE_ROWS)


def plasmid(w: Watched, pages: dict[str, str]) -> None:
    """pLenti6-V5-Puro, 8,835 bp with 27 features: its plasmid record, then its sequence's
    record and Sequence tab, and the dialogs there."""
    page = w.page
    w.open("Plasmid record", pages["plasmid"], "() => !!document.querySelector('h1')")
    w.open("DNA sequence record (8,835 bp)", pages["sequence"], heading("pLenti6-V5-Puro"))
    w.act(
        "Switching to a plasmid's Sequence tab",
        lambda: page.get_by_role("link", name="Sequence", exact=True).click(),
        ready=SEQUENCE_READY,
        loaded="Sequence viewer of an 8,835 bp plasmid",
    )
    w.count("Sequence viewer rows rendered", ".sequence-rows .sequence-row", GRID_ROWS)
    dialogs(w)


def dialogs(w: Watched) -> None:
    """On the record that's open, the search dialog, opened and closed from the keyboard,
    and the record's menu."""
    page = w.page
    w.act(
        "Opening the search dialog",
        lambda: page.keyboard.press("Control+k"),
        ready=DIALOG_OPEN,
        loaded="Search dialog",
    )
    w.act("Closing the search dialog", lambda: page.keyboard.press("Escape"), ready=DIALOG_CLOSED)
    more = page.get_by_role("button", name="More actions for")
    w.act(
        "Opening a record's menu",
        more.click,
        ready="() => !!document.querySelector('[role=menu]')",
    )
    w.act(
        "Closing a record's menu",
        lambda: page.keyboard.press("Escape"),
        ready="() => !document.querySelector('[role=menu]')",
    )


FLOWS: dict[str, Callable[[Watched, dict[str, str]], None]] = {
    "records": records,
    "notebook": notebook,
    "history": history,
    "plate": plate,
    "runs": runs,
    "plasmid": plasmid,
    "request lines": request_lines,
}
