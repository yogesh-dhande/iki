/**
 * Bench work done from a notebook entry's step (ADR 0335, 62w): stock drawn for the step,
 * the analysis launched from it and its samples sent to a service, each recorded once
 * against the step even when it's sent again after a timeout. Each step lists what it did,
 * with who and when, and where a request's samples are; its Editors work from the step's
 * own menu.
 *
 * A draw is the record's ordinary draw, into the entry; a run is the project's ordinary run
 * form; a request is the project's ordinary new-record form, made and sent at once. Each
 * sends the step and a key chosen once for that piece of work, so a retry finds the work
 * already done rather than doing it again.
 */

import { unwrap, type Schemas } from "@ikisci/sdk";
import { queryOptions, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "@tanstack/react-router";
import { createContext, useContext, useId, useMemo, useState, type ReactNode } from "react";
import { Button as AriaButton, Menu, MenuItem, MenuTrigger, Popover } from "react-aria-components";

import { iki } from "../api";
import { ENTITIES, entityQuery, type Entity, type EntityType } from "../entities";
import { RecordPicker } from "../entity-inputs";
import type { Picked } from "../entity-values";
import type { DraftController } from "../notebook-draft";
import { newRowId } from "../notebook-tables";
import { REQUEST_LINE_STATE, RUN_STATUS } from "../status-words";
import { useSteady } from "../steady";
import { ConfirmDialog, Loading } from "../ui";
import { AmountDialog } from "./entity-amount";
import { judgesDates } from "../calendar";

type StepWork = Schemas["StepWorkOut"];
type Ref = Schemas["RefOut"];

/** Everything the entry's steps did, oldest first, with the records drawn from. */
export function stepWorkQuery(entryId: string) {
  return queryOptions({
    queryKey: [...ENTITIES, "step-work", entryId],
    queryFn: async ({ signal }) => {
      const items: StepWork[] = [];
      const refs: Record<string, Ref> = {};
      let cursor: string | null | undefined;
      do {
        const page = unwrap(
          await iki.GET("/api/v1/notebook-entries/{ref}/step-work", {
            params: {
              path: { ref: entryId },
              query: { limit: 100, ...(cursor ? { cursor } : {}) },
            },
            signal,
          }),
        );
        items.push(...page.items);
        Object.assign(refs, page.refs);
        cursor = page.next_cursor;
      } while (cursor);
      return { items, refs };
    },
  });
}

interface Bench {
  entity: Entity;
  types: EntityType[];
  items: StepWork[];
  refs: Record<string, Ref>;
  /** The entry being written, whose Editors work from its steps. */
  controller: DraftController | undefined;
}

const BenchContext = createContext<Bench | null>(null);

/** Gives the entry's steps what they did, and, to an Editor writing it, their menu. */
export function StepWorkProvider({
  entity,
  types,
  steps,
  controller,
  children,
}: {
  entity: Entity;
  types: EntityType[];
  /** Whether its document has steps: only then is what they did read. */
  steps: boolean;
  controller?: DraftController | undefined;
  children: ReactNode;
}) {
  // Refreshed after writes (a request's samples marked at the service, say), inside the
  // entry's steps, above what can be pressed: as it was while a press is on (steady.ts).
  const work = useSteady(useQuery({ ...stepWorkQuery(entity.id), enabled: steps }).data);
  // Typing changes the editor's children without changing what its steps did.
  const bench = useMemo(
    () => ({ entity, types, items: work?.items ?? [], refs: work?.refs ?? {}, controller }),
    [entity, types, work, controller],
  );
  return <BenchContext.Provider value={bench}>{children}</BenchContext.Provider>;
}

type LineState = Schemas["RequestLineOut"]["state"];

const UNREADABLE: Record<StepWork["kind"], string> = {
  draw: "Drew stock",
  run: "Started an analysis",
  batch: "Started analyses",
  request: "Sent samples on a request",
};

function when(value: string): string {
  return new Date(value).toLocaleString("en-GB", { dateStyle: "medium", timeStyle: "short" });
}

function WorkLine({ work, refs }: { work: StepWork; refs: Record<string, Ref> }) {
  const by = `${work.user.name}${work.agent ? `, through ${work.agent.name}` : ""}`;
  const stamp = (
    <span className="muted">
      {" "}
      · {by}, <time dateTime={work.created_at}>{when(work.created_at)}</time>
    </span>
  );
  if (work.draw) {
    const record = work.draw.record === "unreadable" ? undefined : refs[work.draw.record];
    return (
      <li>
        Drew {work.draw.amount} {work.draw.unit_symbol} from{" "}
        {record ? (
          <Link to="/entities/$ref/" params={{ ref: record.hrid }}>
            {record.hrid}
          </Link>
        ) : (
          "a record you can’t read"
        )}
        {work.draw.purpose === "qa_sampling" ? " for QA sampling" : ""}
        {stamp}
      </li>
    );
  }
  if (work.run) {
    // A run the work was imported without stays where it was done, with no page here.
    return (
      <li>
        Started{" "}
        {work.run.at ? (
          `${work.run.hrid} at ${work.run.at}`
        ) : (
          <Link to="/runs/$ref/" params={{ ref: work.run.hrid }}>
            {work.run.hrid}
          </Link>
        )}
        : {RUN_STATUS[work.run.status]}
        {stamp}
      </li>
    );
  }
  if (work.request) {
    const sent = work.request;
    const states = Object.entries(sent.counts)
      .filter(([, n]) => n > 0)
      .map(([state, n]) => `${String(n)} ${REQUEST_LINE_STATE[state as LineState].toLowerCase()}`);
    return (
      <li>
        Sent{" "}
        <Link to="/entities/$ref/" params={{ ref: sent.hrid }}>
          {sent.hrid}
        </Link>{" "}
        to {sent.service.name}
        {states.length ? `: ${states.join(", ")}` : ""}
        {stamp}
      </li>
    );
  }
  if (work.batch) {
    return (
      <li>
        Started{" "}
        {work.batch.at ? (
          `${work.batch.hrid} at ${work.batch.at}`
        ) : (
          <Link to="/batches/$ref/" params={{ ref: work.batch.hrid }}>
            {work.batch.hrid}
          </Link>
        )}
        , {work.batch.size} runs{stamp}
      </li>
    );
  }
  return (
    <li>
      {UNREADABLE[work.kind]} you can’t read{stamp}
    </li>
  );
}

/** What a step did, and to an Editor writing the entry, its menu. Nothing outside an entry. */
export function StepWork({ blockId, instruction }: { blockId: string; instruction: string }) {
  const bench = useContext(BenchContext);
  const id = useId();
  if (!bench) return null;
  const done = bench.items.filter((w) => w.step === blockId);
  const short = instruction.length > 60 ? `${instruction.slice(0, 59)}…` : instruction;
  return (
    <div className="nb-step-work">
      {done.length ? (
        <>
          <p className="nb-step-work-title" id={`${id}-title`}>
            Done for this step
          </p>
          <ul className="nb-step-work-list" aria-labelledby={`${id}-title`}>
            {done.map((w) => (
              <WorkLine key={w.id} work={w} refs={bench.refs} />
            ))}
          </ul>
        </>
      ) : null}
      {bench.controller && bench.entity.can.edit ? (
        <BenchMenu bench={bench} blockId={blockId} instruction={instruction} short={short} />
      ) : null}
    </div>
  );
}

function BenchMenu({
  bench,
  blockId,
  instruction,
  short,
}: {
  bench: Bench;
  blockId: string;
  instruction: string;
  short: string;
}) {
  const navigate = useNavigate();
  const [drawing, setDrawing] = useState(false);
  const project = bench.entity.owner_project;
  // Requests that send samples: with one, its form; with several, a choice first.
  const sending = bench.types.filter(
    (t) => !t.abstract && !t.detached && Boolean(t.request?.materials?.length),
  );
  return (
    <>
      <MenuTrigger>
        <AriaButton className="button button-quiet" aria-label={`Bench work: ${short}`}>
          Bench work
          <svg className="icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
            <path d="m6 9 6 6 6-6" />
          </svg>
        </AriaButton>
        <Popover className="menu-popover" placement="bottom start">
          <Menu
            className="menu"
            aria-label={`Bench work: ${short}`}
            onAction={(key) => {
              if (key === "draw") setDrawing(true);
              if (key === "run" && project) {
                void navigate({
                  to: "/projects/$slug/runs/new/",
                  params: { slug: project.slug },
                  search: { entry: bench.entity.hrid, step: blockId, stepKey: newRowId() },
                });
              }
              if (key === "send" && project) {
                const only = sending.length === 1 ? sending[0]?.name : undefined;
                void navigate({
                  to: "/projects/$slug/entities/new/",
                  params: { slug: project.slug },
                  search: {
                    ...(only ? { type: only } : {}),
                    entry: bench.entity.hrid,
                    step: blockId,
                    stepKey: newRowId(),
                  },
                });
              }
            }}
          >
            <MenuItem id="draw" className="menu-item">
              Draw stock…
            </MenuItem>
            <MenuItem id="run" className="menu-item">
              Run an analysis…
            </MenuItem>
            {sending.length ? (
              <MenuItem id="send" className="menu-item">
                Send samples to a service…
              </MenuItem>
            ) : null}
          </Menu>
        </Popover>
      </MenuTrigger>
      {drawing ? (
        <StepDraw
          bench={bench}
          blockId={blockId}
          instruction={instruction}
          onClose={() => {
            setDrawing(false);
          }}
        />
      ) : null}
    </>
  );
}

/** Drawing stock for a step: the record first, then its ordinary draw, into the entry. */
function StepDraw({
  bench,
  blockId,
  instruction,
  onClose,
}: {
  bench: Bench;
  blockId: string;
  instruction: string;
  onClose: () => void;
}) {
  const client = useQueryClient();
  const [picked, setPicked] = useState<Picked | null>(null);
  const [chosen, setChosen] = useState<Picked | null>(null);
  // One key for this draw, however many times it's sent from this dialog.
  const [key] = useState(newRowId);
  const record = useQuery({ ...entityQuery(chosen?.id ?? ""), enabled: Boolean(chosen) });
  const kept = bench.types.filter((t) => t.amount).map((t) => t.name);
  const type = record.data ? bench.types.find((t) => t.name === record.data.type) : undefined;
  const controller = bench.controller;
  if (chosen && record.data && type?.amount && controller) {
    const kind = type.amount;
    return (
      <AmountDialog
        entity={record.data}
        kept={kind}
        types={bench.types}
        confirmDraw={!!type.storage?.confirm.includes("draw")}
        datesJudged={judgesDates(type)}
        aliquotType={bench.types.find((t) => t.name === (kind.aliquots ?? type.name))}
        doing="draw"
        step={{
          entry: { id: bench.entity.id, hrid: bench.entity.hrid },
          blockId,
          key,
          instruction,
          send: (draw) =>
            controller.inTurn(async () => {
              const made = await draw();
              await controller.refresh();
              await client.invalidateQueries({ queryKey: stepWorkQuery(bench.entity.id).queryKey });
              return made;
            }),
        }}
        onClose={onClose}
      />
    );
  }
  const noAmount = chosen && record.data && !type?.amount;
  return (
    <ConfirmDialog
      isOpen
      title="Draw stock for this step"
      confirmLabel="Continue"
      confirmVariant="primary"
      confirmDisabled={!picked}
      busy={Boolean(chosen) && record.isPending}
      onCancel={onClose}
      onConfirm={() => {
        setChosen(picked);
      }}
    >
      <p className="muted">For the step “{instruction}”.</p>
      <RecordPicker
        label="Draw from"
        to={kept}
        types={bench.types}
        value={picked}
        projectId={bench.entity.owner_project?.id ?? ""}
        onChange={(next) => {
          setPicked(next);
          setChosen(null);
        }}
        error={
          noAmount
            ? `${chosen.hrid} has no amount to draw from. Choose a tube, lot or sample that has one.`
            : record.error
              ? "That record couldn’t be read. Choose another."
              : undefined
        }
        help="The tube, lot or sample the stock comes from."
      />
      {chosen && record.isPending ? <Loading label="Reading the record…" /> : null}
    </ConfirmDialog>
  );
}
