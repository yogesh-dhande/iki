/**
 * Adding files from this computer, saying when their data was acquired (ADR 0177): in the
 * file picker, and in a project's Files tab. Where a file's format records when, Iki reads
 * it from the file and that wins; otherwise it's the day given here, or unknown. Never the
 * upload time.
 */

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { Dialog, Heading, Modal, ModalOverlay } from "react-aria-components";

import { formatSize } from "./entities";
import { refreshFor } from "./refreshed-when";
import { useMedia } from "./media";
import { Button, useMessages } from "./ui";
import {
  capText,
  fileCap,
  LIMITS_UNKNOWN,
  overCap,
  sizeUnderCap,
  upload,
  uploadError,
  uploadLimitsQuery,
  type Progress,
  type UploadCap,
  type UploadLimits,
} from "./uploads";

/** Today, in the person's own calendar: no day after it can be when data was acquired. */
function today(): string {
  const now = new Date();
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${String(now.getFullYear())}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
}

/** How far an upload has got, as one line. */
export function UploadStatus({ name, progress }: { name: string; progress: Progress }) {
  if (progress.phase === "scanning") return <>Scanning {name} for malware…</>;
  if (progress.phase === "checking") return <>Iki is checking {name}’s bytes…</>;
  const percent = progress.total ? Math.floor((progress.done / progress.total) * 100) : 100;
  return (
    <>
      {progress.phase === "hashing" ? "Reading" : "Uploading"} {name}: {percent}% (
      {formatSize(progress.done)} of {formatSize(progress.total)})
    </>
  );
}

/**
 * What the deployment lets someone upload, said where they choose files: its limit, unless
 * the field's own (`fieldMax`) is lower and already said, and where it allows them, the
 * size above which files are added without a malware scan. Inline, for a help line.
 */
export function UploadLimit({
  fieldMax,
  cap = (limits) => fileCap(limits, fieldMax),
  noun = "files",
  paragraph = false,
}: {
  fieldMax?: number | null | undefined;
  cap?: (limits: UploadLimits) => UploadCap;
  noun?: string;
  /** A paragraph of its own, rather than words in a help line: none if there's nothing to
   * say. */
  paragraph?: boolean;
}) {
  // Its question stays asked while it's on the page, even when there's nothing to say:
  // one that came and went with an error would ask again each time it came.
  const limits = useQuery(uploadLimitsQuery);
  let said: ReactNode = null;
  if (limits.isError) {
    said = (
      <>
        {LIMITS_UNKNOWN}{" "}
        <Button variant="quiet" onClick={() => void limits.refetch()}>
          Try again
        </Button>
      </>
    );
  } else if (limits.data) {
    said = capText(cap(limits.data), { noun, fieldMax }) || null;
  }
  if (said === null) return null;
  return paragraph ? <p className="muted">{said}</p> : <span>{said}</span>;
}

/** When the files' data was acquired, as the person adding them says: optional. */
export function AcquiredField({
  value,
  onChange,
  several,
  error,
}: {
  value: string;
  onChange: (value: string) => void;
  several: boolean;
  error?: string | undefined;
}) {
  const id = useId();
  const dated = useMedia()
    .formats.filter((f) => f.reader)
    .map((f) => f.label);
  return (
    <div className={error ? "field field-invalid" : "field"}>
      <label htmlFor={id}>
        {several ? "When their data was acquired" : "When its data was acquired"}
        <span className="optional"> (optional)</span>
      </label>
      {error ? (
        <p className="field-error" id={`${id}-error`}>
          {error}
        </p>
      ) : null}
      <input
        id={id}
        type="date"
        className="file-acquired-input"
        value={value}
        max={today()}
        aria-invalid={error ? "true" : undefined}
        aria-describedby={error ? `${id}-error ${id}-help` : `${id}-help`}
        onChange={(event) => {
          onChange(event.target.value);
        }}
      />
      <p className="field-help" id={`${id}-help`}>
        Iki uses the date in the file when its format records one.{" "}
        {dated.length
          ? `Formats Iki checks include ${new Intl.ListFormat("en").format(dated)}. `
          : ""}
        For other files, give the day here or leave it unknown.
      </p>
    </div>
  );
}

/** The files chosen from this computer, before they're sent: what they are, and when. One
 * over the upload limit (the deployment's, or the field's `maxSize` if lower) says so and
 * stays behind; the others go. */
export function UploadStep({
  files,
  onUpload,
  onBack,
  backLabel = "Back",
  maxSize,
}: {
  files: readonly File[];
  onUpload: (files: File[], acquiredAt: string) => void;
  onBack: () => void;
  backLabel?: string;
  maxSize?: number | null | undefined;
}) {
  const [acquiredAt, setAcquiredAt] = useState("");
  const limits = useQuery(uploadLimitsQuery);
  const cap = limits.data ? fileCap(limits.data, maxSize) : undefined;
  const refused = files.map((file) => (cap ? overCap(file, cap) : undefined));
  const permitted = cap ? files.filter((_, i) => !refused[i]) : [];
  const late = acquiredAt > today();
  const count = permitted.length || files.length;
  return (
    <div className="file-upload-step">
      <UploadLimit fieldMax={maxSize} paragraph />
      <ul className="file-upload-list">
        {files.map((file, i) => {
          const problem = refused[i];
          return (
            <li key={`${String(i)} ${file.name}`}>
              <span className="file-upload-name">{file.name}</span>{" "}
              <span className="muted">{sizeUnderCap(file.size, cap)}</span>
              {problem ? <p className="field-error">{problem}</p> : null}
            </li>
          );
        })}
      </ul>
      <AcquiredField
        value={acquiredAt}
        onChange={setAcquiredAt}
        several={files.length > 1}
        error={late ? "Its data can’t have been acquired after today: check the day." : undefined}
      />
      <div className="actions">
        <Button
          variant="primary"
          disabled={late || permitted.length === 0}
          onClick={() => {
            onUpload(permitted, acquiredAt);
          }}
        >
          {files.length === 1
            ? "Upload it"
            : `Upload ${String(count)} ${count === 1 ? "file" : "files"}`}
        </Button>
        <Button variant="quiet" onClick={onBack}>
          {backLabel}
        </Button>
      </div>
    </div>
  );
}

type Sending =
  | { state: "waiting" }
  | { state: "sending"; progress: Progress | null }
  | { state: "added" }
  | { state: "failed"; problem: string };

/** At most this many files send at once; each sends its parts a few at a time too. */
const AT_ONCE = 3;

/** A project's Files tab's Upload files: chosen here, then sent, each with its progress. */
export function UploadFiles({
  projectId,
  projectName,
}: {
  projectId: string;
  projectName: string;
}) {
  const input = useRef<HTMLInputElement>(null);
  const [files, setFiles] = useState<File[]>([]);
  const [sending, setSending] = useState<Sending[] | null>(null);
  const transfer = useRef<AbortController | null>(null);
  const client = useQueryClient();
  const { say } = useMessages();
  const busy = sending?.some((s) => s.state === "waiting" || s.state === "sending") ?? false;

  // Leaving the page stops what's still sending.
  useEffect(
    () => () => {
      transfer.current?.abort();
    },
    [],
  );

  const close = () => {
    transfer.current?.abort();
    transfer.current = null;
    setFiles([]);
    setSending(null);
  };

  async function send(chosen: readonly File[], acquiredAt: string) {
    const controller = new AbortController();
    transfer.current = controller;
    const states: Sending[] = chosen.map(() => ({ state: "waiting" }));
    const show = (i: number, next: Sending) => {
      states[i] = next;
      if (!controller.signal.aborted) setSending([...states]);
    };
    setSending([...states]);
    let next = 0;
    const worker = async () => {
      while (next < chosen.length && !controller.signal.aborted) {
        const i = next++;
        const file = chosen[i];
        if (!file) continue;
        show(i, { state: "sending", progress: null });
        try {
          await upload(
            file,
            projectId,
            (progress) => {
              show(i, { state: "sending", progress });
            },
            controller.signal,
            undefined,
            acquiredAt,
          );
          show(i, { state: "added" });
        } catch (failure) {
          show(i, { state: "failed", problem: uploadError(failure) });
        }
      }
    };
    await Promise.all(Array.from({ length: Math.min(AT_ONCE, chosen.length) }, worker));
    if (controller.signal.aborted) return;
    transfer.current = null;
    refreshFor(client, "files uploaded");
    const added = states.filter((s) => s.state === "added").length;
    if (added === chosen.length) {
      say(
        added === 1 ? `Added ${chosen[0]?.name ?? "the file"}.` : `Added ${String(added)} files.`,
      );
      close();
    }
  }

  return (
    <>
      <Button
        onClick={() => {
          input.current?.click();
        }}
      >
        Upload files
      </Button>
      <input
        ref={input}
        type="file"
        hidden
        multiple
        aria-label="Upload files"
        onChange={(event) => {
          const chosen = [...(event.target.files ?? [])];
          event.target.value = "";
          if (chosen.length) setFiles(chosen);
        }}
      />
      <ModalOverlay
        className="dialog-overlay"
        isOpen={files.length > 0}
        isDismissable={!busy}
        onOpenChange={(open) => {
          if (!open) close();
        }}
      >
        <Modal className="dialog">
          <Dialog className="dialog-body">
            <Heading slot="title" className="section-title">
              {files.length === 1
                ? `Upload a file to ${projectName}`
                : `Upload files to ${projectName}`}
            </Heading>
            {sending ? (
              <>
                <ul className="file-upload-list" aria-live="polite">
                  {files.map((file, i) => {
                    const s = sending[i] ?? { state: "waiting" };
                    return (
                      <li key={`${String(i)} ${file.name}`}>
                        {s.state === "sending" && s.progress ? (
                          <UploadStatus name={file.name} progress={s.progress} />
                        ) : (
                          <>
                            <span className="file-upload-name">{file.name}</span>{" "}
                            <span className={s.state === "failed" ? "field-error" : "muted"}>
                              {s.state === "waiting"
                                ? "Waiting"
                                : s.state === "sending"
                                  ? "Starting…"
                                  : s.state === "added"
                                    ? "Added"
                                    : s.problem}
                            </span>
                          </>
                        )}
                      </li>
                    );
                  })}
                </ul>
                <div className="actions">
                  <Button variant="quiet" onClick={close}>
                    {busy ? "Cancel" : "Close"}
                  </Button>
                </div>
              </>
            ) : (
              <UploadStep
                files={files}
                backLabel="Cancel"
                onBack={close}
                onUpload={(permitted, acquiredAt) => {
                  // Those over the limit stay behind; the dialog follows the others.
                  setFiles(permitted);
                  void send(permitted, acquiredAt);
                }}
              />
            )}
          </Dialog>
        </Modal>
      </ModalOverlay>
    </>
  );
}
