/**
 * How an entity's values read on its pages: references link, files download, units show,
 * long text is cut short, lists of objects and rows are tables, and a value a viewer tab
 * shows in full says where.
 */

import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useId, useState } from "react";

import {
  formatSize,
  hasIdentity,
  quantity,
  recordSearch,
  typesQuery,
  valueText,
  type Entity,
  type EntityPageSearch,
  type EntityType,
  type FieldDef,
  type Pinned,
  type Ref,
} from "../entities";
import { isOptionRef, listSearch } from "../lab-lists";
import { objectList, type ObjectList } from "../object-lists";
import { PreviewButton } from "../previews/preview-places";
import { FIXED_FACT, REGISTRY_MARK } from "../registries";
import { Button } from "../ui";
import { FEATURES_ID, type MapOf } from "./record-map";

/** The most lines of a JSON value an entity's page shows unfolded. */
const JSON_LINES_SHOWN = 20;

/** Whose a field's value is, for a record of a registry entry (ADR 0115). */
export function registryNote(field: FieldDef): string | null {
  if (field.registry === "fact" && field.immutable) return FIXED_FACT;
  return field.registry ? REGISTRY_MARK[field.registry] : null;
}

/** A reference, linked. An entry's records share its HRID, so a link to one opens the
 * record in `project`: the referring record's, which holds what it refers to. */
function RefLink({
  found,
  project,
  pinned,
}: {
  found: Ref;
  project: string | undefined;
  pinned?: PinOf | undefined;
}) {
  const types = useQuery(typesQuery).data;
  const search = project && hasIdentity(types, found.type) ? { project } : {};
  if (isOptionRef(found)) return <OptionRef found={found} project={project} />;
  if (pinned && !found.purged) return <PinnedLink found={found} pin={pinned} search={search} />;
  if (found.purged) {
    return (
      <span>
        <Link to="/entities/$ref/" params={{ ref: found.hrid }} search={search}>
          {found.hrid}
        </Link>
        <span className="muted"> (purged)</span>
      </span>
    );
  }
  return (
    <span>
      <Link to="/entities/$ref/" params={{ ref: found.hrid }} search={search}>
        {found.title}
      </Link>
      {found.title !== found.hrid ? <span className="muted"> {found.hrid}</span> : null}
      {found.archived ? <span className="muted"> (archived)</span> : null}
    </span>
  );
}

/** A record a row pins at a revision (ADR 0189), such as an experiment's captured result:
 * as it was at that revision (`then`, which the record's read gives), opening that
 * revision. Renamed since, it says what it's called now beside it, never in its place;
 * without `then`, it's named by its HRID alone. */
function PinnedLink({
  found,
  pin,
  search,
}: {
  found: Ref;
  pin: PinOf;
  search: { project?: string };
}) {
  const hrid = pin.then?.hrid ?? found.hrid;
  const title = pin.then?.title ?? hrid;
  const revision = String(pin.revision);
  return (
    <span>
      <Link
        to="/entities/$ref/revisions/$number/"
        params={{ ref: hrid, number: revision }}
        search={search}
        aria-label={`${title === hrid ? hrid : `${title} ${hrid}`}, revision ${revision}`}
      >
        {title}
      </Link>
      {title !== hrid ? <span className="muted"> {hrid}</span> : null}
      <span className="muted"> · revision {revision}</span>
      {pin.then && found.title !== pin.then.title ? (
        <span className="muted"> (since renamed “{found.title}”)</span>
      ) : null}
      {found.archived ? <span className="muted"> (archived)</span> : null}
    </span>
  );
}

/** A row's pin (ADR 0189) of the record a reference names: its revision, and the record as
 * it was then, where the read says. */
export interface PinOf {
  revision: number;
  then: Pinned | undefined;
}

/** The pin a row makes of `id`, if it's one: a row with `record_id` and `record_revision`
 * (and `entry_revision`, for a registered record), whose reference names that record or
 * its registry entry. */
export function pinnedBy(
  pins: readonly Pinned[] | undefined,
  row: Record<string, unknown> | undefined,
  id: string,
): PinOf | undefined {
  const record = row?.["record_id"];
  const revision = row?.["record_revision"];
  if (typeof record !== "string" || typeof revision !== "number") return undefined;
  if (id !== record && id !== row?.["entry_id"]) return undefined;
  const entry = row?.["entry_revision"] ?? null;
  const then = pins?.find(
    (p) => p.id === record && p.revision === revision && (p.entry_revision ?? null) === entry,
  );
  return { revision, then };
}

/** A lab list's option (ADR 0270): its label, as it's called now, and what's become of it
 * if no dropdown offers it any more. On a record that stands signed or locked, the label
 * its signer read, if it's been relabelled since (ADR 0322). It's nobody's record: it
 * leads to its list, in the registry of the project the record is in, where its history
 * and curators are. */
export function OptionRef({
  found,
  project,
}: {
  found: Pick<Ref, "type" | "code" | "title" | "archived" | "superseded" | "relabelled">;
  project: string | undefined;
}) {
  const retired = found.superseded ? "superseded" : found.archived ? "archived" : null;
  const relabelled = found.relabelled;
  return (
    <span>
      <Link
        to="/types/$/"
        params={{ _splat: found.type }}
        search={listSearch(project)}
        hash={`option-${found.code ?? ""}`}
      >
        {found.title}
      </Link>
      {retired ? <span className="muted"> ({retired})</span> : null}
      {relabelled ? (
        <span className="muted">
          {" "}
          (relabelled since it was {relabelled.by === "signed" ? "signed" : "locked"}: was “
          {relabelled.was}”)
        </span>
      ) : null}
    </span>
  );
}

/** Where a value leads in another system, such as its LIMS record (ADR 0082): its field's
 * link with the value in it, encoded. Only ever https, as the API gives it. */
export function linkTo(field: FieldDef, value: unknown): string | null {
  if (typeof value !== "string" || !field.link?.startsWith("https://")) return null;
  return field.link.replaceAll("{value}", encodeURIComponent(value));
}

/** A text value longer than this is cut short on a page, as a genome's bases are: shown in
 * full on asking, or in the viewer that shows it, as GitHub folds a long file and Benchling
 * keeps a sequence in its sequence view. */
const LONG_VALUE = 300;
/** How much of a long value shows before it's cut short. */
const LONG_SHOWN = 200;

/** A viewer tab that shows a field's value in full, such as a sequence's. */
export interface ShownIn {
  viewer: string;
  label: string;
  /** What its characters are: bases, residues. */
  noun: string;
  search: EntityPageSearch;
  hrid: string;
}

/** The viewer tab that shows a field, if a sequence viewer of its type does. */
export function shownIn(
  entity: Entity,
  type: EntityType | undefined,
  field: string,
): ShownIn | undefined {
  const viewer = (type?.viewers ?? []).find(
    (v) => v.viewer === "sequence" && "sequence" in v && v.sequence === field,
  );
  if (!viewer || !("alphabet" in viewer)) return undefined;
  return {
    viewer: viewer.viewer,
    label: viewer.label,
    noun: viewer.alphabet === "protein" ? "residues" : "bases",
    search: recordSearch(entity),
    hrid: entity.hrid,
  };
}

/** The sequence viewer that draws a field as its features, or as one of the layers beside
 * them, if one of its type's does. */
export function drawnBy(type: EntityType | undefined, field: string) {
  return (type?.viewers ?? []).find(
    (v) =>
      v.viewer === "sequence" &&
      (v.features === field || (v.overlays ?? []).some((o) => o.field === field)),
  );
}

/** A field a viewer draws, such as a plasmid's features: how many, and where to see them.
 * The rail's map shows them too; the audit trail has their JSON. */
export function DrawnBy({
  entity,
  value,
  viewer,
}: {
  entity: Entity;
  value: unknown;
  viewer: { viewer: string; label: string };
}) {
  if (!Array.isArray(value) || value.length === 0) {
    return <span className="muted">None</span>;
  }
  return (
    <span>
      {value.length.toLocaleString()} {value.length === 1 ? "feature" : "features"}.{" "}
      <Link
        to="/entities/$ref/viewers/$viewer/"
        params={{ ref: entity.hrid, viewer: viewer.viewer }}
        search={recordSearch(entity)}
      >
        Open in {viewer.label}
      </Link>
    </span>
  );
}

/** A field the page's map draws, such as a plasmid's annotated features: how many, and
 * where they're listed, in the Features card below. */
export function MappedFeatures({ map }: { map: MapOf }) {
  const n = map.features.length;
  return (
    <span>
      {n.toLocaleString()} {n === 1 ? "feature" : "features"}, drawn in its map and listed in{" "}
      <a href={`#${FEATURES_ID}`}>Features</a>
    </span>
  );
}

/** A long text value, cut short: it wraps within its cell, never widening the page. */
function LongValue({
  value,
  label,
  text,
  shown,
}: {
  value: string;
  label: string;
  text: boolean;
  shown: ShownIn | undefined;
}) {
  const [all, setAll] = useState(false);
  // eslint-disable-next-line @typescript-eslint/no-misused-spread -- code points, as the API counts
  const length = [...value].length;
  const counted = `${length.toLocaleString()} ${shown?.noun ?? "characters"}`;
  const cut = all ? value : `${value.slice(0, LONG_SHOWN)}…`;
  return (
    <span className="value-long">
      {text ? <span className="preserve-lines">{cut}</span> : <code>{cut}</code>}
      <span className="cell-meta">
        {counted}.{" "}
        <Button
          variant="quiet"
          label={`${all ? "Show less of" : "Show all of"} ${label}`}
          onClick={() => {
            setAll(!all);
          }}
        >
          {/* Its count is just before it: its name, "Show all of Bases", holds what it reads
              (WCAG 2.5.3). */}
          {all ? "Show less" : "Show all"}
        </Button>
        {shown ? (
          <>
            {" "}
            <Link
              to="/entities/$ref/viewers/$viewer/"
              params={{ ref: shown.hrid, viewer: shown.viewer }}
              search={shown.search}
            >
              Open in {shown.label}
            </Link>
          </>
        ) : null}
      </span>
    </span>
  );
}

/** One value as it reads on the page: references link, files download, units show. */
export function Value({
  field,
  value,
  entity,
  shown,
  values,
}: {
  field: FieldDef;
  value: unknown;
  /** With its owner project, references to registry entries open that project's records.
   * With what it pins, a row's pinned record reads as it was then (ADR 0189). */
  entity: Pick<Entity, "refs" | "files" | "people"> & {
    owner_project?: { slug: string } | null;
    pinned?: readonly Pinned[] | undefined;
  };
  /** The viewer tab that shows it in full, for a long value. */
  shown?: ShownIn | undefined;
  /** The record's values with it, or its row's: which unit a quantity was entered in (ADR
   * 0316). Without them, a quantity reads in its own unit. */
  values?: Record<string, unknown> | undefined;
}) {
  if (value === null || value === undefined) {
    return <span className="muted">Not set</span>;
  }
  if (Array.isArray(value) && field.items === "row") {
    if (value.length === 0) return <span className="muted">None</span>;
    return <Rows field={field} rows={value as Record<string, unknown>[]} entity={entity} />;
  }
  if (Array.isArray(value)) {
    if (value.length === 0) return <span className="muted">None</span>;
    // A list of objects, such as a plasmid's features: a table of what they hold, never JSON.
    const objects = objectList(value);
    if (objects) return <ObjectTable list={objects} label={field.label} />;
    const item: FieldDef = { ...field, type: field.items ?? "string" };
    // A long list of JSON, such as a sequence's features, is folded, as a long JSON value
    // is: it would otherwise fill the page.
    const lines = item.type === "json" ? JSON.stringify(value, null, 2).split("\n").length : 0;
    if (lines > JSON_LINES_SHOWN) {
      return (
        <details className="disclosure">
          <summary>{`Show its JSON (${value.length.toLocaleString()} items)`}</summary>
          {/* eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- a scrollable region */}
          <pre className="code" tabIndex={0} role="region" aria-label={`${field.label} as JSON`}>
            <code>{JSON.stringify(value, null, 2)}</code>
          </pre>
        </details>
      );
    }
    return (
      <ul className="value-list">
        {(value as unknown[]).map((v, index) => (
          // Items can repeat; their position tells them apart.
          <li key={index}>
            <Value field={item} value={v} entity={entity} />
          </li>
        ))}
      </ul>
    );
  }
  const link = linkTo(field, value);
  if (link) {
    return (
      <a href={link} target="_blank" rel="noreferrer noopener">
        {value as string}
      </a>
    );
  }
  if (
    typeof value === "string" &&
    (field.type === "string" || field.type === "text") &&
    value.length > LONG_VALUE
  ) {
    return (
      <LongValue value={value} label={field.label} text={field.type === "text"} shown={shown} />
    );
  }
  switch (field.type) {
    case "ref": {
      const found = entity.refs[value as string];
      if (!found) return <span className="muted">An entity you can’t read</span>;
      return (
        <RefLink
          found={found}
          project={entity.owner_project?.slug}
          pinned={pinnedBy(entity.pinned, values, value as string)}
        />
      );
    }
    case "person": {
      const found = entity.people?.[value as string];
      if (!found) return <span className="muted">Someone you can’t see</span>;
      return (
        <span>
          {found.name}
          {found.email && found.email !== found.name ? (
            <span className="muted"> {found.email}</span>
          ) : null}
          {found.active ? null : <span className="muted"> (deactivated)</span>}
        </span>
      );
    }
    case "file": {
      const found = entity.files[value as string];
      if (!found) return <span className="muted">A file you can’t read</span>;
      return (
        <span>
          <a href={`/api/v1/files/${value as string}/content`} download={found.name}>
            {found.name}
          </a>{" "}
          <span className="muted">
            {formatSize(found.size)} · {found.media_type}
          </span>{" "}
          <PreviewButton id={value as string} name={found.name} mediaType={found.media_type} />
        </span>
      );
    }
    case "quantity": {
      const { shown, stored } = quantity(field, value as number, values);
      return (
        <span>
          {shown}
          {shown !== stored ? <span className="muted"> ({stored})</span> : null}
        </span>
      );
    }
    case "date":
    case "datetime":
      // Marked up as a time, with the value as it's kept, for whatever reads the page.
      return <time dateTime={value as string}>{valueText(field, value, entity, values)}</time>;
    case "text":
      return <span className="preserve-lines">{value as string}</span>;
    case "json": {
      const text = JSON.stringify(value, null, 2);
      // Scrolled sideways when it's wide: so reachable from the keyboard.
      const code = (
        // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- a scrollable region
        <pre className="code" tabIndex={0} role="region" aria-label={`${field.label} as JSON`}>
          <code>{text}</code>
        </pre>
      );
      // A long value, such as what a viewer or a tab draws, is folded: it would otherwise
      // fill the page.
      const lines = text.split("\n").length;
      if (lines <= JSON_LINES_SHOWN) return code;
      return (
        <details className="disclosure">
          <summary>{`Show its JSON (${lines.toLocaleString()} lines)`}</summary>
          {code}
        </details>
      );
    }
    default:
      return <>{valueText(field, value, entity, values)}</>;
  }
}

/** The rows of a list of objects shown before it's asked for all of them. */
const OBJECTS_SHOWN = 10;

/** A list of objects as a small table (see object-lists.ts): a column per key they share,
 * the first rows, and the rest on asking. */
/** The fields a record leaves empty, under its values: each its own item, so two labels
 * that start alike read as two fields. */
export function UnsetFields({ fields }: { fields: readonly Pick<FieldDef, "name" | "label">[] }) {
  const id = useId();
  if (!fields.length) return null;
  return (
    <div className="field-rows-unset">
      <span className="muted" id={id}>
        Not set:
      </span>
      <ul className="tags" aria-labelledby={id}>
        {fields.map((f) => (
          <li key={f.name} className="badge badge-muted">
            {f.label}
          </li>
        ))}
      </ul>
    </div>
  );
}

export function ObjectTable({ list, label }: { list: ObjectList; label: string }) {
  const [all, setAll] = useState(false);
  const id = useId();
  const rows = all ? list.rows : list.rows.slice(0, OBJECTS_SHOWN);
  const more = list.rows.length - OBJECTS_SHOWN;
  return (
    <div className="object-list">
      {/* A wide one scrolls across within the value, by keyboard too. */}
      {/* eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- a scrollable region */}
      <div className="table-scroll" tabIndex={0} role="group" aria-label={label}>
        <table className="value-rows" id={`${id}-table`}>
          <caption className="visually-hidden">{label}</caption>
          <thead>
            <tr>
              {list.columns.map((c) => (
                <th key={c.key} scope="col" className={c.numeric ? "numeric" : undefined}>
                  {c.label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row, index) => (
              // Rows can repeat; their position tells them apart.
              <tr key={index}>
                {list.columns.map((c) => {
                  const text = c.text(row);
                  return (
                    <td key={c.key} className={c.numeric ? "numeric" : undefined}>
                      {text || <span className="muted">—</span>}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {more > 0 ? (
        <button
          type="button"
          className="button button-quiet object-list-more"
          aria-controls={`${id}-table`}
          aria-expanded={all}
          onClick={() => {
            setAll(!all);
          }}
        >
          {all ? "Show fewer" : `Show all ${list.rows.length.toLocaleString()}`}
        </button>
      ) : null}
    </div>
  );
}

/** A list of rows (ADR 0137) as a table: a column per row field, a row per row. */
function Rows({
  field,
  rows,
  entity,
}: {
  field: FieldDef;
  rows: Record<string, unknown>[];
  entity: Parameters<typeof Value>[0]["entity"];
}) {
  // A quantity's entered unit is shown with it (ADR 0316).
  const cells = (field.row?.fields ?? []).filter((c) => c.made_by !== "quantity.units");
  return (
    <div className="table-scroll">
      <table className="value-rows">
        <caption className="visually-hidden">{field.label}</caption>
        <thead>
          <tr>
            {cells.map((c) => (
              <th key={c.name} scope="col">
                {c.label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, index) => (
            // Rows can repeat; their position tells them apart.
            <tr key={index}>
              {cells.map((c) => (
                <td key={c.name}>
                  {row[c.name] === null || row[c.name] === undefined ? (
                    <span className="muted">—</span>
                  ) : (
                    <Value field={c} value={row[c.name]} entity={entity} values={row} />
                  )}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
