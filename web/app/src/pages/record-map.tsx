/**
 * A small map of a sequence's features, for a record page's rail (ADR 0176): a plasmid
 * as a ring, anything else as a line, each feature drawn in its kind's color, as the
 * sequence viewer colors them. The viewer's tab has the sequence itself.
 */

import { featureColor } from "@ikisci/science/plasmid-thumbnail";
import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { createElement, useEffect, useState, type ReactNode } from "react";

import { componentsQuery, entityTabs } from "../components";
import { recordQuery, recordSearch, typesQuery, type Entity, type EntityType } from "../entities";
import type { FeatureEditor } from "../feature-editor";
import { featureName, readFeatures, type Feature } from "../sequence";

type Viewer = Extract<EntityType["viewers"][number], { viewer: "sequence" }>;

/** Where its features are drawn in full: a viewer's tab of Iki's, or a plugin's tab. */
export type MapOpens =
  | { label: string; viewer: string; component?: undefined }
  | { label: string; component: string; viewer?: undefined };

export interface MapOf {
  /** The field its features are in. */
  field: string;
  alphabet: Viewer["alphabet"];
  length: number;
  circular: boolean;
  features: readonly Feature[];
  opens: MapOpens | null;
  /** For a record whose sequence is another's (ADR 0163): that record, where its own
   * features are annotated. */
  from?: { hrid: string } | undefined;
}

/** The id of a record page's Features card, which its features field's row links to. */
export const FEATURES_ID = "record-features";

/** A link to where its features are drawn in full. */
function OpenLink({
  map,
  entity,
  className,
  children,
}: {
  map: MapOf;
  entity: Entity;
  className?: string;
  children: ReactNode;
}) {
  const opens = map.opens;
  if (!opens) return null;
  return opens.viewer ? (
    <Link
      className={className}
      to="/entities/$ref/viewers/$viewer/"
      params={{ ref: entity.hrid, viewer: opens.viewer }}
      search={recordSearch(entity)}
    >
      {children}
    </Link>
  ) : (
    <Link
      className={className}
      to="/entities/$ref/components/$/"
      params={{ ref: entity.hrid, _splat: opens.component }}
      search={recordSearch(entity)}
    >
      {children}
    </Link>
  );
}

/** The features a table lists before it's asked for all of them. */
const LISTED = 10;

const STRAND = { forward: "forward", reverse: "reverse", none: "neither", mixed: "both" };

/** The ID of the button that edits the feature at `index` in its field, in the table. */
function editId(index: number): string {
  return `${FEATURES_ID}-edit-${String(index)}`;
}

/** Puts focus where a removed feature's row was: on the row in its place, or the one
 * before it, or else on adding one. */
export function focusFeatureRow(index: number): void {
  (
    document.getElementById(editId(index)) ??
    document.getElementById(editId(index - 1)) ??
    document.getElementById(`${FEATURES_ID}-add`)
  )?.focus();
}

/** Its features as a table, under its values: what they are and where they lie, and, for
 * a reader who may change them, a feature added, edited or removed. The viewer has them
 * along the sequence. `picked`: the feature pressed on the map, whose row is marked and
 * takes focus. */
export function FeatureTable({
  map,
  entity,
  editor,
  picked,
}: {
  map: MapOf;
  entity: Entity;
  editor?: FeatureEditor | undefined;
  picked?: { index: number } | null | undefined;
}) {
  const [all, setAll] = useState(false);
  const id = FEATURES_ID;
  const at = picked ? map.features.findIndex((f) => f.index === picked.index) : -1;
  const listAll = all || at >= LISTED;
  const shown = listAll ? map.features : map.features.slice(0, LISTED);
  const more = map.features.length - LISTED;
  const editing = editor?.editable ? editor : null;
  // Pressed on the map: its row comes into view and takes focus, so its editing is next.
  useEffect(() => {
    if (!picked) return;
    const row = document.getElementById(`${id}-row-${String(picked.index)}`);
    row?.scrollIntoView({ block: "center" });
    row?.querySelector<HTMLElement>("[data-feature-name]")?.focus({ preventScroll: true });
  }, [picked, id]);
  return (
    <section className="card record-section" id={id} aria-labelledby={`${id}-title`}>
      <div className="section-head">
        <h2 className="section-title" id={`${id}-title`}>
          Features
        </h2>
        <p className="muted">
          {map.features.length.toLocaleString()} along its {map.length.toLocaleString()}{" "}
          {map.alphabet === "protein" ? "residues" : "bp"}
        </p>
        <OpenLink map={map} entity={entity} className="section-link">
          Open in {map.opens?.label}
        </OpenLink>
        {editing ? (
          <button
            type="button"
            className="button"
            id={`${id}-add`}
            onClick={() => {
              editing.request({ action: "add", start: null, end: null });
            }}
          >
            Add feature
          </button>
        ) : null}
      </div>
      {map.from && !editing ? (
        <p className="muted feature-note">
          They lie along the bases of {map.from.hrid}, its sequence, which has the features
          annotated by hand.{" "}
          <Link to="/entities/$ref/" params={{ ref: map.from.hrid }} hash={id}>
            Edit {map.from.hrid}’s features
          </Link>
        </p>
      ) : null}
      {!map.features.length ? <p className="muted feature-note">It has no features yet.</p> : null}
      {map.features.length ? (
        // On a phone it scrolls across within its card, by keyboard too.
        // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- a scrollable region
        <div className="feature-table" tabIndex={0} role="group" aria-labelledby={`${id}-caption`}>
          <table className="table" id={`${id}-table`}>
            <caption className="visually-hidden" id={`${id}-caption`}>
              Features of {entity.title}
            </caption>
            <thead>
              <tr>
                <th scope="col">Feature</th>
                <th scope="col">Kind</th>
                <th scope="col" className="numeric">
                  Start
                </th>
                <th scope="col" className="numeric">
                  End
                </th>
                <th scope="col">Strand</th>
                {editing ? (
                  <th scope="col">
                    <span className="visually-hidden">Change</span>
                  </th>
                ) : null}
              </tr>
            </thead>
            <tbody>
              {shown.map((f) => (
                <tr
                  key={f.index}
                  id={`${id}-row-${String(f.index)}`}
                  className={picked?.index === f.index ? "is-target" : undefined}
                >
                  <td data-feature-name="" tabIndex={-1}>
                    <svg className="feature-dot" viewBox="0 0 8 8" aria-hidden="true">
                      <circle fill={featureColor(f.type)} cx="4" cy="4" r="4" />
                    </svg>
                    {featureName(f)}
                  </td>
                  <td className="muted">{f.type}</td>
                  <td className="numeric">{f.start.toLocaleString()}</td>
                  <td className="numeric">{f.end.toLocaleString()}</td>
                  <td>{STRAND[f.strand]}</td>
                  {editing ? (
                    <td className="feature-change">
                      <button
                        type="button"
                        className="button button-quiet"
                        id={editId(f.index)}
                        aria-label={`Edit ${featureName(f)}`}
                        onClick={() => {
                          editing.request({ action: "edit", index: f.index });
                        }}
                      >
                        Edit
                      </button>
                      <button
                        type="button"
                        className="button button-quiet"
                        aria-label={`Remove ${featureName(f)}`}
                        onClick={() => {
                          editing.request({ action: "remove", index: f.index });
                        }}
                      >
                        Remove
                      </button>
                    </td>
                  ) : null}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
      {more > 0 ? (
        <p className="feature-more">
          <button
            type="button"
            className="button button-quiet"
            aria-controls={`${id}-table`}
            aria-expanded={listAll}
            onClick={() => {
              setAll(!listAll);
            }}
          >
            {listAll ? "Show fewer" : `Show all ${map.features.length.toLocaleString()}`}
          </button>
        </p>
      ) : null}
    </section>
  );
}

/** What the rail's map shows, for a record whose type's sequence viewer has features: none
 * for one with no features set, unless `empty` asks for its map anyway, for a reader who
 * may add the first. */
export function miniMapOf(entity: Entity, type: EntityType, empty = false): MapOf | null {
  const viewer = type.viewers.find(
    (v): v is Viewer => v.viewer === "sequence" && "features" in v && Boolean(v.features),
  );
  if (!viewer?.features) return null;
  const bases = entity.values[viewer.sequence];
  if (typeof bases !== "string" || !bases.length) return null;
  const features = readFeatures(entity.values[viewer.features], bases.length);
  if (!features.length && !empty) return null;
  const circular = viewer.topology !== null && entity.values[viewer.topology] === "circular";
  return {
    field: viewer.features,
    alphabet: viewer.alphabet,
    length: bases.length,
    circular,
    features,
    opens: { label: viewer.label, viewer: viewer.viewer },
  };
}

/** A type whose sequence is another record's, as a plasmid's is its DNA sequence's
 * (ADR 0163): the reference and its own features field, from the sequence export that
 * writes the two together (ADR 0171). */
function referencedSequence(type: EntityType): { sequence: string; features: string } | null {
  const field = (name: string) => type.fields.find((f) => f.name === name);
  for (const e of type.exports ?? []) {
    if (e.export === "sequence" && e.features && field(e.sequence)?.type === "ref") {
      return { sequence: e.sequence, features: e.features };
    }
  }
  return null;
}

/**
 * The rail's map: from its own sequence viewer, or, for a record whose sequence is
 * another's, from that record's bases and its own features. Where it's drawn in full is
 * then its plugin's Map tab, if it has one. Null while what it needs is read, and for a
 * record with no features or whose sequence the reader can't read.
 */
export function useMiniMap(entity: Entity, type: EntityType | undefined): MapOf | null {
  const own = type ? miniMapOf(entity, type) : null;
  const referenced = !own && type ? referencedSequence(type) : null;
  const ref = referenced ? entity.values[referenced.sequence] : null;
  const wanted =
    typeof ref === "string" && Array.isArray(entity.values[referenced?.features ?? ""]);
  const types = useQuery({ ...typesQuery, enabled: wanted }).data;
  const components = useQuery({ ...componentsQuery, enabled: wanted }).data;
  const sequence = useQuery({
    ...recordQuery(typeof ref === "string" ? ref : "", entity.owner_project?.id),
    enabled: wanted,
    retry: false,
  }).data;
  if (own) return own;
  if (!wanted || !referenced || !sequence || !types) return null;
  const its = types.find((t) => t.name === sequence.type);
  const viewer = its?.viewers.find((v): v is Viewer => v.viewer === "sequence");
  const bases = viewer ? sequence.values[viewer.sequence] : null;
  if (!viewer || typeof bases !== "string" || !bases.length) return null;
  const features = readFeatures(entity.values[referenced.features], bases.length);
  if (!features.length) return null;
  // A plugin's map of it, such as the plasmid plugin's (ADR 0084), draws them in full.
  const tab = entityTabs(entity.type, types, components ?? []).find(
    (t) => t.label.toLowerCase() === "map",
  );
  return {
    field: referenced.features,
    alphabet: viewer.alphabet,
    length: bases.length,
    circular: viewer.topology !== null && sequence.values[viewer.topology] === "circular",
    features,
    opens: tab ? { label: tab.label, component: tab.component.name } : null,
    from: { hrid: sequence.hrid },
  };
}

/** The rail's map. Pressing a feature on it says which (`onPick`): the Features table,
 * where the keyboard reaches them, marks its row. */
export function MiniMap({
  map,
  entity,
  onPick,
}: {
  map: MapOf;
  entity: Entity;
  onPick?: ((index: number) => void) | undefined;
}) {
  return (
    <section className="card rail-card record-map" aria-label="Map">
      {createElement("iki-plasmid-thumbnail", {
        data: {
          title: entity.title,
          alphabet: map.alphabet,
          circular: map.circular,
          length: map.length,
          features: map.features,
          ...(onPick ? { pickable: true } : {}),
        },
        ...(onPick
          ? {
              "onfeature-pick": (event: CustomEvent<number>) => {
                onPick(event.detail);
              },
            }
          : {}),
      })}
      <OpenLink map={map} entity={entity}>
        {map.opens?.viewer ? `Open the ${map.opens.label.toLowerCase()}` : "Open the full map"}
      </OpenLink>
    </section>
  );
}
