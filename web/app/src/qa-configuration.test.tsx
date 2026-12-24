/**
 * Admin → QA configuration (ADR 0392), against a fake API: an Org Admin and an Auditor each
 * see the deployment's configuration, and anyone else is told who it's for without a request.
 * Download as JSON saves the very response shown, read once. Each record type's review flow
 * says whether it's a project's own choice, the deployment's default, or inherited from the
 * choice for a type it inherits from. A value nothing measured, and a name nobody recorded,
 * read as unknown. After an idle sign-out a fresh sign-in is requested, and what each identity
 * provider last said about it is shown as a dated reading.
 */

import { screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { renderApp } from "./entity-fixtures";
import { downloadName, span } from "./qa-configuration";
import { answer, calls, ME, problem, QA_CONFIGURATION, signedIn } from "./test-server";

const PATH = "/admin/qa-configuration/";
const API = "/api/v1/qa-configuration";
type Report = typeof QA_CONFIGURATION;

/** The report as the server sends it: compact, in its own order, so a copy that was read and
 * written out again wouldn't match it byte for byte. */
function serve(report: Report = QA_CONFIGURATION): string {
  const body = JSON.stringify(report);
  answer(
    `GET ${API}`,
    () => new Response(body, { headers: { "Content-Type": "application/json" } }),
  );
  return body;
}

/** Each row of a table, as the text of its cells. */
function rows(name: string): string[][] {
  const table = screen.getByRole("table", { name });
  return within(table)
    .getAllByRole("row")
    .slice(1)
    .map((row) => [...row.querySelectorAll("th, td")].map((cell) => cell.textContent));
}

/** A description list's terms and their values. */
function terms(region: string): Record<string, string> {
  const list = within(screen.getByRole("region", { name: region })).getAllByRole("term");
  return Object.fromEntries(
    list.map((dt) => [dt.textContent, dt.nextElementSibling?.textContent ?? ""]),
  );
}

async function opened(can: Partial<typeof ME.can>) {
  signedIn({ can: { ...ME.can, ...can } });
  const shown = await renderApp(PATH);
  await screen.findByRole("region", { name: "Projects" });
  return shown;
}

let saved: { name: string; blob: Blob }[] = [];

beforeEach(() => {
  saved = [];
  let made: Blob | undefined;
  URL.createObjectURL = vi.fn((blob: Blob) => {
    made = blob;
    return "blob:qa";
  });
  URL.revokeObjectURL = vi.fn();
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
    this: HTMLAnchorElement,
  ) {
    if (made) saved.push({ name: this.download, blob: made });
  });
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("Admin → QA configuration", () => {
  it("shows an Org Admin what the report is, when it was made and from which build", async () => {
    serve();
    await opened({ manage_org: true });
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("QA configuration");
    const link = screen
      .getByRole("navigation", { name: "Admin" })
      .querySelector('a[href="/admin/qa-configuration/"]');
    expect(link).toHaveTextContent("QA configuration");
    expect(link).toHaveAttribute("aria-current", "page");
    const about = terms("This report");
    expect(about["Release"]).toBe("1.0.0");
    expect(about["Build"]).toBe(QA_CONFIGURATION.build_revision);
    expect(about["Plugin lock (SHA-256)"]).toBe(QA_CONFIGURATION.plugin_lock_digest);
    expect(about["Report format"]).toBe("Version 1");
    expect(about["Generated"]).toMatch(/^24 Dec 2026, \d\d:\d\d:03 /);
    expect(
      within(screen.getByRole("region", { name: "This report" })).getByText(
        /It holds configuration, and dated readings marked as such, with no record data, reasons or credentials\./,
      ),
    ).toBeInTheDocument();
    // In the order a validation reader goes through them.
    expect(screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent)).toEqual([
      "This report",
      "Projects",
      "Review flows",
      "Signatures",
      "Retention",
      "Recovery",
      "File scanning",
      "Notebook",
      "Sessions",
      "Presets",
    ]);
    expect(rows("Projects")).toEqual([
      [
        "Antibody Discovery",
        "Not regulated",
        expect.stringMatching(/^Turned off by Rosalind Franklin10 Dec 2026, \d\d:20 /) as string,
        "No",
        "The deployment’s defaults",
      ],
      [
        "Kinase Atlas",
        "Regulated",
        expect.stringMatching(/^Turned on by Dorothy Hodgkin2 Dec 2026, \d\d:40 /) as string,
        "No",
        "Its own choice for Purity check, SEC purity check; the deployment’s defaults for the rest",
      ],
      [
        "Old Screens",
        "Not regulated",
        "No change recorded",
        "Archived",
        "The deployment’s defaults",
      ],
      [
        "Sequencing Core",
        "Not regulated",
        "No change recorded",
        "No",
        "Its own choice for Sequencing request; the deployment’s defaults for the rest",
      ],
    ]);
    expect(terms("Signatures")).toEqual({
      "Signing in to sign": "OpenID Connect identity provider",
      "What Iki checks": "Second factor required (OpenID Connect acr)",
      "Second factor required": "Yes",
      "Certification to the FDA recorded": "Yes",
    });
    expect(terms("Retention")).toEqual({ Default: "90 days", Minimum: "30 days" });
    expect(rows("Actions’ own retention")).toEqual([
      ["acme/protein.sec_integrate", "14 days", "30 days"],
    ]);
    expect(terms("File scanning")).toEqual({
      Scanner: "ClamAV (clamd)",
      "Largest file scanned": "100 MiB (104,857,600 bytes)",
      "A larger file": "Refused",
      "A file registered in place": "Registered, and flagged when its lock can’t be verified",
    });
    expect(terms("Notebook")).toEqual({ "Draft window": "1 day, set by Iki" });
    // The timeouts exactly as configured, and a fresh sign-in requested after one, without a
    // claim that the provider gave it.
    expect(terms("Sessions")).toEqual({
      "Signed out after no activity for": "480 minutes",
      "Signed out, however active, after": "24 hours",
      "Background refreshes count as activity": "No",
      "Waiting for an upload counts as activity": "Yes",
      "Fresh sign-in at the identity provider after an idle sign-out": "Requested",
    });
    expect(screen.getByRole("region", { name: "Sessions" })).toHaveTextContent(
      "Iki asks the identity provider to sign the person in again. It records whether the provider confirms it did, and never refuses a sign-in when it doesn’t.",
    );
    expect(rows("Presets")).toEqual([
      [
        "Purity reviewacme/protein.purity_review@1.0.0",
        "Purity checkacme/protein.PurityCheck",
        "Result review: ResearchResult review: Regulated QC",
        "Result review: Research",
      ],
    ]);
    expect(calls("GET", API)).toHaveLength(1);
  });

  it("offers an Auditor the page in Compliance and shows them the same report", async () => {
    serve();
    await opened({ read_audit: true });
    const nav = screen.getByRole("navigation", { name: "Admin" });
    const compliance = within(nav).getByRole("list", { name: "Compliance" });
    expect(within(compliance).getByRole("link", { name: "QA configuration" })).toHaveAttribute(
      "href",
      PATH,
    );
    expect(rows("Projects")[1]?.slice(0, 2)).toEqual(["Kinase Atlas", "Regulated"]);
    expect(screen.getByRole("button", { name: "Download as JSON" })).toBeInTheDocument();
  });

  it("tells anyone else who can see it, without asking the API", async () => {
    signedIn();
    await renderApp(PATH);
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Not allowed");
    expect(
      screen.getByText("Only Org Admins and Auditors can see this deployment’s QA configuration."),
    ).toBeInTheDocument();
    expect(screen.queryByRole("navigation", { name: "Admin" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Download as JSON" })).not.toBeInTheDocument();
    expect(calls("GET", API)).toHaveLength(0);
    expect(document.title).toMatch(/^Not allowed/);
  });

  it("says the same when the API refuses, as it does a token given only some projects", async () => {
    answer(
      `GET ${API}`,
      problem(403, "token_limited_to_projects", "This report needs access to all projects."),
    );
    signedIn({ can: { ...ME.can, read_audit: true } });
    await renderApp(PATH);
    await screen.findByText(
      "Only Org Admins and Auditors can see this deployment’s QA configuration.",
    );
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Not allowed");
  });

  it("says it couldn't read the report, and reads it again when asked", async () => {
    answer(`GET ${API}`, () => problem(500, "server_error", "The server had a problem."));
    signedIn({ can: { ...ME.can, manage_org: true } });
    const { user } = await renderApp(PATH);
    // After its retries.
    const alert = await screen.findByRole("alert", {}, { timeout: 10_000 });
    expect(alert).toHaveTextContent(
      "Iki couldn’t read the QA configuration. The server had a problem.",
    );
    serve();
    await user.click(within(alert).getByRole("button", { name: "Try again" }));
    await screen.findByRole("region", { name: "Projects" });
  });

  it("says it's reading until the report comes", async () => {
    let release: () => void = () => undefined;
    const held = new Promise<void>((done) => {
      release = done;
    });
    const body = JSON.stringify(QA_CONFIGURATION);
    answer(`GET ${API}`, async () => {
      await held;
      return new Response(body, { headers: { "Content-Type": "application/json" } });
    });
    signedIn({ can: { ...ME.can, manage_org: true } });
    await renderApp(PATH);
    expect(screen.getByText("Reading the configuration…")).toHaveRole("status");
    expect(screen.queryByRole("button", { name: "Download as JSON" })).not.toBeInTheDocument();
    release();
    await screen.findByRole("region", { name: "Projects" });
  });

  it("downloads exactly the response it shows, without reading it again", async () => {
    const body = serve();
    const { user } = await opened({ read_audit: true });
    await user.click(screen.getByRole("button", { name: "Download as JSON" }));
    await waitFor(() => {
      expect(saved).toHaveLength(1);
    });
    const [file] = saved;
    expect(file?.name).toBe("iki-qa-configuration-1.0.0-2026-12-24.json");
    expect(file?.blob.type).toBe("application/json");
    const text = await file?.blob.text();
    // The bytes the server sent, and the object the page shows.
    expect(text).toBe(body);
    expect(JSON.parse(text ?? "")).toEqual(QA_CONFIGURATION);
    expect(calls("GET", API)).toHaveLength(1);
  });

  it("names the download for its release and the day it was generated", () => {
    expect(
      downloadName({
        ...QA_CONFIGURATION,
        release: "1.1.0.dev3+g7eaae35",
        generated_at: "2027-01-05T09:00:00+00:00",
      }),
    ).toBe("iki-qa-configuration-1.1.0.dev3-g7eaae35-2027-01-05.json");
    expect(span(700)).toBe("11 minutes and 40 seconds");
    expect(span(90_000)).toBe("1 day and 1 hour");
    expect(span(0)).toBe("0 seconds");
  });

  it("tells a project's own choice from the default and from one inherited", async () => {
    serve();
    await opened({ manage_org: true });
    const shown = rows("Review flows").map(([type, projects, flow, from, roles, chosen]) => [
      type,
      projects,
      flow,
      from,
      roles,
      chosen?.replace(/\d\d:\d\d \S+$/, "TIME"),
    ]);
    expect(shown).toEqual([
      [
        "Case findingacme/protein.CaseFindingFollows the record in its case field",
        "Every project",
        "The review flow of the record it follows, in its case field",
        undefined,
        undefined,
        undefined,
      ],
      // Inherited from the choice for a type with no review row of its own, named by its label.
      [
        "IEX purity checkacme/protein.IexPurityCheckPinned when a record is made",
        "Every project",
        "Researchiki/core.result_review@1/research",
        "Deployment defaultInheritedInherited from the choice for Chromatography resultNot from a starter",
        "reviewer: QC reviewer",
        "18 Nov 2026, TIME",
      ],
      // The deployment's default, where a project hasn't chosen.
      [
        "Purity checkacme/protein.PurityCheckPinned when a record is made",
        "Every project without its own choice",
        "Researchiki/core.result_review@1/research",
        "Deployment defaultFrom the starter acme/protein.purity_review@1.0.0",
        "reviewer: QC reviewer",
        "20 Nov 2026, TIME",
      ],
      // Kinase Atlas's own.
      [
        "Purity checkacme/protein.PurityCheckPinned when a record is made",
        "Kinase Atlas",
        "Regulated QCiki/core.result_review@1/regulated_qc",
        "The project’s own choiceFrom the starter acme/protein.purity_review@1.0.0",
        "analyst: QC analystreviewer: QC reviewerqa: QA approver",
        "2 Dec 2026, TIME",
      ],
      // SEC purity checks inherit purity checks' choices: the deployment's, and Kinase Atlas's.
      [
        "SEC purity checkacme/protein.SecPurityCheckPinned when a record is made",
        "Every project without its own choice",
        "Researchiki/core.result_review@1/research",
        "Deployment defaultInheritedInherited from the choice for Purity checkFrom the starter acme/protein.purity_review@1.0.0",
        "reviewer: QC reviewer",
        "20 Nov 2026, TIME",
      ],
      [
        "SEC purity checkacme/protein.SecPurityCheckPinned when a record is made",
        "Kinase Atlas",
        "Regulated QCiki/core.result_review@1/regulated_qc",
        "The project’s own choiceInheritedInherited from the choice for Purity checkFrom the starter acme/protein.purity_review@1.0.0",
        "analyst: QC analystreviewer: QC reviewerqa: QA approver",
        "2 Dec 2026, TIME",
      ],
      // A request takes the choice of the project it's sent to, which may have none.
      [
        "Sequencing requestacme/protein.SequencingRequestPinned when a request is sent, from the choice of the project it’s sent to",
        "Every project without its own choice",
        "None chosen. A project can’t take these requests until its Admin chooses, or an Org Admin sets a default.",
        undefined,
        undefined,
        undefined,
      ],
      [
        "Sequencing requestacme/protein.SequencingRequestPinned when a request is sent, from the choice of the project it’s sent to",
        "Sequencing Core",
        "Researchiki/core.result_review@1/research",
        "The project’s own choiceNot from a starter",
        // A role with no label in the report reads as its name.
        "reviewer: sequencing_lead",
        "9 Dec 2026, TIME",
      ],
    ]);
    const region = screen.getByRole("region", { name: "Review flows" });
    expect(region).toHaveTextContent(
      "A record already made keeps the flow it was pinned to when it was made: its history shows which.",
    );
    // Each flow's stages, with who may move a record into each and what it's signed with.
    const qc = within(region).getByRole("table", { name: "Result review: Regulated QC" });
    expect(
      within(qc)
        .getAllByRole("row")
        .slice(1)
        .map((row) => [...row.querySelectorAll("th, td")].map((cell) => cell.textContent)),
    ).toEqual([
      ["Recordedrecorded", "No", "None", "None", "None"],
      ["Submittedsubmitted", "Yes", "analyst", "Authored", "None"],
      ["Reviewedreviewed", "Yes", "reviewer", "Reviewed", "Not whoever submitted it"],
      [
        "Releasedreleased",
        "Yes",
        "qa",
        "Approved, ReleasedEach by a different person",
        "Not whoever submitted or reviewed it",
      ],
    ]);
    expect(
      within(region).getByRole("region", { name: "Result review: Regulated QC" }),
    ).toHaveTextContent("Second factor to signRequired");
  });

  it("gives each identity provider's latest fresh sign-in as a dated reading", async () => {
    serve();
    await opened({ read_audit: true });
    const region = screen.getByRole("region", { name: "Sessions" });
    expect(within(region).getByRole("heading", { level: 3 })).toHaveTextContent(
      "Fresh sign-ins seen",
    );
    expect(region).toHaveTextContent(
      "The latest result for each identity provider, from its most recent sign-in after an idle sign-out. A reading, not a setting.",
    );
    expect(rows("Fresh sign-ins seen")).toEqual([
      // A provider with no sign-in after an idle sign-out yet: no result, and no time.
      ["Entra ID", "SAML", "unknown", "unknown"],
      [
        "Google",
        "OpenID Connect",
        "Not confirmed: the provider reported an earlier sign-in",
        expect.stringMatching(/^23 Dec 2026, \d\d:05 /) as string,
      ],
      [
        "Okta",
        "OpenID Connect",
        "Confirmed: the provider reported a fresh sign-in",
        expect.stringMatching(/^24 Dec 2026, \d\d:12 /) as string,
      ],
      // Disabled since, and still listed.
      [
        "Shibboleth Disabled",
        "SAML",
        "Not stated: the provider didn’t say when the person signed in",
        expect.stringMatching(/^1 Dec 2026, \d\d:30 /) as string,
      ],
    ]);
    const shibboleth = within(screen.getByRole("table", { name: "Fresh sign-ins seen" })).getByRole(
      "rowheader",
      { name: /Shibboleth/ },
    );
    expect(within(shibboleth).getByText("Disabled")).toHaveClass("badge-muted");
    expect(
      within(screen.getByRole("table", { name: "Fresh sign-ins seen" })).getByRole("rowheader", {
        name: "Okta",
      }),
    ).not.toHaveTextContent("Disabled");
  });

  it("says when no sign-in after an idle sign-out has been recorded yet", async () => {
    serve({
      ...QA_CONFIGURATION,
      sessions: { ...QA_CONFIGURATION.sessions, fresh_sign_in_observations: [] },
    });
    await opened({ manage_org: true });
    const region = screen.getByRole("region", { name: "Sessions" });
    expect(within(region).getByRole("heading", { level: 3 })).toHaveTextContent(
      "Fresh sign-ins seen",
    );
    expect(
      within(region).getByText("No sign-in after an idle sign-out has been recorded yet."),
    ).toBeInTheDocument();
    expect(within(region).queryByRole("table")).not.toBeInTheDocument();
  });

  it("shows nothing more for a report from before the readings, and no error", async () => {
    const sessions = { ...QA_CONFIGURATION.sessions };
    delete sessions.fresh_sign_in_observations;
    serve({ ...QA_CONFIGURATION, sessions });
    await opened({ manage_org: true });
    const region = screen.getByRole("region", { name: "Sessions" });
    expect(terms("Sessions")["Signed out after no activity for"]).toBe("480 minutes");
    expect(within(region).queryByRole("heading", { level: 3 })).not.toBeInTheDocument();
    expect(within(region).queryByRole("table")).not.toBeInTheDocument();
    expect(region).not.toHaveTextContent("No sign-in after an idle sign-out");
    expect(region).not.toHaveTextContent("A reading, not a setting.");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Presets" })).toBeInTheDocument();
  });

  it("makes no claim of asking for a fresh sign-in where none is requested", async () => {
    serve({
      ...QA_CONFIGURATION,
      sessions: { ...QA_CONFIGURATION.sessions, fresh_idp_login_requested_after_idle: false },
    });
    await opened({ read_audit: true });
    expect(terms("Sessions")["Fresh sign-in at the identity provider after an idle sign-out"]).toBe(
      "Not requested",
    );
    expect(screen.getByRole("region", { name: "Sessions" })).not.toHaveTextContent(
      "Iki asks the identity provider",
    );
  });

  it("reads a recovery window nothing measured as unknown, and gives the installer's schedule", async () => {
    serve({
      ...QA_CONFIGURATION,
      recovery: {
        source: "deployment",
        registration_window_days: 0,
        expected_locked_days: null,
        observation: {
          source: "installer",
          observed_at: null,
          freshness: "never",
          locked_days: "unknown",
          point_in_time_recovery: "unknown",
        },
        installer_schedule: {
          source: "installer",
          observed_at: "2026-12-24T16:00:00Z",
          every_minutes: 60,
          retention: { hourly: 48, daily: 35, weekly: 26, monthly: 24 },
          restore_test_every_days: 7,
        },
      },
    });
    await opened({ read_audit: true });
    const region = screen.getByRole("region", { name: "Recovery" });
    const read = Object.fromEntries(
      within(region)
        .getAllByRole("term")
        .map((dt) => [dt.textContent, dt.nextElementSibling?.textContent ?? ""]),
    );
    expect(read).toMatchObject({
      "Files registered in place must be locked for":
        "No window set: registrations aren’t checked for a lock",
      "Locked backups expected to reach back": "Not set",
      "Read from": "The single-machine installer",
      "Read at": "unknown",
      Reading: "Never read",
      "Locked backups reach back": "unknown",
      "Point-in-time recovery": "unknown",
      "Reported by": "The single-machine installer",
      Schedule: "A recovery point every hour",
      Keeps: "48 hourly, 35 daily, 26 weekly and 24 monthly points",
      "Restore test": "Every 7 days",
    });
    expect(read["Reported at"]).toMatch(/^24 Dec 2026, /);
  });

  it("shows a stale reading's time, and its window as unknown", async () => {
    serve({
      ...QA_CONFIGURATION,
      recovery: {
        ...QA_CONFIGURATION.recovery,
        observation: {
          source: "aws",
          observed_at: "2026-12-23T09:00:00Z",
          freshness: "stale",
          locked_days: "unknown",
          point_in_time_recovery: "unknown",
        },
      },
    });
    await opened({ manage_org: true });
    const read = terms("Recovery");
    expect(read["Read from"]).toBe("AWS");
    expect(read["Read at"]).toMatch(/^23 Dec 2026, /);
    expect(read["Reading"]).toBe("Stale: not read since then");
    expect(read["Locked backups reach back"]).toBe("unknown");
  });

  it("names whoever changed a project's regulation as recorded, or unknown", async () => {
    const [kinase, antibody, ...rest] = QA_CONFIGURATION.projects;
    if (!kinase || !antibody) throw new Error("expected Kinase Atlas and Antibody Discovery");
    const older = { ...antibody };
    delete older.regulated_changed_to;
    serve({
      ...QA_CONFIGURATION,
      projects: [
        {
          ...kinase,
          regulated_changed_by: { id: "00000000-0000-7000-8000-0000000000u3", name: "unknown" },
        },
        // A report from before it said which way: who and when, without a direction.
        older,
        ...rest,
      ],
    });
    await opened({ read_audit: true });
    const changed: Record<string, string | undefined> = Object.fromEntries(
      rows("Projects").map(([name, , last]) => [name ?? "", last]),
    );
    expect(changed["Kinase Atlas"]).toMatch(/^Turned on by unknown2 Dec 2026, \d\d:40 /);
    expect(changed["Antibody Discovery"]).toMatch(/^Changed by Rosalind Franklin10 Dec 2026, /);
    expect(changed["Sequencing Core"]).toBe("No change recorded");
  });

  it("names a role by its label, and adds its name where two roles share one", async () => {
    const [research, regulated, ...rest] = QA_CONFIGURATION.choices;
    if (!research || !regulated) throw new Error("expected the purity choices");
    serve({
      ...QA_CONFIGURATION,
      choices: [
        research,
        {
          ...regulated,
          role_labels: { analyst: "QC analyst", reviewer: "Reviewer", qa: "Reviewer" },
        },
        ...rest,
      ],
    });
    await opened({ manage_org: true });
    const kinase = rows("Review flows").find(
      ([type, projects]) => type?.startsWith("Purity check") && projects === "Kinase Atlas",
    );
    expect(kinase?.[4]).toBe(
      "analyst: QC analystreviewer: Reviewerqc_reviewerqa: Reviewerqa_approver",
    );
  });

  it("names a type by its review row, or by its qualified name, where the report gives no label", async () => {
    const older = { ...QA_CONFIGURATION };
    delete older.type_labels;
    serve(older);
    await opened({ manage_org: true });
    const iex = rows("Review flows").find(([type]) => type?.startsWith("IEX purity check"));
    expect(iex?.[3]).toContain(
      "Inherited from the choice for acme/protein.ChromatographyResultNot from a starter",
    );
    expect(rows("Presets")[0]?.[1]).toBe("Purity checkacme/protein.PurityCheck");
  });
});
