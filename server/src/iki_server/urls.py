"""Root URL configuration."""

from django.urls import URLPattern, URLResolver, include, path, re_path

from iki_server.accounts import views as accounts
from iki_server.api import middleware, worker
from iki_server.api.v1 import api as api_v1
from iki_server.components import views as components
from iki_server.mcp import views as mcp
from iki_server.realtime import views as realtime
from iki_server.web import admin_area, viewers
from iki_server.web import views as web

handler500 = middleware.server_error

urlpatterns: list[URLPattern | URLResolver] = [
    path("", web.home, name="home"),
    path("login/", accounts.login, name="login"),
    path("logout/", accounts.logout, name="logout"),
    path("signed-out/", accounts.signed_out, name="signed_out"),
    path("setup/", include("iki_server.setup.urls")),
    # The admin area (ADR 0176): every organization-wide page is under /admin/, and
    # /admin/ itself opens the first one this person may open.
    path("admin/", admin_area.home, name="admin"),
    path("", include("iki_server.org.urls")),
    path("", include("iki_server.audit.urls")),
    path("", include("iki_server.scim.page_urls")),
    path("accounts/", include(accounts.allauth_urlpatterns)),
    path("scim/v2/", include("iki_server.scim.urls")),
    # Before the API's own routes: an async streaming view, outside django-ninja.
    path("api/v1/events", realtime.events, name="events"),
    path(
        "api/v1/entities/<str:ref>/comment-events",
        realtime.comment_events,
        name="comment-events",
    ),
    path("api/v1/runs/<str:ref>/events", realtime.run_events, name="run-events"),
    path("api/v1/batches/<str:ref>/events", realtime.batch_events, name="batch-events"),
    path(
        "api/v1/workflow-runs/<str:ref>/events",
        realtime.workflow_events,
        name="workflow-run-events",
    ),
    path("api/v1/compute/setups/<str:ref>/events", realtime.setup_events, name="setup-events"),
    path("api/v1/", api_v1.urls),
    # AI agents' (ADR 0013): MCP over Streamable HTTP.
    path("mcp", mcp.endpoint, name="mcp"),
    # Workers' (ADR 0043), under the version of the protocol this server speaks (ADR
    # 0441). Leasing waits for a job, and watching its jobs waits for one to be cancelled,
    # so they're async views outside django-ninja.
    path(f"worker/v{worker.PROTOCOL}/lease", worker.lease, name="worker_lease"),
    path(f"worker/v{worker.PROTOCOL}/watch", worker.watch_jobs, name="worker_watch_jobs"),
    path(f"worker/v{worker.PROTOCOL}/", worker.api.urls),
    # Any other version's: a worker that speaks one hears which this server speaks.
    re_path(r"^worker/v(?P<version>[0-9]{1,4})/", worker.other_protocol),
    path("", include("iki_server.oauth.urls")),
    path("", include("iki_server.oauth.page_urls")),
    path("", include("iki_server.notifications.urls")),
    path("notifications/", web.app, name="notifications"),
    path("work/", web.app, name="work"),  # My work (ADR 0122)
    # My work's reviews (ADR 0340): yours, and those that need someone else.
    path("work/reviews/", web.app, name="work_reviews"),
    path("work/substitutes/", web.app, name="work_substitutes"),
    path("admin/costs/", web.app, name="costs"),
    # The web app's: the organization's webhooks (project ones are in org.urls).
    path("admin/webhooks/", web.app, name="webhook_settings"),
    # Outside APIs and the projects each is approved for (ADR 0130).
    path("admin/outside-apis/", web.app, name="outside_api_settings"),
    # Each reviewed type's deployment default (ADR 0302).
    path("admin/review-procedures/", web.app, name="review_defaults"),
    path("admin/review-procedures/stages/<qualified:name>/", web.app, name="review_default_stages"),
    path("admin/compute/", web.app, name="compute"),
    path("admin/compute/workers/", web.app, name="compute_workers"),
    path("admin/compute/slurm/", web.app, name="compute_slurm"),
    path("admin/compute/quotas/", web.app, name="compute_quotas"),
    path("admin/compute/volumes/", web.app, name="compute_volumes"),
    path("admin/compute/images/", web.app, name="compute_images"),
    path("admin/webhooks/<uuid:webhook_id>/", web.app, name="webhook_setting"),
    # The files the malware scan holds, for Quarantine Admins (ADR 0217).
    path("admin/quarantine/", web.app, name="quarantine"),
    path("admin/quarantine/<uuid:decision_id>/", web.app, name="quarantined"),
    # The deployment's backups against their targets, for Org Admins (ADR 0366).
    path("admin/backup-health/", web.app, name="backup_health"),
    # The deployment's configuration for a qualification packet, for Org Admins and Auditors
    # (ADR 0392).
    path("admin/qa-configuration/", web.app, name="qa_configuration"),
    path("admin/moves/", web.app, name="moves"),
    path("admin/moves/<uuid:move_id>/", web.app, name="move"),
    # The zone new projects start in, which judges their dates (DA-S-5).
    path("admin/time-zone/", web.app, name="deployment_calendar"),
    # One of the reader's saved searches, by its own address: the sidebar's saved views.
    path("saved-searches/<uuid:saved_id>/", web.app, name="saved_search"),
    # Entities and their types (a project's entities are in org.urls).
    path("types/", web.app, name="entity_types"),
    path("types/<qualified:name>/", web.app, name="entity_type"),
    # Every record its reader can read, across projects, and one type's table (ADR 0176).
    path("entities/", web.app, name="entities"),
    path("entities/types/<qualified:name>/", web.app, name="entity_type_table"),
    path("entities/<str:ref>/", web.app, name="entity"),
    path("entities/<str:ref>/edit/", web.app, name="entity_edit"),
    path("entities/<str:ref>/audit/", web.app, name="entity_audit"),
    path("entities/<str:ref>/history/", web.app, name="entity_history"),
    path("entities/<str:ref>/lineage/", web.app, name="entity_lineage"),
    path("entities/<str:ref>/viewers/<str:viewer>/", web.app, name="entity_viewer"),
    path("entities/<str:ref>/components/<qualified:name>/", web.app, name="entity_component"),
    path("entities/<str:ref>/apps/<str:app>/", web.app, name="entity_app"),
    # A record as it was at a revision, read only (ADR 0189).
    path("entities/<str:ref>/revisions/<int:number>/", web.app, name="entity_revision"),
    # One of its electronic signatures: how it was authenticated, and its check (ADR 0124).
    path("entities/<str:ref>/signatures/<uuid:signature_id>/", web.app, name="entity_signature"),
    # Registry entries (ADR 0115): a registry's, for its registrars, and one entry.
    path("registries/<uuid:registry_id>/entries/", web.app, name="registry_entries"),
    path("entries/<str:ref>/", web.app, name="entry"),
    path("entries/<str:ref>/revisions/<int:number>/", web.app, name="entry_revision"),
    # Plugins' components, for the web app's sandboxed frames (ADR 0084).
    # The frames Iki's own viewers run in (ADR 0085).
    path("viewers/structure/", viewers.structure_frame, name="structure_frame"),
    path(
        "plugin-components/<qualified:name>/<str:digest>/<str:bridge>/",
        components.frame,
        name="component_frame",
    ),
    path(
        "plugin-components/<qualified:name>/<str:digest>.js",
        components.module,
        name="component_module",
    ),
    # Requests and runs across projects (ADR 0176); a project's are in org.urls.
    path("requests/", web.app, name="requests"),
    path("runs/", web.app, name="runs"),
    path("runs/<str:ref>/", web.app, name="run"),
    # Files across projects, and one file (ADR 0177); a project's are in org.urls.
    path("files/", web.app, name="files"),
    path("files/<uuid:file_id>/", web.app, name="file"),
    # Storage (ADR 0180): its places, receiving a request's material, a reconciliation, and
    # a container's map.
    path("storage/", web.app, name="storage"),
    path("storage/receive/<str:ref>/", web.app, name="storage_receive"),
    path(
        "storage/reconciliations/<uuid:reconciliation_id>/",
        web.app,
        name="storage_reconciliation",
    ),
    path("storage/<str:ref>/", web.app, name="storage_container"),
    path("batches/<str:ref>/", web.app, name="batch"),
    path("workflow-runs/<str:ref>/", web.app, name="workflow_run"),
    path("csp-report/", web.csp_report, name="csp_report"),
]
