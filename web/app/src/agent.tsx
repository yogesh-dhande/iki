/**
 * The agent that acted for a person (ADR 0072): "Ada Lovelace, through Claude
 * Code", and in a record's summary, what Iki knows of it and what it says of
 * itself.
 */

import type { Schemas } from "@ikisci/sdk";
import type { ReactNode } from "react";

import { RelativeTime } from "./ui";

export type Agent = Schemas["AgentOut"];

/** ", through Claude Code". Nothing when no agent acted. */
export function Through({ agent }: { agent: Agent | null | undefined }) {
  return agent ? <>, through {agent.name}</> : null;
}

/** A summary's rows about the agent: its client and grant, its MCP session, and what it
 * says it is, labelled as its own word. Nothing when no agent acted. */
export function AgentRows({ agent }: { agent: Agent | null | undefined }) {
  if (!agent) return null;
  return (
    <>
      <dt>Agent</dt>
      <dd>
        {agent.name}
        {agent.client_id ? (
          <>
            {" "}
            (client <code>{agent.client_id}</code>)
          </>
        ) : null}
        {agent.grant ? (
          <>
            , grant <code>{agent.grant}</code>
          </>
        ) : null}
      </dd>
      {agent.mcp_session ? (
        <>
          <dt>MCP session</dt>
          <dd>
            <code>{agent.mcp_session}</code>
          </dd>
        </>
      ) : null}
      {agent.reported.software || agent.reported.model ? (
        <>
          <dt>Says it is</dt>
          <dd>
            {[agent.reported.software, agent.reported.model].filter(Boolean).join(", ")}{" "}
            <span className="muted">(as the agent reports it)</span>
          </dd>
        </>
      ) : null}
    </>
  );
}

/**
 * For work an agent started through a person's grant that was revoked or narrowed since
 * (ADR 0072): which, and when. `children` says what stays and what doesn't start.
 */
export function GrantRestrictionNote({
  restriction,
  agent,
  person,
  since,
  children,
}: {
  restriction: Schemas["GrantRestrictionOut"];
  agent: Agent | null | undefined;
  person: Schemas["PersonRef"];
  /** What the narrowed grant allows less than: "when this run was requested". */
  since: string;
  children: ReactNode;
}) {
  const how = restriction.narrowed ? "narrowed" : "revoked";
  return (
    <div className="alert alert-warning" role="status">
      <p className="alert-title">Grant {how}</p>
      <p>
        {person.name}’s grant to {agent?.name ?? "its agent"} was {how}{" "}
        <RelativeTime value={restriction.at} />
        {restriction.narrowed ? `, so it allows less than ${since}` : ""}. {children}
      </p>
    </div>
  );
}

/** "Ada Lovelace through Claude": whom what an agent recorded is attributed to. */
export function underAgent(person: Schemas["PersonRef"], agent: Agent | null | undefined): string {
  return agent ? `${person.name} through ${agent.name}` : person.name;
}
