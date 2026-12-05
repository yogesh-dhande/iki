/** Compute → Workers' address, read without loading the Compute pages: the router checks
 * it before it fetches a page's code. */

import type { Admission, Tier } from "./compute";

const TIERS: readonly Tier[] = ["self_hosted", "backend", "container", "vm"];
const ADMISSIONS: readonly Admission[] = ["pending", "approved", "quarantined", "rejected"];

/** ?tier=backend shows only that tier's workers, and ?state=pending only those waiting for
 * approval. */
export function validateWorkersSearch(search: Record<string, unknown>): {
  tier?: Tier;
  state?: Admission;
} {
  const tier = TIERS.find((t) => t === search["tier"]);
  const state = ADMISSIONS.find((a) => a === search["state"]);
  return { ...(tier ? { tier } : {}), ...(state ? { state } : {}) };
}
