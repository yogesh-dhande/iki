// Progressive enhancement for server-rendered pages. Every page works without it.
// Runs under a strict CSP with Trusted Types: no innerHTML, eval or inline handlers.
"use strict";

// Times on these pages are in the viewer's time zone, as in the web app, which sets this
// cookie too (iki_server.web.timezones). Without it, a page shows UTC and says so.
(() => {
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  if (!zone || !/^[A-Za-z0-9_+\-/]+$/.test(zone)) return;
  const secure = window.location.protocol === "https:" ? "; secure" : "";
  document.cookie = `iki_time_zone=${zone}; path=/; max-age=31536000; samesite=lax${secure}`;
})();

document.addEventListener("DOMContentLoaded", () => {
  // Setup links carry their one-time code in the URL fragment, which browsers
  // never send to servers. Move it into the form, drop it from the address bar
  // and history, and continue.
  const tokenForm = document.getElementById("setup-token-form");
  const code = window.location.hash.slice(1);
  if (tokenForm && code) {
    history.replaceState(null, "", window.location.pathname);
    const input = tokenForm.querySelector("input[name=token]");
    if (input && !tokenForm.querySelector(".field-error")) {
      input.value = code;
      tokenForm.requestSubmit();
    }
  }

  // Busy state: disable submit buttons after the first click, so a slow
  // redirect to the identity provider isn't submitted twice.
  // Heard on the document, so a form that arrives later (setUpRefresh) has it too.
  document.addEventListener("submit", (event) => {
    const form = event.target.closest("form[data-busy-form]");
    if (!form || event.defaultPrevented) return;
    if (form.dataset.busy === "true") {
      event.preventDefault();
      return;
    }
    form.dataset.busy = "true";
    const button = event.submitter || form.querySelector("button[type=submit]");
    if (button) {
      button.setAttribute("aria-disabled", "true");
      button.setAttribute("aria-busy", "true");
      if (button.dataset.busyText) button.textContent = button.dataset.busyText;
    }
  });

  // Copy buttons: data-copy names the element whose text is copied.
  for (const button of document.querySelectorAll("button[data-copy]")) {
    button.addEventListener("click", async () => {
      const source = document.getElementById(button.dataset.copy);
      if (!source || !navigator.clipboard) return;
      const label = button.textContent;
      try {
        await navigator.clipboard.writeText(source.textContent.trim());
        button.textContent = "Copied";
      } catch {
        button.textContent = "Copy failed";
      }
      setTimeout(() => {
        button.textContent = label;
      }, 2000);
    });
  }

  // Move focus to an error summary, so keyboard and screen reader users land on it.
  const summary = document.querySelector("[data-focus-on-load]");
  if (summary) {
    summary.setAttribute("tabindex", "-1");
    summary.focus();
  }

  // A form sent to its own page goes to the page's address without its #part. The page that
  // comes back would open at that part, and Chromium and WebKit then take focus away from its
  // error summary, so a refusal after a link to #run-budget or a summary's link to its field
  // wouldn't land on the summary.
  document.addEventListener("submit", (event) => {
    const form = event.target;
    if (!window.location.hash || form.getAttribute("action")) return;
    if (event.submitter?.hasAttribute("formaction")) return;
    form.setAttribute("action", window.location.pathname + window.location.search);
  });

  // The main sidebar, or the admin area's: either is a drawer on a narrow screen.
  const sidebar = document.querySelector("[data-sidebar]");
  if (sidebar) setUpSidebar(sidebar);

  const description = document.querySelector("[data-description]");
  if (description) setUpDescription(description);

  const refreshed = document.querySelector("[data-refresh]");
  if (refreshed) setUpRefresh(refreshed);
});

// --- What's being prepared in the background ---------------------------------------------

// Asks for a part of the page again, at its data-refresh, until it comes back without one:
// what it was waiting for is done. Until then nothing on the page changes. Then its words
// change in their live region, which a screen reader reads once, and what follows them is
// replaced. Focus stays where it is, and so does what's being read below.
function setUpRefresh(region) {
  const words = region.querySelector("[role=status]");
  const trouble = region.querySelector("[data-refresh-trouble]");
  // Two seconds at first, as the app asks after an export, then less often for a long one.
  let wait = 2000;
  const again = () => {
    setTimeout(ask, wait);
    wait = Math.min(wait * 1.25, 15000);
  };
  const ask = () => {
    // The browser parses the answer into a document, without running anything in it.
    const request = new window.XMLHttpRequest();
    request.open("GET", region.dataset.refresh);
    request.responseType = "document";
    request.timeout = 30000;
    request.addEventListener("loadend", () => {
      const next = request.status === 200 && request.response?.querySelector("[data-state]");
      trouble.hidden = Boolean(next);
      if (next && !next.hasAttribute("data-refresh")) finish(next);
      // Signed out, or no longer theirs: asking again won't help, and reloading says why.
      else if (next || request.status === 0 || request.status === 429 || request.status >= 500)
        again();
    });
    request.send();
  };
  const finish = (next) => {
    const above = region.getBoundingClientRect().bottom <= 0;
    const height = document.documentElement.scrollHeight;
    // The browser's own adjustment would be on top of this one, and not every browser has it.
    document.documentElement.style.overflowAnchor = "none";
    const nextWords = next.querySelector("[role=status]");
    const rest = [...next.children].filter((child) => child !== nextWords);
    region.className = next.className;
    region.dataset.state = next.dataset.state;
    delete region.dataset.refresh;
    // The live region itself stays in the page: one put back in it may not be read.
    while (words.nextSibling) words.nextSibling.remove();
    region.append(...rest);
    words.replaceChildren(...nextWords.childNodes);
    if (above) window.scrollBy(0, document.documentElement.scrollHeight - height);
    document.documentElement.style.overflowAnchor = "";
  };
  again();
}

// --- A page's line about itself (ADR 0176), as the web app's PageHeader shows it ---------

// Beside the page's title, in one line. Cut short where it doesn't fit, it has an (i) button
// that opens the whole of it in a toggletip: a dialog under the button, closed by Escape, a
// click elsewhere or moving on from it.
function setUpDescription(description) {
  const line = description.querySelector(".page-description-text");
  const button = description.querySelector(".page-about");
  const popover = description.querySelector(".page-about-popover");
  const dialog = popover?.querySelector("[role=dialog]");
  if (!line || !button || !popover || !dialog) return;
  const show = (open) => {
    popover.hidden = !open;
    button.setAttribute("aria-expanded", String(open));
    if (open) place(popover, button, description);
  };
  const measure = () => {
    const cut = line.scrollWidth > line.clientWidth + 1;
    button.hidden = !cut;
    if (!cut && !popover.hidden) show(false);
  };
  measure();
  new window.ResizeObserver(measure).observe(line);
  button.addEventListener("click", () => {
    const open = popover.hidden;
    show(open);
    if (open) dialog.focus();
  });
  description.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !popover.hidden) {
      event.stopPropagation();
      show(false);
      button.focus();
    }
  });
  description.addEventListener("focusout", (event) => {
    if (!description.contains(event.relatedTarget)) show(false);
  });
  document.addEventListener("click", (event) => {
    if (!description.contains(event.target)) show(false);
  });
  window.addEventListener("resize", () => {
    if (!popover.hidden) place(popover, button, description);
  });
}

// Under its button, starting where the button does, but kept on the screen, 16px clear of
// its edges.
function place(popover, button, within) {
  const gutter = 16;
  const from = within.getBoundingClientRect().left;
  const at = button.getBoundingClientRect().left;
  const width = popover.getBoundingClientRect().width;
  const room = document.documentElement.clientWidth - gutter - width;
  const left = Math.max(gutter, Math.min(at, room));
  popover.style.left = `${left - from}px`;
}

// --- The sidebar (ADR 0176), as the web app's sidebar.tsx works -----------------------

// Below this width the sidebar is a drawer, opened from the menu button (iki.css).
const DRAWER = window.matchMedia("(max-width: 56rem)");
// Whether the Entities section is open, as the reader left it (iki_server.web.navigation).
const ENTITIES_COOKIE = "iki_entities";

function setUpSidebar(sidebar) {
  // The shortcut as this computer's keyboard says it.
  if (/Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent)) {
    for (const kbd of sidebar.querySelectorAll("[data-shortcut]")) kbd.textContent = "⌘K";
  }

  // Search everything: the web app's palette, which this page loads with the button, and
  // which binds ⌘K (Ctrl+K) itself.
  sidebar.querySelector("[data-search]")?.addEventListener("click", () => {
    window.dispatchEvent(new window.CustomEvent("iki:search"));
  });

  const toggle = sidebar.querySelector("[data-entities-toggle]");
  const types = sidebar.querySelector("[data-entity-types]");
  toggle?.addEventListener("click", () => {
    const open = toggle.getAttribute("aria-expanded") !== "true";
    toggle.setAttribute("aria-expanded", String(open));
    types.hidden = !open;
    const secure = window.location.protocol === "https:" ? "; secure" : "";
    document.cookie = `${ENTITIES_COOKIE}=${open ? "open" : "closed"}; path=/; max-age=31536000; samesite=lax${secure}`;
  });
  // The current item in view, where the list scrolls: now, and again once the types are in.
  const nav = sidebar.querySelector(".sidebar-nav");
  if (nav) revealCurrent(nav);
  if (types) showEntityTypes(types).then(() => nav && revealCurrent(nav));

  setUpAccount(sidebar);
  setUpDrawer(sidebar);
}

// The types of entity with records the reader can read, with how many of each (ADR 0176).
// Where counting would be slow, every type is listed without a count; if the counts can't
// be read, All entities alone.
async function showEntityTypes(list) {
  let types;
  let total;
  try {
    const counted = await window.fetch("/api/v1/entities/counts", {
      credentials: "same-origin",
      headers: { Accept: "application/json" },
    });
    if (!counted.ok) return;
    ({ types, total } = await counted.json());
  } catch {
    return;
  }
  const all = list.querySelector("a");
  if (total !== null) all?.append(count(total));
  // Two types of one label are told apart by their plugins, in muted text, as the app's
  // sidebar does.
  const labelled = (t) => t.label.trim().toLowerCase();
  for (const t of types) {
    const link = document.createElement("a");
    link.className = "nav-item";
    link.href = `/entities/types/${encodeURI(t.type)}/`;
    const dot = document.createElement("span");
    dot.className = "type-dot";
    dot.dataset.swatch = String(swatchOf(t.type));
    dot.setAttribute("aria-hidden", "true");
    link.append(dot);
    const label = document.createElement("span");
    label.className = "nav-label";
    label.textContent = t.label;
    if (types.some((other) => other.type !== t.type && labelled(other) === labelled(t))) {
      const plugin = document.createElement("span");
      plugin.className = "type-plugin";
      plugin.textContent = t.type.slice(0, t.type.lastIndexOf("."));
      label.append(" ", plugin);
    }
    link.append(label);
    if (t.count !== null) link.append(count(t.count));
    if (window.location.pathname.startsWith(link.pathname)) {
      all?.removeAttribute("aria-current");
      link.setAttribute("aria-current", "page");
    }
    list.append(link);
  }
}

// Scrolls the sidebar's list so its current item is in view, if it isn't: the list, not the
// page, as the app's sidebar.tsx does.
function revealCurrent(list) {
  const item = list.querySelector('[aria-current="page"]');
  if (!item) return;
  const box = list.getBoundingClientRect();
  const at = item.getBoundingClientRect();
  const room = at.height;
  if (at.top < box.top) list.scrollTop -= box.top - at.top + room;
  else if (at.bottom > box.bottom) list.scrollTop += at.bottom - box.bottom + room;
}

// A type's color, one of the stylesheet's eight swatches from its name, as the app's
// project-color.ts and the server's navigation.swatch_of work it out (FNV-1a).
function swatchOf(name) {
  let hash = 0x811c9dc5;
  for (let i = 0; i < name.length; i += 1) {
    hash ^= name.charCodeAt(i);
    hash = Math.imul(hash, 0x01000193);
  }
  hash ^= hash >>> 16;
  hash = Math.imul(hash, 0x85ebca6b);
  hash ^= hash >>> 13;
  hash = Math.imul(hash, 0xc2b2ae35);
  hash ^= hash >>> 16;
  return ((hash >>> 0) % 8) + 1;
}

// How many: after a space, which a flex row doesn't draw but a screen reader reads.
function count(n) {
  const span = document.createElement("span");
  span.className = "nav-count";
  span.textContent = n.toLocaleString();
  const both = document.createDocumentFragment();
  both.append(" ", span);
  return both;
}

// The account menu: opens over the sidebar, and closes on Escape, a click elsewhere, or
// moving on from it.
function setUpAccount(sidebar) {
  const button = sidebar.querySelector("[data-account-toggle]");
  const menu = sidebar.querySelector("[data-account-menu]");
  if (!button || !menu) return;
  const account = button.parentElement;
  const show = (open) => {
    button.setAttribute("aria-expanded", String(open));
    menu.hidden = !open;
  };
  button.addEventListener("click", () => {
    const open = menu.hidden;
    show(open);
    if (open) menu.querySelector("a, button")?.focus();
  });
  account.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !menu.hidden) {
      event.stopPropagation();
      show(false);
      button.focus();
    }
  });
  account.addEventListener("focusout", (event) => {
    if (!account.contains(event.relatedTarget)) show(false);
  });
  document.addEventListener("click", (event) => {
    if (!account.contains(event.target)) show(false);
  });
}

// On a narrow screen: a drawer over the page, which is out of reach until it closes.
function setUpDrawer(sidebar) {
  const opener = document.querySelector("[data-drawer-open]");
  const backdrop = document.querySelector(".sidebar-backdrop");
  if (!opener) return;
  const outside = () =>
    [...document.body.children].filter(
      (el) => el !== sidebar && el !== backdrop && el.tagName !== "SCRIPT",
    );
  const close = (refocus) => {
    if (sidebar.dataset.open !== "true") return;
    delete sidebar.dataset.open;
    for (const name of ["role", "aria-modal", "aria-label"]) sidebar.removeAttribute(name);
    backdrop.hidden = true;
    opener.setAttribute("aria-expanded", "false");
    for (const el of outside()) el.inert = false;
    if (refocus) opener.focus();
  };
  opener.addEventListener("click", () => {
    sidebar.dataset.open = "true";
    sidebar.setAttribute("role", "dialog");
    sidebar.setAttribute("aria-modal", "true");
    sidebar.setAttribute("aria-label", "Menu");
    backdrop.hidden = false;
    opener.setAttribute("aria-expanded", "true");
    for (const el of outside()) el.inert = true;
    sidebar.querySelector("[data-drawer-close]")?.focus();
  });
  for (const el of document.querySelectorAll("[data-drawer-close]")) {
    el.addEventListener("click", () => close(true));
  }
  sidebar.addEventListener("keydown", (event) => {
    if (event.key === "Escape") close(true);
  });
  DRAWER.addEventListener("change", (event) => {
    if (!event.matches) close(false);
  });
}
