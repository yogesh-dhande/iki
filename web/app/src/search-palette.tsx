/**
 * Search everything (ADR 0176): the ⌘K palette's dialog, which every page has. What it
 * shows (search-palette-body.tsx) is loaded when it's first opened, so the app starts
 * without it. Esc closes it, putting focus back where it was.
 */

import { Suspense, useEffect, useState } from "react";
import { Dialog, Modal, ModalOverlay } from "react-aria-components";

import { lazyPart } from "./lazy-part";
import { bindSearchShortcut, SEARCH_EVENT } from "./search";
import { Loading } from "./ui";

const Palette = lazyPart(
  () => import("./search-palette-body").then((m) => m.Palette),
  "Search couldn’t load.",
);

export function SearchPalette({ navigate }: { navigate: (href: string) => void }) {
  const [open, setOpen] = useState(false);
  useEffect(() => {
    bindSearchShortcut();
    const show = () => {
      setOpen(true);
    };
    window.addEventListener(SEARCH_EVENT, show);
    return () => {
      window.removeEventListener(SEARCH_EVENT, show);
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
