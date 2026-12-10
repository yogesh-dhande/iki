/**
 * Uploading a file from the browser, as the files API takes it (ADR 0036):
 *
 * 1. Its SHA-256, read a slice at a time so a file of any size fits in
 *    memory. The page yields between slices, so it stays responsive.
 *    (A worker would be faster, but the CSP's Trusted Types allow no script
 *    URLs, workers' included.)
 * 2. `POST /uploads` with its name, type, size and hash: the answer lists its
 *    parts, each with a signed URL to object storage.
 * 3. Each part PUT straight to storage, a few at a time, with progress. A
 *    part that fails is sent again; one whose URL expired is signed again.
 * 4. `POST /uploads/{id}/complete`, then Iki reads the bytes back to check
 *    them against the hash, then scans them before they can be used.
 *
 * Cancelling stops the transfers and cancels the upload, so storage keeps
 * nothing.
 */

import { ApiError, unwrap, type Schemas } from "@ikisci/sdk";
import { sha256 } from "@noble/hashes/sha2.js";
import { bytesToHex } from "@noble/hashes/utils.js";
import { queryOptions } from "@tanstack/react-query";

import { whileWorking } from "./activity";
import { iki, queryClient } from "./api";
import { formatSize } from "./entities";
import { FormatError, formatsQuery } from "./media";

export type UploadedFile = Schemas["FileOut"];
export type UploadLimits = Schemas["UploadLimitsOut"];

/** The deployment's upload limit and scan ceiling (ADR 0216), shared by every place that
 * uploads, so a file can be refused before it's read rather than after. */
export const uploadLimitsQuery = queryOptions({
  queryKey: ["upload-limits"],
  queryFn: async ({ signal }) => unwrap(await iki.GET("/api/v1/uploads/limits", { signal })),
  staleTime: 60_000,
});

export const LIMITS_UNKNOWN = "Couldn’t check the upload limit.";

/** What can be uploaded somewhere: up to `max` bytes, if known, and above `unscannedAbove`
 * without a malware scan, where the deployment allows that. */
export interface UploadCap {
  max: number | undefined;
  unscannedAbove: number | undefined;
}

/** A file's cap: the deployment's limit, or the field's own if that's lower. Under the
 * deployment's `refuse` policy its limit is already within what it scans. */
export function fileCap(limits: UploadLimits, fieldMax?: number | null): UploadCap {
  const max =
    fieldMax != null ? Math.min(fieldMax, limits.max_upload_bytes) : limits.max_upload_bytes;
  return {
    max,
    unscannedAbove:
      limits.oversize_policy === "allow" && limits.max_scan_bytes < max
        ? limits.max_scan_bytes
        : undefined,
  };
}

/** A bundle's cap: bundles have their own size limit, which the server checks; under
 * `refuse` none can be larger than the scan ceiling either. */
export function bundleCap(limits: UploadLimits): UploadCap {
  return limits.oversize_policy === "refuse"
    ? { max: limits.max_scan_bytes, unscannedAbove: undefined }
    : { max: undefined, unscannedAbove: limits.max_scan_bytes };
}

/** The cap in words, to show before someone chooses: "You can upload files up to 100 MiB."
 * Nothing if the field's own rule already says as much. */
export function capText(
  cap: UploadCap,
  { noun = "files", fieldMax }: { noun?: string; fieldMax?: number | null | undefined } = {},
): string {
  return [
    cap.max !== undefined && (fieldMax == null || cap.max < fieldMax)
      ? `You can upload ${noun} up to ${formatSize(cap.max)}.`
      : "",
    cap.unscannedAbove !== undefined
      ? `${noun.charAt(0).toUpperCase()}${noun.slice(1)} larger than ${formatSize(cap.unscannedAbove)} are added without a malware scan.`
      : "",
  ]
    .filter(Boolean)
    .join(" ");
}

/** A number of bytes, exactly: "104,857,601 bytes". */
export function exactBytes(bytes: number): string {
  return bytes === 1 ? "1 byte" : `${bytes.toLocaleString()} bytes`;
}

/**
 * A size and the limit it's measured against, each in words precise enough to tell them
 * apart. Rounded as sizes usually are ("150 MiB" and "100 MiB"), unless rounding makes them
 * read the same: then the size is in exact bytes and the limit gives its own
 * ("104,857,601 bytes" and "100 MiB (104,857,600 bytes)"). Every message that sets a file
 * against an upload or scan limit says them this way.
 */
export function sizeAgainstLimit(size: number, limit: number): { size: string; limit: string } {
  const rounded = { size: formatSize(size), limit: formatSize(limit) };
  if (size === limit || rounded.size !== rounded.limit) return rounded;
  return { size: exactBytes(size), limit: `${rounded.limit} (${exactBytes(limit)})` };
}

/** Why a file can't be uploaded under the cap, or undefined if it can. */
export function overCap(file: { name: string; size: number }, cap: UploadCap): string | undefined {
  if (cap.max === undefined || file.size <= cap.max) return undefined;
  const said = sizeAgainstLimit(file.size, cap.max);
  return `${file.name} is ${said.size}, larger than the ${said.limit} upload limit.`;
}

/** A file's size as the place choosing it shows it: precise enough, beside the cap it's
 * over, to see that it is. */
export function sizeUnderCap(size: number, cap: UploadCap | undefined): string {
  return cap?.max !== undefined && size > cap.max
    ? sizeAgainstLimit(size, cap.max).size
    : formatSize(size);
}

/**
 * Refuses a file over the cap before any of it is read. A file over the cap as last read is
 * checked against the deployment's limits as they are now, in case they were raised; the
 * server checks again when the upload starts, in case they're lowered.
 */
export async function checkCap(
  file: File,
  capOf: (limits: UploadLimits) => UploadCap,
): Promise<void> {
  const read = (fresh: boolean) =>
    queryClient.query(fresh ? { ...uploadLimitsQuery, staleTime: 0 } : uploadLimitsQuery);
  let limits: UploadLimits;
  try {
    limits = await read(false);
    if (overCap(file, capOf(limits))) limits = await read(true);
  } catch {
    throw new UploadFailed(`${LIMITS_UNKNOWN} Try again.`);
  }
  const problem = overCap(file, capOf(limits));
  if (problem) throw new UploadFailed(problem);
}

/** The answer to starting an upload. One refusing its size means the deployment's limits
 * changed since the page read them, so they're read again for what the page shows; the
 * server's own words say what the limit is now. */
export async function startAnswer<T>(
  request: Promise<{ data?: T; error?: unknown; response: Response }>,
): Promise<T> {
  try {
    return unwrap(await request);
  } catch (error) {
    if (error instanceof ApiError && error.problem.errors?.some((e) => e.pointer === "#/size")) {
      void queryClient.invalidateQueries({ queryKey: uploadLimitsQuery.queryKey });
    }
    throw error;
  }
}

export type Progress =
  | { phase: "hashing"; done: number; total: number }
  | { phase: "sending"; done: number; total: number }
  | { phase: "checking" }
  | { phase: "scanning" };

export function progressLabel(progress: Progress, name: string): string {
  const verb = {
    hashing: "Reading",
    sending: "Uploading",
    checking: "Checking",
    scanning: "Scanning",
  };
  return verb[progress.phase] + " " + name;
}

const SLICE = 1024 * 1024;
/** Parts in flight at once: enough to fill a lab's uplink, few enough for a laptop's. */
const PARALLEL = 4;
const TRIES = 4;

/** Waits, in milliseconds: before sending a part again, and between checks. Tests shorten them. */
export const timing = { retry: 500, poll: 500, maxPoll: 5000 };

export class UploadFailed extends Error {}

function aborted(signal: AbortSignal | undefined): void {
  if (signal?.aborted) throw new DOMException("The upload was cancelled.", "AbortError");
}

/** Lets the page draw and respond between slices. */
function yieldToPage(): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, 0));
}

/** Waits, as the upload's retries and checks do: cancelling it stops the wait. */
export function wait(ms: number, signal: AbortSignal | undefined): Promise<void> {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(resolve, ms);
    signal?.addEventListener(
      "abort",
      () => {
        clearTimeout(timer);
        reject(new DOMException("The upload was cancelled.", "AbortError"));
      },
      { once: true },
    );
  });
}

export async function sha256Of(
  file: Blob,
  onProgress?: (done: number) => void,
  signal?: AbortSignal,
): Promise<string> {
  const hash = sha256.create();
  for (let start = 0; start < file.size; start += SLICE) {
    aborted(signal);
    const slice = file.slice(start, Math.min(start + SLICE, file.size));
    hash.update(new Uint8Array(await slice.arrayBuffer()));
    onProgress?.(Math.min(start + SLICE, file.size));
    await yieldToPage();
  }
  return bytesToHex(hash.digest());
}

/** PUTs one part, reporting bytes sent. Resolves with the HTTP status. */
function put(
  url: string,
  body: Blob,
  onSent: (bytes: number) => void,
  signal: AbortSignal | undefined,
): Promise<number> {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    request.open("PUT", url);
    request.upload.onprogress = (event) => {
      onSent(event.loaded);
    };
    request.onload = () => {
      resolve(request.status);
    };
    request.onerror = () => {
      resolve(0);
    };
    const abort = () => {
      request.abort();
      reject(new DOMException("The upload was cancelled.", "AbortError"));
    };
    signal?.addEventListener("abort", abort, { once: true });
    request.onloadend = () => {
      signal?.removeEventListener("abort", abort);
    };
    request.send(body);
  });
}

/** Uploads the file to the project, recognized against the installed formats, its
 * data acquired `acquiredAt` (a day, or "" if the person didn't say: the file's own wins,
 * where its format records one, ADR 0177). The person waits on it, so they count as
 * active while it runs, however long it takes (ADR 0153). */
export function upload(
  file: File,
  projectId: string,
  onProgress: (progress: Progress) => void,
  signal?: AbortSignal,
  allowed: readonly string[] = [],
  acquiredAt = "",
  /** An attachment to a form or a notebook entry not yet saved (ADR 0342): if it's taken
   * out again before anything uses it, `discardDraftUpload` lets it age out of Files. */
  { draft = false }: { draft?: boolean } = {},
): Promise<UploadedFile> {
  return whileWorking(async () => {
    await checkCap(file, (limits) => fileCap(limits));
    aborted(signal);
    onProgress({ phase: "hashing", done: 0, total: file.size });
    const media = await queryClient.query(formatsQuery);
    const mediaType = await media.identify(file, allowed);
    aborted(signal);
    const made = await uploadNow(file, projectId, onProgress, signal, mediaType, acquiredAt, draft);
    if (draft) drafted.add(made.id);
    return made;
  });
}

/** The files this page uploaded as draft attachments. */
const drafted = new Set<string>();

/**
 * A draft attachment taken out of what it was uploaded for before that was saved: Files
 * shows it as unused, and it ages out unless something uses it (ADR 0342). Only a file this
 * page uploaded as a draft is discarded: one chosen from Files, or one an upload found
 * already there, is left as it is. Iki keeps any file a record, run or notebook uses.
 */
export async function discardDraftUpload(id: string): Promise<void> {
  if (!drafted.has(id)) return;
  drafted.delete(id);
  try {
    unwrap(
      await iki.PUT("/api/v1/files/{file_id}/draft-discard", {
        params: { path: { file_id: id } },
        body: { discarded: true },
        // Sent even if the page is left straight after: removing it is often the last thing
        // done before leaving a form.
        keepalive: true,
      }),
    );
  } catch {
    // Not one Iki takes back (it was there before, or something uses it): it stays.
  }
}

async function uploadNow(
  file: File,
  projectId: string,
  onProgress: (progress: Progress) => void,
  signal: AbortSignal | undefined,
  mediaType: string,
  acquiredAt: string,
  draft: boolean,
): Promise<UploadedFile> {
  const hash = await sha256Of(
    file,
    (done) => {
      onProgress({ phase: "hashing", done, total: file.size });
    },
    signal,
  );
  aborted(signal);
  const started = await startAnswer(
    iki.POST("/api/v1/uploads", {
      body: {
        project: projectId,
        name: file.name,
        media_type: mediaType,
        size: file.size,
        acquired_at: acquiredAt,
        sha256: hash,
        ...(draft ? { draft: true } : {}),
      },
    }),
  );
  try {
    if (started.state === "ready") return checked(started.file);
    if (started.state !== "pending") return await finished(started.id, onProgress, signal);
    await sendParts(
      file,
      started.parts,
      started.part_size,
      async (numbers) =>
        unwrap(
          await iki.POST("/api/v1/uploads/{upload_id}/parts", {
            params: { path: { upload_id: started.id } },
            body: { numbers },
          }),
        ),
      onProgress,
      signal,
    );
    aborted(signal);
    unwrap(
      await iki.POST("/api/v1/uploads/{upload_id}/complete", {
        params: { path: { upload_id: started.id } },
      }),
    );
    onProgress({ phase: "checking" });
    return await finished(started.id, onProgress, signal);
  } catch (error) {
    if (signal?.aborted) {
      // Nothing half-sent is kept.
      void iki.DELETE("/api/v1/uploads/{upload_id}", {
        params: { path: { upload_id: started.id } },
      });
    }
    throw error;
  }
}

/** Sends each part to its signed URL, a few at a time; ``resign`` signs parts again when
 * their URLs expired. Imports of bundles send theirs this way too. */
export async function sendParts(
  file: File,
  parts: Schemas["PartOut"][],
  partSize: number,
  resign: (numbers: number[]) => Promise<Schemas["PartOut"][]>,
  onProgress: (progress: Progress) => void,
  signal: AbortSignal | undefined,
): Promise<void> {
  const sent = new Map<number, number>();
  const report = () => {
    let done = 0;
    for (const bytes of sent.values()) done += bytes;
    onProgress({ phase: "sending", done, total: file.size });
  };
  report();
  const queue = [...parts];
  const sendOne = async (part: Schemas["PartOut"]) => {
    const start = (part.number - 1) * partSize;
    const body = file.slice(start, start + part.size);
    let url = part.url;
    for (let attempt = 1; ; attempt++) {
      aborted(signal);
      const status = await put(
        url,
        body,
        (bytes) => {
          sent.set(part.number, bytes);
          report();
        },
        signal,
      );
      if (status >= 200 && status < 300) {
        sent.set(part.number, part.size);
        report();
        return;
      }
      sent.set(part.number, 0);
      if (attempt >= TRIES) {
        throw new UploadFailed(
          status === 0
            ? "The file couldn’t reach storage. Check your connection, then try again."
            : `Storage refused part ${String(part.number)} (HTTP ${String(status)}). Try again.`,
        );
      }
      if (status === 403) {
        // Its URL expired (they last an hour): sign it again.
        const fresh = await resign([part.number]);
        url = fresh[0]?.url ?? url;
      }
      await wait(timing.retry * 2 ** (attempt - 1), signal);
    }
  };
  const lanes = Array.from({ length: Math.min(PARALLEL, queue.length) }, async () => {
    for (let part = queue.shift(); part; part = queue.shift()) await sendOne(part);
  });
  await Promise.all(lanes);
}

/** Waits for Iki to check the bytes. Large files take a while: it reads them back. */
async function finished(
  uploadId: string,
  onProgress: (progress: Progress) => void,
  signal: AbortSignal | undefined,
): Promise<UploadedFile> {
  for (let delay = timing.poll; ; delay = Math.min(delay * 1.5, timing.maxPoll)) {
    const current = unwrap(
      await iki.GET("/api/v1/uploads/{upload_id}", {
        // The upload owns this poll and its cancellation, independently of the current page.
        fetch: globalThis.fetch,
        params: { path: { upload_id: uploadId } },
      }),
    );
    if (current.state === "ready") return checked(current.file);
    if (current.state === "scanning") {
      onProgress({ phase: "scanning" });
    } else if (current.state !== "checking" && current.state !== "pending") {
      throw new UploadFailed(current.error || `The upload ${current.state}.`);
    }
    await wait(delay, signal);
  }
}

function checked(file: UploadedFile | null): UploadedFile {
  if (file === null) {
    throw new UploadFailed("The upload finished. You no longer have access to the file.");
  }
  if (!file.scan.usable) {
    if (file.scan.state === "infected") {
      throw new UploadFailed(`Iki quarantined ${file.name}. A Quarantine Admin can review it.`);
    }
    throw new UploadFailed(
      `Iki could not scan ${file.name}. This deployment holds unscanned files.`,
    );
  }
  return file;
}

/** What went wrong, in words, for any error an upload throws. */
export function uploadError(error: unknown): string {
  if (error instanceof UploadFailed || error instanceof FormatError) return error.message;
  if (error instanceof ApiError) return error.problem.errors?.[0]?.detail ?? error.problem.detail;
  return "The upload failed. Check your connection, then try again.";
}
