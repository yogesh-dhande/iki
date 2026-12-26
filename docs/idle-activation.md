# Wake idle web and managed workers

Enable web and worker activation independently. The application keeps its
normal public URL, secrets, service accounts and data access on every start.
Keep at least one task runner for schedules and queue recovery. Maintenance
and backup-health CronJobs keep their own schedules, and task runners and
collectors continue to publish metrics and alerts during idle periods.

## HTTP activation with KEDA

Install KEDA and its HTTP Add-on in the cluster. The example uses KEDA 2.21.1
and HTTP Add-on 0.16.0. Set these chart values for release `iki` in namespace
`iki`.

```yaml
publicUrl: https://iki.example.com
allowedHosts: [iki.example.com]
# The interceptor's pods, which forward each client's address: your pod network.
forwardedAllowIps: "10.0.0.0/16"
web:
  activation:
    enabled: true
networkPolicy:
  ingressFrom:
    - namespaceSelector:
        matchLabels: { kubernetes.io/metadata.name: keda }
      podSelector:
        matchLabels:
          app.kubernetes.io/instance: keda-add-ons-http
          app.kubernetes.io/component: interceptor
```

Leave `web.autoscaling.enabled` and `ingress.enabled` off. Route the public
host through your ingress or Gateway to the interceptor Service
`keda-add-ons-http-interceptor-proxy` in namespace `keda`. Apply these
resources in Iki's namespace. Update names and pod selectors to match your
actual release and controller. Repeat with a distinct hostname, route,
and release for each deployment.

```yaml
apiVersion: http.keda.sh/v1beta1
kind: InterceptorRoute
metadata:
  name: iki-web
  namespace: iki
spec:
  target: { service: iki-web, port: 8000 }
  rules:
    - hosts: [iki.example.com]
  scalingMetric:
    concurrency: { targetValue: 25 }
  timeouts:
    readiness: 45s
  coldStart:
    maxPendingRequests: 100
---
apiVersion: keda.sh/v1alpha1
kind: ScaledObject
metadata:
  name: iki-web
  namespace: iki
spec:
  scaleTargetRef: { name: iki-web }
  minReplicaCount: 0
  maxReplicaCount: 4
  cooldownPeriod: 120
  triggers:
    - type: external-push
      metadata:
        scalerAddress: keda-add-ons-http-external-scaler.keda.svc:9090
        interceptorRoute: iki-web
```

Send all application traffic, including sign-in callbacks, MCP and worker
requests, through the activator when web activation is enabled. Point the
worker at the public URL or an internal hostname explicitly routed to the
same deployment, and admit the path in `networkPolicy.egress.server`.
Configure the edge to preserve the original Host and overwrite externally
supplied forwarding headers with its trusted values. Set
`forwardedAllowIps` for the real proxy chain, terminate TLS at the edge,
and keep the interceptor private. Use the interceptor's `/readyz` on its admin port (9090 with the reference
chart) for private edge probes so they leave an idle deployment asleep. Keep
the scaler's Kubernetes access scoped to the namespaces it serves.

The interceptor uses ready Service endpoints and preserves the request
method, path, query string, headers and body. Set the edge timeout above the
readiness deadline and disable proxy retries for mutations. KEDA returns
HTTP 504 if readiness is late, and HTTP 503 if the pending request limit is
full. In both cases these requests are dropped before being forwarded. A
response timeout after forwarding has a different outcome. Verify the
write's result before resubmitting an ambiguous request.

Scrape the interceptor's metrics, including
`interceptor_cold_start_duration_seconds`,
`interceptor_cold_start_rejections_total`, and
`interceptor_request_count_total` by `route_namespace` and `route_name`.
Use measured readiness latency to tune the deadline and set a cooldown
long enough for expected startup times. Poll the controllers' conditions and
alert if requests repeatedly time out or any autoscaler cannot read its
signal. See the [HTTP Add-on's metrics reference](https://keda.sh/http-add-on/0.16/reference/metrics/).

## Managed backend workers

For unattended registration, create a dedicated backend registration token
with `iki-server create_registration_token --operator "$USER" --tier backend --label "Managed backend pool" --auto-approve`
and store it in the deployment's worker registration Secret. Each pod still
uses its own [machine key](adr/0348-workers-prove-possession-of-a-machine-key.md).
Preserve the worker's original scheme and host through the proxy so its
signed requests match their destination.

Build the worker image with the deployment's plugins using
`iki deploy build --workers`. Derive the exact code and environments from
that image and refresh the values when changing the image.

```sh
docker run --rm --network none --entrypoint cat "$WORKER_IMAGE" /opt/iki/plugins/plugins.json |
  jq '{backendWorkers: {activation: {plugins: [.plugins[] |
    {name, sha: (.sha // ""), environments: (.environments | keys)}]}}}'
```

Merge the output with the worker's normal values and this opt-in.

```yaml
backendWorkers:
  enabled: true
  activation:
    enabled: true
    from:
      - namespaceSelector:
          matchLabels: { kubernetes.io/metadata.name: keda }
        podSelector:
          matchLabels: { app: keda-operator }
```

The worker's requested CPU (or limit), memory limit and scratch limit define
the pool's capacity. Use a whole number of bytes or binary units for memory
and scratch. Use the chart's standard CPU backend worker environment. Give
the worker termination grace enough time for the longest attempt, including
staging and uploads. Kubernetes can forcibly stop a pod that exceeds the
grace period, and Iki then recovers the lease using the attempt's retry policy.

The internal Service `iki-worker-demand` answers
`GET /worker-demand/v1/backend` with `{"queued": N}`. The task runners
read the same database, so each returns the total for this pool. The count
excludes attempts for other worker classes and attempts waiting for their
retry time, scans or checkpoints. Running limits and enforced spending rules
can also hold queued attempts. Keep the Service private. Grant access
only to the autoscaler pods. A database error is HTTP 503 and an unknown
signal. The metric requests do not wake web.

```yaml
apiVersion: keda.sh/v1alpha1
kind: ScaledObject
metadata:
  name: iki-worker
  namespace: iki
spec:
  scaleTargetRef: { name: iki-worker }
  minReplicaCount: 0
  maxReplicaCount: 4
  pollingInterval: 5
  cooldownPeriod: 60
  triggers:
    - type: metrics-api
      metadata:
        url: http://iki-worker-demand.iki.svc:8001/worker-demand/v1/backend
        valueLocation: queued
        activationTargetValue: "0"
        targetValue: "1"
```

Use the [KEDA Metrics API scaler](https://keda.sh/docs/2.21/scalers/metrics-api/)
to observe demand. Combine the reported queue size, worker replica count,
and Iki's usual queue-age and attempt metrics to see whether capacity
matches demand. When the last waiting attempt is leased, the queue reaches
zero and the pool can drain. A scheduled attempt can wake the pool while
both web and workers are at zero. The newly started worker then reaches
Iki through the HTTP activator.

## Upgrades, maintenance and recovery

The chart starts opted-in Deployments at zero. The external controller owns
replica changes after installation. Configure continuous reconciliation to
ignore replica drift and expect an explicit Helm upgrade to reapply the
chart's initial replica count. Pause the deployment's scaler before a
planned manual scale operation.

[Read-only mode](read-only-mode.md) still admits sign-in and reads, and its
write fence applies to the first request following activation. Worker demand
is zero while read-only or recovery mode is active. If web is idle, an
operator can run the mode command in the task Deployment instead.

Before a [recovery fence](disaster-recovery.md#fence-the-deployment), close the
edge routes and remove or pause both external scaling objects at zero.
Keep those controllers fenced throughout restore and verification. Use
`recoveryVerificationOnly` to keep web and tasks stopped during the checks.
When you are ready for controlled reads, apply the normal recovery values
and use an operator-only route to the web Service. Re-enable the external
scalers and public route after recovery reconciliation and verification.
