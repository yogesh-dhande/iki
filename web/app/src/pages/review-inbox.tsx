/**
 * My work's reviews (ADR 0340): the review stages you're named for, once each record gets
 * to yours, soonest due first; and, for a project's Admins, those whose reviewer can't
 * review them any more, until someone else is named. Each opens its record where it's
 * reviewed. They follow live updates, as My work does.
 */

import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { Link, useNavigate, useSearch } from "@tanstack/react-router";
import { useId } from "react";

import { problemOf, projectsQuery } from "../api";
import { typeLabel, typesQuery } from "../entities";
import { usePageTitle } from "../layout";
import {
  dueWords,
  inboxQuery,
  substitutesQuery,
  type ReviewAssignment,
} from "../review-assignments";
import { Badge, Button, Loading, PageHeader, ProblemAlert, SelectField, useNow } from "../ui";
import { WorkTabs } from "./work-tabs";

type Tab = "reviews" | "substitutes";

export function ReviewInbox() {
  return <ReviewList tab="reviews" />;
}

export function ReviewSubstitutes() {
  return <ReviewList tab="substitutes" />;
}

function ReviewList({ tab }: { tab: Tab }) {
  usePageTitle(tab === "reviews" ? "My reviews" : "Reviews that need someone else");
  const from = tab === "reviews" ? "/work/reviews" : "/work/substitutes";
  const search = useSearch({ from });
  const navigate = useNavigate({ from });
  const projects = useQuery(projectsQuery).data;
  const listed = useInfiniteQuery(
    tab === "reviews" ? inboxQuery(search.project) : substitutesQuery(search.project),
  );
  const items = listed.data?.pages.flatMap((p) => p.items) ?? [];
  const shown = (projects ?? []).filter((p) =>
    tab === "reviews" ? p.my_role : p.can.manage && !p.archived,
  );
  const here = search.project ? " here" : "";
  return (
    <>
      <PageHeader title="My work" />
      <WorkTabs search={search} {...(tab === "substitutes" ? { admin: true } : {})} />
      <div className="toolbar" role="group" aria-label="Filters">
        <SelectField
          label="Project"
          value={search.project ?? ""}
          onChange={(value) => {
            void navigate({ search: value ? { project: value } : {}, replace: true });
          }}
          options={[
            { value: "", label: "All projects" },
            ...shown.map((p) => ({ value: p.id, label: p.name })),
          ]}
        />
      </div>
      {listed.isPending ? (
        <Loading label={tab === "reviews" ? "Loading your reviews…" : "Loading…"} />
      ) : listed.isError ? (
        <ProblemAlert problem={problemOf(listed.error)} />
      ) : items.length === 0 ? (
        <section className="card empty">
          {tab === "reviews" ? (
            <>
              <h2>No reviews for you{here}</h2>
              <p>
                When someone names you to review a record, it’s here once the record gets to your
                stage, and you’re told.
              </p>
            </>
          ) : (
            <>
              <h2>Every review has a reviewer{here}</h2>
              <p>
                When a named reviewer can’t review a record any more, such as after a role change or
                an edit of their own, it’s here until someone else is named. Only the projects
                you’re an Admin of are shown.
              </p>
            </>
          )}
        </section>
      ) : (
        <>
          <ul
            className="rows"
            aria-label={tab === "reviews" ? "Your reviews" : "Reviews that need someone else"}
          >
            {items.map((item) => (
              <ReviewRow key={item.id} item={item} tab={tab} />
            ))}
          </ul>
          {listed.hasNextPage ? (
            <p>
              <Button
                busy={listed.isFetchingNextPage}
                busyText="Loading…"
                onClick={() => void listed.fetchNextPage()}
              >
                Show more
              </Button>
            </p>
          ) : null}
        </>
      )}
    </>
  );
}

function ReviewRow({ item, tab }: { item: ReviewAssignment; tab: Tab }) {
  const id = useId();
  const types = useQuery(typesQuery).data;
  const projects = useQuery(projectsQuery).data;
  const now = useNow();
  const due = dueWords(item.due_at, now);
  const project = projects?.find((p) => p.id === item.project);
  const name = item.title !== item.hrid ? `${item.title} (${item.hrid})` : item.hrid;
  return (
    <li className="row">
      <div className="row-main">
        <span className="row-title" id={`${id}-title`}>
          {/* Straight to where it's reviewed, or to who reviews it, for someone else. */}
          <Link
            to="/entities/$ref/"
            params={{ ref: item.hrid }}
            search={project ? { project: project.slug } : {}}
            hash={tab === "reviews" ? "signatures" : "reviewers"}
          >
            {name}
          </Link>{" "}
          <Badge muted>{item.stage_label}</Badge>
          {due.overdue ? (
            <>
              {" "}
              <Badge>Overdue</Badge>
            </>
          ) : null}
        </span>
        <span className="row-meta">
          {[
            typeLabel(types, item.entity_type),
            project?.name,
            `${due.overdue ? "Was due" : "Due"} ${due.text}`,
            tab === "reviews"
              ? `Named by ${item.assigned_by.name}`
              : `${item.assignee.name}, named by ${item.assigned_by.name}`,
          ]
            .filter(Boolean)
            .join(" · ")}
        </span>
        {tab === "substitutes" && item.invalid_reason ? (
          <span className="row-meta">{item.invalid_reason}</span>
        ) : null}
      </div>
    </li>
  );
}
