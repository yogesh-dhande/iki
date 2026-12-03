/**
 * Writing a protocol's method or a template (ADR 0335): a document of blocks, each with its
 * own fields, put in order with Move up and Move down and saved as a whole. A protocol's
 * method has steps, each required or optional, as a run records them; a template has
 * prompts for what to record and result tables' columns, which entries started from it
 * fill in. And who else can use it: this project only, chosen projects, or every project.
 */

import type { Schemas } from "@ikisci/sdk";
import { useQuery } from "@tanstack/react-query";
import { useId, useState } from "react";
import { Button as AriaButton, Menu, MenuItem, MenuTrigger, Popover } from "react-aria-components";

import { projectsQuery } from "../api";
import type { EntityType } from "../entities";
import { today } from "../notebook";
import type { Sharing } from "../notebook-library";
import { columnHeading, type ResultTable } from "../notebook-tables";
import {
  Button,
  CheckboxesField,
  CheckboxField,
  ConfirmDialog,
  RadioField,
  TextField,
  useLeaveGuard,
} from "../ui";
import { BlockView } from "./notebook-document";
import { ProseInput } from "./notebook-prose";
import { NewTableDialog } from "./notebook-table";

type ProtocolBlock = Schemas["ProtocolVersionOut"]["body"][number];
type TemplateBlock = Schemas["NotebookTemplateOut"]["body"][number];
/** A block of a method or template, as Iki keeps it. */
export type MethodBlock = ProtocolBlock | TemplateBlock;
/** One being written here: with a key for the page, until it's saved. */
export type FormBlock = MethodBlock & { key: string };
export type MethodKind = "section" | "prose" | "checklist" | "step" | "prompt" | "table";

let counter = 0;
function newKey(): string {
  counter += 1;
  return `m${String(counter)}`;
}

export function toForm(blocks: readonly MethodBlock[]): FormBlock[] {
  return blocks.map((b) => ({ ...b, key: b.block_id ?? newKey() }));
}

/** The blocks as Iki takes them: without the page's keys, and without text left empty. */
export function fromForm<T extends MethodBlock>(blocks: readonly FormBlock[]): T[] {
  return blocks
    .filter((b) => !(b.kind === "prose" && !b.prose.some((s) => s.text.trim())))
    .map((b) => {
      const block: Partial<FormBlock> = { ...b };
      delete block.key;
      return block as T;
    });
}

const KIND_LABEL: Record<MethodBlock["kind"], string> = {
  image: "Image",
  file: "File",
  section: "Section",
  prose: "Text",
  checklist: "Checklist",
  step: "Step",
  prompt: "Prompt",
  table: "Result table",
  working_table: "Working table",
  working_values: "Working values",
};

const KIND_HINT: Record<MethodKind, string> = {
  section: "A heading that starts a part of it",
  prose: "Instructions or background",
  checklist: "Items to tick off",
  step: "An instruction whose outcome each run records",
  prompt: "Something to record, answered in each entry",
  table: "Columns of results that become records",
};

/** What's missing from a block before it can be saved, or nothing. */
export function blockProblem(block: MethodBlock): string | null {
  switch (block.kind) {
    case "section":
      return block.heading.trim() ? null : "Give the section a heading.";
    case "checklist":
      return block.steps.some((s) => s.text.trim()) ? null : "Add at least one item.";
    case "step":
      return block.instruction.trim() ? null : "Write the step’s instruction.";
    case "prompt":
      return block.prompt_label.trim() ? null : "Say what to record.";
    default:
      return null;
  }
}

function newBlock(kind: Exclude<MethodKind, "table">): FormBlock {
  const key = newKey();
  switch (kind) {
    case "section":
      return { key, kind, heading: "", date: today() };
    case "prose":
      return { key, kind, prose: [], method: true };
    case "checklist":
      return { key, kind, steps: [{ text: "", checked: false }], method: true };
    case "step":
      return { key, kind, instruction: "", required: true };
    case "prompt":
      return { key, kind, prompt_label: "", prompt_hint: null };
  }
}

/** The document form: its blocks in order, each with its fields and controls. */
export function MethodForm({
  label,
  blocks,
  kinds,
  onChange,
  tables,
  showProblems,
}: {
  /** What's written, for the region's name: "Method", "Template". */
  label: string;
  blocks: readonly FormBlock[];
  kinds: readonly MethodKind[];
  onChange: (blocks: FormBlock[]) => void;
  /** Where a result table's columns are asked, for a template. */
  tables?: { projectId: string; types: readonly EntityType[] };
  /** After a save was tried: each block says what it's missing. */
  showProblems: boolean;
}) {
  const id = useId();
  const [tabling, setTabling] = useState(false);
  const change = (key: string, next: (b: FormBlock) => FormBlock) => {
    onChange(blocks.map((b) => (b.key === key ? next(b) : b)));
  };
  const move = (index: number, by: -1 | 1) => {
    const next = [...blocks];
    const [moved] = next.splice(index, 1);
    if (!moved) return;
    next.splice(index + by, 0, moved);
    onChange(next);
  };
  return (
    <div className="nb-method-form" role="group" aria-labelledby={`${id}-label`}>
      <h3 className="visually-hidden" id={`${id}-label`}>
        {label}
      </h3>
      {blocks.length ? (
        <ol className="nb-method-blocks">
          {blocks.map((block, index) => {
            const problem = showProblems ? blockProblem(block) : null;
            const name = `${KIND_LABEL[block.kind]} ${String(index + 1)}`;
            return (
              <li
                key={block.key}
                className={`nb-method-block${problem ? " nb-method-block-invalid" : ""}`}
                aria-label={name}
              >
                <div className="nb-method-block-head">
                  <span className="nb-method-block-kind">{KIND_LABEL[block.kind]}</span>
                  <span className="nb-method-block-actions">
                    <Button
                      variant="quiet"
                      label={`Move ${name} up`}
                      disabled={index === 0}
                      onClick={() => {
                        move(index, -1);
                      }}
                    >
                      <span aria-hidden="true">↑</span>
                    </Button>
                    <Button
                      variant="quiet"
                      label={`Move ${name} down`}
                      disabled={index === blocks.length - 1}
                      onClick={() => {
                        move(index, 1);
                      }}
                    >
                      <span aria-hidden="true">↓</span>
                    </Button>
                    <Button
                      variant="quiet"
                      label={`Remove ${name}`}
                      onClick={() => {
                        onChange(blocks.filter((b) => b.key !== block.key));
                      }}
                    >
                      <span aria-hidden="true">×</span>
                    </Button>
                  </span>
                </div>
                <BlockFields
                  block={block}
                  name={name}
                  problem={problem}
                  tables={tables}
                  onChange={(next) => {
                    change(block.key, next);
                  }}
                />
              </li>
            );
          })}
        </ol>
      ) : (
        <p className="muted nb-method-empty">Nothing written yet. Add a block to start.</p>
      )}
      <MenuTrigger>
        <AriaButton className="button">
          Add a block
          <svg className="icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
            <path d="m6 9 6 6 6-6" />
          </svg>
        </AriaButton>
        <Popover className="menu-popover" placement="bottom start">
          <Menu
            className="menu"
            aria-label="Add a block"
            onAction={(key) => {
              const kind = String(key) as MethodKind;
              if (kind === "table") setTabling(true);
              else onChange([...blocks, newBlock(kind)]);
            }}
          >
            {kinds.map((kind) => (
              <MenuItem key={kind} id={kind} className="menu-item" textValue={KIND_LABEL[kind]}>
                <span className="menu-item-label">{KIND_LABEL[kind]}</span>
                <span className="menu-item-hint">{KIND_HINT[kind]}</span>
              </MenuItem>
            ))}
          </Menu>
        </Popover>
      </MenuTrigger>
      {tabling && tables ? (
        <NewTableDialog
          on={{ project: tables.projectId }}
          types={tables.types}
          onClose={() => {
            setTabling(false);
          }}
          onAdd={(table) => {
            onChange([...blocks, { key: newKey(), kind: "table", table }]);
            setTabling(false);
          }}
        />
      ) : null}
    </div>
  );
}

function BlockFields({
  block,
  name,
  problem,
  tables,
  onChange,
}: {
  block: FormBlock;
  name: string;
  problem: string | null;
  tables: { projectId: string; types: readonly EntityType[] } | undefined;
  onChange: (next: (b: FormBlock) => FormBlock) => void;
}) {
  switch (block.kind) {
    case "section":
      return (
        <TextField
          label="Heading"
          value={block.heading}
          maxLength={200}
          error={problem ?? undefined}
          onChange={(heading) => {
            onChange((b) => (b.kind === "section" ? { ...b, heading } : b));
          }}
        />
      );
    case "prose":
      return (
        <ProseInput
          label={name}
          spans={block.prose}
          placeholder="Write the instructions"
          onChange={(prose) => {
            onChange((b) => (b.kind === "prose" ? { ...b, prose } : b));
          }}
        />
      );
    case "checklist":
      return (
        <TextField
          label="Items, one to a line"
          multiline
          value={block.steps.map((s) => s.text).join("\n")}
          maxLength={100 * 1000}
          error={problem ?? undefined}
          onChange={(text) => {
            const steps = text
              .split("\n")
              .slice(0, 100)
              .map((line) => ({ text: line.slice(0, 1000), checked: false }));
            onChange((b) => (b.kind === "checklist" ? { ...b, steps } : b));
          }}
        />
      );
    case "step":
      return (
        <>
          <TextField
            label="Instruction"
            multiline
            value={block.instruction}
            maxLength={4000}
            error={problem ?? undefined}
            onChange={(instruction) => {
              onChange((b) => (b.kind === "step" ? { ...b, instruction } : b));
            }}
          />
          <CheckboxField
            label="Required: each run records its outcome"
            checked={block.required}
            onChange={(required) => {
              onChange((b) => (b.kind === "step" ? { ...b, required } : b));
            }}
            help="An optional step reads as part of the method, with nothing to record."
          />
        </>
      );
    case "prompt":
      return (
        <>
          <TextField
            label="What to record"
            value={block.prompt_label}
            maxLength={200}
            error={problem ?? undefined}
            help="Such as “Hypothesis” or “Cell passage number”."
            onChange={(prompt_label) => {
              onChange((b) => (b.kind === "prompt" ? { ...b, prompt_label } : b));
            }}
          />
          <TextField
            label="Hint"
            optional
            value={block.prompt_hint ?? ""}
            maxLength={2000}
            onChange={(hint) => {
              onChange((b) => (b.kind === "prompt" ? { ...b, prompt_hint: hint || null } : b));
            }}
          />
        </>
      );
    case "table":
      return <TableColumns table={block.table} types={tables?.types ?? []} />;
    case "working_table":
    case "working_values":
      return <BlockView block={block} />;
    default:
      return <p className="muted">Kept as it is.</p>;
  }
}

/** A template's table, as its columns: entries started from it type the rows. */
function TableColumns({ table, types }: { table: ResultTable; types: readonly EntityType[] }) {
  const type = types.find((t) => t.name === table.type);
  const field = (name: string) => type?.fields.find((f) => f.name === name);
  return (
    <p className="nb-method-table">
      Records of <strong>{type?.label ?? table.type}</strong>, with columns{" "}
      {table.columns
        .map((c) => {
          const f = field(c.field);
          return columnHeading(
            c,
            f ? { label: f.label, unit: f.unit ?? null } : undefined,
            f?.input_units,
          );
        })
        .join(", ")}
      .
    </p>
  );
}

// --- Sharing ------------------------------------------------------------------------------

/** Who else can use it: chosen projects or every project, if the project allows sharing. */
export function SharingField({
  value,
  onChange,
  projectId,
  allowed,
  what,
}: {
  value: Sharing;
  onChange: (sharing: Sharing) => void;
  projectId: string;
  /** Whether the project lets its records be shared. */
  allowed: boolean;
  /** "protocol", "template". */
  what: string;
}) {
  const projects = useQuery({ ...projectsQuery, enabled: value.scope === "projects" }).data ?? [];
  const others = projects.filter((p) => p.id !== projectId && !p.archived);
  if (!allowed) {
    return (
      <p className="muted">
        Only this project can use it. Its owner can let the project share records in its settings.
      </p>
    );
  }
  return (
    <>
      <RadioField
        label={`Who can use this ${what}`}
        value={value.scope}
        onChange={(scope) => {
          onChange({ scope, projects: scope === "projects" ? (value.projects ?? []) : [] });
        }}
        options={[
          { value: "project", label: "Only this project" },
          { value: "projects", label: "This project and projects I choose" },
          {
            value: "deployment",
            label: "Every project",
            description: `any project in Iki can start entries from this ${what}`,
          },
        ]}
      />
      {value.scope === "projects" ? (
        others.length ? (
          <CheckboxesField
            label="Projects"
            value={value.projects ?? []}
            onChange={(chosen) => {
              onChange({ scope: "projects", projects: chosen });
            }}
            options={others.map((p) => ({ value: p.id, label: p.name }))}
          />
        ) : (
          <p className="muted">No other projects you can see.</p>
        )
      ) : null}
    </>
  );
}

/** Leaving with the document unsaved asks first. */
export function UnsavedGuard({ unsaved, what }: { unsaved: boolean; what: string }) {
  const leave = useLeaveGuard(unsaved);
  return (
    <ConfirmDialog
      isOpen={leave.asking}
      title="Discard your changes?"
      confirmLabel="Discard changes"
      cancelLabel="Keep editing"
      busy={false}
      onCancel={leave.stay}
      onConfirm={leave.leave}
    >
      <p>Your changes to the {what} aren’t saved. Discarding them leaves it as it was.</p>
    </ConfirmDialog>
  );
}
