/**
 * A monthly run budget (ADR 0050): what a person lets a trigger they turned on spend on
 * costly runs each UTC month without asking them. Within it, a run starts at once; past it,
 * or for a kind it doesn't cover, the run waits for their approval. Only they set, change or
 * revoke it, here in the web app.
 */

import { unwrap } from "@ikisci/sdk";
import { useState, type SubmitEvent } from "react";
import { Dialog, Heading, Modal, ModalOverlay } from "react-aria-components";

import { iki, problemOf, useApiMutation } from "../api";
import { money, monthName } from "../costs";
import { useForm } from "../forms";
import type { RunBudgetKind, RunCredential } from "../runs";
import {
  Button,
  CheckboxesField,
  ConfirmDialog,
  TextField,
  Time,
  useMessages,
  useNow,
} from "../ui";
import { listed } from "../views";

const KIND_WORDS: Record<RunBudgetKind, string> = {
  container: "container runs",
  vm: "VM runs",
  outside_api: "priced outside APIs",
};

/** "Container runs and priced outside APIs". */
export function coversText(kinds: readonly RunBudgetKind[]): string {
  const text = listed(
    (["container", "vm", "outside_api"] as const)
      .filter((k) => kinds.includes(k))
      .map((k) => KIND_WORDS[k]),
  );
  return text.charAt(0).toUpperCase() + text.slice(1);
}

export const RESERVE_NOTE =
  "While a run works, Iki reserves its estimated cost from the budget. Once it finishes, its actual cost counts instead, and that can be more or less than the estimate.";

/** A day and time, with its zone: when a budget ends. */
function moment(value: string): string {
  return new Date(value).toLocaleString("en-GB", {
    day: "numeric",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    timeZoneName: "short",
  });
}

/**
 * A credential's run budget: this month's spending and what it covers, with Set, Change
 * and Revoke. `what` names it in sentences (“Relax new structures”); `kinds` are what a new
 * budget covers unless the person chooses otherwise.
 */
export function RunBudgetSection({
  credential,
  what,
  kinds,
  where,
}: {
  credential: RunCredential;
  what: string;
  kinds: RunBudgetKind[];
  /** Where its outside APIs are approved: “this project”. */
  where: string;
}) {
  const [editing, setEditing] = useState(false);
  const [revoking, setRevoking] = useState(false);
  const now = useNow();
  const budget = credential.preauthorisation;
  const ended = budget?.expires_at ? new Date(budget.expires_at).getTime() <= now : false;
  const titleId = `budget-${credential.credential}`;
  return (
    <section className="run-budget" aria-labelledby={titleId}>
      <h3 className="run-budget-title" id={titleId}>
        Run budget
        {ended ? (
          <>
            {" "}
            <span className="badge badge-bad">Ended</span>
          </>
        ) : null}
      </h3>
      {budget ? (
        <>
          {ended && budget.expires_at ? (
            <p>
              This budget ended {moment(budget.expires_at)}, so costly runs wait for your approval
              again.
            </p>
          ) : null}
          <dl className="summary">
            <dt>Each month</dt>
            <dd>{money(budget.amount, budget.currency)}</dd>
            <dt>This month</dt>
            <dd>{monthName(budget.month)}, in UTC</dd>
            <dt>Spent</dt>
            <dd>{money(budget.spent, budget.currency)}</dd>
            <dt>Reserved</dt>
            <dd>
              {money(budget.reserved, budget.currency)}{" "}
              <span className="muted">for runs still working</span>
            </dd>
            <dt>Remaining</dt>
            <dd>{money(budget.remaining, budget.currency)}</dd>
            <dt>Covers</dt>
            <dd>{coversText(budget.kinds)}</dd>
            <dt>Set by</dt>
            <dd>{budget.authorised_by.name}</dd>
            <dt>Ends</dt>
            <dd>
              {budget.expires_at ? <Time value={budget.expires_at} /> : "When it’s turned off"}
            </dd>
          </dl>
        </>
      ) : (
        <p className="muted">
          No run budget, so each costly run it starts waits for your approval.
        </p>
      )}
      {credential.currency ? (
        <div className="actions">
          <Button
            variant="quiet"
            label={`${budget && !ended ? "Change budget" : budget ? "Set a new budget" : "Set a run budget"} for ${what}`}
            onClick={() => {
              setEditing(true);
            }}
          >
            {budget && !ended ? "Change budget" : budget ? "Set a new budget" : "Set a run budget"}
          </Button>
          {budget ? (
            <Button
              variant="quiet"
              label={`Revoke budget for ${what}`}
              onClick={() => {
                setRevoking(true);
              }}
            >
              Revoke budget
            </Button>
          ) : null}
        </div>
      ) : (
        <p className="muted">
          This deployment has no prices yet, so Iki can’t estimate what runs cost or keep a run
          budget. Each costly run waits for your approval.
        </p>
      )}
      {editing && credential.currency ? (
        <RunBudgetDialog
          credential={credential}
          currency={credential.currency}
          what={what}
          kinds={budget && !ended ? budget.kinds : kinds}
          where={where}
          onClose={() => {
            setEditing(false);
          }}
        />
      ) : null}
      {revoking ? (
        <RevokeRunBudget
          credential={credential}
          what={what}
          onClose={() => {
            setRevoking(false);
          }}
        />
      ) : null}
    </section>
  );
}

function RunBudgetDialog({
  credential,
  currency,
  what,
  kinds: initialKinds,
  where,
  onClose,
}: {
  credential: RunCredential;
  currency: string;
  what: string;
  kinds: RunBudgetKind[];
  where: string;
  onClose: () => void;
}) {
  const { say } = useMessages();
  const budget = credential.preauthorisation;
  const [amount, setAmount] = useState(budget ? budget.amount.toFixed(2) : "");
  const [kinds, setKinds] = useState<RunBudgetKind[]>(initialKinds);
  const save = useApiMutation(async (body: { amount: string; kinds: RunBudgetKind[] }) =>
    unwrap(
      await iki.PUT("/api/v1/run-preauthorisations/{credential}", {
        params: { path: { credential: credential.credential } },
        body,
      }),
    ),
  );
  const form = useForm(save.error, save.isPending);

  function submit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const number = Number(amount);
    const ok = form.validate({
      amount:
        !amount.trim() || !Number.isFinite(number) || number <= 0
          ? "Enter what it may spend in a month, such as 50."
          : !/^\d+(\.\d{1,2})?$/.test(amount.trim()) &&
            "Give it to the cent at most, such as 49.99.",
      kinds: !kinds.length && "Choose at least one kind of run.",
    });
    if (!ok) return;
    save.mutate(
      { amount: amount.trim(), kinds },
      {
        onSuccess: (saved) => {
          const shown = money(saved.amount, saved.currency);
          say(
            budget
              ? `Changed the run budget for ${what} to ${shown} a month.`
              : `Set a run budget of ${shown} a month for ${what}.`,
          );
          onClose();
        },
      },
    );
  }

  return (
    <ModalOverlay
      className="dialog-overlay"
      isOpen
      isDismissable={!save.isPending}
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
    >
      <Modal className="dialog">
        <Dialog className="dialog-body">
          <Heading slot="title" className="section-title">
            {budget ? `Run budget for ${what}` : `Set a run budget for ${what}`}
          </Heading>
          <form {...form.props} onSubmit={submit}>
            {form.alert}
            <p>
              Within the budget, its costly runs start without asking you. Past it, or for a kind it
              doesn’t cover, they wait for your approval.
            </p>
            <TextField
              label="Each month"
              value={amount}
              onChange={setAmount}
              error={form.errors["amount"]}
              help={`In ${currency}. Months are calendar months in UTC.`}
            />
            <CheckboxesField
              label="Covers"
              literal={false}
              value={kinds}
              onChange={setKinds}
              error={form.errors["kinds"]}
              help="A run that needs a kind you leave out waits for your approval."
              options={[
                { value: "container", label: "Container runs" },
                { value: "vm", label: "VM runs" },
                {
                  value: "outside_api",
                  label: "Priced outside APIs",
                  description: `Choosing this agrees, for you, to send data to the outside APIs approved for ${where}, as each API’s statement says.`,
                },
              ]}
            />
            <p className="muted">{RESERVE_NOTE}</p>
            <div className="actions">
              <Button variant="primary" type="submit" busy={save.isPending} busyText="Saving…">
                {budget ? "Save budget" : "Set budget"}
              </Button>
              <Button variant="quiet" onClick={onClose} disabled={save.isPending}>
                Cancel
              </Button>
            </div>
          </form>
        </Dialog>
      </Modal>
    </ModalOverlay>
  );
}

function RevokeRunBudget({
  credential,
  what,
  onClose,
}: {
  credential: RunCredential;
  what: string;
  onClose: () => void;
}) {
  const { say } = useMessages();
  const revoke = useApiMutation(async () => {
    unwrap(
      await iki.DELETE("/api/v1/run-preauthorisations/{credential}", {
        params: { path: { credential: credential.credential } },
      }),
    );
  });
  return (
    <ConfirmDialog
      isOpen
      title={`Revoke the run budget for ${what}?`}
      confirmLabel="Revoke budget"
      cancelLabel="Keep it"
      busy={revoke.isPending}
      problem={revoke.error ? problemOf(revoke.error) : undefined}
      onCancel={onClose}
      onConfirm={() => {
        revoke.mutate(undefined, {
          onSuccess: () => {
            say(
              `Revoked the run budget for ${what}. Its costly runs wait for your approval again.`,
            );
            onClose();
          },
        });
      }}
    >
      <p>
        From now on, each costly run it starts waits for your approval. Runs already started carry
        on. What they spent stays recorded.
      </p>
    </ConfirmDialog>
  );
}
