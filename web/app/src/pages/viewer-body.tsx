/**
 * One of Iki's own viewers, showing an entity or what a saved view kept of one: the
 * sequence viewer, the structure viewer, the alignment viewer or the virtual gel. Apart from
 * the pages that show one, which load it when they draw it: the viewers are most of what
 * they weigh.
 */

import { createElement, useCallback, useMemo } from "react";
import "@ikisci/science/sequence-viewer";
// Each viewer loads its own styles as it's drawn. They're part of this page too, which isn't
// shown until they're in: so nobody sees a viewer without them, or its rows move as they come.
import "@ikisci/science/alignment-viewer.css";
import "@ikisci/science/sequence-viewer.css";
import "@ikisci/science/viewer-theme.css";
import type {
  FeatureEditRequest,
  SequenceViewerElement,
  SequenceData,
  SequenceFeature,
  SequenceOverlay,
} from "@ikisci/science/sequence-viewer";
import type { Entity, EntityType } from "../entities";
import type { Camera, Capture, FeatureRef, TargetState } from "../views";
import { AlignmentViewer } from "./alignment-viewer";
import { GelViewer } from "./entity-gel";
import { StructureViewer } from "./structure-viewer";

type AnyViewer = EntityType["viewers"][number];

/** What a viewer shows: an entity now, or as it was at a revision (for a saved view). */
export interface Source {
  title: string;
  values: Record<string, unknown>;
  files: Entity["files"];
  refs: Entity["refs"];
  /** The project to run actions in on what the viewer picks, if there's one. */
  owner_project?: Entity["owner_project"] | undefined;
}

/** A sequence viewer's features being edited by its reader: what they ask for goes to
 * `request`, and `onElement` is given the viewer, to put focus back in it. */
export interface FeatureEditing {
  request: (request: FeatureEditRequest) => void;
  onElement: (element: SequenceViewerElement | null) => void;
}

/** A viewer, showing `source` as `state` says: for a tab, or for one entity of a saved
 * view. */
export function ViewerBody({
  source,
  type,
  viewer,
  state,
  camera,
  onCapture,
  editing,
}: {
  source: Source;
  type: EntityType;
  viewer: AnyViewer;
  /** What a saved view kept of it. */
  state?: TargetState | undefined;
  /** Where a saved view's camera was, for the structure viewer. */
  camera?: Camera | undefined;
  onCapture?: ((capture: Capture | null) => void) | undefined;
  /** A tab's, for a reader who may change its features. */
  editing?: FeatureEditing | undefined;
}) {
  if (viewer.viewer === "gel") {
    return <GelViewer source={source} type={type} viewer={viewer} />;
  }
  if (viewer.viewer === "alignment") {
    return (
      <AlignmentViewer
        source={source}
        type={type}
        viewer={viewer}
        position={state?.position}
        onCapture={onCapture}
      />
    );
  }
  return viewer.viewer === "structure" ? (
    <StructureViewer
      source={source}
      type={type}
      viewer={viewer}
      camera={camera}
      state={state}
      onCapture={onCapture}
    />
  ) : (
    <SequenceViewer
      source={source}
      type={type}
      viewer={viewer}
      feature={state?.feature}
      onCapture={onCapture}
      editing={editing}
    />
  );
}

function SequenceViewer({
  source,
  type,
  viewer,
  feature,
  onCapture,
  editing,
}: {
  source: Source;
  type: EntityType;
  viewer: Extract<AnyViewer, { viewer: "sequence" }>;
  feature?: FeatureRef | undefined;
  onCapture?: ((capture: Capture | null) => void) | undefined;
  editing?: FeatureEditing | undefined;
}) {
  const editable = Boolean(editing && viewer.features);
  const data = useMemo((): SequenceData => {
    const value = source.values[viewer.sequence];
    const strands = viewer.strands ? source.values[viewer.strands] : undefined;
    const label = type.fields.find((field) => field.name === viewer.sequence)?.label;
    // The package validates each JSON feature, coordinate and numeric track before drawing.
    const features = viewer.features ? source.values[viewer.features] : undefined;
    // Read-only layers the type declares beside its own features, each with where its
    // intervals came from when it names a field that says.
    const overlays = (viewer.overlays ?? []).map((overlay): SequenceOverlay => {
      const found = source.values[overlay.field];
      const from = overlay.source ? source.values[overlay.source] : undefined;
      const fromLabel = type.fields.find((f) => f.name === overlay.source)?.label;
      return {
        id: overlay.field,
        label: overlay.label,
        features: Array.isArray(found) ? (found as SequenceFeature[]) : null,
        ...(typeof from === "string" && from.trim()
          ? { source: { label: fromLabel ?? "Source", value: from } }
          : {}),
      };
    });
    return {
      title: source.title,
      ...(overlays.length ? { overlays } : {}),
      alphabet: viewer.alphabet,
      sequence: typeof value === "string" ? value : "",
      ...(label ? { label } : {}),
      ...(feature ? { feature } : {}),
      ...(viewer.features
        ? { features: Array.isArray(features) ? (features as SequenceFeature[]) : [] }
        : {}),
      ...(strands === "single" || strands === "double" ? { strands } : {}),
      topology:
        viewer.topology && source.values[viewer.topology] === "circular" ? "circular" : "linear",
      tracks: viewer.tracks.map((track) => ({
        ...track,
        id: track.field,
        values: source.values[track.field] as (number | null)[] | null,
      })),
      ...(editable ? { editable } : {}),
    };
  }, [source, type, viewer, feature, editable]);
  const onElement = editing?.onElement;
  const setViewer = useCallback(
    (viewing: SequenceViewerElement | null) => {
      onElement?.(viewing);
      if (!viewing) {
        onCapture?.(null);
        return;
      }
      onCapture?.(() => {
        const shown = viewing.shownFeature;
        return Promise.resolve({ targets: [shown ? { feature: shown } : {}] });
      });
    },
    [onCapture, onElement],
  );
  const request = editing?.request;
  return createElement("iki-sequence-viewer", {
    data,
    ref: setViewer,
    ...(request
      ? {
          "onfeature-edit": (event: CustomEvent<FeatureEditRequest>) => {
            request(event.detail);
          },
        }
      : {}),
  });
}
