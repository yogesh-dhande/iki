/**
 * Status wording comes from one table: a status or state the API sends reads as the server
 * words it, or as status-words.ts does. A page that spells one out itself (a map of a
 * status's values to words, or a branch on a status that yields a word) fails here.
 *
 * Nor is a value the API sends shown as it's stored: a status or state put on the page as
 * it is (`{run.status}`), or an enum's value (`field.values.map((v) => <li>{v}</li>)`) where
 * its type's `value_labels` say how people read it. A word another system said, shown as it
 * said it in `<code>`, such as a Slurm job's state, is that system's, not Iki's.
 */

import { readdirSync, readFileSync, statSync } from "node:fs";
import { join, relative } from "node:path";
import ts from "typescript";
import { describe, expect, it } from "vitest";

import { STATUS_WORDS } from "./status-words";

const SRC = join(process.cwd(), "src");

/**
 * States that are the app's own, not the API's, and happen to share a value's name with
 * one: they're worded where they're kept.
 */
const OWN_STATES: Record<string, string> = {
  "src/file-upload.tsx": "each file's place in the upload dialog's queue",
  "src/uploads.ts": "the phases of sending one file's bytes",
};

interface Schema {
  $ref?: string;
  enum?: unknown[];
  anyOf?: Schema[];
  allOf?: Schema[];
  properties?: Record<string, Schema>;
}

/** A schema's string values, following a `$ref` or a nullable `anyOf`. */
function valuesOf(schema: Schema | undefined, schemas: Record<string, Schema>): string[] {
  if (!schema) return [];
  if (schema.$ref) return valuesOf(schemas[schema.$ref.split("/").pop() ?? ""], schemas);
  if (schema.enum) return schema.enum.filter((v): v is string => typeof v === "string");
  return [...(schema.anyOf ?? []), ...(schema.allOf ?? [])].flatMap((s) => valuesOf(s, schemas));
}

/** Every `status` or `state` the API sends, with its values. */
function apiStatuses(): Status[] {
  const found: Status[] = [];
  // Read the document at test time so the compiler only needs the schema fields we use.
  const document = JSON.parse(
    readFileSync(join(SRC, "../../packages/sdk/openapi.json"), "utf8"),
  ) as { components: { schemas: Record<string, Schema> } };
  const schemas = document.components.schemas;
  for (const [schema, { properties = {} }] of Object.entries(schemas)) {
    for (const key of ["status", "state"]) {
      const values = valuesOf(properties[key], schemas);
      if (values.length) found.push({ name: `${schema}.${key}`, values: new Set(values) });
    }
  }
  return found;
}

/** Every word the one table gives a status. */
const WORDS = new Set(Object.values(STATUS_WORDS).flatMap((words) => Object.values(words)));

/** Whether `label` words `status`: as the table does, or as the value itself reads. */
function words(label: string, status: string): boolean {
  return WORDS.has(label) || label.toLowerCase() === status.replace(/_/g, " ");
}

function sources(dir = SRC): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) return sources(path);
    return /\.tsx?$/.test(name) && !/\.test\.tsx?$/.test(name) && !name.includes("fixtures")
      ? [path]
      : [];
  });
}

/** A word or two that names something, as a badge or a heading says it: not a sentence. */
function isLabel(text: string): boolean {
  const trimmed = text.trim();
  return /^[A-Z]/.test(trimmed) && trimmed.split(/\s+/).length <= 4 && !/[.:!?]$/.test(trimmed);
}

function labelOf(node: ts.Node | undefined): string | undefined {
  if (!node) return undefined;
  if (ts.isParenthesizedExpression(node)) return labelOf(node.expression);
  if (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)) {
    return isLabel(node.text) ? node.text : undefined;
  }
  if (ts.isJsxFragment(node) || ts.isJsxElement(node)) {
    const [only] = node.children;
    return node.children.length === 1 && only && ts.isJsxText(only) && isLabel(only.text)
      ? only.text.trim()
      : undefined;
  }
  if (ts.isObjectLiteralExpression(node)) {
    for (const p of node.properties) {
      const label = ts.isPropertyAssignment(p) ? labelOf(p.initializer) : undefined;
      if (label) return label;
    }
  }
  return undefined;
}

/** `x.status === "failed"`: the value of an API status it compares with, if it does. */
function comparedStatus(node: ts.Expression, statuses: Set<string>): string | undefined {
  if (ts.isParenthesizedExpression(node)) return comparedStatus(node.expression, statuses);
  if (!ts.isBinaryExpression(node)) return undefined;
  const op = node.operatorToken.kind;
  if (
    op !== ts.SyntaxKind.EqualsEqualsEqualsToken &&
    op !== ts.SyntaxKind.ExclamationEqualsEqualsToken
  ) {
    return undefined;
  }
  const left = node.left;
  const named = ts.isPropertyAccessExpression(left) ? left.name.text : undefined;
  if (named !== "status" && named !== "state") return undefined;
  return ts.isStringLiteral(node.right) && statuses.has(node.right.text)
    ? node.right.text
    : undefined;
}

interface Status {
  name: string;
  values: Set<string>;
}

/** Each place `text` words an API status itself, as "file:line: what". */
function spelledOutIn(file: string, text: string, statuses: Status[]): string[] {
  const values = new Set(statuses.flatMap((s) => [...s.values]));
  const source = ts.createSourceFile(file, text, ts.ScriptTarget.Latest, false, ts.ScriptKind.TSX);
  const at = (node: ts.Node) =>
    `${file}:${String(source.getLineAndCharacterOfPosition(node.getStart(source)).line + 1)}`;
  const found: string[] = [];
  const visit = (node: ts.Node): void => {
    if (ts.isObjectLiteralExpression(node)) {
      // { succeeded: "Succeeded", failed: "Failed" }: a table of a status's words.
      const worded = node.properties.flatMap((p) =>
        ts.isPropertyAssignment(p) && labelOf(p.initializer) !== undefined
          ? [p.name.getText(source).replace(/^"|"$/g, "")]
          : [],
      );
      for (const { name, values: of } of statuses) {
        const keys = worded.filter((k) => of.has(k));
        if (keys.length >= 2 && keys.length * 2 >= worded.length) {
          found.push(`${at(node)}: words ${name} (${keys.join(", ")})`);
          break;
        }
      }
    }
    if (ts.isConditionalExpression(node)) {
      // status === "completed" ? "Completed" : "Cancelled"
      const status = comparedStatus(node.condition, values);
      const label = [labelOf(node.whenTrue), labelOf(node.whenFalse)].find(
        (l) => l !== undefined && status !== undefined && words(l, status),
      );
      if (status && label) found.push(`${at(node)}: words "${status}" as "${label}"`);
    }
    if (ts.isIfStatement(node) && ts.isReturnStatement(node.thenStatement)) {
      // if (scan.state === "pending") return "Scanning";
      const status = comparedStatus(node.expression, values);
      const label = labelOf(node.thenStatement.expression);
      if (status && label && words(label, status))
        found.push(`${at(node)}: words "${status}" as "${label}"`);
    }
    ts.forEachChild(node, visit);
  };
  visit(source);
  return found;
}

/** The callback's parameter, for `(v) => …` or `function (v) {…}` with one plain one. */
function onlyParameter(node: ts.Expression | undefined): string | undefined {
  if (!node || !(ts.isArrowFunction(node) || ts.isFunctionExpression(node))) return undefined;
  const [first] = node.parameters;
  return first && ts.isIdentifier(first.name) ? first.name.text : undefined;
}

/** Whether `node` sits in a `<code>` element: a word quoted as another system said it. */
function inCode(node: ts.Node): boolean {
  // The tree's root has no parent, whatever the declared type says.
  let at = node.parent as ts.Node | undefined;
  while (at) {
    if (ts.isJsxElement(at)) return at.openingElement.tagName.getText() === "code";
    at = at.parent;
  }
  return false;
}

/** Each place `text` shows a value the API sends as it's stored, as "file:line: what". */
function shownRawIn(file: string, text: string): string[] {
  const source = ts.createSourceFile(file, text, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const at = (node: ts.Node) =>
    `${file}:${String(source.getLineAndCharacterOfPosition(node.getStart(source)).line + 1)}`;
  const found: string[] = [];
  /** Where an enum's value, the callback's `name`, is put on the page or in a sentence. */
  const shows = (body: ts.Node, name: string, list: string): void => {
    const visit = (node: ts.Node): void => {
      // A child of an element, not an attribute (`key={v}`), or part of a sentence.
      const shown = ts.isJsxExpression(node)
        ? ts.isJsxAttribute(node.parent)
          ? undefined
          : node.expression
        : ts.isTemplateSpan(node)
          ? node.expression
          : undefined;
      if (shown && ts.isIdentifier(shown) && shown.text === name && !inCode(node)) {
        found.push(`${at(node)}: shows ${list}'s values as they're stored`);
      }
      ts.forEachChild(node, visit);
    };
    visit(body);
  };
  const visit = (node: ts.Node): void => {
    // field.values.map((v) => <option>{v}</option>), or `${v}` in what it says.
    if (
      ts.isCallExpression(node) &&
      ts.isPropertyAccessExpression(node.expression) &&
      ["map", "flatMap"].includes(node.expression.name.text)
    ) {
      const list = node.expression.expression;
      const name = onlyParameter(node.arguments[0]);
      if (ts.isPropertyAccessExpression(list) && list.name.text === "values" && name) {
        shows(node.arguments[0] as ts.Node, name, list.getText(source));
      }
    }
    // field.values.join(", "): the values as they're stored, run together.
    if (
      ts.isCallExpression(node) &&
      ts.isPropertyAccessExpression(node.expression) &&
      node.expression.name.text === "join" &&
      ts.isPropertyAccessExpression(node.expression.expression) &&
      node.expression.expression.name.text === "values"
    ) {
      found.push(`${at(node)}: shows ${node.expression.expression.getText(source)} as stored`);
    }
    // <td>{run.status}</td>: a status or state on the page as the API sends it.
    if (
      ts.isJsxExpression(node) &&
      node.expression &&
      ts.isPropertyAccessExpression(node.expression) &&
      ["status", "state"].includes(node.expression.name.text) &&
      (ts.isJsxElement(node.parent) || ts.isJsxFragment(node.parent)) &&
      !inCode(node)
    ) {
      found.push(`${at(node)}: shows ${node.expression.getText(source)} as the API sends it`);
    }
    ts.forEachChild(node, visit);
  };
  visit(source);
  return found;
}

describe("values the API sends", () => {
  it("are never shown as they're stored", () => {
    const found = sources().flatMap((path) => {
      const file = relative(process.cwd(), path);
      if (file in OWN_STATES) return [];
      return shownRawIn(file, readFileSync(path, "utf8"));
    });
    expect(
      found,
      "use valueLabel or valueText for an enum, status_info, state_info or status-words.ts for a status",
    ).toEqual([]);
  });

  it("are found however a page shows them as stored", () => {
    const page = [
      `const a = field.values.map((v) => <option key={v} value={v}>{v}</option>);`,
      `const b = \`One of: \${field.values.join(", ")}\`;`,
      `const c = <td>{run.status}</td>;`,
      `const d = item.values.map(function (value) { return \`is \${value}\`; });`,
      // As its type words it, a word quoted from another system, or a value as a key or an
      // attribute: none is shown as stored.
      `const e = field.values.map((v) => <option key={v} value={v}>{valueLabel(field, v)}</option>);`,
      `const f = <dd><code>{slurm.state}</code></dd>;`,
      `const g = <Badge tone={tone(run.status)}>{run.status_info.label}</Badge>;`,
    ].join("\n");
    expect(shownRawIn("page.tsx", page)).toEqual([
      "page.tsx:1: shows field.values's values as they're stored",
      "page.tsx:2: shows field.values as stored",
      "page.tsx:3: shows run.status as the API sends it",
      "page.tsx:4: shows item.values's values as they're stored",
    ]);
  });
});

describe("status wording", () => {
  it("is never spelled out outside the one table", () => {
    const statuses = apiStatuses();
    expect(statuses.length).toBeGreaterThan(20);
    const found = sources().flatMap((path) => {
      const file = relative(process.cwd(), path);
      if (file === "src/status-words.ts" || file in OWN_STATES) return [];
      return spelledOutIn(file, readFileSync(path, "utf8"), statuses);
    });
    expect(found, "use status_info, state_info or submission_info, or status-words.ts").toEqual([]);
  });

  it("is found however a page spells it out", () => {
    const page = [
      `const WORDS = { succeeded: "Succeeded", failed: "Failed" };`,
      `const a = run.status === "failed" ? "Failed" : "Running";`,
      `function b() { if (run.state === "queued") return <>Queued</>; }`,
      `const c = r.status === "completed" ? { text: "Completed" } : undefined;`,
      // A sentence about a status, words for something else, or a state the API never
      // sends aren't its word.
      `const f = made.state === "applied" ? "What happened" : "What happens";`,
      `const d = run.status === "failed" ? "It failed: try again." : "";`,
      `const e = copy.state === "copied" ? "Copied" : "Copy";`,
    ].join("\n");
    expect(spelledOutIn("page.tsx", page, apiStatuses())).toEqual([
      expect.stringMatching(/^page\.tsx:1: words \w+\.status \(succeeded, failed\)$/),
      `page.tsx:2: words "failed" as "Failed"`,
      `page.tsx:3: words "queued" as "Queued"`,
      `page.tsx:4: words "completed" as "Completed"`,
    ]);
  });

  it("has a table for each status, naming every one of its values", () => {
    // Each table is typed by its status's values, so tsc refuses a missing or a stray one;
    // this checks each table words exactly the values of a status the API sends.
    const worded = new Set(apiStatuses().map(({ values }) => [...values].sort().join()));
    for (const [table, words] of Object.entries(STATUS_WORDS)) {
      expect(worded.has(Object.keys(words).sort().join()), table).toBe(true);
    }
  });
});
