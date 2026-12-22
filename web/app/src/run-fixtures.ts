/** Actions, runs and attempts for the run pages' tests. */

import type { Schemas } from "@ikisci/sdk";

import { field, KINASE } from "./entity-fixtures";
import { RUN_STATUS as STATUS, STEP_STATE } from "./status-words";
import { ME } from "./test-server";

function statusInfo(name: Schemas["RunStatus"]): Schemas["StatusWording"] {
  return { name, label: STATUS[name], description: `The run is ${STATUS[name].toLowerCase()}.` };
}

/** A workflow step's state as the server words it. */
export function stepInfo(name: Schemas["StepState"]): Schemas["StatusWording"] {
  const label = STEP_STATE[name];
  return { name, label, description: `The step is ${label.toLowerCase()}.` };
}

export const RUN_ID = "00000000-0000-7000-8000-0000000000r1";

export function run(overrides: Partial<Schemas["RunOut"]> = {}): Schemas["RunOut"] {
  return {
    id: RUN_ID,
    hrid: "RUN-000001",
    action: "iki/protein.compute_properties",
    plugin_version: "1.2.0",
    plugin_sha: "",
    project: KINASE.id,
    requested_by: { id: ME.id, name: ME.name },
    via: "web",
    client: "",
    agent: null,
    approval: null,
    reason: "",
    batch: null,
    workflow_run: null,
    trigger: null,
    tier: "backend",
    environment: "sequence-tools",
    labels: [],
    params: { ph: 7.4 },
    settings: {},
    network: [],
    files: {},
    inputs: [
      {
        name: "protein",
        entity: "00000000-0000-7000-8000-00000000e001",
        hrid: "PRT-000001",
        revision: 2,
      },
    ],
    included: [],
    status: "running",
    status_info: statusInfo(overrides.status ?? "running"),
    attempts: 1,
    created_at: "2026-03-14T09:00:00Z",
    started_at: "2026-03-14T09:00:05Z",
    finished_at: null,
    cancel_requested_at: null,
    error: null,
    effects: [],
    effects_next_cursor: null,
    effect_counts: { created: 0, updated: 0, reused: 0 },
    metrics: {},
    messages: [],
    waiting: null,
    waiting_for_scan: null,
    needs_worker: null,
    seed: 1234567,
    reused: false,
    reused_from: null,
    reproduces: null,
    follows: null,
    reproduction: null,
    imported: null,
    can: { cancel: true, reproduce: false, run_again: false },
    cost: null,
    apis: [],
    consent: null,
    park: null,
    ...overrides,
  };
}

/** An agent acting for the person, through their grant, in an MCP session. */
export const AGENT: Schemas["AgentOut"] = {
  client_id: "c-81f3",
  name: "Claude",
  grant: "00000000-0000-7000-8000-0000000000g1",
  mcp_session: "5e55",
  reported: { software: "claude-code 2.1", model: "claude-opus-5-5" },
};

/** A request an agent made for `run`, waiting for the person who signed it in. */
export function approval(
  overrides: Partial<Schemas["RunApprovalOut"]> = {},
): Schemas["RunApprovalOut"] {
  return {
    id: "00000000-0000-7000-8000-0000000000a1",
    state: "pending",
    client: "Claude",
    agent: AGENT,
    trigger: null,
    requested_by: { id: ME.id, name: ME.name },
    decider: { id: ME.id, name: ME.name },
    created_at: "2026-03-14T09:00:00Z",
    expires_at: "2026-03-21T09:00:00Z",
    decided_by: null,
    decided_at: null,
    note: "",
    runs: [{ id: RUN_ID, hrid: "RUN-000001" }],
    can: { decide: true },
    consent: [],
    ...overrides,
  };
}

export function attempt(
  overrides: Partial<Schemas["RunAttemptOut"]> = {},
): Schemas["RunAttemptOut"] {
  return {
    attempt: 1,
    state: "running",
    worker: "pod-7",
    worker_labels: [],
    environment_build: "sha256:4f2a9c1e7b3d5a6f8e9d0c1b2a3f4e5d",
    template: "",
    queued_at: "2026-03-14T09:00:00Z",
    started_at: "2026-03-14T09:00:05Z",
    finished_at: null,
    progress: 0.25,
    progress_message: "Weighing",
    log_size: 6,
    error: null,
    network: [],
    secrets: [],
    volumes: {},
    pack: null,
    slurm: null,
    scan_wait: null,
    bulk_import: null,
    checkpoint: null,
    resumed_from: null,
    ...overrides,
  };
}

export const BATCH_ID = "00000000-0000-7000-8000-0000000000b1";

/** BAT-000001: iki/protein.compute_properties on three proteins, one done, one going. */
export function batch(overrides: Partial<Schemas["BatchOut"]> = {}): Schemas["BatchOut"] {
  return {
    id: BATCH_ID,
    hrid: "BAT-000001",
    action: "iki/protein.compute_properties",
    project: KINASE.id,
    requested_by: { id: ME.id, name: ME.name },
    via: "web",
    client: "",
    agent: null,
    reason: "Weights for the kinase panel",
    each: "protein",
    size: 3,
    statuses: { succeeded: 1, running: 2 },
    created_at: "2026-03-14T09:00:00Z",
    finished_at: null,
    can: { cancel: true },
    ...overrides,
  };
}

export const ACTION = {
  name: "iki/protein.compute_properties",
  plugin: "iki/protein",
  label: "Compute properties",
  description: null,
  tier: "backend",
  environment: "sequence-tools",
  labels: [],
  inputs: [
    {
      name: "protein",
      label: "Protein",
      description: null,
      type: "iki/protein.Protein",
      cardinality: "one",
      max: null,
      optional: false,
      from_project: false,
    },
  ],
  params: [
    {
      ...field({ name: "ph", label: "pH", type: "float" }),
      default: 7,
      min: 0,
      max: 14,
      min_length: null,
      max_length: null,
      pattern: null,
    },
  ],
  params_schema: {
    type: "object",
    properties: {
      ph: {
        anyOf: [{ type: "number", minimum: 0, maximum: 14 }, { type: "null" }],
        title: "pH",
        default: 7,
      },
    },
    required: [],
    additionalProperties: false,
  },
  has_launch_checks: false,
  creates: [],
  updates: [],
  metrics: [],
  deterministic: true,
  network: [],
  secrets: [],
  timeout: 600,
  batchable: 1,
  available: true,
  unavailable_reason: null,
  needs: "editor",
  estimate: null,
  apis: [],
} satisfies Schemas["ActionOut"];

export const WEIGH_ACTION = {
  ...ACTION,
  name: "acme/weighing.compute_properties",
  plugin: "acme/weighing",
};

/** acme/weighing.weigh_twice: no inputs to choose here, only the pH, and an approval. */
export const WORKFLOW = {
  name: "acme/weighing.weigh_twice",
  plugin: WEIGH_ACTION.plugin,
  label: "Weigh twice",
  description: "Weighs, then weighs again once someone has checked.",
  inputs: [],
  updates: [],
  params: ACTION.params,
  params_schema: ACTION.params_schema,
  steps: [
    {
      id: "first",
      label: "First",
      action: WEIGH_ACTION.name,
      inputs: {},
      params: { ph: "$params.ph" },
      after: [],
      each: null,
      when: [],
      approval: null,
    },
    {
      id: "second",
      label: "Second",
      action: WEIGH_ACTION.name,
      inputs: {},
      params: {},
      after: ["first"],
      each: null,
      when: [],
      approval: { role: "runner", approver: "a Runner or above", instructions: "" },
    },
  ],
  tiers: ["backend"],
  available: true,
  unavailable_reason: null,
  apis: [],
} satisfies Schemas["WorkflowOut"];

export const WORKFLOW_ID = "00000000-0000-7000-8000-0000000000w1";

/** WF-000001: acme/protein_translation.translate_and_characterize, a lab's workflow of
 * iki/protein's actions (ADR 0298): translated, characterizing. */
export function workflowRun(
  overrides: Partial<Schemas["WorkflowRunOut"]> = {},
): Schemas["WorkflowRunOut"] {
  return {
    id: WORKFLOW_ID,
    hrid: "WF-000001",
    workflow: "acme/protein_translation.translate_and_characterize",
    label: "Translate and characterize",
    plugin_version: "1.2.0",
    project: KINASE.id,
    requested_by: { id: ME.id, name: ME.name },
    via: "web",
    client: "",
    agent: null,
    reason: "The kinase panel",
    inputs: [
      {
        name: "sequence",
        entity: "00000000-0000-7000-8000-00000000d001",
        hrid: "DNA-000001",
        revision: 1,
      },
    ],
    params: { frame: 1 },
    status: "running",
    status_info: statusInfo(overrides.status ?? "running"),
    steps: [
      {
        id: "translate",
        label: "Translate",
        action: "iki/protein.translate",
        after: [],
        each: null,
        when: [],
        approval: null,
        approval_requested_at: null,
        approval_expires_at: null,
        decision: null,
        carried_from: null,
        can: { decide: false },
        state: "succeeded",
        state_info: statusInfo("succeeded"),
        started_at: "2026-03-14T09:00:00Z",
        finished_at: "2026-03-14T09:00:30Z",
        error: null,
        run: {
          id: RUN_ID,
          hrid: "RUN-000001",
          status: "succeeded",
          status_info: statusInfo("succeeded"),
        },
        batch: null,
      },
      {
        id: "properties",
        label: "Properties",
        action: "iki/protein.compute_properties",
        after: ["translate"],
        each: null,
        when: [],
        approval: null,
        approval_requested_at: null,
        approval_expires_at: null,
        decision: null,
        carried_from: null,
        can: { decide: false },
        state: "running",
        state_info: statusInfo("running"),
        started_at: "2026-03-14T09:00:31Z",
        finished_at: null,
        error: null,
        run: {
          id: "00000000-0000-7000-8000-0000000000r2",
          hrid: "RUN-000002",
          status: "queued",
          status_info: statusInfo("queued"),
        },
        batch: null,
      },
    ],
    created_at: "2026-03-14T09:00:00Z",
    finished_at: null,
    cancel_requested_at: null,
    error: null,
    rerun_of: null,
    reruns: [],
    can: { cancel: true, rerun: false },
    ...overrides,
  };
}
