/**
 * The dialog that asks for an inspection export, loaded when it's first opened: a record's
 * page offers it from its ⋯ menu, and the app's first load shouldn't carry it.
 */

import { lazy, Suspense, type ComponentProps } from "react";

const Dialog = lazy(async () => ({
  default: (await import("./inspection-request")).InspectionDialog,
}));

export function InspectionDialog(props: ComponentProps<typeof Dialog>) {
  return (
    <Suspense fallback={null}>
      <Dialog {...props} />
    </Suspense>
  );
}
