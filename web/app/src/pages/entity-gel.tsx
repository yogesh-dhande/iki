/**
 * The virtual gel, one of Iki's own viewers (ADR 0202): a type's recorded fragments, one
 * lane for each part they're of, beside a DNA ladder, run on the agarose chosen. The ladder
 * and agarose are the reader's own, kept only while they look.
 */

import {
  GEL_LADDERS,
  type GelFragment,
  type GelLadderId,
  type GelLane,
  type VirtualGelData,
} from "@ikisci/science/virtual-gel";
import "@ikisci/science/virtual-gel.css";
import { createElement, useMemo, useState } from "react";

import type { EntityType } from "../entities";
import { SelectField } from "../ui";
import type { Source } from "./viewer-body";

type GelViewerSpec = Extract<EntityType["viewers"][number], { viewer: "gel" }>;

const LADDER_OPTIONS = (Object.keys(GEL_LADDERS) as GelLadderId[]).map((value) => ({
  value,
  label: GEL_LADDERS[value].label,
}));
const AGAROSE_OPTIONS = ["0.5", "0.7", "0.8", "1", "1.2", "1.5", "2", "2.5", "3"].map((value) => ({
  value,
  label: `${value}%`,
}));

/** Recorded rows, one for each fragment, as lanes: one for each `part`, in the order the
 * rows first name it, each band `length` base pairs. Rows without both are left out. */
function gelLanes(value: unknown): GelLane[] {
  if (!Array.isArray(value)) return [];
  const parts = new Map<string, GelFragment[]>();
  for (const row of value as unknown[]) {
    if (!row || typeof row !== "object" || !("part" in row) || !("length" in row)) continue;
    const { part, length } = row;
    if (typeof part !== "string" || !part.trim()) continue;
    if (typeof length !== "number" || !Number.isSafeInteger(length) || length < 1) continue;
    const fragment = { sizeBp: length };
    const fragments = parts.get(part);
    if (fragments) fragments.push(fragment);
    else parts.set(part, [fragment]);
  }
  return Array.from(parts, ([label, fragments]) => ({ label, fragments }));
}

export function GelViewer({
  source,
  type,
  viewer,
}: {
  source: Source;
  type: EntityType;
  viewer: GelViewerSpec;
}) {
  const [ladder, setLadder] = useState<GelLadderId>("neb-1-kb");
  const [agarose, setAgarose] = useState("1");
  const fragments = source.values[viewer.fragments];
  const data = useMemo<VirtualGelData | undefined>(() => {
    const lanes = gelLanes(fragments);
    if (!lanes.length) return undefined;
    return { agarosePercent: Number(agarose), lanes: [{ ladder }, ...lanes] };
  }, [fragments, agarose, ladder]);
  if (!data) {
    const field = type.fields.find((f) => f.name === viewer.fragments);
    return <p className="muted">It has no {field?.label.toLowerCase() ?? "fragments"} yet.</p>;
  }
  return (
    <section aria-label={`${viewer.label} of ${source.title}`}>
      <div className="toolbar">
        <SelectField
          label="DNA ladder"
          value={ladder}
          onChange={setLadder}
          options={LADDER_OPTIONS}
        />
        <SelectField
          label="Agarose (%)"
          value={agarose}
          onChange={setAgarose}
          options={AGAROSE_OPTIONS}
        />
      </div>
      {createElement("iki-virtual-gel", { data })}
    </section>
  );
}
