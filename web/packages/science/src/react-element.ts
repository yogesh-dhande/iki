import { startTransition, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";

/** React owns the light DOM of a complex viewer. Its host owns the element itself. */
export abstract class ReactElement extends HTMLElement {
  private root: Root | null = null;

  connectedCallback() {
    this.root ??= createRoot(this);
    // Often within the commit of its host's own React tree, whose priority a plain render
    // would take: drawn whole before the browser can answer the person who opened it. A
    // transition is drawn in slices, once the host's page is in place.
    startTransition(() => {
      this.invalidate();
    });
  }

  disconnectedCallback() {
    // The host may be committing its own React tree, or moving us within the document.
    queueMicrotask(() => {
      if (this.isConnected) return;
      this.root?.unmount();
      this.root = null;
    });
  }

  protected invalidate() {
    this.root?.render(this.renderView());
  }

  protected abstract renderView(): ReactNode;
}
