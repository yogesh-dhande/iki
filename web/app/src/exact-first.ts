/**
 * What someone typed, taken at its word: the record whose ID, or whose whole name, is what
 * was typed comes first in every list that finds records as people type (the @ list, the
 * record pickers, a lab list's options). Whatever else orders a list, what was used lately,
 * the project's own, a list's curated order or Iki's, orders only the rest, so typing an ID
 * and pressing Enter picks that record.
 */

/** Text as it's compared: the same letters whatever their case, spacing or Unicode form. */
function plain(text: string): string {
  return text.normalize("NFC").replace(/\s+/gu, " ").trim().toLocaleLowerCase();
}

/** How exactly `typed` names a record: 0 its ID, 1 its whole name, 2 neither. */
export function exactness(
  typed: string,
  id: string | null | undefined,
  name: string | null | undefined,
): 0 | 1 | 2 {
  const wanted = plain(typed);
  if (!wanted) return 2;
  if (id && plain(id) === wanted) return 0;
  if (name && plain(name) === wanted) return 1;
  return 2;
}

/**
 * `items` with those `typed` names exactly first, the one with that ID before one with that
 * name, and otherwise in the order they came. With nothing typed, as they came.
 */
export function exactFirst<T>(
  items: readonly T[],
  typed: string,
  idOf: (item: T) => string | null | undefined,
  nameOf: (item: T) => string | null | undefined,
): T[] {
  if (!plain(typed)) return [...items];
  return items
    .map((item, i) => ({ item, i, rank: exactness(typed, idOf(item), nameOf(item)) }))
    .sort((a, b) => a.rank - b.rank || a.i - b.i)
    .map(({ item }) => item);
}
