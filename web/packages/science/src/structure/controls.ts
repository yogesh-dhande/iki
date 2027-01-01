/**
 * The structure viewer's own controls, above Mol*'s: buttons that rotate, pan and zoom the
 * camera by a step and reset it, and "Go to residue", which selects a residue by its chain
 * and number, centres the camera on it and says what is within 5 Å of it. Each works by
 * tap, click or keyboard, so a view is reached without dragging or a pointer, and what the
 * viewer shows of a residue can be read as text as well as seen.
 */

import type { CameraStep } from "./camera.js";

export interface ChainChoice {
  /** What the control sends back for it. */
  value: string;
  /** What the person sees. */
  label: string;
}

export interface ControlActions {
  step: (step: CameraStep) => void;
  reset: () => void;
  chains: ChainChoice[];
  /** Goes to the residue typed in `chain`, and returns what the viewer says of it. */
  go: (chain: string, residue: string) => { said: string; found: boolean };
}

const GROUPS: { label: string; steps: [CameraStep, string, string][] }[] = [
  {
    label: "Rotate",
    steps: [
      ["rotate-left", "Rotate left", "←"],
      ["rotate-right", "Rotate right", "→"],
      ["rotate-up", "Rotate up", "↑"],
      ["rotate-down", "Rotate down", "↓"],
    ],
  },
  {
    label: "Pan",
    steps: [
      ["pan-left", "Pan left", "←"],
      ["pan-right", "Pan right", "→"],
      ["pan-up", "Pan up", "↑"],
      ["pan-down", "Pan down", "↓"],
    ],
  },
  {
    label: "Zoom",
    steps: [
      ["zoom-in", "Zoom in", "+"],
      ["zoom-out", "Zoom out", "−"],
    ],
  },
];

let made = 0;

function element<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  props: Partial<HTMLElementTagNameMap[K]> = {},
  ...children: (Node | string)[]
): HTMLElementTagNameMap[K] {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
}

/** The controls, with the status line that says where "Go to residue" went, and the id of
 * the text that says which keys the focused 3D view takes. */
export function makeControls(actions: ControlActions): { view: HTMLElement; hint: string } {
  const id = `iki-structure-${String(++made)}`;
  const bar = element("div", { className: "iki-controls" });
  for (const group of GROUPS) {
    const label = element(
      "span",
      { id: `${id}-${group.label}`, className: "iki-group-label" },
      group.label,
    );
    const buttons = group.steps.map(([step, name, glyph]) => {
      const button = element("button", { type: "button", title: name });
      button.setAttribute("aria-label", name);
      button.append(element("span", {}, glyph));
      button.firstElementChild?.setAttribute("aria-hidden", "true");
      button.addEventListener("click", () => {
        actions.step(step);
      });
      return button;
    });
    const box = element("div", { className: "iki-group" }, label, ...buttons);
    box.setAttribute("role", "group");
    box.setAttribute("aria-labelledby", label.id);
    bar.append(box);
  }
  const reset = element("button", { type: "button" }, "Reset view");
  reset.addEventListener("click", actions.reset);
  bar.append(reset);

  const status = element("p", { id: `${id}-at`, className: "iki-at" });
  status.setAttribute("role", "status");
  if (actions.chains.length) {
    const chain = element(
      "select",
      { id: `${id}-chain`, name: "chain" },
      ...actions.chains.map((c) => element("option", { value: c.value }, c.label)),
    );
    const residue = element("input", {
      id: `${id}-residue`,
      name: "residue",
      type: "text",
      autocomplete: "off",
      spellcheck: false,
      size: 6,
    });
    residue.setAttribute("aria-describedby", status.id);
    const go = element("button", { type: "button" }, "Go to residue");
    // Not a form: Iki's frame is sandboxed without forms, so a form would never submit.
    const goTo = () => {
      const { said, found } = actions.go(chain.value, residue.value);
      if (found) residue.removeAttribute("aria-invalid");
      else residue.setAttribute("aria-invalid", "true");
      status.textContent = said;
    };
    go.addEventListener("click", goTo);
    residue.addEventListener("keydown", (event) => {
      if (event.key !== "Enter") return;
      event.preventDefault();
      goTo();
    });
    const box = element(
      "div",
      { className: "iki-go" },
      element("label", { htmlFor: chain.id }, "Chain"),
      chain,
      element("label", { htmlFor: residue.id }, "Residue"),
      residue,
      go,
    );
    box.setAttribute("role", "group");
    box.setAttribute("aria-label", "Go to residue");
    bar.append(box);
  }
  const hint = element(
    "p",
    { id: `${id}-keys`, className: "iki-hidden" },
    "The arrow keys rotate the structure, Shift with an arrow key pans it, and plus and minus zoom in and out.",
  );
  return { view: element("div", { className: "iki-view" }, bar, status, hint), hint: hint.id };
}

/** The controls' styles, in the colours of Mol*'s theme, light or dark. */
export function controlsStyle(dark: boolean): string {
  const c = dark
    ? { fg: "#ccd4e0", bg: "#111318", control: "#0c0d11", border: "#6b7591", focus: "#5cc8be" }
    : { fg: "#332b1f", bg: "#eeece7", control: "#f3f2ee", border: "#8d8471", focus: "#0b6e5f" };
  return `
.iki-view { position: relative; z-index: 1; color: ${c.fg}; background: ${c.bg}; font: 13px/1.4 system-ui, sans-serif;
  border-bottom: 1px solid ${c.border}; }
.iki-controls { display: flex; flex-wrap: wrap; align-items: center; gap: 0.375rem 1rem;
  padding: 0.375rem 0.5rem 0; }
.iki-group, .iki-go { display: flex; flex-wrap: wrap; align-items: center; gap: 0.25rem; }
.iki-group-label { margin-right: 0.125rem; }
.iki-go label { margin-left: 0.25rem; }
.iki-view button, .iki-view select, .iki-view input { min-width: 28px; min-height: 28px;
  box-sizing: border-box; padding: 0 0.5rem; font: inherit; color: inherit;
  background: ${c.control}; border: 1px solid ${c.border}; border-radius: 4px; }
.iki-view button { cursor: pointer; }
.iki-view input { width: 5rem; }
.iki-view [aria-invalid="true"] { border-color: currentColor; border-width: 2px; }
.iki-at { min-height: 1.4em; margin: 0; padding: 0.25rem 0.5rem 0.375rem; }
.iki-hidden { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%);
  white-space: nowrap; }
@layer iki-focus {
  /* One visible focus ring for every control in the viewer, Mol*'s included. Mol*'s own
     styles remove outlines with !important; a layer's !important comes first. */
  .iki-view :focus-visible, .msp-plugin :focus-visible {
    outline: 2px solid ${c.focus} !important; outline-offset: -2px !important; }
  .msp-plugin .msp-viewport:focus-visible { outline: none !important; }
  .msp-plugin .msp-viewport:focus-visible::after { content: ""; position: absolute; inset: 0;
    z-index: 1; border: 3px solid ${c.focus}; pointer-events: none; }
}
/* Mol*'s secondary labels, as dark as its text needs on its light panels. */
.msp-plugin .msp-25-lower-contrast-text { color: ${dark ? "#7d91b0" : "#735f44"}; }
`;
}
