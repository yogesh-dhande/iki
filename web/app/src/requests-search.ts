/** A project's Requests tab's address, read without loading the tab: the router checks it
 * before it fetches the tab's code. */

import { validateEntitySearch, type EntitySearch } from "./entities";

/** A project's Requests tab: the requests sent to it as a service, or those it sent. */
export type Side = "received" | "sent";

/** The Requests tab's address: `?side=`, and its grid's search as the Entities tab's,
 * without a collection. */
export interface RequestsSearch extends EntitySearch {
  side?: Side | undefined;
}

export function validateRequestsSearch(search: Record<string, unknown>): RequestsSearch {
  const found: RequestsSearch = validateEntitySearch(search);
  delete found.collection;
  if (search["side"] === "received" || search["side"] === "sent") found.side = search["side"];
  return found;
}
