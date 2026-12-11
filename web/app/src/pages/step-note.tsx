/**
 * The notebook entry's step a form's work is done from (ADR 0335): a run launched from it, or
 * a request sent from it. The form's address names the entry, the step and the key that
 * records the work against the step once.
 */

import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import type { ReactNode } from "react";

import { entityQuery } from "../entities";

/** A notebook entry's step some work is done from, from a form's address. */
export interface FromStep {
  entry: string;
  blockId: string;
  key: string;
}

/** The step a form's work is for, from its address: all of it, or none. */
export function fromStep(search: {
  entry?: string | undefined;
  step?: string | undefined;
  stepKey?: string | undefined;
}): FromStep | undefined {
  return search.entry && search.step && search.stepKey
    ? { entry: search.entry, blockId: search.step, key: search.stepKey }
    : undefined;
}

/** Which step of which entry a form's work is for, and what that means. */
export function StepNote({ step, children }: { step: FromStep; children: ReactNode }) {
  const entry = useQuery(entityQuery(step.entry)).data;
  const body = (entry?.values["body"] ?? []) as {
    kind: string;
    block_id?: string;
    instruction?: string;
  }[];
  const instruction = body.find(
    (b) => b.kind === "step" && b.block_id === step.blockId,
  )?.instruction;
  return (
    <div className="alert alert-info" role="note">
      <p>
        For {instruction ? <>the step “{instruction}” in </> : "a step of "}
        <Link to="/entities/$ref/" params={{ ref: step.entry }}>
          {step.entry}
        </Link>
        . {children}
      </p>
    </div>
  );
}
