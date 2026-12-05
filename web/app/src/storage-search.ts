/** A container's page's address, read without loading the storage pages: the router checks
 * it before it fetches a page's code. */

/** `?at=A1`: the position it opens on. */
export function validateContainerSearch(search: Record<string, unknown>): { at?: string } {
  const at = typeof search["at"] === "string" ? search["at"].slice(0, 8) : undefined;
  return at ? { at } : {};
}
