/**
 * Search everything (ADR 0176): the ⌘K palette's dialog, which every page has. What it
 * shows (search-palette-body.tsx) is loaded when it's first opened, or before then once the
 * page is idle, so the app starts without it: ⌘K opens it at once all the same. Esc closes
 * it, putting focus back where it was.
 */

import { lazy, Suspense, useEffect, useState } from "react";
import { Dialog, Modal, ModalOverlay } from "react-aria-components";

import { bindSearchShortcut, SEARCH_EVENT } from "./search";
import { Loading } from "./ui";

const body = () => import("./search-palette-body");
const Palette = lazy(() => body().then((m) => ({ default: m.Palette })));

/** Loads what the palette shows once the page has nothing else to do (Safari has no
 * idle callback: a moment after the page is drawn, there). */
function whenIdle(load: () => void): () => void {
  const idle = (window as Partial<Pick<Window, "requestIdleCallback">>).requestIdleCallback;
  if (idle) {
    const handle = idle.call(window, load, { timeout: 5000 });
    return () => {
      window.cancelIdleCallback(handle);
    };
  }
  const timer = window.setTimeout(load, 2000);
  return () => {
    window.clearTimeout(timer);
  };
}

export function SearchPalette({ navigate }: { navigate: (href: string) => void }) {
  const [open, setOpen] = useState(false);
  useEffect(() => {
    bindSearchShortcut();
    const show = () => {
      setOpen(true);
    };
    window.addEventListener(SEARCH_EVENT, show);
    const cancel = whenIdle(() => void body());
    return () => {
      window.removeEventListener(SEARCH_EVENT, show);
      cancel();
    };
  }, []);
  return (
    <ModalOverlay
      className="dialog-overlay palette-overlay"
      isOpen={open}
      onOpenChange={setOpen}
      isDismissable
    >
      <Modal className="palette-modal">
        <Dialog className="palette-dialog" aria-label="Search everything">
          <Suspense fallback={<Loading label="Opening search…" />}>
            <Palette
              onOpen={(href) => {
                setOpen(false);
                navigate(href);
              }}
              onClose={() => {
                setOpen(false);
              }}
            />
          </Suspense>
        </Dialog>
      </Modal>
    </ModalOverlay>
  );
}
