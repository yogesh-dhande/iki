# ruff: noqa: F811 - test_browser's fixtures are imported by name.
"""Firefox's font diagnostics with a real renderer and a controlled navigation."""

from collections.abc import Iterator
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest
from playwright.sync_api import Browser, Route
from test_browser import (  # noqa: F401 - the disposable browser fixtures
    FAILED_REQUESTS,
    PAGE_ERRORS,
    WATCH_CSP,
    assert_clean,
    browser,
    playwright,
    watch,
)

from iki_server.web import frontend

pytestmark = pytest.mark.browser


@pytest.fixture
def font_site(tmp_path: Path) -> Iterator[str]:
    handler = partial(SimpleHTTPRequestHandler, directory=str(tmp_path))
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()


@pytest.mark.parametrize("browser", ["firefox"], indirect=True)
@pytest.mark.parametrize("status", [200, 404], ids=["recovered", "missing"])
def test_a_firefox_font_abort_needs_a_successful_font_load(
    browser: Browser, status: int, tmp_path: Path, font_site: str
) -> None:
    local_font = tmp_path / "inter.woff2"
    font_url = f"{font_site}/{local_font.name}"
    local_font.write_bytes(
        (
            Path(frontend.__file__).parent / "static/iki/fonts/inter-latin-wght-normal.woff2"
        ).read_bytes()
    )
    document = """<!doctype html><html lang="en"><head><title>Font test</title>
      <link rel="icon" href="data:,">
      <style>
        @font-face { font-family: "Inter Variable"; src: url("/inter.woff2"); }
        body { font-family: "Inter Variable", sans-serif; }
      </style></head><body><main><h1>Font test</h1></main></body></html>"""
    (tmp_path / "source.html").write_text(document)
    (tmp_path / "destination.html").write_text(document)
    abort = (
        '[JavaScript Error: "downloadable font: download failed (font-family: "Inter Variable" '
        "style:normal weight:100..900 width:100 src index:0): "
        f'status=2152398850 source: {font_url}"]'
    )
    context = browser.new_context(base_url=font_site)
    try:
        context.add_init_script(WATCH_CSP)
        page = watch(context.new_page())

        def navigate(route: Route) -> None:
            # Replay Firefox's console event during navigation, after the source's
            # font request finished. There is no corresponding requestfailed event.
            page.evaluate("message => console.error(message)", abort)
            route.continue_()

        page.route("**/destination.html", navigate)
        with page.expect_request_finished(lambda request: request.url == font_url):
            page.goto("/source.html")
        if status == 404:
            local_font.unlink()
        page.goto("/destination.html")
        page.evaluate("async () => { await document.fonts.ready; }")
        if status == 200:
            assert FAILED_REQUESTS[page] == []
            assert_clean(page)
        else:
            with pytest.raises(AssertionError, match="downloadable font: download failed"):
                assert_clean(page)
            assert abort in PAGE_ERRORS[page]
            assert f"GET {font_url}: 404" in FAILED_REQUESTS[page]
    finally:
        context.close()
