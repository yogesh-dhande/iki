/**
 * Where a record is filed (ADR 0337), on its page: every folder it's in, in each project
 * you can read, each a link to the folder and, for its Editors, removable; and adding it to
 * a folder or moving it to another, from its ⋯ menu. The record is stored once, however
 * many folders hold it. Filing changes nothing in it: no revision is made, and a signed or
 * locked record is filed like any other.
 */

import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useState } from "react";

import { problemOf, projectsQuery, useApiMutation, type Project } from "../api";
import { apiRef, type Entity } from "../entities";
import { changePlacements, pathText, recordFoldersQuery, type FolderMembership } from "../folders";
import { ProblemAlert, RadioField, useMessages } from "../ui";
import { FolderIcon, FolderPicker } from "./folder-dialogs";

/** The projects it can be filed in: those it's in that you edit, its own first. */
export function useFilingProjects(entity: Entity): Project[] {
  const projects = useQuery(projectsQuery).data ?? [];
  return (entity.projects ?? [])
    .map((ref) => projects.find((p) => p.id === ref.id))
    .filter((p): p is Project => Boolean(p && p.can.edit && !p.archived));
}

/** Whether it's in a folder of a project you edit: what Move to folder… moves it from. */
export function useFiled(entity: Entity): boolean {
  const projects = useFilingProjects(entity);
  const placements = useQuery(recordFoldersQuery(apiRef(entity))).data ?? [];
  return placements.some((p) => projects.some((q) => q.id === p.project.id));
}

/** The folders it's in, under its title: each a link, and removable by its Editors. */
export function RecordFolders({ entity }: { entity: Entity }) {
  const placements = useQuery(recordFoldersQuery(apiRef(entity))).data ?? [];
  const filing = useFilingProjects(entity);
  const { say } = useMessages();
  const remove = useApiMutation(async (placement: FolderMembership) => {
    const leaf = placement.breadcrumb.at(-1);
    if (!leaf) return;
    await changePlacements(placement.project.id, [entity.id], leaf.id, null);
  });
  if (!placements.length) return null;
  // Its project is said where it's in more than one.
  const several = (entity.projects ?? []).length > 1;
  return (
    <div className="record-folders">
      <span className="record-folders-label" id={`folders-of-${entity.id}`}>
        In {placements.length === 1 ? "folder" : "folders"}
      </span>
      <ul className="record-folders-list" aria-labelledby={`folders-of-${entity.id}`}>
        {placements.map((placement) => {
          const leaf = placement.breadcrumb.at(-1);
          if (!leaf) return null;
          const where = pathText(placement.breadcrumb);
          const removable = filing.some((p) => p.id === placement.project.id);
          return (
            <li key={`${placement.project.id}:${leaf.id}`} className="folder-chip">
              <Link
                to="/projects/$slug/folders/"
                params={{ slug: placement.project.slug }}
                search={{ folder: leaf.id }}
                className="folder-chip-link"
              >
                <FolderIcon />
                {several ? (
                  <span className="folder-chip-project">{placement.project.name} › </span>
                ) : null}
                {where}
              </Link>
              {removable ? (
                <button
                  type="button"
                  className="folder-chip-remove"
                  aria-label={`Remove from ${where}`}
                  title="Remove from this folder. The record isn’t deleted."
                  disabled={remove.isPending}
                  onClick={() => {
                    remove.mutate(placement, {
                      onSuccess: () => {
                        say(
                          `Removed ${entity.hrid} from ${leaf.name}. It’s still in ${placement.project.name}.`,
                        );
                      },
                    });
                  }}
                >
                  <svg viewBox="0 0 16 16" aria-hidden="true" focusable="false">
                    <path d="M4.5 4.5l7 7m0-7l-7 7" />
                  </svg>
                </button>
              ) : null}
            </li>
          );
        })}
      </ul>
      {remove.error ? <ProblemAlert problem={problemOf(remove.error)} /> : null}
    </div>
  );
}

/** "Every folder it's in": moved from all of them, into one. */
const EVERY = "every";

/** Adding it to a folder, or moving it to one from a folder it's in, in a project you edit. */
export function RecordFilingDialog({
  entity,
  mode,
  onClose,
}: {
  entity: Entity;
  mode: "add" | "move";
  onClose: () => void;
}) {
  const projects = useFilingProjects(entity);
  const placements = useQuery(recordFoldersQuery(apiRef(entity))).data ?? [];
  const [from, setFrom] = useState<Record<string, string>>({});
  const inProject = (project: Project) =>
    placements.filter((p) => p.project.id === project.id && p.breadcrumb.length);
  // Where it's moved from, in this project: chosen, or the first folder it's in.
  const source = (project: Project) =>
    from[project.id] ?? inProject(project)[0]?.breadcrumb.at(-1)?.id;
  // For a move, the projects it's in a folder of.
  const offered = mode === "move" ? projects.filter((p) => inProject(p).length) : projects;
  return (
    <FolderPicker
      title={`${mode === "add" ? "Add" : "Move"} ${entity.hrid} to a folder`}
      intro={
        <p className="muted">
          {mode === "add"
            ? "It stays in any folders it’s in now. A record is stored once, however many folders hold it."
            : "It leaves the folder it’s moved from, and stays in any others."}{" "}
          Filing never changes the record: no new revision is made, and its signatures stay as they
          are.
        </p>
      }
      projects={offered}
      confirmLabel={mode === "add" ? "Add to folder" : "Move"}
      excluded={(folder, project) =>
        mode === "add"
          ? inProject(project).some((p) => p.breadcrumb.at(-1)?.id === folder.id)
          : source(project) !== EVERY && folder.id === source(project)
      }
      extra={(project) => {
        const here = inProject(project);
        if (mode !== "move" || here.length < 2) return null;
        return (
          <RadioField
            label="Move it from"
            value={source(project) ?? EVERY}
            onChange={(value) => {
              setFrom({ ...from, [project.id]: value });
            }}
            options={[
              ...here.map((p) => ({
                value: p.breadcrumb.at(-1)?.id ?? "",
                label: pathText(p.breadcrumb),
              })),
              {
                value: EVERY,
                label: "Every folder it’s in",
                description: "it’s left in this one only",
              },
            ]}
          />
        );
      }}
      onConfirm={async (project, to) => {
        if (!to) return "";
        const where = to.path.at(-1)?.name ?? "the folder";
        if (mode === "add") {
          await changePlacements(project.id, [entity.id], null, to.id);
          return `Added ${entity.hrid} to ${where}.`;
        }
        const chosen = source(project);
        if (chosen === EVERY || chosen === undefined) {
          await changePlacements(project.id, [entity.id], null, to.id, true);
        } else {
          await changePlacements(project.id, [entity.id], chosen, to.id);
        }
        return `Moved ${entity.hrid} to ${where}.`;
      }}
      onClose={onClose}
    />
  );
}

/** Records picked in a list, added to a folder of the list's project, or moved to one: a
 * move takes each out of every other folder it's in there, wherever it was. */
export function RecordsFilingDialog({
  project,
  records,
  mode,
  onClose,
}: {
  project: Project;
  records: readonly Pick<Entity, "id" | "hrid">[];
  mode: "add" | "move";
  onClose: (done: boolean) => void;
}) {
  const what =
    records.length === 1
      ? (records[0]?.hrid ?? "1 record")
      : `${records.length.toLocaleString()} records`;
  const one = records.length === 1;
  return (
    <FolderPicker
      title={`${mode === "add" ? "Add" : "Move"} ${what} to a folder`}
      intro={
        <p className="muted">
          {mode === "add"
            ? `${one ? "It stays" : "They stay"} in any folders ${one ? "it’s" : "they’re"} in now.`
            : `${one ? "It leaves" : "Each leaves"} every other folder in ${project.name}, and is filed in this one only.`}{" "}
          Filing never changes a record: no new revision is made, and signatures stay as they are.
        </p>
      }
      projects={[project]}
      confirmLabel={mode === "add" ? "Add to folder" : "Move"}
      onConfirm={async (_, to) => {
        if (!to) return "";
        const ids = records.map((r) => r.id);
        await changePlacements(project.id, ids, null, to.id, mode === "move");
        return `${mode === "add" ? "Added" : "Moved"} ${what} to ${to.path.at(-1)?.name ?? "the folder"}.`;
      }}
      onClose={() => {
        onClose(false);
      }}
      onDone={() => {
        onClose(true);
      }}
    />
  );
}
