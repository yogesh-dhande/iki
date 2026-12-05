/**
 * Search everything (ADR 0176): the ⌘K palette's dialog, which every page has. What it
 * shows (search-palette-body.tsx) is loaded when it's first opened, so the app starts
 * without it. Esc closes it, putting focus back where it was.
 */

import { lazy, Suspense, useEffect, useState } from "react";
import { Dialog, Modal, ModalOverlay } from "react-aria-components";

import { isLeaving, staying } from "./page-reads";
import { bindSearchShortcut, SEARCH_EVENT } from "./search";
import { Button, Loading } from "./ui";

type Body = Pick<typeof import("./search-palette-body"), "Palette">;

async function body(): Promise<Body> {
  try {
    return await import("./search-palette-body");
  } catch (error) {
    // A browser cuts off what a document is loading once it starts to leave: loaded again
    // if it stays, rather than reported as an error nobody would see.
    if (isLeaving()) {
      await staying();
      return body();
    }
    // Most likely a release replaced it. Reloading by itself could lose what's being
    // written on the page, so the person chooses when.
    console.warn("Could not load search.", error);
    return { Palette: Unavailable };
  }
}

const Palette = lazy(() => body().then((m) => ({ default: m.Palette })));

function Unavailable() {
  return (
    <div className="alert alert-error" role="alert">
      <p>Search couldn’t load.</p>
      <Button
        onClick={() => {
          window.location.reload();
        }}
      >
        Reload the page
      </Button>
    </div>
  );
}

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
