/**
 * Iki's own viewers on an entity's page, as its type configures them: the sequence
 * viewer, with the sequence's features, the read-only layers its type declares beside them,
 * and its tracks of per-residue values along it, the structure viewer, the alignment viewer
 * and the virtual gel. Each is a tab of the entity's. What can be run on it, such as a
 * search that adds a layer, is the record header's Run action.
 */

import { useParams } from "@tanstack/react-router";
import type { SequenceViewerElement } from "@ikisci/science/sequence-viewer";
import { useCallback, useMemo, useRef } from "react";
import { useFeatureEditor } from "../feature-editor";
import { usePageTitle } from "../layout";
import type { Capture } from "../views";
import { useEntity } from "./entity-header";
import { NoSuchTab } from "./errors";
import { SavedViews } from "./saved-views";
import { ViewerBody, type FeatureEditing } from "./viewer-body";

export function EntityViewer() {
  const { entity, type } = useEntity();
  const { viewer: name } = useParams({ from: "/entities/$ref/viewers/$viewer" });
  const viewer = type?.viewers.find((v) => v.viewer === name);
  const capture = useRef<Capture | null>(null);
  const onCapture = useCallback((fn: Capture | null) => {
    capture.current = fn;
  }, []);
  // Its features, edited where they're drawn, for a reader who may change them.
  const element = useRef<SequenceViewerElement | null>(null);
  const editor = useFeatureEditor(
    entity,
    type,
    viewer?.viewer === "sequence" ? viewer.features : null,
    // On the saved feature's row, found by where it is now: the dialog gives focus back to
    // the button that opened it, whose row someone else's change may have given to another
    // feature. Or, after a removal, on the row in its place.
    (index) => {
      element.current?.focusFeature(index);
    },
  );
  const request = editor.editable ? editor.request : null;
  const editing = useMemo(
    (): FeatureEditing | undefined =>
      request
        ? {
            request,
            onElement: (viewing) => {
              element.current = viewing;
            },
          }
        : undefined,
    [request],
  );
  usePageTitle(viewer ? `${viewer.label} of ${entity.title} (${entity.hrid})` : undefined);
  if (!viewer || !type) return <NoSuchTab />;
  return (
    <>
      <ViewerBody
        source={entity}
        type={type}
        viewer={viewer}
        onCapture={onCapture}
        editing={editing}
      />
      {editor.dialog}
      <SavedViews entity={entity} viewer={viewer} capture={capture} />
    </>
  );
}
