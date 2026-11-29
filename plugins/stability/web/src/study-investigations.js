import * as iki from "@ikisci/component";

const STYLE = `
  :host {
    display: block; min-width: 0; padding: .75rem; overflow-wrap: anywhere;
    color-scheme: light dark;
    --text: light-dark(#1d1f21, #e8e9eb); --surface: light-dark(#fff, #1a1b1e);
    --muted: light-dark(#5d6064, #a3a6ab); --border: light-dark(#e4e4df, #2d2f33);
    --accent: light-dark(#0b6e5f, #5cc8be); --oos: light-dark(#b42318, #ff8a80);
    color: var(--text); background: var(--surface);
    font: .875rem/1.45 "Inter Variable", system-ui, sans-serif;
  }
  h2, ul, p { margin: 0; }
  h2 { font-size: 1rem; margin-bottom: .35rem; }
  ul { padding: 0; list-style: none; }
  li { display: flex; align-items: center; gap: .65rem; flex-wrap: wrap;
    padding: .55rem 0; border-bottom: 1px solid var(--border); }
  li p { flex: 1 1 14rem; }
  small { display: block; color: var(--muted); font-size: .85rem; }
  .open { color: var(--oos); font-weight: 600; }
  .actions { margin-top: .65rem; }
  button { font: inherit; background: var(--surface); color: var(--accent);
    padding: .3rem .65rem; border: 1px solid var(--muted); border-radius: 6px; cursor: pointer; }
  button:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
`;
// A signed conclusion, in core's result review: Research's sign-off or QA's release.
const FINAL = new Set(["signed_off", "released"]);
// An invalidated result stays, marked as invalidated; a confirmed or inconclusive one
// stands (FDA OOS guidance §V).
const CONCLUSIONS = {
  confirmed: "Confirmed, the result stands",
  invalidated: "Invalidated by an assignable cause",
  inconclusive: "Inconclusive, the result stands",
};
const STATES = {
  recorded: "Being investigated",
  submitted: "Submitted for review",
  reviewed: "Reviewed, awaiting QA release",
  signed_off: "Signed off",
  released: "Released by QA",
};

function node(tag, ...children) {
  const element = document.createElement(tag);
  element.append(...children);
  return element;
}

function button(label, onClick) {
  const element = node("button", label);
  element.type = "button";
  element.addEventListener("click", onClick);
  return element;
}

class StudyInvestigations extends HTMLElement {
  #data = { items: [], loading: true };

  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this.#draw();
  }

  set entities(data) {
    this.#data = data;
    this.#draw();
  }

  #row(item) {
    const { values, refs = {}, people = {} } = item;
    const signed = FINAL.has(values.review);
    // The result it investigates, as the study's trend shows it.
    const original = refs[values.original]?.title ?? "Its original result";
    const named = CONCLUSIONS[values.resolution] ?? values.resolution;
    const conclusion = signed
      ? (named ?? "Signed")
      : named
        ? `Proposed: ${named.toLowerCase()}`
        : "No conclusion yet";
    const status = node("span", signed ? conclusion : "Open");
    if (!signed) status.className = "open";
    const who = [
      values.observed_by && people[values.observed_by]
        ? `Observed by ${people[values.observed_by].name}`
        : null,
      values.investigator && people[values.investigator]
        ? `investigated by ${people[values.investigator].name}`
        : null,
    ]
      .filter(Boolean)
      .join(", ");
    const details = [
      signed ? STATES[values.review] : `${STATES[values.review] ?? values.review} · ${conclusion}`,
      ...(who ? [who] : []),
    ].join(" · ");
    const open = button(`Open ${item.hrid}`, () => iki.open(this, item.hrid));
    return node(
      "li",
      node("p", `${original} · `, status, node("small", `${item.hrid} · ${details}`)),
      open,
    );
  }

  #draw() {
    const { items, loading, error, limited, more } = this.#data;
    // Open investigations first, each group as the study recorded them.
    const ordered = [
      ...items.filter(({ values }) => !FINAL.has(values.review)),
      ...items.filter(({ values }) => FINAL.has(values.review)),
    ];
    const body = [node("style", STYLE), node("h2", "Out-of-specification investigations")];
    if (ordered.length) {
      const list = node("ul", ...ordered.map((item) => this.#row(item)));
      list.setAttribute("role", "list");
      body.push(list);
    }
    if (loading || error || !ordered.length || limited) {
      const message =
        error ||
        (loading
          ? "Loading investigations…"
          : limited
            ? "Showing the first investigations. Open the study's records to see the rest."
            : "No result of this study has been out of specification.");
      const status = node("p", message);
      status.setAttribute("role", "status");
      body.push(status);
    }
    if (more && !loading && !limited && !error) {
      const controls = node(
        "div",
        button("Show more investigations", () => iki.more(this)),
      );
      controls.className = "actions";
      body.push(controls);
    }
    this.shadowRoot.replaceChildren(...body);
  }
}

customElements.define("stability-study-investigations", StudyInvestigations);
