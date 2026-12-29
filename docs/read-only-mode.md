# Put Iki in read-only mode

For a maintenance window, an operator with access to the deployment runs
`iki-server read_only_mode` inside it. Give the name of the person or
automation responsible for the change. Iki records the operator and reason
in its audit log and displays the active reason on its pages.

```sh
kubectl -n iki exec deploy/iki-web -c web -- iki-server read_only_mode enable \
  --operator "Release engineering" --reason "Validating the December deployment"
kubectl -n iki exec deploy/iki-web -c web -- iki-server read_only_mode status
kubectl -n iki exec deploy/iki-web -c web -- iki-server read_only_mode disable \
  --operator "Release engineering" --reason "Validation complete"
```

While the command waits for admitted writes to finish, new writes get
HTTP 503 with a `Retry-After` header. Reads and searches continue. The
command reports its progress every five seconds. After one minute, or
sooner if your database sets a shorter lock timeout, the command stops
waiting and leaves the mode unchanged. Check the status and try again
when the work has finished.

After the enable command succeeds, new changes through Iki are refused with
the problem code `deployment_read_only`. This applies to web changes, REST,
MCP tools, SCIM provisioning, and worker results.
Scheduled triggers retain their due time. The runner resumes queued work
when writes reopen.

If jobs are running, the command warns you how many have a live lease.
Allow them to finish before a long pause when possible. A worker with a
final result or failure to report retries it for up to five minutes.
When writes resume, each job keeps the lease time it had left at the start
of the pause. This includes setup builds and Slurm jobs. The command's own
time limit continues to run. If the worker stops or its reporting time runs
out, the usual lease recovery and retry policy applies. A job may run again.

People with an account can still sign in, read, search, and create and download exports,
including bundles and inspection packs. Sign-in and token renewal, audit
evidence, export housekeeping, and data protection such as backup health
collection and retention checks continue. The banner shows the reason on
the next page load.

Recovery mode has its own switch and audit trail. During recovery you
can enable read-only mode as well to refuse record changes. For a
database restore or storage cutover, use the fencing procedure in
[Disaster recovery](disaster-recovery.md). Direct database or bucket access
and upload URLs already issued to clients are controlled outside Iki's
write admission.
