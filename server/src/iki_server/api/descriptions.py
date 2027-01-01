"""Descriptions shared by the HTTP reference (ADR 0429)."""

RESOURCE = (
    "The path of what the request made, such as /api/v1/entities/{id}. A 200 points to the record "
    "the project already had. A replay may leave it out."
)
REDIRECT = (
    "A signed object-store URL that downloads the file under its name for five minutes, with no "
    "Iki token. Call this operation again for a new one."
)
STREAM_RESPONSE = (
    "A Server-Sent Events stream. It starts with `ready`: read what you need then, and nothing "
    "after it is missed. A comment keeps it open every 20 seconds. `resync` means events may have "
    "been lost, so read again. It sends `signed_out` and closes when the session or token is no "
    "longer valid, and closes after at most 30 minutes. Reconnect and read again on the new "
    "`ready`. Too many open streams give 429, and a busy server gives 503, each with Retry-After."
)

#: Summaries for views that name none, in place of the title Ninja makes from the view's name.
SUMMARIES = {
    "change_deployment_calendar": "Change the deployment calendar",
    "control_collection_rule": "Approve, dry-run, start or stop a collection rule",
    "create_collection_rule": "Create a collection rule",
    "delete_comment_message": "Delete a comment",
    "deployment_calendar": "Get the deployment calendar",
    "download_inspection": "Download an inspection export",
    "edit_comment_message": "Edit a comment",
    "get_collection_rule": "Get a collection rule",
    "get_comment_thread": "Get a comment thread",
    "get_file_collection": "Get how a file was collected",
    "get_inspection": "Get an inspection export",
    "inspection_export_content_url": "Get a download link for an inspection export",
    "link_collected_file": "Link a collected file to a record or run",
    "list_collected_files": "List a collection rule's files",
    "list_collection_acquisitions": "List a collection rule's acquisitions",
    "list_collection_flags": "List collected files that changed at their source",
    "list_collection_preview": "List what a collection rule's dry run found",
    "list_collection_rule_versions": "List a collection rule's editions",
    "list_collection_rules": "List a project's collection rules",
    "list_comment_message_history": "List a comment's earlier versions",
    "list_comment_messages": "List a thread's comments",
    "list_comment_threads": "List a record's comment threads",
    "list_inspections": "List your inspection exports in a project",
    "open_comment_thread": "Start a comment thread on a record",
    "reply_from_comment_notification": "Reply from a mention notification",
    "reply_to_comment_thread": "Reply to a comment thread",
    "search_comments": "Search comments",
    "set_comment_thread_state": "Resolve or reopen a comment thread",
    "update_collection_rule": "Save a new edition of a collection rule",
}

STREAM_SUMMARIES = {
    "batch_events": "Follow a batch's runs live",
    "comment_events": "Follow a record's discussion live",
    "events": "Follow your notifications and work live",
    "run_events": "Follow a run live",
    "setup_events": "Follow an environment setup build live",
    "workflow_events": "Follow a workflow run live",
}

OPERATIONS = {
    "batch_events": (
        "Streams `run`, with the run's ID, whenever one of a batch's runs changes status. On "
        "`ready`, `run` and `resync`, read the batch's runs with `GET /runs?batch=`. Takes the "
        "batch's HRID or ID, and gives 404 unless you can read its project."
    ),
    "change_deployment_calendar": (
        "Sets the IANA time zone new projects get by default. Org Admins only, with the admin "
        "scope. Existing projects keep their own time zone, and the change is recorded in the "
        "audit log."
    ),
    "change_notification_policy": (
        "Turns on or off, for one project, a notification that a plugin adds to another plugin's "
        "type. Project Admins only. Repeating the request changes nothing, and an archived project "
        "gives 409."
    ),
    "clear_choice": (
        "Ends the review procedure choice for a type's new records. Without `project`, it ends the "
        "deployment's default: Org Admins only, and a reason is required. With `project`, it ends "
        "that project's choice: project Admins only."
    ),
    "comment_events": (
        "Streams `comments`, with no data, whenever the discussion on a record changes. On "
        "`ready`, `comments` and `resync`, read the record's threads again. Gives 404 unless you "
        "can read the record."
    ),
    "control_collection_rule": (
        "Approves, dry-runs, starts or stops a collection rule's current edition. Send the rule's "
        "current `version`, or you get 409. Approving needs a Compute Admin with the admin scope "
        "and also starts a dry run. The other controls need the project Admin role. A start or a "
        "dry run needs an approved edition, and a dry run needs a stopped rule."
    ),
    "create_collection_rule": (
        "Creates a rule that collects an instrument's files from a folder on a collection-only "
        "worker, named by `worker_id` or by `label` but not both. Needs the project Admin role. "
        "The rule starts at version 1 and collects nothing until a Compute Admin approves it and "
        "it's started."
    ),
    "create_folder": (
        "Creates a folder at the project's top level, or inside `parent`, at the position you "
        "give. Needs the Editor role. The audit log records the new folder's path."
    ),
    "create_org_webhook": (
        "Adds a webhook for organization events and sends it a `ping` at once. Org Admins only. "
        "The response shows the signing secret this once, and a replay returns null in its place. "
        "The organization can have up to 20 webhooks."
    ),
    "create_team": (
        "Creates a team. Org Admins only. A name already in use gives 409 `already_exists`, with "
        "the existing team's ID when you can see it."
    ),
    "create_worker_federation": (
        "Trusts one workload identity, an exact OIDC issuer, audience and subject, to enroll "
        "workers under an active registration token's scope without the token itself. Org Admins "
        "only. Workers enrolled this way wait for another Compute Admin to approve them."
    ),
    "delete_budget": (
        "Removes a budget and records the removal in the audit log. Runs the budget was holding "
        "back can start. Compute Admins only."
    ),
    "delete_quota": (
        "Removes a run quota and records the removal in the audit log. Jobs the quota was holding "
        "back can start. Compute Admins only."
    ),
    "deployment_calendar": (
        "Returns the IANA time zone new projects get by default. Anyone signed in may read it."
    ),
    "deployment_preflight": (
        "Checks an upgrade from the running build to the installed candidate image, without "
        "changing anything, and returns an `iki.deployment-preflight/v1` report: a verdict with "
        "reasons, the migration plan, plugin findings and a capacity check. Org Admins only, with "
        "a bearer token that has the read and admin scopes and can read every project, archived "
        "ones included."
    ),
    "end_sessions": (
        "Signs someone out everywhere at once, ending their browser sessions and revoking their "
        "OAuth tokens. Org Admins only. They can sign in again, and the audit log records it."
    ),
    "events": (
        "Streams changes that concern you. `ready` carries your unread count. `notification` (its "
        "ID and the new count), `notifications_read`, `work` (your assigned work changed) and "
        "`notebook_amendment` (a source entry's ID and its new amendment's) follow as they happen, "
        "each sent only if you may see it now."
    ),
    "get_account": (
        "Returns a service account with its description, org roles and who created it. Org Admins "
        "only."
    ),
    "get_action": (
        "Returns an installed action's inputs, params and their JSON Schema, and what it creates "
        "and updates. It also returns its tier, timeout and batch size, the secrets and outside "
        "APIs it uses, the project role that runs it, and whether it can run here."
    ),
    "get_budget": (
        "Returns one budget: its scope, monthly amount, what's been spent this month and whether "
        "it has stopped container and VM runs. Compute Admins, Auditors and Org Admins may read "
        "it."
    ),
    "get_bundle_import": (
        "Returns a bundle import: its state, where the bundle comes from and, once it's planned, "
        "the plan with any problems that block applying it. Needs the project Admin role and the "
        "Org Admin role. Send `planned_at` back unchanged when you apply it."
    ),
    "get_certification": (
        "Returns the certification in force, which tells the FDA that the organization's "
        "electronic signatures bind like handwritten ones (21 CFR 11.100(c)). It is null until an "
        "Org Admin records one, and until then nobody can sign."
    ),
    "get_choices": (
        "Returns the deployment's default procedure for a reviewed type and the installed "
        "procedures and flows that fit it. With `project`, it also returns the project's own "
        "choice and the `effective` one its next record follows. When `effective` is null, "
        "creating one is refused with 409 `procedure_not_chosen`."
    ),
    "get_collection_rule": (
        "Returns a collection rule's current edition, who saved it and whether a Compute Admin "
        "approved it, with the worker collecting now, its last heartbeat, the backlog and the "
        "status. Needs the project Admin role."
    ),
    "get_composition": (
        "Returns the review flow a type's new records follow as editable steps, with every earlier "
        "version and who saved each, when and why. With `project` you get the project's flow, "
        "which needs read access to it. Without `project` you get the deployment's default."
    ),
    "get_delivery": (
        "Returns one delivery with the exact body sent, its webhook-id and every attempt's status "
        "code, error and duration. Deliveries are kept for 30 days."
    ),
    "get_export": (
        "Returns a bundle export and its state. Once it's `ready`, download it before "
        "`expires_at`. Needs the project Admin role."
    ),
    "get_file_collection": (
        "Returns how a file was collected: its source folder and path, hashes and timestamps, the "
        "worker and rule edition, and its link. Gives 404 for a file no rule collected. Needs the "
        "project Admin role."
    ),
    "get_list": (
        "Returns one lab list in a registry, chosen by `project` or `registry`, which you must "
        "give. It includes how many options a dropdown offers, how many are archived or "
        "superseded, and whether you may curate it."
    ),
    "get_move": (
        "Returns a move of this deployment's work to another deployment: its state, each project's "
        "bundle, and the receipt once it has ended. Org Admins only."
    ),
    "get_notebook_amendments": (
        "Returns a notebook entry's amendment chain: the release it amends and why, its released "
        "or pending amendment, and the current conclusion, which is the last released version. "
        "Entries you can't read are left out."
    ),
    "get_notebook_edit": (
        "Returns one saved edit of a notebook entry, by its sequence number, with the whole "
        "document as it was saved. The entry's edit list gives the sequence numbers. Needs read "
        "access to the project that keeps the entry."
    ),
    "get_option": (
        "Returns one option of a lab list by its code, including an archived or superseded one and "
        "what replaces it. Give `project` or `registry`. The ETag is its revision, for an If-Match "
        "when you change it."
    ),
    "get_org_roles": "Returns the org roles a person or service account holds. Org Admins only.",
    "get_project": (
        "Returns a project with your role, your lab roles and what you may do in it. Anyone with a "
        "role in it may read it, and so may Org Admins."
    ),
    "get_quota": (
        "Returns one run quota: its scope, tier and limits, and how many jobs are running and "
        "runs waiting in its scope now. Compute Admins only."
    ),
    "get_registration": (
        "Returns one of your file registrations and its state: checking, scanning, ready or "
        "failed. Only the person who started it can read it. If you can no longer read the file or "
        "its project, you get the state alone."
    ),
    "get_registry": (
        "Returns a registry and what you may do with it. Org Admins see every registry. Others see "
        "the ones their teams' projects may use, their projects' own, and those they hold a role "
        "in. Only Org Admins see its teams."
    ),
    "get_registry_role": (
        "Returns one registrar or list curator grant, with who granted it and when. Anyone who can "
        "see the registry may read it."
    ),
    "get_review_assignments": (
        "Returns each review stage of a record's pinned procedure with its current assignment, "
        "whether it's ready to sign and who may be named. Each stage's assignment history from the "
        "audit log is included, oldest first."
    ),
    "get_saved_search": (
        "Returns a saved search you can see: your own, or one shared with a project you read. To "
        "run it, send its `query` to `POST /entities/search`."
    ),
    "get_signature": (
        "Returns one electronic signature on a record you can read: its manifestation, signer, "
        "meaning, the change it signed and where it stands. `document` is null unless you can open "
        "everything it was signed on. Check it again with `GET "
        "/signatures/{signature_id}/verification`."
    ),
    "get_team": (
        "Returns a team, its linked identity provider groups and what you may do with it. Org "
        "Admins and the team's members may read it."
    ),
    "get_type": (
        "Returns an installed type's definition: its fields, the JSON Schema for its values, its "
        "parents and subtypes, its identity fields and its HRID prefix. Any signed-in caller may "
        "read it."
    ),
    "get_upload": (
        "Returns one of your own uploads: its state, when it expires and, once it's ready, the "
        "file it became. After you complete the upload, poll this until it's `ready` or `failed`. "
        "If you can no longer read the file, only the state comes back."
    ),
    "get_user": (
        "Returns a person or service account by ID, including deactivated ones. Anyone signed in "
        "may look one up."
    ),
    "get_webhook": (
        "Returns a webhook with its status and last delivery. Org Admins may read organization "
        "webhooks, and a project's Admins its webhooks. Anyone else gets 404."
    ),
    "get_worker_registration": (
        "Returns a worker registration token's settings, expiry, last use and how many workers "
        "registered with it, never the token itself: `hint` shows its last four characters. "
        "Compute Admins only."
    ),
    "get_workflow": (
        "Returns an installed workflow's inputs, params and their JSON Schema, and its steps in "
        "start order. It also returns the tiers its steps run on, what they send to outside APIs, "
        "and whether every step can run on this deployment."
    ),
    "label_sizes": (
        "Lists the label stock sizes in millimetres and the printer resolutions in dpi that `POST "
        "/storage/labels` accepts."
    ),
    "link_collected_file": (
        "Links a collected file to exactly one run or active record in the project, when the "
        "rule's own matching didn't link it. A file that already has a link gets 409. A regulated "
        "project needs a reason, which is kept in the audit log. Needs the project Admin role."
    ),
    "list_accounts": (
        "Lists the organization's service accounts, a page at a time. Org Admins only."
    ),
    "list_collected_files": (
        "Lists the files a rule collected, newest first. Each gives its source path, SHA-256, "
        "source timestamps, the worker that saw it, the rule edition and any record or run it's "
        "linked to. Filter to files with no link, or to one acquisition. Needs the project Admin "
        "role."
    ),
    "list_collection_acquisitions": (
        "Lists the acquisitions a rule's grouping found. Each is the folder or shared prefix its "
        "files have in common. Needs the project Admin role."
    ),
    "list_collection_flags": (
        "Lists, newest first, source files that changed or disappeared after the rule collected "
        "them. Each gives the earlier SHA-256 and the one observed now. Needs the project Admin "
        "role."
    ),
    "list_collection_preview": (
        "Lists the files the rule's latest dry run found, with the record or run each would be "
        "linked to. The page also counts the files modified before the effective date and those on "
        "or after it. It's empty until a dry run is requested, and fills in when the worker "
        "reports. Needs the project Admin role."
    ),
    "list_collection_rule_versions": (
        "Lists every saved edition of a collection rule, newest first, each with its settings and "
        "who saved it. Needs the project Admin role."
    ),
    "list_collection_rules": (
        "Lists a project's instrument collection rules, each with its current edition, approval, "
        "worker and status. Needs the project Admin role."
    ),
    "list_eligible_reviewers": (
        "Lists, by name, the people who may sign a review stage of a record. People barred by its "
        "maker and independence rules are left out, and so is anyone assigned to a parallel stage. "
        "Only the record's author, or a project Admin replacing a reviewer, may ask (403 "
        "otherwise)."
    ),
    "list_my_review_assignments": (
        "Lists the review stages assigned to you that are ready to sign, soonest due first. Stages "
        "not yet reached, assignments waiting for a substitute, and archived records are left out."
    ),
    "list_notebook_file_sources": (
        "Lists the notebook entries and file blocks whose file a record was imported from. Each "
        "gives the entry revision or draft edit that held it. A block still counts after its file "
        "is replaced. Only files you can read are listed."
    ),
    "list_notebook_template_revisions": (
        "Lists a template's revisions, newest first, with who made each, when, and the fields it "
        "changed. Needs read access to the project that keeps the template."
    ),
    "list_notebook_template_starters": (
        "Lists the built-in documents a new template can start from, such as a dilution series. "
        "Pass one's `id` as `starter` when you create a template."
    ),
    "list_procedures": (
        "Lists the review procedures installed plugins declare, by ID, with their slots, states "
        "and flows. A flow's `readiness_problem` says what the deployment needs before anyone can "
        "choose it."
    ),
    "list_projects": (
        "Lists the projects you can see, a page at a time, each with your role in it. A token "
        "limited to some projects lists only those."
    ),
    "list_team_members": (
        "Lists a team's members with their team role and who added them, a page at a time. Org "
        "Admins and the team's members may read it."
    ),
    "list_worker_federations": (
        "Lists the trusted workload identities, newest first, including revoked ones. Org Admins "
        "and Compute Admins only."
    ),
    "mark": (
        "Marks one of your notifications read or unread and returns it. Repeating it changes "
        "nothing. Your open live-update streams get the new unread count."
    ),
    "mark_all": (
        "Marks your unread notifications read and returns how many it marked and how many stay "
        "unread. With `up_to`, only those created by then are marked, so ones that arrive "
        "meanwhile stay unread."
    ),
    "me": (
        "Returns the signed-in person or service account, with org roles and what they may do "
        "across the organization. With the browser's session, `session` says how long until it "
        "ends. With a token, it also names the agent and any delegation it acts under, and "
        "`unread_notifications` and `session` are null."
    ),
    "my_signing": (
        "Says whether you can sign now and, if not, why. It also returns the statement you agree "
        "to before your first signature, the identity provider you sign in again at, whether a "
        "second factor is required and whether failed attempts locked your signing."
    ),
    "notification_policy": (
        "Lists, by kind, the notifications plugins add to other plugins' types, with whom each "
        "tells and whether this project sends it. Project Admins only."
    ),
    "notification_settings": (
        "Returns every kind of notification you can receive, with its default and how you chose to "
        "be told of it everywhere. Also returns your per-project choices, which override it there, "
        "and whether email is available."
    ),
    "org_webhooks": (
        "Lists the organization's own webhooks with each one's last delivery, a page at a time. "
        "Org Admins only. `GET /project-webhooks` lists the projects' webhooks."
    ),
    "patch_account": (
        "Renames, describes, deactivates or reactivates a service account, changing only the "
        "fields you send. Org Admins only. A deactivated account's credentials stop working until "
        "it's reactivated."
    ),
    "patch_registry": (
        "Changes a registry's name, description or teams, changing only the fields you send. Org "
        "Admins only. A team taken off keeps its existing projects in the registry but can't put "
        "new ones there. The default registry stays open to every team."
    ),
    "patch_team": (
        "Renames, describes, archives or restores a team, changing only the fields you send. Org "
        "Admins only. Send `archived: false` to restore it."
    ),
    "patch_webhook": (
        "Changes a webhook's address, description, events or payload version, or turns it off or "
        "on, changing only the fields you send. Turning it back on clears its failing state. Org "
        "Admins can turn off any project's webhook but can't change it, and see only the host it "
        "sends to."
    ),
    "ping": (
        "Queues a ping to the webhook and returns its delivery with 202. Use the delivery to check "
        "that your receiver verifies the signature. A webhook that's off gives 409."
    ),
    "project_webhooks": (
        "Lists a project's webhooks with each one's last delivery, a page at a time. Project "
        "Admins only."
    ),
    "remove_project_member": (
        "Removes a person's or team's grant from the project, and their lab roles with it. Project "
        "Admins and Org Admins may do this. A project's last Admin can't be removed."
    ),
    "remove_team_member": (
        "Removes someone from the team, and tells them. Org Admins and Team Admins may do this, "
        "but only an Org Admin can remove a Team Admin. Refused while identity provider groups "
        "decide the team's members."
    ),
    "rename_folder": (
        "Renames a folder. The new path is recorded for each record filed under it. Giving the "
        "folder its current name changes nothing. Needs the Editor role."
    ),
    "revoke_run_preauthorisation": (
        "Ends a credential's monthly pre-authorisation (ADR 0050). Its later container, VM and "
        "outside API launches wait for approval again, and a service account's go to the person "
        "who set it. Only that person can revoke it, signed in to the web app."
    ),
    "revoke_worker_federation": (
        "Stops trusting a workload identity. Workers that enrolled through it are refused from "
        "their next call to Iki, and no new ones can enroll. Org Admins only. Revoking it again "
        "returns it unchanged."
    ),
    "run_events": (
        "Streams `run` when a run's status, an attempt or its progress changes, and `log`, with "
        "the attempt number and the log's size in bytes, when an attempt's log grows. On `ready`, "
        "`run` and `resync`, read the run with `GET /runs/{ref}`. Takes the run's HRID or ID, and "
        "gives 404 unless you can read its project."
    ),
    "setup_events": (
        "Streams `setup`, with the build's ID, when an environment setup build's state, progress "
        "or log changes. On `ready`, `setup` and `resync`, read the build with `GET "
        "/compute/setups/{ref}`. Compute Admins only, checked again before each event."
    ),
    "signing_keys_list": (
        "Returns this deployment's name and its Ed25519 public keys, oldest first. One set signs "
        "electronic signatures, and the other signs bundles, inspection packs and moves. Use them "
        "to verify these offline."
    ),
    "start_notebook_amendment": (
        "Starts a signed addendum to a notebook entry's current signed release: a new entry of the "
        "same type and project that follows the source's review flow. Send the source's ETag as "
        "If-Match. A source that already has an amendment gives 409 `amendment_exists`. The source "
        "stays the published conclusion until the addendum is released (ADR 0361)."
    ),
    "stock_lots": (
        "Lists a catalogue item's lots with their amounts, expiry, holds and storage positions. "
        "Amounts are exact decimal strings in the item's unit. Containers you can't read aren't "
        "named. Needs read access to the project."
    ),
    "stock_orders": (
        "Lists the project's reorders that aren't fully received, each with its item and the packs "
        "ordered, received and outstanding. Needs read access to the project."
    ),
    "summary": "Returns how many of your notifications are unread.",
    "update_collection_rule": (
        "Saves a new edition of a collection rule. Send the `version` you read, or you get 409 if "
        "someone saved another edition since. A change to anything but `effective_from` clears the "
        "approval, stops collection and discards the dry run, so a Compute Admin must approve the "
        "new edition. Needs the project Admin role."
    ),
    "upload_limits": (
        "Returns this deployment's largest accepted upload, its largest scanned file and whether "
        "larger files are accepted without a malware scan, all in bytes. Check it before you start "
        "a large upload."
    ),
    "watch": (
        "Says whether you watch a record, mute it or follow the default, and whether its type lets "
        "you watch or mute it. A registry entry gives 409: ask about one of its projects' records "
        "instead."
    ),
    "webhook_policy": (
        "Says whether project Admins may add webhooks to their projects. When they may not, only "
        "Org Admins add webhooks and project webhooks don't send. Anyone signed in may read it."
    ),
    "worker_fleet": (
        "Returns the limit on approved self-hosted workers, null when there's none, and how many "
        "are approved now. Org Admins and Compute Admins only."
    ),
    "workflow_events": (
        "Streams `workflow`, with the workflow run's ID, when it or one of its steps changes. On "
        "`ready`, `workflow` and `resync`, read it with `GET /workflow-runs/{ref}`. Takes the "
        "workflow run's HRID or ID, and gives 404 unless you can read its project."
    ),
}

INPUTS = {
    "accounts.project_id": "The project whose Slurm account to set or clear, by UUID.",
    "actions.name": "The action's qualified name, such as iki/protein.compute_properties.",
    "approvals.project_id": "The project whose approval to revoke, by UUID.",
    "artifacts.artifact_id": "The artifact's ID, as the run's artifacts list it.",
    "attempts.attempt": "The attempt's number. A run's first attempt is 1.",
    "batches.ref": "The batch's HRID, such as BAT-000123, or its UUID.",
    "budgets.budget_id": "The budget's ID.",
    "bundles.export_id": "The bundle export's ID, as starting the export returned it.",
    "calculations.name": "The calculation's qualified name, as the plugin declares it.",
    "collected-files.item_id": "The collected file's ID, as the rule's collected files list it.",
    "collection-rules.rule_id": "The collection rule's ID.",
    "collections.ref": "The collection's HRID or UUID.",
    "comment-threads.thread_id": "The discussion thread's ID.",
    "components.name": "The component's qualified name, as its plugin declares it.",
    "containers.ref": "The container's HRID, such as a freezer's, rack's or box's, or its UUID.",
    "deliveries.delivery_id": "The delivery's ID, as the webhook's deliveries list it.",
    "deliveries.status": (
        "Only deliveries in this state: `pending` while Iki is still trying, `succeeded` once the "
        "receiver accepted it, or `failed` after the last attempt failed."
    ),
    "drafts.draft_id": "The app draft's ID, as creating the draft returned it.",
    "edits.sequence": "The edit's number in the entry's draft, counting from 1.",
    "entities.ref": (
        "The record's HRID, such as PRT-000012, or its UUID. HRIDs match in any case. A registry "
        "entry's HRID or ID names your project's record of it."
    ),
    "entity-exports.export_id": "The record export's ID, as starting the export returned it.",
    "entity-types.name": "The type's qualified name, such as iki/protein.Protein.",
    "entries.ref": (
        "The registry entry's HRID or UUID. A record's HRID or UUID names its entry too."
    ),
    "file-blocks.block_id": "The ID of the file block in the entry's document.",
    "files.file_id": "The file's ID.",
    "folders.folder_id": "The folder's ID.",
    "get_notebook_protocol_run.revision": (
        "The entry revision to read the outcomes at. Defaults to the current revision."
    ),
    "get_notebook_result_columns.type": (
        "The qualified name of the record type the table creates or updates, such as "
        "iki/protein.Protein. Lab lists are refused."
    ),
    "get_project_result_columns.type": (
        "The qualified name of the record type the table creates or updates, such as "
        "iki/protein.Protein. Lab lists are refused."
    ),
    "header.If-None-Match": (
        "The ETag you hold. If the record hasn't changed, the answer is 304 with no body."
    ),
    "header.webhook-id": (
        "The message's ID: `msg_` and 32 hexadecimal digits. Every retry and redelivery of a "
        "message sends the same ID, so deduplicate on it."
    ),
    "header.webhook-signature": (
        "`v1,` and the base64 HMAC-SHA256 of `{webhook-id}.{webhook-timestamp}.{body}`, keyed with "
        "the base64-decoded secret after `whsec_`. During a secret rotation it holds two "
        "signatures separated by a space: accept the message if either matches."
    ),
    "header.webhook-timestamp": (
        "When this attempt was signed, in Unix seconds. Each attempt is signed again. Refuse a "
        "message more than five minutes from your clock."
    ),
    "holds.hold_id": "The hold's ID, as the record's holds list it.",
    "imports.import_id": "The bundle import's ID, as starting the import returned it.",
    "inspection-exports.export_id": (
        "The inspection export's ID, as starting the export returned it."
    ),
    "items.item_id": "The stock item's ID, as the project's stock items list it.",
    "lines.line_id": "The line's ID in the receipt or reconciliation the path names.",
    "list_comment_threads.revision": "Only the threads pinned to this revision of the record.",
    "list_effects.kind": (
        "Only records the run created, updated or reused. A reused record is one the run would "
        "have made that existed already, or one an identical earlier run made whose results this "
        "run reused."
    ),
    "list_lines.state": "Only the lines in this state.",
    "list_notebook_file_entities.revision": (
        "The numbered revision whose pinned records to read. Defaults to the latest. Leave it out "
        "when `draft` is true."
    ),
    "list_runs.status": "Only runs in this status.",
    "list_setups.state": "Only setup builds in this state.",
    "list_users.kind": "Only people (`person`) or only service accounts (`service`).",
    "list_workflow_runs.status": "Only workflow runs in this status.",
    "lists.name": "The lab list's qualified type name.",
    "members.membership_id": (
        "The membership's ID, as the project's members list it. It isn't the person's ID."
    ),
    "members.user_id": "The person's or service account's user ID.",
    "messages.message_id": "The message's ID within the thread.",
    "move-imports.move_id": "The ID of the move arriving here.",
    "moves.move_id": "The ID of the move leaving here.",
    "notebook-entries.ref": "The notebook entry's HRID, such as NBK-000031, or its UUID.",
    "notebook-protocol-versions.ref": (
        "The protocol version's HRID, such as NPV-000004, or its UUID."
    ),
    "notebook-protocols.ref": "The protocol's HRID, such as NPT-000002, or its UUID.",
    "notebook-references.entity_id": "The UUID of the record, file or run that entries mention.",
    "notebook-templates.ref": "The template's HRID, such as NBT-000003, or its UUID.",
    "notebook_references_out.revision": (
        "The numbered revision to read. Defaults to the latest. Leave it out when `draft` is true."
    ),
    "notifications.notification_id": "The notification's ID.",
    "options.code": "The option's code in its list.",
    "outside-apis.name": "The outside API's qualified name, as its plugin declares it.",
    "plugins.name": "The plugin's name, such as iki/protein.",
    "projects.project_id": (
        "The project's UUID. To find it from the slug in a project's URL, use `GET "
        "/projects?slug=`."
    ),
    "quarantine-decisions.decision_id": "The quarantine decision's ID.",
    "query.accepts": (
        "Only files a field or parameter takes: its media types, written as for `format`."
    ),
    "query.acquisition": "Only files from this acquisition, by ID.",
    "query.action": (
        "Only the bundle's records that applying it would add (new), update, skip, or that "
        "conflict with records here."
    ),
    "query.active": "`true`: only active accounts. `false`: only deactivated ones.",
    "query.admission": (
        "Only workers in this admission state: pending approval, approved, rejected or quarantined."
    ),
    "query.archived": (
        "`true`: only archived ones. `false`: only those not archived. Omit for both."
    ),
    "query.by": (
        "How to group the costs. Defaults to project across the organization, and to action for "
        "one project."
    ),
    "query.changes_only": (
        "`true`: the body sends only `changes` to the saved draft, by block index, rather than the "
        "whole document."
    ),
    "query.cursor": (
        "The `next_cursor` from the page you last read. Leave it empty to read from the start."
    ),
    "query.draft": "`true`: read the open draft rather than a numbered revision.",
    "query.entry_revision": (
        "A registry entry revision, to read the registry fields as a pin recorded them. Defaults "
        "to the entry as it was while this was the record's latest revision."
    ),
    "query.flow": "The flow to draw, with `procedure`, such as a record's pinned one.",
    "query.format": "Format IDs, media types such as application/x-abi, or image/* for any image.",
    "query.from": "Only files acquired on this day or later.",
    "query.low_only": (
        "`true`: only items whose available amount is at or below their reorder threshold. A page "
        "can then be empty and still have a next cursor."
    ),
    "query.max_size": "Only files of this many bytes or fewer.",
    "query.mode": (
        "`empty`, the default, refuses a folder that holds anything. `move_up` moves its contents "
        "to its parent. `remove_tree` deletes it and every folder in it. Records are kept in each "
        "mode."
    ),
    "query.offset": "The byte to read the log from: the `size` you already have. Defaults to 0.",
    "query.procedure": "The review procedure to draw, with `flow`, such as a record's pin.",
    "query.project": (
        "When the path names a registry entry that several of your projects hold records of, the "
        "UUID of the project whose record you mean."
    ),
    "query.project.in": "The project to answer for, by UUID. You need to be able to read it.",
    "query.project.into": (
        "The project the copy would start in, by UUID. You need to be able to edit there."
    ),
    "query.project.only": "Only this project's, by UUID. Omit for every project you can read.",
    "query.project.receiving": (
        "A project it's shared with, by UUID, to read it there. Omit to read it in the project "
        "that keeps it."
    ),
    "query.project.setting": (
        "The project whose choice this is, by UUID. Omit for the deployment's default, which Org "
        "Admins set."
    ),
    "query.q": "Part of a template's title or HRID. Retired templates match too.",
    "query.role": "Only registrars, or only lab list curators.",
    "query.run": "A run, by ID or HRID: the files it read or made.",
    "query.sample": (
        "A sample, by ID or HRID: the files it holds, and those a run that read it read or made."
    ),
    "query.section_date": "The date to put on the copied sections, as YYYY-MM-DD.",
    "query.show": (
        "`in_use`, the default: current templates and your drafts. `retired`: retired templates. "
        "`archived`: archived drafts."
    ),
    "query.superseded": "`true`: only superseded entries. `false`: only current ones.",
    "query.team": "Only this team's projects, by team UUID.",
    "query.tier": "Only workers on this tier.",
    "query.to": "Only files acquired on this day or earlier.",
    "query.trigger": "Only this trigger's firings, by its qualified name.",
    "query.unmatched": "`true`: only collected files not yet linked to a record.",
    "query.unused": "`true`: only unused files. `false`: leave unused files out.",
    "query.value": "The value of the unique field to look up, such as a LIMS ID.",
    "quota_scopes.kind": "Whether to search teams or projects.",
    "quotas.quota_id": "The quota's ID.",
    "receipt_history.line_id": (
        "A line's ID, to follow only its observations, even after the line was removed."
    ),
    "receipts.receipt_id": "The receipt's ID.",
    "reconciliation_history.line_id": (
        "A line's ID, to follow only its observations, even after the line was removed."
    ),
    "reconciliations.reconciliation_id": "The reconciliation's ID.",
    "registration-tokens.token_id": "The worker registration token's ID.",
    "registrations.registration_id": (
        "The file registration's ID, as starting the registration returned it."
    ),
    "registries.registry_id": "The registry's ID.",
    "result-tables.block_id": "The ID of the result table block in the entry's document.",
    "review-assignments.stage": (
        "The review stage's key, as the record's review assignments list it."
    ),
    "review-choices.name": "The reviewed type's qualified name, such as iki/protein.Protein.",
    "review-compositions.name": "The reviewed type's qualified name, such as iki/protein.Protein.",
    "revisions.number": "The revision's number, counting from 1.",
    "roles.role_id": "The registry role grant's ID.",
    "run-approvals.approval_id": "The run approval request's ID.",
    "run-preauthorisations.credential": (
        "The credential's key, as the list of run pre-authorisations gives it."
    ),
    "runs.ref": "The run's HRID, such as RUN-000123, or its UUID.",
    "saved-searches.saved_id": "The saved search's ID.",
    "service-accounts.account_id": "The service account's user ID.",
    "setups.ref": "The setup build's HRID, such as SETUP-000012, or its UUID.",
    "signatures.signature_id": "The signature's ID.",
    "signings.signing_id": "The signing's ID, as starting it returned it.",
    "slurm-clusters.cluster": "The Slurm cluster's name, as this deployment configures it.",
    "spreadsheet-imports.import_id": (
        "The spreadsheet import's ID, as starting the import returned it."
    ),
    "spreadsheet-mappings.mapping_id": "The saved column mapping's ID.",
    "starters.name": "The starter's ID, as the list of starters gives it.",
    "states.field": "The name of the record's state field, such as status.",
    "steps.block_id": "The published step's block ID in the entry's protocol run.",
    "steps.step": "The step's name in the workflow.",
    "teams.team_id": "The team's ID.",
    "triggers.name": "The trigger's qualified name, as its plugin declares it.",
    "uploads.upload_id": "The upload's ID, as starting the upload returned it.",
    "users.user_id": "The person's or service account's user ID.",
    "webhooks.webhook_id": "The webhook's ID.",
    "worker-federations.federation_id": "The worker federation's ID.",
    "workers.worker_id": "The worker's ID.",
    "workflow-runs.ref": "The workflow run's HRID, such as WF-000123, or its UUID.",
    "workflows.name": "The workflow's qualified name, as its plugin declares it.",
}
