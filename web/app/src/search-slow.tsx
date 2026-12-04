/**
 * A search that ran out of time (ADR 0176) says so, with a way to search again: a record
 * it didn't get to isn't one that doesn't exist, so it's never said to match nothing.
 */

import { buttonClass } from "./ui";
import { TOOK_TOO_LONG, TOOK_TOO_LONG_PARTLY } from "./search";

/** Searches again. In a list that typing drives (a mention, a cell's record, a picker's
 * box), pressing it leaves focus and the caret where they were (`keepFocus`). */
export function SearchAgain({
  onRetry,
  keepFocus = false,
}: {
  onRetry: () => void;
  keepFocus?: boolean;
}) {
  return (
    <button
      type="button"
      className={`${buttonClass("quiet")} search-slow-retry`}
      onMouseDown={
        keepFocus
          ? (event) => {
              event.preventDefault();
            }
          : undefined
      }
      onClick={onRetry}
    >
      Try again
    </button>
  );
}

/** That it took too long, and the button that searches again. */
export function TookTooLong({
  partly,
  onRetry,
  keepFocus = false,
}: {
  /** Some were found: those shown may not be everything. */
  partly: boolean;
  onRetry: () => void;
  keepFocus?: boolean;
}) {
  return (
    <span className="search-slow">
      {partly ? TOOK_TOO_LONG_PARTLY : TOOK_TOO_LONG}{" "}
      <SearchAgain onRetry={onRetry} keepFocus={keepFocus} />
    </span>
  );
}
