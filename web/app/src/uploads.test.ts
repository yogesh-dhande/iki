import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { queryClient } from "./api";
import { answer, calls, CLEAN_SCAN, problem, respond, UPLOAD_LIMITS } from "./test-server";
import {
  bundleCap,
  capText,
  discardDraftUpload,
  fileCap,
  overCap,
  sha256Of,
  sizeAgainstLimit,
  sizeUnderCap,
  timing,
  upload,
  uploadError,
  uploadLimitsQuery,
  type Progress,
} from "./uploads";

const UPLOAD_ID = "00000000-0000-7000-8000-0000000b0001";
const PROJECT_ID = "00000000-0000-7000-8000-0000000c0001";

/** Storage, as the browser's XMLHttpRequest reaches it: answers each PUT with a status. */
class FakeStorage {
  static puts: { url: string; size: number }[] = [];
  static answers: number[] = [];
  upload: { onprogress: ((event: { loaded: number }) => void) | null } = { onprogress: null };
  onload: (() => void) | null = null;
  onerror: (() => void) | null = null;
  onloadend: (() => void) | null = null;
  status = 0;
  private url = "";
  open(_method: string, url: string): void {
    this.url = url;
  }
  abort(): void {
    /* nothing in flight */
  }
  send(body: Blob): void {
    FakeStorage.puts.push({ url: this.url, size: body.size });
    this.status = FakeStorage.answers.shift() ?? 200;
    setTimeout(() => {
      this.upload.onprogress?.({ loaded: body.size });
      this.onload?.();
      this.onloadend?.();
    }, 0);
  }
}

function started(overrides: Record<string, unknown> = {}) {
  return {
    id: UPLOAD_ID,
    project: PROJECT_ID,
    name: "plate.csv",
    media_type: "text/csv",
    size: 10,
    sha256: "x".repeat(64),
    state: "pending",
    part_size: 6,
    part_count: 2,
    file: null,
    error: "",
    created_at: "2026-03-14T09:00:00Z",
    expires_at: "2026-03-15T09:00:00Z",
    parts: [
      { number: 1, size: 6, url: "https://storage.example/part-1" },
      { number: 2, size: 4, url: "https://storage.example/part-2" },
    ],
    ...overrides,
  };
}

const FILE = {
  id: "00000000-0000-7000-8000-0000000f0009",
  name: "plate.csv",
  media_type: "text/csv",
  size: 10,
  sha256: "x".repeat(64),
  project: null,
  created_by: null,
  created_at: "2026-03-14T09:00:00Z",
  external: false,
  scan: CLEAN_SCAN,
};

beforeEach(() => {
  FakeStorage.puts = [];
  FakeStorage.answers = [];
  vi.stubGlobal("XMLHttpRequest", FakeStorage);
  Object.assign(timing, { retry: 1, poll: 1, maxPoll: 1 });
});
afterEach(() => {
  vi.unstubAllGlobals();
});

describe("hashing", () => {
  it("reads the file a slice at a time, to the same SHA-256", async () => {
    expect(await sha256Of(new Blob(["abc"]))).toBe(
      "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
    );
    const big = new Blob([new Uint8Array(3 * 1024 * 1024 + 5)]);
    const seen: number[] = [];
    await sha256Of(big, (done) => seen.push(done));
    expect(seen).toEqual([1048576, 2097152, 3145728, 3145733]);
  });
});

describe("uploading", () => {
  it("sends each part, signs an expired one again, and waits for the check", async () => {
    answer("POST /api/v1/uploads", respond(201, started()));
    answer("POST /api/v1/uploads/" + UPLOAD_ID + "/parts", [
      { number: 2, size: 4, url: "https://storage.example/part-2-again" },
    ]);
    answer(
      "POST /api/v1/uploads/" + UPLOAD_ID + "/complete",
      respond(202, started({ state: "checking" })),
    );
    let checks = 0;
    answer("GET /api/v1/uploads/" + UPLOAD_ID, () => {
      checks += 1;
      return checks < 2 ? started({ state: "scanning" }) : started({ state: "ready", file: FILE });
    });
    // Part 1 goes through; part 2's URL has expired.
    FakeStorage.answers = [200, 403, 200];
    const seen: Progress["phase"][] = [];
    const file = new File(["0123456789"], "plate.csv", { type: "text/csv" });
    const made = await upload(file, PROJECT_ID, (p) => seen.push(p.phase));

    expect(made).toEqual(FILE);
    expect(calls("POST", "/api/v1/uploads")[0]?.body).toEqual({
      project: PROJECT_ID,
      name: "plate.csv",
      media_type: "text/csv",
      size: 10,
      // Unknown here: Iki reads it from the file where its format records it.
      acquired_at: "",
      sha256: "84d89877f0d4041efb6bf91a16f0248f2fd573e6af05c19f96bedb9f882f7882",
    });
    expect(FakeStorage.puts).toEqual([
      { url: "https://storage.example/part-1", size: 6 },
      { url: "https://storage.example/part-2", size: 4 },
      { url: "https://storage.example/part-2-again", size: 4 },
    ]);
    expect(calls("POST", "/api/v1/uploads/" + UPLOAD_ID + "/parts")[0]?.body).toEqual({
      numbers: [2],
    });
    expect(new Set(seen)).toEqual(new Set(["hashing", "sending", "checking", "scanning"]));
  });

  it("retains a quarantined upload and reports the hold to the person attaching it", async () => {
    answer("POST /api/v1/uploads", respond(201, started({ state: "scanning", parts: [] })));
    answer(
      "GET /api/v1/uploads/" + UPLOAD_ID,
      started({
        state: "ready",
        file: { ...FILE, scan: { state: "infected", usable: false } },
      }),
    );
    const file = new File([], "plate.csv");
    await expect(upload(file, PROJECT_ID, () => undefined)).rejects.toThrow(
      "Iki quarantined plate.csv",
    );
    expect(FakeStorage.puts).toEqual([]);
    expect(calls("DELETE", "/api/v1/uploads/" + UPLOAD_ID)).toEqual([]);
  });

  it("reports when the upload finished and the file is no longer readable", async () => {
    answer("POST /api/v1/uploads", respond(201, started()));
    answer("POST /api/v1/uploads/" + UPLOAD_ID + "/complete", respond(202, { state: "checking" }));
    answer("GET /api/v1/uploads/" + UPLOAD_ID, { state: "ready", file: null, error: "" });
    const file = new File(["0123456789"], "plate.csv", { type: "text/csv" });
    await expect(upload(file, PROJECT_ID, () => undefined)).rejects.toThrow(
      "The upload finished. You no longer have access to the file.",
    );
  });

  it("reports lost access immediately when the upload starts ready without a file", async () => {
    answer("POST /api/v1/uploads", respond(201, started({ state: "ready", parts: [] })));
    const file = new File([], "plate.csv");
    await expect(upload(file, PROJECT_ID, () => undefined)).rejects.toThrow(
      "The upload finished. You no longer have access to the file.",
    );
    expect(calls("GET", "/api/v1/uploads/" + UPLOAD_ID)).toEqual([]);
  });

  it("gives up on a part after a few tries, saying why", async () => {
    answer("POST /api/v1/uploads", respond(201, started()));
    FakeStorage.answers = [500, 500, 500, 500, 500, 500, 500, 500];
    const file = new File(["0123456789"], "plate.csv", { type: "text/csv" });
    const failure: unknown = await upload(file, PROJECT_ID, () => undefined).catch(
      (error: unknown) => error,
    );
    expect(uploadError(failure)).toMatch(/^Storage refused part \d \(HTTP 500\)\. Try again\.$/);
  });

  it("cancels the upload when people cancel, so storage keeps nothing", async () => {
    answer("POST /api/v1/uploads", respond(201, started()));
    answer("DELETE /api/v1/uploads/" + UPLOAD_ID, respond(204));
    const controller = new AbortController();
    const file = new File(["0123456789"], "plate.csv", { type: "text/csv" });
    const done = upload(
      file,
      PROJECT_ID,
      (p) => {
        if (p.phase === "sending") controller.abort();
      },
      controller.signal,
    );
    await expect(done).rejects.toThrow("The upload was cancelled.");
    await vi.waitFor(() => {
      expect(calls("DELETE")).toHaveLength(1);
    });
  });

  it("refuses a file over the upload limit before reading any of it", async () => {
    answer("GET /api/v1/uploads/limits", { ...UPLOAD_LIMITS, max_upload_bytes: 5 });
    const seen: Progress["phase"][] = [];
    const file = new File(["0123456789"], "plate.csv", { type: "text/csv" });
    await expect(upload(file, PROJECT_ID, (p) => seen.push(p.phase))).rejects.toThrow(
      "plate.csv is 10 bytes, larger than the 5 bytes upload limit.",
    );
    expect(seen).toEqual([]);
    expect(calls("POST", "/api/v1/uploads")).toEqual([]);
  });

  it("checks the limit again before refusing, in case it was raised", async () => {
    // Read while the limit was lower; raised since.
    queryClient.setQueryData(uploadLimitsQuery.queryKey, { ...UPLOAD_LIMITS, max_upload_bytes: 5 });
    answer(
      "POST /api/v1/uploads",
      respond(201, started({ state: "ready", parts: [], file: FILE })),
    );
    const file = new File(["0123456789"], "plate.csv", { type: "text/csv" });
    await expect(upload(file, PROJECT_ID, () => undefined)).resolves.toMatchObject({
      name: "plate.csv",
    });
    expect(calls("GET", "/api/v1/uploads/limits")).toHaveLength(1);
  });

  it("says when it couldn’t check the upload limit, and sends nothing", async () => {
    answer("GET /api/v1/uploads/limits", () =>
      problem(429, "rate_limited", "Too many requests. Try again in a moment."),
    );
    const file = new File(["0123456789"], "plate.csv", { type: "text/csv" });
    const failure: unknown = await upload(file, PROJECT_ID, () => undefined).catch(
      (error: unknown) => error,
    );
    expect(uploadError(failure)).toBe("Couldn’t check the upload limit. Try again.");
    expect(calls("POST", "/api/v1/uploads")).toEqual([]);
  });

  it("says what the server said when it refuses to start", async () => {
    answer(
      "POST /api/v1/uploads",
      respond(422, {
        type: "about:blank",
        title: "Error",
        status: 422,
        code: "validation_failed",
        detail: "Some fields are invalid.",
        errors: [{ pointer: "#/size", detail: "Files can be at most 5 GiB here." }],
      }),
    );
    const file = new File(["0123456789"], "plate.csv", { type: "text/csv" });
    const failure: unknown = await upload(file, PROJECT_ID, () => undefined).catch(
      (error: unknown) => error,
    );
    expect(uploadError(failure)).toBe("Files can be at most 5 GiB here.");
    // Its limit changed since the page read it: the page reads it again.
    expect(queryClient.getQueryState(uploadLimitsQuery.queryKey)?.isInvalidated).toBe(true);
  });
});

describe("upload limits", () => {
  const MiB = 1024 * 1024;
  const ALLOW = {
    max_upload_bytes: 100 * 1024 * MiB,
    max_scan_bytes: 100 * MiB,
    oversize_policy: "allow" as const,
  };

  it("are the deployment's, or a field's own where it's lower", () => {
    expect(fileCap(UPLOAD_LIMITS)).toEqual({ max: 100 * MiB, unscannedAbove: undefined });
    expect(fileCap(UPLOAD_LIMITS, 10 * MiB).max).toBe(10 * MiB);
    expect(fileCap(ALLOW)).toEqual({ max: 100 * 1024 * MiB, unscannedAbove: 100 * MiB });
    // A field that takes no more than is scanned never takes one unscanned.
    expect(fileCap(ALLOW, 50 * MiB)).toEqual({ max: 50 * MiB, unscannedAbove: undefined });
  });

  it("are said once, and not where a field's own rule already says less", () => {
    expect(capText(fileCap(UPLOAD_LIMITS))).toBe("You can upload files up to 100 MiB.");
    expect(capText(fileCap(UPLOAD_LIMITS, 10 * MiB), { fieldMax: 10 * MiB })).toBe("");
    expect(capText(fileCap(UPLOAD_LIMITS, 1024 * MiB), { fieldMax: 1024 * MiB })).toBe(
      "You can upload files up to 100 MiB.",
    );
    expect(capText(fileCap(ALLOW))).toBe(
      "You can upload files up to 100 GiB. Files larger than 100 MiB are added without a malware scan.",
    );
  });

  it("hold bundles to the scan limit only where larger files are refused", () => {
    expect(capText(bundleCap(UPLOAD_LIMITS), { noun: "bundles" })).toBe(
      "You can upload bundles up to 100 MiB.",
    );
    expect(capText(bundleCap(ALLOW), { noun: "bundles" })).toBe(
      "Bundles larger than 100 MiB are added without a malware scan.",
    );
    expect(overCap({ name: "staging.iki-bundle.tar.gz", size: 101 * MiB }, bundleCap(ALLOW))).toBe(
      undefined,
    );
    expect(
      overCap({ name: "staging.iki-bundle.tar.gz", size: 101 * MiB }, bundleCap(UPLOAD_LIMITS)),
    ).toBe("staging.iki-bundle.tar.gz is 101 MiB, larger than the 100 MiB upload limit.");
  });

  it("say a file one byte over in exact bytes, so it doesn't read as the limit itself", () => {
    const limit = { max: 100 * MiB, unscannedAbove: undefined };
    expect(overCap({ name: "plate-07.tif", size: 100 * MiB + 1 }, limit)).toBe(
      "plate-07.tif is 104,857,601 bytes, larger than the 100 MiB (104,857,600 bytes) upload limit.",
    );
    // Within rounding of the limit, but more than a byte over.
    expect(sizeAgainstLimit(105_277_030, 100 * MiB)).toEqual({
      size: "105,277,030 bytes",
      limit: "100 MiB (104,857,600 bytes)",
    });
    // Rounding already tells them apart, or they're the same: sizes read as they usually do.
    expect(sizeAgainstLimit(150 * MiB, 100 * MiB)).toEqual({ size: "150 MiB", limit: "100 MiB" });
    expect(sizeAgainstLimit(100 * MiB, 100 * MiB)).toEqual({ size: "100 MiB", limit: "100 MiB" });
    // A small limit reads to a decimal place, and the same holds there.
    expect(sizeAgainstLimit(MiB + 10_000, MiB)).toEqual({
      size: "1,058,576 bytes",
      limit: "1.0 MiB (1,048,576 bytes)",
    });
    expect(sizeAgainstLimit(1, 0)).toEqual({ size: "1 byte", limit: "0 bytes" });
    // A file within the cap reads as usual; one over it, beside the cap, as precisely.
    expect(sizeUnderCap(100 * MiB, limit)).toBe("100 MiB");
    expect(sizeUnderCap(100 * MiB + 1, limit)).toBe("104,857,601 bytes");
    expect(sizeUnderCap(100 * MiB + 1, { max: undefined, unscannedAbove: undefined })).toBe(
      "100 MiB",
    );
  });
});

describe("draft attachments", () => {
  it("uploads as a draft, and discards only a draft it uploaded when it's taken out", async () => {
    answer("POST /api/v1/uploads", respond(201, started({ state: "scanning", parts: [] })));
    answer("GET /api/v1/uploads/" + UPLOAD_ID, started({ state: "ready", file: FILE }));
    answer(`PUT /api/v1/files/${FILE.id}/draft-discard`, { ...FILE, draft_discarded: true });
    const file = new File([], "plate.csv", { type: "text/csv" });
    const made = await upload(file, PROJECT_ID, () => undefined, undefined, [], "", {
      draft: true,
    });
    expect(calls("POST", "/api/v1/uploads")[0]?.body).toMatchObject({ draft: true });

    // A file picked from Files, not uploaded here, is left as it is.
    await discardDraftUpload("00000000-0000-7000-8000-0000000f0010");
    expect(calls("PUT")).toEqual([]);

    await discardDraftUpload(made.id);
    const discarded = calls("PUT", `/api/v1/files/${FILE.id}/draft-discard`);
    expect(discarded.map((c) => c.body)).toEqual([{ discarded: true }]);
    // Taking a file out is often the last thing done before leaving the form.
    expect(discarded[0]?.keepalive).toBe(true);
    // Once only: it's no longer this page's draft.
    await discardDraftUpload(made.id);
    expect(calls("PUT")).toHaveLength(1);
  });
});
