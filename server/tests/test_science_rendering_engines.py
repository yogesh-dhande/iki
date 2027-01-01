# ruff: noqa: F811 - pytest injects these fixtures by name.
"""Standalone molecular viewers use their own engine and release their old scene on replacement."""

from typing import Literal

import pytest
from playwright.sync_api import Browser, expect
from test_browser import AXE, RUN_AXE, WCAG_22_AA, browser, playwright  # noqa: F401
from test_web_package_stories import gallery_url  # noqa: F401

pytestmark = pytest.mark.built_web_app


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_molecular_drawing_updates(
    browser: Browser, gallery_url: str, theme: Literal["light", "dark"]
) -> None:
    context = browser.new_context(viewport={"width": 390, "height": 844}, color_scheme=theme)
    try:
        page = context.new_page()
        urls: list[str] = []
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("request", lambda req: urls.append(req.url))
        page.on("response", lambda res: errors.append(res.url) if res.status >= 400 else None)
        page.goto(f"{gallery_url}/science/stories/chemical-depiction.html")
        image = page.get_by_role("img", name="The structure of aspirin:", exact=False)
        expect(image).to_be_visible(timeout=60_000)
        page.evaluate("""() => document.addEventListener('depiction-error', e => {
            window.depictionError = e.detail;
        }, {once: true})""")
        page.add_script_tag(path=AXE)
        assert page.evaluate(RUN_AXE, WCAG_22_AA) == []
        page.get_by_label("SMILES").fill("C1CC")
        expect(page.get_by_role("alert")).to_contain_text("RDKit can't read its SMILES")
        assert "RDKit can't read its SMILES" in page.evaluate("window.depictionError")
        page.get_by_label("SMILES").fill("O")
        expect(page.get_by_role("img")).to_have_accessible_name("The structure of compound: O")
        assert not errors, errors
        assert all(url.startswith((f"{gallery_url}/", f"blob:{gallery_url}/")) for url in urls), (
            urls
        )
        assert all("structure-viewer" not in url and not url.endswith(".wasm") for url in urls)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    finally:
        context.close()


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_molstar_scene_and_replacement(
    browser: Browser, gallery_url: str, theme: Literal["light", "dark"]
) -> None:
    context = browser.new_context(viewport={"width": 390, "height": 844}, color_scheme=theme)
    try:
        page = context.new_page()
        urls: list[str] = []
        errors: list[str] = []
        page.on("request", lambda req: urls.append(req.url))
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("response", lambda res: errors.append(res.url) if res.status >= 400 else None)
        page.goto(f"{gallery_url}/science/stories/structure-viewer.html")
        viewer = page.locator("iki-structure-viewer")
        page.wait_for_function(
            """() => {
            const viewer = document.querySelector('iki-structure-viewer');
            return viewer.getState?.() ||
                viewer.shadowRoot?.textContent.includes('WebGL is unavailable');
        }""",
            timeout=70_000,
        )
        page.add_script_tag(path=AXE)
        assert page.evaluate(RUN_AXE, WCAG_22_AA) == []
        if viewer.get_by_text("WebGL is unavailable", exact=False).is_visible():
            assert browser.browser_type.name == "firefox"
        else:
            assert viewer.evaluate("e => e.getState().camera.position.length") == 3
            assert viewer.evaluate("""async e => {
                await e.setColour(0, '#bb4422');
                e.setHidden(0, true);
                return e.getState().structures[0].hidden;
            }""")
            assert (
                viewer.evaluate("""async e => {
                const ready = new Promise(done =>
                    e.addEventListener('structure-ready', done, {once: true}));
                e.data = {...e.data};
                await ready;
                return e.getState().structures[0];
            }""")
                == {}
            )
            # An empty Mol* viewport puts the project logo back in the tab order.
            viewer.get_by_role("button", name="State Tree").click()
            viewer.get_by_role("button", name="Remove All").click()
            viewer.get_by_role("button", name="State Tree").click()
            logo = viewer.get_by_role("link", name="Mol* project website", exact=True)
            expect(logo).to_be_visible()
            expect(logo).to_have_attribute("href", "https://molstar.org")
            assert logo.evaluate("link => link.tabIndex") == 0
            logo.focus()
            expect(logo).to_be_focused()
            assert page.evaluate(RUN_AXE, WCAG_22_AA) == []
            viewer.evaluate("e => { e.data = null; }")
            expect(viewer.locator("canvas")).to_have_count(0)
        assert not errors, errors
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert all(url.startswith(f"{gallery_url}/") for url in urls), urls
        assert all("chemical-depiction" not in url and not url.endswith(".wasm") for url in urls)
    finally:
        context.close()


#: Whether the story's structure viewer has drawn its scene, or said it can't.
MOL_STAR_READY = """() => {
  const viewer = document.querySelector('iki-structure-viewer');
  return viewer.getState?.() || viewer.shadowRoot?.textContent.includes('WebGL is unavailable');
}"""

#: What has focus, through shadow roots: its name, and how its focus shows.
FOCUSED = """() => {
  let a = document.activeElement;
  while (a?.shadowRoot?.activeElement) a = a.shadowRoot.activeElement;
  if (!a || a === document.body) return null;
  const style = getComputedStyle(a);
  const after = getComputedStyle(a, "::after");
  const box = a.getBoundingClientRect();
  return {
    name: a.getAttribute("aria-label") ?? a.labels?.[0]?.textContent
      ?? (a.title || a.textContent.trim()),
    inViewer: a.getRootNode() !== document,
    size: [box.width, box.height],
    ring: style.outlineStyle !== "none" ? parseFloat(style.outlineWidth)
      : after.content !== "none" ? parseFloat(after.borderTopWidth) : 0,
  };
}"""

CAMERA = "e => JSON.stringify(e.getState().camera)"

#: Whether the story's camera has left where it was (the argument).
CAMERA_MOVED = """(before) => JSON.stringify(
  document.querySelector('iki-structure-viewer').getState().camera) !== before"""

#: Whether the story's camera is back within 0.01 Å of where it was (the argument).
CAMERA_BACK = """(before) => {
  const now = document.querySelector('iki-structure-viewer').getState().camera;
  const was = JSON.parse(before);
  return ["position", "target", "up"].every((k) =>
    now[k].every((v, i) => Math.abs(v - was[k][i]) < 0.01));
}"""

#: The contrast of an element's text with the first opaque background behind it.
CONTRAST = """(e) => {
  const rgb = (c) => c.match(/[\\d.]+/g).map(Number);
  const lum = ([r, g, b]) => [r, g, b].map((v) => {
    v /= 255;
    return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4;
  }).reduce((sum, v, i) => sum + v * [0.2126, 0.7152, 0.0722][i], 0);
  let back = e;
  while (back && rgb(getComputedStyle(back).backgroundColor)[3] === 0) {
    back = back.parentElement;
  }
  const a = lum(rgb(getComputedStyle(e).color));
  const b = lum(rgb(getComputedStyle(back).backgroundColor));
  return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
}"""


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_molstar_camera_and_residues_without_a_pointer(
    browser: Browser, gallery_url: str, theme: Literal["light", "dark"]
) -> None:
    """The viewer's own controls turn, pan and zoom the camera by a step, and go to a
    residue by its chain and number, by keyboard, click or tap; every control in the
    viewer, Mol*'s included, shows its focus; Mol*'s letter keys don't act under a parked
    pointer; and a menu opened from the keyboard takes focus with it."""
    context = browser.new_context(
        viewport={"width": 1280, "height": 900}, color_scheme=theme, has_touch=True
    )
    try:
        page = context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(f"{gallery_url}/science/stories/structure-viewer.html")
        viewer = page.locator("iki-structure-viewer")
        page.wait_for_function(MOL_STAR_READY, timeout=70_000)
        if viewer.get_by_text("WebGL is unavailable", exact=False).is_visible():
            assert browser.browser_type.name == "firefox"
            return

        def camera() -> str:
            return str(viewer.evaluate(CAMERA))

        start = camera()

        # Every control by keyboard, in order, ahead of Mol*'s own, each with a visible ring.
        page.get_by_label("Structure file").focus()
        names = [
            *("Rotate left", "Rotate right", "Rotate up", "Rotate down"),
            *("Pan left", "Pan right", "Pan up", "Pan down"),
            *("Zoom in", "Zoom out", "Reset view", "Chain", "Residue", "Go to residue"),
            *("Crambin", "Select Animation", "Reset Zoom"),
        ]
        for name in names:
            page.keyboard.press("Tab")
            focused = page.evaluate(FOCUSED)
            assert focused["name"] == name and focused["ring"] >= 2, focused

        # Each step changes the camera: by keyboard, by click, and by tap.
        for name in ["Rotate left", "Rotate up", "Pan left", "Pan up", "Zoom in"]:
            before = camera()
            viewer.get_by_role("button", name=name, exact=True).press("Enter")
            page.wait_for_function(CAMERA_MOVED, arg=before)
        for name in ["Rotate right", "Rotate down", "Pan right"]:
            before = camera()
            viewer.get_by_role("button", name=name, exact=True).click()
            page.wait_for_function(CAMERA_MOVED, arg=before)
        for name in ["Pan down", "Zoom out"]:
            before = camera()
            viewer.get_by_role("button", name=name, exact=True).tap()
            page.wait_for_function(CAMERA_MOVED, arg=before)
        viewer.get_by_role("button", name="Reset view").press("Enter")
        page.wait_for_function(CAMERA_BACK, arg=start)

        # The focused 3D view takes the arrow keys, Shift and the arrow keys, and plus.
        view = viewer.get_by_role("application", name="Crambin")
        expect(view).to_have_attribute("aria-roledescription", "3D view")
        view.focus()
        for key in ["ArrowLeft", "Shift+ArrowUp", "+"]:
            before = camera()
            page.keyboard.press(key)
            page.wait_for_function(CAMERA_MOVED, arg=before)

        # Go to residue selects it as Mol*'s own residue list does, and says what's near it.
        residue = viewer.get_by_role("textbox", name="Residue")
        residue.fill("3")
        residue.press("Enter")
        status = viewer.get_by_role("status")
        expect(status).to_have_text(
            "CYS 3, chain A; within 5 Å: THR 1, THR 2, CYS 4, PRO 5, ARG 10."
        )
        expect(residue).to_be_focused()
        viewer.get_by_text("1 Residue Selected").wait_for()
        assert viewer.evaluate("e => e.getState().structures[0].selection") == [
            {"chain": "A", "start": 3, "end": 3}
        ]
        residue.fill("300")
        residue.press("Enter")
        expect(status).to_have_text("Chain A has no residue 300.")
        expect(residue).to_have_attribute("aria-invalid", "true")

        # Mol*'s letter keys do nothing with the pointer over the model and focus elsewhere.
        box = viewer.locator("canvas").bounding_box()
        assert box is not None
        page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        page.evaluate("() => document.activeElement.blur()")
        before = camera()
        for key in "itwase":
            page.keyboard.press(key)
        page.wait_for_timeout(1000)
        assert camera() == before

        # A menu opened from the keyboard takes focus to its first item.
        viewer.get_by_role("button", name="Toggle Selection Mode").press("Enter")
        viewer.get_by_role("button", name="Set Selection", exact=False).first.press("Enter")
        page.wait_for_function(
            """() => {
            let a = document.activeElement;
            while (a?.shadowRoot?.activeElement) a = a.shadowRoot.activeElement;
            return a?.closest?.('.msp-selection-viewport-controls-actions') != null;
        }"""
        )
        viewer.get_by_role("button", name="Turn selection mode off").click()

        # Through the whole viewer, every stop shows where focus is, and none is hidden.
        page.get_by_label("Structure file").focus()
        for _ in range(80):
            page.keyboard.press("Tab")
            focused = page.evaluate(FOCUSED)
            if not focused or not focused["inViewer"]:
                break
            assert min(focused["size"]) > 0 and focused["ring"] >= 2, focused
        else:
            pytest.fail("focus never left the viewer")
        collapsed = viewer.locator("[aria-label='Scene navigation']")
        expect(collapsed).to_be_hidden()
        assert collapsed.get_attribute("tabindex") == "-1"

        # Mol*'s secondary labels read against its panels.
        labels = [x for x in viewer.locator(".msp-25-lower-contrast-text").all() if x.is_visible()]
        assert labels
        for label in labels:
            assert label.evaluate(CONTRAST) >= 4.5, label.inner_text()

        page.add_script_tag(path=AXE)
        violations = page.evaluate(RUN_AXE, WCAG_22_AA)
        assert violations == [], violations
        assert not errors, errors
    finally:
        context.close()
