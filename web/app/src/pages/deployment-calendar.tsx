/**
 * Admin → Time zone (DA-S-5): for Org Admins, the deployment's time zone, which each new
 * project starts in. A project's own zone judges its dates (expiry, retest, stability pulls,
 * due dates), and its Admins can change it; changing this one changes no existing project.
 */

import { unwrap } from "@ikisci/sdk";
import { useQueryClient, useSuspenseQuery } from "@tanstack/react-query";
import { useState, type SubmitEvent } from "react";

import { iki, useApiMutation } from "../api";
import {
  DEPLOYMENT_CALENDAR,
  deploymentCalendarQuery,
  TimeZonePicker,
  zoneLabel,
} from "../calendar";
import { useForm } from "../forms";
import { usePageTitle } from "../layout";
import { Button, PageHeader, useMessages } from "../ui";

export function DeploymentCalendarPage() {
  usePageTitle("Deployment time zone");
  const saved = useSuspenseQuery(deploymentCalendarQuery).data;
  const client = useQueryClient();
  const { say } = useMessages();
  // What's picked, until it's saved: then the saved zone shows again.
  const [picked, setPicked] = useState<string | null | undefined>(undefined);
  const zone = picked === undefined ? saved.time_zone : picked;
  const save = useApiMutation(async (time_zone: string) =>
    unwrap(await iki.PATCH("/api/v1/deployment/calendar", { body: { time_zone } })),
  );
  const form = useForm(save.error, save.isPending);

  function submit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!form.validate({ time_zone: zone ? undefined : "Choose a time zone." }) || !zone) return;
    save.mutate(zone, {
      onSuccess: (changed) => {
        client.setQueryData(DEPLOYMENT_CALENDAR, changed);
        setPicked(undefined);
        say(`New projects start in ${zoneLabel(changed.time_zone)} now.`);
      },
    });
  }

  return (
    <>
      <PageHeader
        title="Deployment time zone"
        description="This sets the default time zone for new projects."
      />
      <section className="card">
        <p>
          Each project judges dates such as a lot’s expiry, a retest or a stability pull by midnight
          in its own time zone. New projects start in this one. Changing it doesn’t change existing
          projects: their Admins set each one’s zone in its settings.
        </p>
        {form.alert}
        <form {...form.props} onSubmit={submit}>
          <TimeZonePicker
            label="Time zone for new projects"
            help="Type a city or region, such as Tokyo or New York."
            value={zone}
            onChange={setPicked}
            error={form.errors["time_zone"]}
          />
          <Button
            type="submit"
            variant="primary"
            busy={save.isPending}
            busyText="Saving…"
            disabled={zone === saved.time_zone}
          >
            Save
          </Button>
        </form>
      </section>
    </>
  );
}
