/** The lineage page's address, read without loading the page: the router checks it before
 * it fetches the page's code. */

import type { EdgeKind } from "./lineage";

export const EDGE_KINDS: readonly { value: EdgeKind; label: string; description: string }[] = [
  { value: "reference", label: "References", description: "A field names it." },
  { value: "run", label: "Runs", description: "A run made or changed it from it." },
  { value: "file", label: "Files", description: "A run made it from a file it held." },
  { value: "aliquot", label: "Aliquots", description: "It was split from it." },
  { value: "transfer", label: "Transfers", description: "Some of it was moved into it." },
  { value: "used", label: "Material draws", description: "It used material drawn from the stock." },
];

/** As the server allows: how far a walk goes, at most, and when it isn't said. */
export const MAX_DEPTH = 30;
export const DEFAULT_DEPTH = 10;
/** How many steps each way the graph shows at first, each "Show" adds, and at most. */
export const GRAPH_STEPS = 3;
export const MAX_GRAPH_STEPS = 10;

/** The lineage page's address: ?direction=downstream&view=list&depth=4&edges=run&type=… */
export interface LineageSearch {
  direction?: "downstream" | undefined;
  view?: "list" | "graph" | undefined;
  depth?: number | undefined;
  edges?: EdgeKind[] | undefined;
  type?: string | undefined;
  up?: number | undefined;
  down?: number | undefined;
}

function count(value: unknown, min: number, max: number): number | undefined {
  const n = typeof value === "string" ? Number(value) : value;
  return typeof n === "number" && Number.isInteger(n) && n >= min && n <= max ? n : undefined;
}

export function validateLineageSearch(search: Record<string, unknown>): LineageSearch {
  const out: LineageSearch = {};
  if (search["direction"] === "downstream") out.direction = "downstream";
  if (search["view"] === "list" || search["view"] === "graph") out.view = search["view"];
  const depth = count(search["depth"], 1, MAX_DEPTH);
  if (depth !== undefined && depth !== DEFAULT_DEPTH) out.depth = depth;
  const given = Array.isArray(search["edges"]) ? (search["edges"] as unknown[]) : [];
  const edges = EDGE_KINDS.map((k) => k.value).filter((k) => given.includes(k));
  if (edges.length && edges.length < EDGE_KINDS.length) out.edges = edges;
  const type = search["type"];
  if (typeof type === "string" && /^[\w/.:-]{1,200}$/.test(type)) out.type = type;
  const up = count(search["up"], 0, MAX_GRAPH_STEPS);
  const down = count(search["down"], 0, MAX_GRAPH_STEPS);
  if (up !== undefined && up !== GRAPH_STEPS) out.up = up;
  if (down !== undefined && down !== GRAPH_STEPS) out.down = down;
  return out;
}
