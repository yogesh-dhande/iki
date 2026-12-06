from django.urls import URLPattern, path

from iki_server.org import views
from iki_server.plugins import pages as plugin_pages
from iki_server.signatures import pages as signature_pages
from iki_server.web.views import app

app_name = "org"

urlpatterns: list[URLPattern] = [
    # The web app's pages. The names stay, for links from server-rendered pages.
    path("projects/", app, name="project_list"),
    path("projects/new/", app, name="project_new"),
    path("projects/<slug:slug>/", app, name="project_detail"),
    path("projects/<slug:slug>/members/", app, name="project_members"),
    path("projects/<slug:slug>/entities/", app, name="project_entities"),
    path("projects/<slug:slug>/entities/new/", app, name="project_entity_new"),
    path("projects/<slug:slug>/notebook/", app, name="project_notebook"),
    # Its notebook library (ADR 0335): protocols and templates, and one of each.
    path("projects/<slug:slug>/notebook/protocols/", app, name="project_protocols"),
    path("projects/<slug:slug>/notebook/protocols/<str:ref>/", app, name="project_protocol"),
    path("projects/<slug:slug>/notebook/templates/", app, name="project_templates"),
    path("projects/<slug:slug>/notebook/templates/<str:ref>/", app, name="project_template"),
    path(
        "projects/<slug:slug>/notebook/templates/<str:ref>/compare/",
        app,
        name="project_template_compare",
    ),
    # Importing a spreadsheet (ADR 0178), and an import at its step.
    path("projects/<slug:slug>/entities/import/", app, name="project_sheet_import"),
    path(
        "projects/<slug:slug>/entities/import/<uuid:import_id>/",
        app,
        name="project_sheet_import_detail",
    ),
    # Its folders (ADR 0337), at the top level or ?folder=.
    path("projects/<slug:slug>/folders/", app, name="project_folders"),
    path("projects/<slug:slug>/requests/", app, name="project_requests"),
    path("projects/<slug:slug>/runs/", app, name="project_runs"),
    path("projects/<slug:slug>/runs/new/", app, name="project_run_new"),
    path("projects/<slug:slug>/files/", app, name="project_files"),
    # Its instrument collection rules (row 62ak): the list, a new one, one, and its editor.
    path("projects/<slug:slug>/files/collection/", app, name="project_collection_rules"),
    path("projects/<slug:slug>/files/collection/new/", app, name="project_collection_rule_new"),
    path(
        "projects/<slug:slug>/files/collection/<uuid:rule_id>/",
        app,
        name="project_collection_rule",
    ),
    path(
        "projects/<slug:slug>/files/collection/<uuid:rule_id>/edit/",
        app,
        name="project_collection_rule_edit",
    ),
    path("projects/<slug:slug>/stock/", app, name="project_stock"),
    # Automation's three (ADR 0176).
    path("projects/<slug:slug>/automation/", app, name="project_automation"),
    path("projects/<slug:slug>/automation/workflows/", app, name="project_workflows"),
    path("projects/<slug:slug>/automation/workflows/new/", app, name="project_workflow_new"),
    path("projects/<slug:slug>/automation/triggers/", app, name="project_triggers"),
    path("projects/<slug:slug>/automation/webhooks/", app, name="project_webhooks"),
    path(
        "projects/<slug:slug>/automation/webhooks/<uuid:webhook_id>/",
        app,
        name="project_webhook",
    ),
    path("projects/<slug:slug>/settings/", app, name="project_settings"),
    path("projects/<slug:slug>/settings/starters/", app, name="project_starters"),
    path(
        "projects/<slug:slug>/settings/review-stages/<qualified:name>/",
        app,
        name="project_review_stages",
    ),
    path("projects/<slug:slug>/imports/<uuid:import_id>/", app, name="project_import"),
    # Its inspection exports (ADR 0343), and one export's page.
    path("projects/<slug:slug>/inspection/", app, name="project_inspection"),
    path(
        "projects/<slug:slug>/inspection/<uuid:export_id>/",
        app,
        name="project_inspection_export",
    ),
    path("projects/<slug:slug>/apps/drafts/<uuid:draft>/", app, name="project_app_draft"),
    # Teams (ADR 0364): the list, a team's page with its roster, and its settings.
    path("teams/", app, name="team_list"),
    path("teams/<slug:slug>/", app, name="team_detail"),
    path("teams/<slug:slug>/settings/", app, name="team_settings"),
    path("admin/legal-holds/", views.legal_holds, name="legal_holds"),
    path("admin/signatures/", signature_pages.signatures, name="signatures"),
    path("admin/registries/", views.registry_list, name="registries"),
    path("admin/registries/<uuid:registry_id>/", views.registry_detail, name="registry"),
    path("admin/plugins/", plugin_pages.plugins, name="plugins"),
    path("admin/plugins/<plugin:name>/", plugin_pages.plugin, name="plugin"),
    path("admin/people/", views.people, name="people"),
    path("admin/people/<uuid:user_id>/", views.person, name="person"),
    path("admin/service-accounts/", views.service_accounts, name="service_accounts"),
    path("admin/service-accounts/<uuid:user_id>/", views.service_account, name="service_account"),
]
