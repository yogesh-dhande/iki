/**
 * Each sample a request sent, on a line of its own (ADR 0335): where it travelled (alone, or
 * at a position of a box or rack, as that held it when it was sent), where it is at the
 * service, and the results released for it. Both sides read the lines on the request; the
 * service's Editors mark them received by hand (material a receipt doesn't receive), rejected,
 * in progress or failed. A sample's own page lists the requests it went on.
 */

import { unwrap, type Schemas } from "@ikisci/sdk";
import {
  infiniteQueryOptions,
  queryOptions,
  useInfiniteQuery,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { memo, useCallback, useId, useMemo, useState } from "react";

import { iki, problemOf, useApiMutation } from "../api";
import { ENTITIES, type Entity, type EntityType } from "../entities";
import { REQUEST_LINE_STATE } from "../status-words";
import { useSteady } from "../steady";
import {
  Button,
  ConfirmDialog,
  Loading,
  ProblemAlert,
  RelativeTime,
  TextField,
  useMessages,
} from "../ui";

type Line = Schemas["RequestLineOut"];
type LineState = Line["state"];
type Settable = Schemas["RequestLinePage"]["can_set"][number];
type Ref = Schemas["RefOut"];
type SentIn = Schemas["SentInOut"];

/** What the service sets, and from where: as the server allows. */
const FROM: Record<Settable, readonly LineState[]> = {
  received: ["expected"],
  rejected: ["expected", "received"],
  in_progress: ["received"],
  failed: ["received", "in_progress"],
};

const ACTIONS: readonly {
  state: Settable;
  text: string;
  /** Why it's unavailable for what's chosen. */
  needs: string;
}[] = [
  {
    state: "received",
    text: "Mark received",
    needs: "Only expected samples that don’t come with a receipt are marked received by hand.",
  },
  { state: "in_progress", text: "Start work", needs: "Only received samples can start." },
  {
    state: "rejected",
    text: "Reject…",
    needs: "Only expected or received samples can be rejected.",
  },
  {
    state: "failed",
    text: "Mark failed…",
    needs: "Only received samples, or those in progress, can fail.",
  },
];

const EXPLAINED: ReadonlySet<Settable> = new Set(["rejected", "failed"]);

/** Whether a record has sample lines: a request of a type that sends material, once it's
 * sent. Its page draws them, and reads them as soon as the record says so (entity.tsx). */
export function hasLines(
  type: Pick<EntityType, "request"> | null | undefined,
  entity: Pick<Entity, "request">,
): boolean {
  return Boolean(type?.request?.materials?.length && entity.request?.submitted);
}

export function requestLinesQuery(ref: string) {
  return infiniteQueryOptions({
    queryKey: [...ENTITIES, "request-lines", ref],
    initialPageParam: undefined as string | undefined,
    queryFn: async ({ pageParam, signal }) =>
      unwrap(
        await iki.GET("/api/v1/entities/{ref}/request/lines", {
          params: {
            path: { ref },
            query: { limit: 100, ...(pageParam ? { cursor: pageParam } : {}) },
          },
          signal,
        }),
      ),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
}

/** Every request a record went on that the reader can read, newest first. */
export function sentInQuery(ref: string) {
  return queryOptions({
    queryKey: [...ENTITIES, "sent-in", ref],
    queryFn: async ({ signal }) => {
      const items: SentIn[] = [];
      const refs: Record<string, Ref> = {};
      let cursor: string | null | undefined;
      do {
        const page = unwrap(
          await iki.GET("/api/v1/entities/{ref}/request-lines", {
            params: { path: { ref }, query: { limit: 100, ...(cursor ? { cursor } : {}) } },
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

function RecordName({
  id,
  refs,
  unread,
}: {
  id: string;
  refs: Record<string, Ref>;
  unread: string;
}) {
  const ref = refs[id];
  if (!ref) return <span className="muted">{unread}</span>;
  return (
    <Link to="/entities/$ref/" params={{ ref: ref.hrid }}>
      {ref.hrid}
      {ref.title !== ref.hrid ? ` · ${ref.title}` : ""}
    </Link>
  );
}

function Results({ line, refs }: { line: Line; refs: Record<string, Ref> }) {
  if (!line.results.length) return <span className="muted">None yet</span>;
  return (
    <ul className="value-list" aria-label="Its results">
      {line.results.map((r, i) => {
        const ref = refs[r.result];
        return (
          <li key={ref ? r.result : `unreadable-${String(i)}`}>
            {ref ? (
              <Link to="/entities/$ref/" params={{ ref: ref.hrid }}>
                {ref.hrid}
              </Link>
            ) : (
              <span className="muted">A result you can’t open</span>
            )}
          </li>
        );
      })}
    </ul>
  );
}

function SentAs({ line, refs }: { line: Line; refs: Record<string, Ref> }) {
  if (line.container === null) return <span className="muted">On its own</span>;
  const container = refs[line.container];
  const name = container?.hrid ?? "A container you can’t open";
  return (
    <>
      {container ? (
        <Link to="/entities/$ref/" params={{ ref: container.hrid }}>
          {name}
        </Link>
      ) : (
        <span className="muted">{name}</span>
      )}
      {line.position ? `, ${line.position}` : ""}
    </>
  );
}

function StateText({ line }: { line: Pick<Line, "state" | "reason"> }) {
  return (
    <>
      <span className={`line-state line-state-${line.state}`}>
        {REQUEST_LINE_STATE[line.state]}
      </span>
      {line.reason ? <span className="line-reason muted">{line.reason}</span> : null}
    </>
  );
}

/** One sample's line. Memoised, as a page has 100 of them, each with links: choosing one, or a
 * press anywhere on the page (useSteady), draws only the lines it changes. */
const LineRow = memo(function LineRow({
  line,
  refs,
  serving,
  chosen,
  onChoose,
}: {
  line: Line;
  refs: Record<string, Ref>;
  serving: boolean;
  chosen: boolean;
  onChoose: (line: string, on: boolean) => void;
}) {
  const name = refs[line.sample]?.hrid ?? `sample ${String(line.number)}`;
  return (
    <tr>
      {serving ? (
        <td>
          <input
            type="checkbox"
            className="line-pick"
            aria-label={`Choose ${name}`}
            checked={chosen}
            onChange={(event) => {
              onChoose(line.id, event.target.checked);
            }}
          />
        </td>
      ) : null}
      <td>{line.number}</td>
      <th scope="row">
        <RecordName id={line.sample} refs={refs} unread="A sample you can’t open" />
      </th>
      <td>
        <SentAs line={line} refs={refs} />
      </td>
      <td>
        <StateText line={line} />
        <span className="muted line-when">
          {" · "}
          <RelativeTime value={line.updated_at} />
        </span>
      </td>
      <td>
        <Results line={line} refs={refs} />
      </td>
    </tr>
  );
});

function tally(counts: Record<string, number>, total: number): string {
  const parts = (Object.keys(REQUEST_LINE_STATE) as LineState[])
    .filter((s) => (counts[s] ?? 0) > 0)
    .map((s) => `${String(counts[s] ?? 0)} ${REQUEST_LINE_STATE[s].toLowerCase()}`);
  return `${String(total)} sample${total === 1 ? "" : "s"}: ${parts.join(", ")}.`;
}

/** The request's samples, each on its line, on the request's page once it's sent. */
export function RequestLines({ entity }: { entity: Entity }) {
  const id = useId();
  const lines = useInfiniteQuery(requestLinesQuery(entity.id));
  const [chosen, setChosen] = useState<ReadonlySet<string>>(new Set());
  const [asking, setAsking] = useState<Settable | null>(null);
  // What's being sent: the choice is spent as it's sent, so a sample chosen while the
  // change is saved stays chosen once it's saved.
  const [sending, setSending] = useState<number | null>(null);
  const [reason, setReason] = useState("");
  const client = useQueryClient();
  const { say } = useMessages();
  const set = useApiMutation(
    async ({ state, why, these }: { state: Settable; why: string; these: readonly Line[] }) =>
      unwrap(
        await iki.POST("/api/v1/entities/{ref}/request/lines/state", {
          params: { path: { ref: entity.id } },
          body: {
            state,
            reason: why,
            lines: these.map((l) => ({ id: l.id, revision: l.revision })),
          },
        }),
      ),
  );
  // A refresh can change a row's height (a reason under its state) or the tally's, above
  // rows that can be pressed: drawn as it was while a press is on, and as it came once
  // it's let go, so no box moves under a press (steady.ts).
  const steady = useSteady(lines.data);
  const pages = steady?.pages ?? [];
  // The same while the lines are, so a line drawn from them needn't be drawn again.
  const refs = useMemo(
    () => Object.assign({}, ...(steady?.pages ?? []).map((p) => p.refs)) as Record<string, Ref>,
    [steady],
  );
  // From what's chosen when it's drawn next, not when this was: a box pressed as a change is
  // sent, or as its refresh is drawn, isn't lost.
  const toggle = useCallback((line: string, on: boolean) => {
    setChosen((now) => {
      const next = new Set(now);
      if (on) next.add(line);
      else next.delete(line);
      return next;
    });
  }, []);
  const items = pages.flatMap((p) => p.items);
  const first = pages[0];
  if (lines.error) {
    return (
      <section className="card" aria-labelledby={`${id}-title`}>
        <h2 className="section-title" id={`${id}-title`}>
          Samples
        </h2>
        <ProblemAlert problem={problemOf(lines.error)} />
      </section>
    );
  }
  if (!first) return <Loading label="Finding its samples…" />;
  if (items.length === 0 && !lines.hasNextPage) return null;
  const total = Object.values(first.counts).reduce((a, b) => a + b, 0);
  const fromStep = first.from_step;
  const fromEntry = fromStep ? refs[fromStep.entry] : undefined;
  const serving = first.can_set.length > 0;
  const picked = items.filter((l) => chosen.has(l.id));
  const fits = (state: Settable) =>
    picked.length > 0 &&
    picked.every((l) => FROM[state].includes(l.state) && !(state === "received" && l.by_receipt));
  const apply = (state: Settable, why: string) => {
    const these = picked;
    setSending(these.length);
    setChosen(new Set());
    set.mutate(
      { state, why, these },
      {
        onError: () => {
          setSending(null);
          // Refused: what was chosen is chosen again, unless something else was since.
          setChosen((now) => (now.size ? now : new Set(these.map((l) => l.id))));
        },
        onSuccess: (done) => {
          void client.invalidateQueries({ queryKey: requestLinesQuery(entity.id).queryKey });
          setSending(null);
          // Only a change asked for in the dialog closes it: one made from the toolbar
          // leaves a dialog opened since as it is, with what's typed in it.
          if (EXPLAINED.has(state)) {
            setAsking(null);
            setReason("");
          }
          say(
            `${REQUEST_LINE_STATE[state]}: ${String(done.lines.length)} sample${done.lines.length === 1 ? "" : "s"}.`,
          );
        },
      },
    );
  };
  const action = ACTIONS.find((a) => a.state === asking);
  const count = sending ?? picked.length;
  return (
    <section className="card" aria-labelledby={`${id}-title`}>
      <h2 className="section-title" id={`${id}-title`}>
        Samples
      </h2>
      <p className="muted">{tally(first.counts, total)}</p>
      {fromStep && fromEntry ? (
        <p>
          Sent from {fromStep.instruction ? `the step “${fromStep.instruction}” in ` : "a step of "}
          <Link to="/entities/$ref/" params={{ ref: fromEntry.hrid }}>
            {fromEntry.hrid}
          </Link>
          .
        </p>
      ) : null}
      {serving ? (
        <div
          className="toolbar toolbar-compact"
          role="group"
          aria-label="Set where the chosen samples are"
        >
          {ACTIONS.filter((a) => first.can_set.includes(a.state)).map((a) => {
            const ok = fits(a.state);
            const why = `${id}-${a.state}-why`;
            return (
              <span key={a.state}>
                <Button
                  disabled={!ok}
                  describedBy={ok ? undefined : why}
                  {...(a.state === "rejected" || a.state === "failed"
                    ? { variant: "danger" as const }
                    : {})}
                  onClick={() => {
                    if (EXPLAINED.has(a.state)) {
                      setReason("");
                      setAsking(a.state);
                    } else apply(a.state, "");
                  }}
                >
                  {a.text}
                </Button>
                {ok ? null : (
                  <span id={why} className="visually-hidden">
                    {picked.length ? a.needs : "Choose samples first."}
                  </span>
                )}
              </span>
            );
          })}
        </div>
      ) : null}
      {set.error && !asking ? <ProblemAlert problem={problemOf(set.error)} /> : null}
      <div className="table-scroll">
        <table className="table request-lines">
          <caption className="visually-hidden">Each sample it sent</caption>
          <thead>
            <tr>
              {serving ? (
                <th scope="col">
                  <span className="visually-hidden">Chosen</span>
                </th>
              ) : null}
              <th scope="col">#</th>
              <th scope="col">Sample</th>
              <th scope="col">Sent in</th>
              <th scope="col">Where it is</th>
              <th scope="col">Results</th>
            </tr>
          </thead>
          <tbody>
            {items.map((line) => (
              <LineRow
                key={line.id}
                line={line}
                refs={refs}
                serving={serving}
                chosen={chosen.has(line.id)}
                onChoose={toggle}
              />
            ))}
          </tbody>
        </table>
      </div>
      {lines.hasNextPage ? (
        <div className="actions">
          <Button
            busy={lines.isFetchingNextPage}
            busyText="Loading…"
            onClick={() => void lines.fetchNextPage()}
          >
            Show more samples
          </Button>
        </div>
      ) : null}
      <ConfirmDialog
        isOpen={asking !== null}
        title={
          asking === "rejected"
            ? `Reject ${String(count)} sample${count === 1 ? "" : "s"}`
            : `Mark ${String(count)} sample${count === 1 ? "" : "s"} failed`
        }
        confirmLabel={action?.text.replace("…", "") ?? "Save"}
        confirmVariant="danger"
        confirmDisabled={!reason.trim()}
        busy={set.isPending}
        problem={set.error ? problemOf(set.error) : undefined}
        onCancel={() => {
          setAsking(null);
          setReason("");
          set.reset();
        }}
        onConfirm={() => {
          if (asking) apply(asking, reason.trim());
        }}
      >
        <p>
          {asking === "rejected"
            ? "The project that sent them sees that they were rejected, and why. It can send them again in a new request."
            : "The project that sent them sees that the work failed, and why. It can send them again in a new request."}
        </p>
        <TextField
          label="Why"
          value={reason}
          onChange={setReason}
          maxLength={2000}
          multiline
          help="Kept with each sample’s line, for both projects."
        />
      </ConfirmDialog>
    </section>
  );
}

/** "Sent to services" on a record's page: the requests it went on, and where it is in each. */
export function SentInCard({
  recordId,
  first,
}: {
  recordId: string;
  /** The first page, from the record's Overview. */
  first: Schemas["SentInPage"] | undefined;
}) {
  const id = useId();
  const [all, setAll] = useState(false);
  const rest = useQuery({ ...sentInQuery(recordId), enabled: all });
  // Refreshed as the record's page is, above the rail's other cards: as it was while a
  // press is on, so nothing below moves under it (steady.ts).
  const page = useSteady(first);
  const more = useSteady(rest.data);
  if (!page || page.items.length === 0) return null;
  const shown: { items: readonly SentIn[]; refs: Record<string, Ref> } =
    all && more ? more : { items: page.items, refs: page.refs ?? {} };
  return (
    <section className="card rail-card" aria-labelledby={`${id}-title`}>
      <h2 className="section-title" id={`${id}-title`}>
        Sent to services
      </h2>
      <ul className="rail-links">
        {shown.items.map((line) => (
          <li key={line.id}>
            <RecordName id={line.request} refs={shown.refs} unread="A request you can’t open" />
            <span className="rail-link-note muted">
              To {line.service.name}
              {line.position ? `, at ${line.position}` : ""}: <StateText line={line} />
            </span>
            {line.results.length ? <Results line={line} refs={shown.refs} /> : null}
          </li>
        ))}
      </ul>
      {page.next_cursor && !(all && more) ? (
        <Button
          variant="quiet"
          busy={all && rest.isPending}
          busyText="Reading them…"
          label="Show all the requests it went on"
          onClick={() => {
            setAll(true);
          }}
        >
          Show all
        </Button>
      ) : null}
      {rest.error ? <p className="muted">Couldn’t read the rest. Try again in a moment.</p> : null}
    </section>
  );
}
