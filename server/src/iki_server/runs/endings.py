"""What follows when a run ends, however it ends: finished by its worker, failed, timed
out, cancelled or declined."""

from iki_server.audit import log as audit
from iki_server.runs import checkpoints
from iki_server.runs.models import ActionRun, Job, WorkflowRun


def disposition(run: ActionRun | WorkflowRun, job: Job | None = None) -> None:
    """Record the final transition, including paths that must not schedule more work."""
    if not run.finished:
        raise ValueError("Only a finished run has a disposition.")
    # Only server-defined codes and the verdict belong in the log. Imported runs
    # can carry arbitrary error fields, output differences and worker messages.
    error = run.error or (job.error if job else None)
    code = error.get("code") if isinstance(error, dict) else None
    data = {
        "outcome": run.status,
        "requested_by": str(run.requested_by_id),
        "error_code": code,
    }
    if isinstance(run, ActionRun):
        verdict = run.reproduction.get("matches") if isinstance(run.reproduction, dict) else None
        data.update(
            attempt=job.attempt if job else None,
            job=str(job.pk) if job else None,
            worker=str(job.worker_id) if job and job.worker_id else None,
            reproduction_matches=verdict if isinstance(verdict, bool) else None,
        )
        if run.imported:
            data["bundle_import"] = run.imported["import"]
            data["error_code"] = None if code is None else "imported_error"
        action = "run.ended"
    else:
        action = "workflow.ended"
    audit.record(action, target=run, project=run.project, data=data)


def ended(run: ActionRun, job: Job | None) -> None:
    """The run ended. Call inside the transaction that ended it: what follows is queued in
    it, so it happens exactly when the run has ended."""
    disposition(run, job)
    checkpoints.ended(run)
    if run.workflow_id is not None:
        # Its workflow moves on (ADR 0079).
        from iki_server.runs.tasks import advance_workflow

        advance_workflow.enqueue(str(run.workflow_id))
