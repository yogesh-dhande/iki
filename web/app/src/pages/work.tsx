/**
 * My work (ADR 0122): everything assigned to you across your projects, soonest due first;
 * and the work open to your lab roles, which nobody is assigned. Filter by project, type
 * and state. It follows live updates: work assigned to you while it's open shows up.
 */

import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { Link, useNavigate, useSearch } from "@tanstack/react-router";
import { useId, useState } from "react";

import { problemOf, projectsQuery, useApiMutation } from "../api";
import { recordSearch, typeLabel, typesQuery, type EntityType } from "../entities";
import { usePageTitle } from "../layout";
import {
  dueText,
  personLabel,
  take,
  takeNeedsReason,
  workQuery,
  workStateFields,
  workStates,
  type WorkFilter,
  type WorkItem,
} from "../people";
import { Badge, Button, Loading, PageHeader, ProblemAlert, SelectField, useMessages } from "../ui";
import { TakeDialog } from "./entity-work";
import { WorkTabs } from "./work-tabs";

/** Each type with assignment fields. */
function assignedTypes(types: EntityType[] | undefined): EntityType[] {
  return (types ?? []).filter((t) => !t.abstract && t.fields.some((f) => f.assignment));
}

/** The states to filter work by, each `field.state` (what the API takes), with a label
 * naming the field: “Status: In review”. */
function stateOptions(types: EntityType[]): { value: string; label: string }[] {
  const out = new Map<string, string>();
  for (const t of types) {
    for (const f of workStateFields(t)) {
      for (const s of f.states) out.set(`${f.name}.${s.name}`, `${f.label}: ${s.label}`);
    }
  }
  return [...out].map(([value, label]) => ({ value, label }));
}

export function Work() {
  usePageTitle("My work");
  const search = useSearch({ from: "/work" });
  const navigate = useNavigate({ from: "/work" });
  const types = useQuery(typesQuery).data;
  const projects = useQuery(projectsQuery).data;
  const work = useInfiniteQuery(workQuery(search));
  const items = work.data?.pages.flatMap((p) => p.items) ?? [];
  const assigned = assignedTypes(types);
  const chosenType = assigned.find((t) => t.name === search.type);
  const states = stateOptions(chosenType ? [chosenType] : assigned);
  const set = (change: Partial<WorkFilter>) => {
    void navigate({ search: (was) => ({ ...was, ...change }), replace: true });
  };

  return (
    <>
      <PageHeader title="My work" />
      <WorkTabs search={search} />
      <div className="toolbar" role="group" aria-label="Filters">
        <SelectField
          label="Project"
          value={search.project ?? ""}
          onChange={(value) => {
            set({ project: value || undefined });
          }}
          options={[
            { value: "", label: "All projects" },
            ...(projects ?? [])
              .filter((p) => p.my_role)
              .map((p) => ({ value: p.id, label: p.name })),
          ]}
        />
        <SelectField
          label="Type"
          value={search.type ?? ""}
          onChange={(value) => {
            set({ type: value || undefined, state: undefined });
          }}
          options={[
            { value: "", label: "All types" },
            ...assigned.map((t) => ({ value: t.name, label: t.label_plural })),
          ]}
        />
        {states.length ? (
          <SelectField
            label="State"
            value={search.state ?? ""}
            onChange={(value) => {
              set({ state: value || undefined });
            }}
            options={[{ value: "", label: "Any state" }, ...states]}
          />
        ) : null}
        <SelectField
          label="Sort"
          value={search.sort ?? "due"}
          onChange={(value) => {
            set({ sort: value === "-updated_at" ? "-updated_at" : undefined });
          }}
          options={[
            { value: "due", label: "Soonest due first" },
            { value: "-updated_at", label: "Latest changed first" },
          ]}
        />
      </div>
      {work.isPending ? (
        <Loading label="Loading your work…" />
      ) : work.isError ? (
        <ProblemAlert problem={problemOf(work.error)} />
      ) : items.length === 0 ? (
        <section className="card empty">
          {search.open ? (
            <p>Nothing is open to your lab roles{filtered(search) ? " here" : ""}.</p>
          ) : (
            <>
              <h2>Nothing’s assigned to you{filtered(search) ? " here" : ""}</h2>
              <p>
                When someone names you on a record, such as a sample’s analyst, it’s here while it’s
                your work, and you’re told.
              </p>
            </>
          )}
        </section>
      ) : (
        <>
          <ul className="rows" aria-label={search.open ? "Open work" : "Your work"}>
            {items.map((item) => (
              <WorkRow key={item.entity.id} item={item} types={types} open={search.open ?? false} />
            ))}
          </ul>
          {work.hasNextPage ? (
            <p>
              <Button
                busy={work.isFetchingNextPage}
                busyText="Loading…"
                onClick={() => void work.fetchNextPage()}
              >
                Show more
              </Button>
            </p>
          ) : null}
        </>
      )}
    </>
  );
}

function filtered(search: WorkFilter): boolean {
  return Boolean(search.project ?? search.type ?? search.state);
}

function WorkRow({
  item,
  types,
  open,
}: {
  item: WorkItem;
  types: EntityType[] | undefined;
  open: boolean;
}) {
  const { entity } = item;
  const id = useId();
  const { say } = useMessages();
  // Open work is taken here, as on the record's page: it's a revision, as any edit.
  const taking = useApiMutation((field: string) => take(entity, field));
  // The field being taken with a reason, in its dialog (ADR 0392).
  const [asking, setAsking] = useState<string | null>(null);
  const type = types?.find((t) => t.name === entity.type);
  const fields = item.fields.map(
    (name) => type?.fields.find((f) => f.name === name)?.label ?? name,
  );
  const due = item.due ? dueText(item.due) : null;
  const others = open
    ? []
    : (type?.fields ?? [])
        .filter((f) => f.assignment && !item.fields.includes(f.name))
        .flatMap((f) => {
          const value = entity.values[f.name];
          if (typeof value !== "string") return [];
          return [`${f.label}: ${personLabel(value, entity)}`];
        });
  return (
    <li className="row">
      <div className="row-main">
        <span className="row-title" id={`${id}-title`}>
          <Link to="/entities/$ref/" params={{ ref: entity.hrid }} search={recordSearch(entity)}>
            {entity.title !== entity.hrid ? `${entity.title} (${entity.hrid})` : entity.hrid}
          </Link>{" "}
          {workStates(type, entity).map((label, index) => (
            <span key={index}>
              {" "}
              <Badge muted>{label}</Badge>
            </span>
          ))}
          {due?.late ? (
            <>
              {" "}
              <Badge>Overdue</Badge>
            </>
          ) : null}
        </span>
        <span className="row-meta">
          {[
            typeLabel(types, entity.type),
            entity.owner_project?.name,
            open ? `Open as ${fields.join(" and ")}` : `You’re its ${fields.join(" and ")}`,
            due ? `Due ${due.text}` : undefined,
            ...others,
          ]
            .filter(Boolean)
            .join(" · ")}
        </span>
        {taking.error && !takeNeedsReason(entity, taking.variables, taking.error) ? (
          <ProblemAlert problem={problemOf(taking.error)} />
        ) : null}
      </div>
      {open ? (
        <div className="row-actions">
          {item.fields.map((name, index) => (
            <Button
              key={name}
              describedBy={`${id}-title`}
              label={
                item.fields.length > 1
                  ? `Take as ${fields[index] ?? name}: ${entity.hrid}`
                  : `Take ${entity.hrid} as ${fields[index] ?? name}`
              }
              busy={taking.isPending && taking.variables === name}
              busyText="Taking…"
              onClick={() => {
                if (takeNeedsReason(entity, name)) {
                  setAsking(name);
                  return;
                }
                taking.mutate(name, {
                  onSuccess: () => {
                    say(`${entity.hrid} is yours, as ${fields[index] ?? name}.`);
                  },
                  onError: (error) => {
                    // Iki needs a reason the record didn't say it would: ask for it.
                    if (takeNeedsReason(entity, name, error)) {
                      taking.reset();
                      setAsking(name);
                    }
                  },
                });
              }}
            >
              {item.fields.length > 1 ? `Take as ${fields[index] ?? name}` : "Take"}
            </Button>
          ))}
        </div>
      ) : null}
      {asking ? (
        <TakeDialog
          entity={entity}
          field={asking}
          label={fields[item.fields.indexOf(asking)] ?? asking}
          onClose={() => {
            setAsking(null);
          }}
          onTaken={() => {
            say(`${entity.hrid} is yours, as ${fields[item.fields.indexOf(asking)] ?? asking}.`);
          }}
        />
      ) : null}
    </li>
  );
}
