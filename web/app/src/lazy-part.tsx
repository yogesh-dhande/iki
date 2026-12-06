/**
 * Part of a page loaded apart from it: when someone opens it (the ⌘K palette's results, a
 * record's discussion), or with only the records that have it (a notebook entry's panel and
 * where it stands), so other pages start without it.
 *
 * A browser cuts off what a document is loading once it starts to leave: such an import is
 * loaded again if the page stays, rather than reported as an error nobody would see. Any
 * other failure (most likely a release replaced the file) says so where the part would be,
 * with a button to reload: reloading by itself could lose what's being written on the page.
 */

import { lazy, type ComponentType, type LazyExoticComponent } from "react";

import { isLeaving, staying } from "./page-reads";
import { Button } from "./ui";

async function whileStaying<T>(load: () => Promise<T>): Promise<T> {
  try {
    return await load();
  } catch (error) {
    if (!isLeaving()) throw error;
    await staying();
    return whileStaying(load);
  }
}

/** `load` resolves to the part's component; `failed` is what's said if it can't load. */
export function lazyPart<P extends object>(
  load: () => Promise<ComponentType<P>>,
  failed: string,
): LazyExoticComponent<ComponentType<P>> {
  return lazy(async () => {
    try {
      return { default: await whileStaying(load) };
    } catch (error) {
      console.warn(failed, error);
      return {
        default: function Unavailable() {
          return <CouldNotLoad message={failed} />;
        },
      };
    }
  });
}

function CouldNotLoad({ message }: { message: string }) {
  return (
    <div className="alert alert-error" role="alert">
      <p>{message}</p>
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
