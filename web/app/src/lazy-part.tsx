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

/** A loaded part, as React's `lazy` takes it. */
interface Loaded<P extends object> {
  default: ComponentType<P>;
}

/** A part: drawn at once if it was loaded before it was first drawn, else suspending until
 * it is. */
export type LazyPart<P extends object> = LazyExoticComponent<ComponentType<P>> & {
  /** Loads it, so a page that knows it'll draw the part has it when it does (router.tsx). */
  preload: () => Promise<void>;
};

/**
 * `load` resolves to the part's component; `failed` is what's said if it can't load.
 *
 * Loaded beforehand with `preload`, it's drawn with the page around it rather than suspend:
 * React reveals what a fallback stood for no sooner than 300 ms after it was shown (ADR
 * 0381). React's `lazy` draws its part at once only if what it's given settles as it's
 * asked, so a loaded part is given as a thenable that does.
 */
export function lazyPart<P extends object>(
  load: () => Promise<ComponentType<P>>,
  failed: string,
): LazyPart<P> {
  let loaded: Loaded<P> | undefined;
  let loading: Promise<Loaded<P>> | undefined;
  const start = (): Promise<Loaded<P>> =>
    (loading ??= whileStaying(load).then(
      (component) => (loaded = { default: component }),
      (error: unknown) => {
        console.warn(failed, error);
        return (loaded = {
          default: function Unavailable() {
            return <CouldNotLoad message={failed} />;
          },
        });
      },
    ));
  const part = lazy((): Promise<Loaded<P>> => {
    if (!loaded) return start();
    const done = loaded;
    // Settled as it's asked: React then has the part without suspending.
    return {
      then: (resolve: (value: Loaded<P>) => void) => {
        resolve(done);
      },
    } as unknown as Promise<Loaded<P>>;
  });
  return Object.assign(part, { preload: () => start().then(() => undefined) });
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
