{{/* Chart name, truncated to fit Kubernetes name limits. */}}
{{- define "iki.imageSigner" -}}
{{- $signer := dict "issuer" .issuer }}
{{- if .subject }}
{{- if and .subjectRegExp (not (mustRegexMatch .subjectRegExp .subject)) }}
{{- fail "imagePolicy signer subject does not match its subjectRegExp" }}
{{- end }}
{{- $_ := set $signer "subject" .subject }}
{{- else if .subjectRegExp }}
{{- $_ := set $signer "subjectRegExp" .subjectRegExp }}
{{- else }}
{{- fail "imagePolicy signer needs subject (or subjectRegExp)" }}
{{- end }}
{{- $signer | toJson }}
{{- end }}

{{- define "iki.name" -}}
{{- .Chart.Name | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{/* Fully qualified release name. */}}
{{- define "iki.fullname" -}}
{{- if contains .Chart.Name .Release.Name -}}
{{- .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name .Chart.Name | trunc 63 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}

{{- define "iki.labels" -}}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" }}
app.kubernetes.io/name: {{ include "iki.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/part-of: iki
{{- end -}}

{{/* Selector labels for one component (web, migrate, ...). Call with (dict "ctx" $ "component" "web"). */}}
{{- define "iki.selectorLabels" -}}
app.kubernetes.io/name: {{ include "iki.name" .ctx }}
app.kubernetes.io/instance: {{ .ctx.Release.Name }}
app.kubernetes.io/component: {{ .component }}
{{- end -}}

{{- define "iki.image" -}}
{{- $tag := .Values.image.tag | default .Chart.AppVersion -}}
{{- if .Values.image.digest -}}
{{- printf "%s@%s" .Values.image.repository .Values.image.digest -}}
{{- else -}}
{{- printf "%s:%s" .Values.image.repository $tag -}}
{{- end -}}
{{- end -}}

{{/* Pod-level security context shared by every Iki pod (PodSecurity "restricted"). */}}
{{- define "iki.podSecurityContext" -}}
runAsNonRoot: true
runAsUser: 10001
runAsGroup: 10001
fsGroup: 10001
seccompProfile:
  type: RuntimeDefault
{{- end -}}

{{- define "iki.containerSecurityContext" -}}
allowPrivilegeEscalation: false
readOnlyRootFilesystem: true
privileged: false
capabilities:
  drop: ["ALL"]
{{- end -}}

{{/* Environment shared by the web and migrate containers. */}}
{{/*
Environment for app containers (web, tasks, maintenance): connects as the
app's least-privileged database role. Pass the root context, or a dict with
"ctx" (the root context) and optionally "service" (the OpenTelemetry service
name) and "poolMaxSize".
*/}}
{{- define "iki.env" -}}
{{- $ctx := .ctx | default . -}}
- name: IKI_DATABASE_URL
  valueFrom:
    secretKeyRef:
      name: {{ $ctx.Values.database.existingSecret }}
      key: {{ $ctx.Values.database.uriKey }}
{{ include "iki.commonEnv" . }}
{{- end -}}

{{/*
Only database owner commands get both connections. They grant app privileges
or verify the app login before installing a drain.
*/}}
{{- define "iki.ownerEnv" -}}
{{- $ctx := . -}}
- name: IKI_DATABASE_URL
  valueFrom:
    secretKeyRef:
      name: {{ $ctx.Values.database.migrator.existingSecret }}
      key: {{ $ctx.Values.database.migrator.uriKey }}
- name: IKI_APP_DATABASE_URL
  valueFrom:
    secretKeyRef:
      name: {{ $ctx.Values.database.existingSecret }}
      key: {{ $ctx.Values.database.uriKey }}
{{ include "iki.commonEnv" . }}
{{- end -}}

{{- define "iki.commonEnv" -}}
{{- $ctx := .ctx | default . -}}
{{- if and $ctx.Values.plugins.stockLockConfigMap (not $ctx.Values.image.digest) }}
{{- fail "plugins.stockLockConfigMap requires image.digest" }}
{{- end }}
{{- if $ctx.Values.image.digest }}
- name: IKI_DEPLOYMENT_IMAGE
  value: {{ include "iki.image" $ctx | quote }}
{{- end }}
{{- if $ctx.Values.plugins.stockLockConfigMap }}
- name: PYTHONPATH
  value: /etc/iki/stock-plugins
{{- end }}
- name: IKI_ENVIRONMENT
  value: {{ $ctx.Values.environment | quote }}
{{- if $ctx.Values.backendWorkers.activation.enabled }}
{{- /* What one managed backend worker can give a job: demand counts with it, and a run
none of that size fits says so, even while the pool has no pods. */}}
- name: IKI_BACKEND_DEMAND_CAPACITY
  value: {{ include "iki.backendWorkerDemandCapacity" $ctx | quote }}
{{- end }}
{{- if $ctx.Values.recoveryMode }}
- name: IKI_RECOVERY_MODE_REASON
  value: {{ $ctx.Values.recoveryReason | quote }}
{{- end }}
- name: IKI_RECOVERY_KEY_VERSIONS
  value: {{ $ctx.Values.migrate.recovery.keyVersions | toJson | quote }}
{{- if and (eq $ctx.Values.files.registrationPolicy "refuse") (lt (int $ctx.Values.backupHealth.recoveryWindowDays) 1) }}
{{- fail "files.registrationPolicy refuse needs a positive backupHealth.recoveryWindowDays" }}
{{- end }}
- name: IKI_RECOVERY_WINDOW_DAYS
  value: {{ $ctx.Values.backupHealth.recoveryWindowDays | quote }}
- name: IKI_BACKUP_HEALTH
  value: {{ pick $ctx.Values.backupHealth "provider" "database" "region" "project" "destination" "replicaRegion" "rule" "targets" "recoveryWindowDays" "recoveryCopy" "authority" | merge (dict "bucket" $ctx.Values.files.bucket) | toJson | quote }}
- name: IKI_PUBLIC_URL
  value: {{ $ctx.Values.publicUrl | quote }}
- name: IKI_ALLOW_LOCAL_PLUGINS
  value: {{ $ctx.Values.plugins.allowLocal | quote }}
{{- with $ctx.Values.plugins.mirrors }}
- name: IKI_PLUGIN_MIRRORS
  value: {{ join "," . | quote }}
{{- end }}
- name: IKI_ALLOWED_HOSTS
  value: {{ join "," $ctx.Values.allowedHosts | quote }}
- name: IKI_HTTPS
  value: {{ $ctx.Values.https | quote }}
- name: IKI_LOG_LEVEL
  value: {{ $ctx.Values.log.level | quote }}
- name: IKI_LOG_FORMAT
  value: {{ $ctx.Values.log.format | quote }}
- name: IKI_SECRET_KEY
  valueFrom:
    secretKeyRef:
      name: {{ $ctx.Values.secretKey.existingSecret }}
      key: {{ $ctx.Values.secretKey.key }}
- name: IKI_ENCRYPTION_KEYS
  valueFrom:
    secretKeyRef:
      name: {{ $ctx.Values.encryptionKeys.existingSecret }}
      key: {{ $ctx.Values.encryptionKeys.key }}
{{- with $ctx.Values.bundles.signingKey.existingSecret }}
- name: IKI_BUNDLE_SIGNING_KEY
  valueFrom:
    secretKeyRef:
      name: {{ . }}
      key: {{ $ctx.Values.bundles.signingKey.key }}
{{- end }}
{{- if and $ctx.Values.bundles.trustedConfigMap.name $ctx.Values.bundles.trusted }}
{{- fail "Give bundles.trusted or bundles.trustedConfigMap, not both." }}
{{- end }}
{{- with $ctx.Values.bundles.trustedConfigMap.name }}
- name: IKI_BUNDLE_TRUSTED_KEYS
  valueFrom:
    configMapKeyRef:
      name: {{ . }}
      key: {{ $ctx.Values.bundles.trustedConfigMap.key }}
      optional: true
{{- end }}
{{- with $ctx.Values.bundles.trusted }}
{{- $pairs := list }}
{{- range $name, $keys := . }}
{{- range $keys }}
{{- $pairs = append $pairs (printf "%s=%s" $name .) }}
{{- end }}
{{- end }}
- name: IKI_BUNDLE_TRUSTED_KEYS
  value: {{ join "," $pairs | quote }}
{{- end }}
- name: IKI_BUNDLE_MAX_BYTES
  value: {{ include "iki.bytes" (list $ctx.Values.bundles.maxBytes "bundles.maxBytes") | quote }}
- name: IKI_SESSION_IDLE_TIMEOUT_MINUTES
  value: {{ $ctx.Values.sessions.idleTimeoutMinutes | quote }}
- name: IKI_SESSION_MAX_AGE_HOURS
  value: {{ $ctx.Values.sessions.maxAgeHours | quote }}
- name: IKI_API_RATE_LIMIT_PER_MINUTE
  value: {{ $ctx.Values.api.rateLimitPerMinute | quote }}
- name: IKI_API_TOKEN_RATE_LIMIT_PER_MINUTE
  value: {{ $ctx.Values.api.tokenRateLimitPerMinute | quote }}
- name: IKI_RUNS_CHECKPOINT_INTERVAL
  value: {{ $ctx.Values.checkpoints.interval | quote }}
{{- if $ctx.Values.containerTier.enabled }}
{{- $namespaces := include "iki.runNamespaces" $ctx | fromJsonArray }}
{{- /* Where run pods go: the provisioner starts them there, and the API and tasks say
which version of an environment's volumes machines there get (ADR 0075). */}}
- name: IKI_RUNS_NAMESPACE
  value: {{ first $namespaces | quote }}
- name: IKI_RUNS_NAMESPACES
  value: {{ rest $namespaces | join "," | quote }}
{{- end }}
{{- with $ctx.Values.vmTier }}
{{- if .enabled }}
{{- /* Whose machines the VM tier starts, and on which cloud: the provisioner starts them,
and the API and tasks say where an environment's setup builds go and which version of its
volumes machines there get (ADR 0075). The rest is the provisioner's alone. */}}
- name: IKI_RUNS_VM_OWNER
  value: {{ .owner | quote }}
{{- if eq (.cloud | default "aws") "gcp" }}
- name: IKI_RUNS_VM_CLOUD
  value: gcp
- name: IKI_RUNS_VM_GCP_PROJECT
  value: {{ .gcp.project | quote }}
{{- end }}
{{- end }}
{{- end }}
{{- with $ctx.Values.selfHostedWorkers.version }}
- name: IKI_WORKER_VERSION
  value: {{ . | quote }}
{{- end }}
- name: IKI_WORKER_UPDATES
  value: {{ $ctx.Values.selfHostedWorkers.autoUpdate | quote }}
- name: IKI_WORKER_DOWNLOADS
  value: {{ $ctx.Values.selfHostedWorkers.downloadsUrl | quote }}
- name: IKI_OAUTH_ACCESS_TOKEN_MINUTES
  value: {{ $ctx.Values.oauth.accessTokenMinutes | quote }}
- name: IKI_OAUTH_REFRESH_TOKEN_DAYS
  value: {{ $ctx.Values.oauth.refreshTokenDays | quote }}
- name: IKI_OAUTH_CLIENT_METADATA_DOCUMENTS
  value: {{ $ctx.Values.oauth.clientMetadataDocuments | quote }}
{{- if $ctx.Values.email.existingSecret }}
- name: IKI_EMAIL_URL
  valueFrom:
    secretKeyRef:
      name: {{ $ctx.Values.email.existingSecret }}
      key: {{ $ctx.Values.email.urlKey }}
- name: IKI_EMAIL_FROM
  value: {{ required "email.from is required when email.existingSecret is set" $ctx.Values.email.from | quote }}
- name: IKI_EMAIL_ALLOW_PLAINTEXT
  value: {{ $ctx.Values.email.allowPlaintext | quote }}
{{- if $ctx.Values.email.caSecret.name }}
- name: IKI_EMAIL_CA_FILE
  value: /etc/iki/email-ca/{{ $ctx.Values.email.caSecret.key }}
{{- end }}
{{- end }}
{{- with $ctx.Values.files }}
{{- if .bucket }}
{{- $backend := .backend | default "s3" }}
{{- if and (eq $backend "gcs") .credentials.existingSecret }}
{{- fail "files.credentials is an S3 access key: with files.backend gcs, pods reach Cloud Storage as their Google service account (serviceAccount.annotations), with no key" }}
{{- end }}
{{- $scheme := ternary "gs://" "s3://" (eq $backend "gcs") }}
{{- range (.registerLocations | default list) }}
{{- if not (hasPrefix $scheme .uri) }}
{{- fail (printf "files.registerLocations: %s must start %s with files.backend %s" .uri $scheme $backend) }}
{{- end }}
{{- end }}
- name: IKI_FILES_BACKEND
  value: {{ $backend | quote }}
- name: IKI_FILES_BUCKET
  value: {{ .bucket | quote }}
- name: IKI_FILES_PREFIX
  value: {{ .prefix | quote }}
- name: IKI_FILES_REGION
  value: {{ .region | quote }}
- name: IKI_FILES_ENDPOINT_URL
  value: {{ .endpoint | quote }}
- name: IKI_FILES_PUBLIC_ENDPOINT_URL
  value: {{ .publicEndpoint | default .endpoint | quote }}
- name: IKI_FILES_WORKER_ENDPOINT_URL
  value: {{ .workerEndpoint | quote }}
{{- if .caSecret.name }}
- name: IKI_FILES_CA_BUNDLE
  value: /etc/iki/files-ca/{{ .caSecret.key }}
{{- end }}
- name: IKI_FILES_MAX_UPLOAD_SIZE
  value: {{ .maxUploadSize | quote }}
- name: IKI_FILES_SCANNER
  value: {{ .scanner.adapter | quote }}
- name: IKI_FILES_SCAN_MAX_SIZE
  value: {{ printf "%dB" (int64 .scanner.maxBytes) | quote }}
- name: IKI_FILES_SCAN_OVERSIZE_POLICY
  value: {{ .scanner.oversizePolicy | quote }}
- name: IKI_CLAMD_HOST
  value: {{ .scanner.clamd.host | default (printf "%s-clamd" (include "iki.fullname" $ctx)) | quote }}
- name: IKI_CLAMD_PORT
  value: {{ .scanner.clamd.port | quote }}
- name: IKI_CLAMD_TIMEOUT_SECONDS
  value: {{ .scanner.clamd.timeoutSeconds | quote }}
- name: IKI_FILES_ARTIFACT_RETENTION
  value: {{ .artifactRetention | quote }}
- name: IKI_FILES_ARTIFACT_MIN_RETENTION
  value: {{ .artifactMinRetention | quote }}
- name: IKI_FILES_DRAFT_GRACE
  value: {{ .draftGrace | quote }}
- name: IKI_FILES_REGISTER_LOCATIONS
  value: {{ toJson (.registerLocations | default list) | quote }}
- name: IKI_FILES_REGISTRATION_POLICY
  value: {{ .registrationPolicy | quote }}
{{- $aliases := list }}
{{- range $old, $new := (.bucketAliases | default dict) }}
{{- $aliases = append $aliases (printf "%s=%s" $old $new) }}
{{- end }}
- name: IKI_FILES_BUCKET_ALIASES
  value: {{ join "," $aliases | quote }}
{{- if .credentials.existingSecret }}
- name: AWS_ACCESS_KEY_ID
  valueFrom:
    secretKeyRef:
      name: {{ .credentials.existingSecret }}
      key: {{ .credentials.accessKeyIdKey }}
- name: AWS_SECRET_ACCESS_KEY
  valueFrom:
    secretKeyRef:
      name: {{ .credentials.existingSecret }}
      key: {{ .credentials.secretAccessKeyKey }}
{{- end }}
{{- end }}
{{- end }}
- name: IKI_WEBHOOK_ALLOWED_NETWORKS
  value: {{ join "," $ctx.Values.webhooks.allowedNetworks | quote }}
- name: IKI_WEBHOOK_ALLOW_HTTP
  value: {{ $ctx.Values.webhooks.allowHttp | quote }}
{{- if $ctx.Values.identityProvider.caSecret.name }}
- name: IKI_IDENTITY_PROVIDER_CA_FILE
  value: /etc/iki/identity-provider-ca/{{ $ctx.Values.identityProvider.caSecret.key }}
{{- end }}
{{- if $ctx.Values.webhooks.caSecret.name }}
- name: IKI_WEBHOOK_CA_FILE
  value: /etc/iki/webhook-ca/{{ $ctx.Values.webhooks.caSecret.key }}
{{- end }}
{{- if $ctx.Values.egressProxy.enabled }}
- name: IKI_EGRESS_PROXY_URL
  value: {{ printf "http://%s-egress-proxy:%d" (include "iki.fullname" $ctx) (int $ctx.Values.egressProxy.port) | quote }}
- name: IKI_EGRESS_ALLOWED_NETWORKS
  value: {{ join "," $ctx.Values.egressProxy.allowedNetworks | quote }}
{{- with $ctx.Values.egressProxy.upstreamProxy }}
{{- if .existingSecret }}
- name: IKI_EGRESS_UPSTREAM_PROXY
  valueFrom:
    secretKeyRef:
      name: {{ .existingSecret }}
      key: {{ .key }}
{{- else if .url }}
- name: IKI_EGRESS_UPSTREAM_PROXY
  value: {{ .url | quote }}
{{- end }}
{{- end }}
{{- end }}
{{- with $ctx.Values.containerTier.imagePolicy }}
{{- if .approvals.repository }}
{{- /* Who may sign runs' images, for workers that check them themselves: a Slurm
cluster's (ADR 0133), with no admission controller in front of its nodes. */}}
{{- $iki := include "iki.imageSigner" .iki | fromJson }}
{{- $approvals := include "iki.imageSigner" .approvals | fromJson }}
{{- $_ := set $approvals "repository" .approvals.repository }}
{{- range $signer := list $iki $approvals }}
{{- if hasKey $signer "subjectRegExp" }}
{{- $_ := set $signer "subject_regexp" $signer.subjectRegExp }}
{{- $_ := unset $signer "subjectRegExp" }}
{{- end }}
{{- end }}
- name: IKI_IMAGE_POLICY
  value: {{ dict "iki" $iki "approvals" $approvals | toJson | quote }}
{{- end }}
{{- end }}
{{- $imageAliases := list }}
{{- range $old, $new := ($ctx.Values.images.registryAliases | default dict) }}
{{- $imageAliases = append $imageAliases (printf "%s=%s" $old $new) }}
{{- end }}
{{- if $imageAliases }}
- name: IKI_IMAGE_REGISTRY_ALIASES
  value: {{ join "," $imageAliases | quote }}
{{- end }}
- name: IKI_DB_SSLMODE
  value: {{ $ctx.Values.database.sslmode | quote }}
{{- if $ctx.Values.database.caSecret.name }}
- name: IKI_DB_SSLROOTCERT
  value: /etc/iki/db-ca/{{ $ctx.Values.database.caSecret.key }}
{{- end }}
{{- /* A container given a smaller pool keeps its minimum within it: psycopg_pool refuses
       a minimum above the maximum. */}}
{{- $poolMax := .poolMaxSize | default $ctx.Values.database.pool.maxSize | int }}
- name: IKI_DB_POOL_MIN_SIZE
  value: {{ min ($ctx.Values.database.pool.minSize | int) $poolMax | quote }}
- name: IKI_DB_POOL_MAX_SIZE
  value: {{ $poolMax | quote }}
- name: OTEL_SERVICE_NAME
  value: {{ .service | default "iki-server" }}
- name: K8S_POD_NAME
  valueFrom:
    fieldRef:
      fieldPath: metadata.name
- name: K8S_NAMESPACE
  valueFrom:
    fieldRef:
      fieldPath: metadata.namespace
- name: OTEL_RESOURCE_ATTRIBUTES
  value: {{ printf "k8s.pod.name=$(K8S_POD_NAME),k8s.namespace.name=$(K8S_NAMESPACE)%s" (ternary (printf ",%s" $ctx.Values.otel.resourceAttributes) "" (ne $ctx.Values.otel.resourceAttributes "")) | quote }}
{{- if $ctx.Values.otel.endpoint }}
- name: OTEL_EXPORTER_OTLP_ENDPOINT
  value: {{ $ctx.Values.otel.endpoint | quote }}
{{- end }}
{{- end -}}

{{/*
Where web pods and task runners send plugins' exports (ADR 0230). Only with sandbox.enabled.
*/}}
{{- define "iki.sandboxEnv" -}}
{{- $l := .Values.sandbox.limits }}
- name: IKI_EXPORT_SANDBOX
  value: {{ printf "tcp://%s-sandbox:8090" (include "iki.fullname" .) | quote }}
- name: IKI_EXPORT_INLINE_DEADLINE
  value: {{ $l.inlineSeconds | quote }}
- name: IKI_EXPORT_BACKGROUND_DEADLINE
  value: {{ $l.backgroundSeconds | quote }}
{{- range $key, $name := dict "fuelBase" "FUEL_BASE" "fuelPerByte" "FUEL_PER_BYTE" "outputBytes" "MAX_OUTPUT" "requestBytes" "MAX_REQUEST" "notes" "MAX_NOTES" "noteCharacters" "MAX_NOTE_CHARS" }}
{{- if not (kindIs "invalid" (index $l $key)) }}
- name: IKI_EXPORT_{{ $name }}
  value: {{ index $l $key | int64 | quote }}
{{- end }}
{{- end }}
{{- end -}}

{{- define "iki.volumeMounts" -}}
- name: tmp
  mountPath: /tmp
{{- if .Values.plugins.stockLockConfigMap }}
- name: stock-lock
  mountPath: /etc/iki/stock-plugins/iki_installed_plugins
  readOnly: true
{{- end }}
{{- if .Values.database.caSecret.name }}
- name: db-ca
  mountPath: /etc/iki/db-ca
  readOnly: true
{{- end }}
{{- if .Values.identityProvider.caSecret.name }}
- name: identity-provider-ca
  mountPath: /etc/iki/identity-provider-ca
  readOnly: true
{{- end }}
{{- if .Values.webhooks.caSecret.name }}
- name: webhook-ca
  mountPath: /etc/iki/webhook-ca
  readOnly: true
{{- end }}
{{- if and .Values.files.bucket .Values.files.caSecret.name }}
- name: files-ca
  mountPath: /etc/iki/files-ca
  readOnly: true
{{- end }}
{{- if and .Values.email.existingSecret .Values.email.caSecret.name }}
- name: email-ca
  mountPath: /etc/iki/email-ca
  readOnly: true
{{- end }}
{{- end -}}

{{/*
The pod's volumes. Its /tmp holds 64Mi, or .tmp: the task runner's scratch volume, which
background work's temporary files need (tasks.scratch).
*/}}
{{- define "iki.volumes" -}}
{{- $ctx := .ctx | default . -}}
- name: tmp
  # On the node's disk, not in memory.
  emptyDir:
    sizeLimit: {{ .tmp | default "64Mi" | quote }}
{{- if $ctx.Values.plugins.stockLockConfigMap }}
- name: stock-lock
  configMap:
    name: {{ $ctx.Values.plugins.stockLockConfigMap | quote }}
{{- end }}
{{- if $ctx.Values.database.caSecret.name }}
- name: db-ca
  secret:
    secretName: {{ $ctx.Values.database.caSecret.name }}
    items:
      - key: {{ $ctx.Values.database.caSecret.key }}
        path: {{ $ctx.Values.database.caSecret.key }}
{{- end }}
{{- if $ctx.Values.identityProvider.caSecret.name }}
- name: identity-provider-ca
  secret:
    secretName: {{ $ctx.Values.identityProvider.caSecret.name }}
    items:
      - key: {{ $ctx.Values.identityProvider.caSecret.key }}
        path: {{ $ctx.Values.identityProvider.caSecret.key }}
{{- end }}
{{- if $ctx.Values.webhooks.caSecret.name }}
- name: webhook-ca
  secret:
    secretName: {{ $ctx.Values.webhooks.caSecret.name }}
    items:
      - key: {{ $ctx.Values.webhooks.caSecret.key }}
        path: {{ $ctx.Values.webhooks.caSecret.key }}
{{- end }}
{{- if and $ctx.Values.files.bucket $ctx.Values.files.caSecret.name }}
- name: files-ca
  secret:
    secretName: {{ $ctx.Values.files.caSecret.name }}
    items:
      - key: {{ $ctx.Values.files.caSecret.key }}
        path: {{ $ctx.Values.files.caSecret.key }}
{{- end }}
{{- if and $ctx.Values.email.existingSecret $ctx.Values.email.caSecret.name }}
- name: email-ca
  secret:
    secretName: {{ $ctx.Values.email.caSecret.name }}
    items:
      - key: {{ $ctx.Values.email.caSecret.key }}
        path: {{ $ctx.Values.email.caSecret.key }}
{{- end }}
{{- end -}}

{{/*
The container tier's namespaces: its own, then any others templates may name.
*/}}
{{- define "iki.runNamespaces" -}}
{{- $c := .Values.containerTier -}}
{{- $own := required "containerTier.namespace is required: the namespace run pods go in, not this release's" $c.namespace -}}
{{- if eq $own .Release.Namespace -}}
{{- fail "containerTier.namespace must not be this release's namespace: plugins' images run there, and must never reach Iki's own Secrets" -}}
{{- end -}}
{{- $all := uniq (concat (list $own) ($c.extraNamespaces | default list)) -}}
{{- if has .Release.Namespace $all -}}
{{- fail "containerTier.extraNamespaces must not include this release's namespace" -}}
{{- end -}}
{{- toJson $all -}}
{{- end -}}

{{/*
Network policy peers, as seen from another namespace: a peer that names pods but no
namespace means pods in this release's.
*/}}
{{- define "iki.peersFromElsewhere" -}}
{{- $out := list -}}
{{- range .peers -}}
{{- if and (hasKey . "podSelector") (not (hasKey . "namespaceSelector")) -}}
{{- $out = append $out (merge (dict "namespaceSelector" (dict "matchLabels" (dict "kubernetes.io/metadata.name" $.namespace))) .) -}}
{{- else -}}
{{- $out = append $out . -}}
{{- end -}}
{{- end -}}
{{- toYaml $out -}}
{{- end -}}

{{/*
Where workers and run pods reach the server: the pods and namespaces in
networkPolicy.ingressFrom (an ingress controller in the cluster), then
networkPolicy.egress.server.to. ingressFrom's address blocks aren't added: they're
where traffic to web pods comes from, not where workers connect. As JSON.
*/}}
{{/*
.peers as YAML, with only the address blocks in the cluster's IP families
(networkPolicy.ipFamilies); other peers as given. On an IPv4-only cluster AWS's
network policy agent writes an IPv6 block's exceptions into its IPv4 map; the write
fails, and no new pod the policy selects gets a network (ADR 0372). Fails rather than
leave a rule whose peers were all taken out: a rule with none allows everywhere.
*/}}
{{- define "iki.peers" -}}
{{- $families := .ctx.Values.networkPolicy.ipFamilies | default (list "IPv4" "IPv6") -}}
{{- range $families -}}
{{- if not (has . (list "IPv4" "IPv6")) -}}
{{- fail (printf "networkPolicy.ipFamilies: %v isn't IPv4 or IPv6" .) -}}
{{- end -}}
{{- end -}}
{{- $out := list -}}
{{- range .peers -}}
{{- if and (kindIs "map" .) (hasKey . "ipBlock") -}}
{{- if has (ternary "IPv6" "IPv4" (contains ":" (toString .ipBlock.cidr))) $families -}}
{{- $out = append $out . -}}
{{- end -}}
{{- else -}}
{{- $out = append $out . -}}
{{- end -}}
{{- end -}}
{{- if and .peers (not $out) -}}
{{- fail (printf "%s: none of its address blocks is in networkPolicy.ipFamilies (%s), and a rule with no peers would allow everywhere" .path (join ", " $families)) -}}
{{- end -}}
{{- toYaml $out -}}
{{- end -}}

{{/*
.rules (NetworkPolicy egress rules) as YAML, each one's peers through iki.peers.
*/}}
{{- define "iki.egressRules" -}}
{{- $out := list -}}
{{- range $i, $rule := .rules -}}
{{- $r := deepCopy $rule -}}
{{- if hasKey $rule "to" -}}
{{- $_ := set $r "to" (include "iki.peers" (dict "ctx" $.ctx "peers" $rule.to "path" (printf "%s[%d].to" $.path $i)) | fromYamlArray) -}}
{{- end -}}
{{- $out = append $out $r -}}
{{- end -}}
{{- toYaml $out -}}
{{- end -}}

{{- define "iki.serverPeers" -}}
{{- $out := list -}}
{{- range .Values.networkPolicy.ingressFrom | default list -}}
{{- if not (hasKey . "ipBlock") -}}
{{- $out = append $out . -}}
{{- end -}}
{{- end -}}
{{- toJson (concat $out (.Values.networkPolicy.egress.server.to | default list)) -}}
{{- end -}}

{{/*
Fails unless every address block in .peers is a /8 (IPv4) or a /32 (IPv6) or
narrower. IPv6 blocks in ::/16 are refused too: IPv4 addresses written as IPv6
(::ffff:0:0/96) are there, and some network plugins match them as IPv4. .path
names the value they came from.
*/}}
{{- define "iki.checkNarrowPeers" -}}
{{- range .peers -}}
{{- with .ipBlock -}}
{{- $cidr := .cidr | default "" | toString -}}
{{- $parts := splitList "/" $cidr -}}
{{- $bound := ternary 32 8 (contains ":" $cidr) -}}
{{- if or (ne (len $parts) 2) (lt (atoi (last $parts)) $bound) -}}
{{- fail (printf "%s: %s is wider than workers and run pods may reach, a /%d at most: list the server's and object storage's own addresses (ADR 0155)" $.path $cidr $bound) -}}
{{- end -}}
{{- if regexMatch "^(::|0{1,4}:)" $cidr -}}
{{- fail (printf "%s: %s is in ::/16, where IPv6 writes IPv4 addresses: list the server's and object storage's own addresses (ADR 0155)" $.path $cidr) -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{/*
Workers and run pods run plugins' commands, so they reach only the server, object
storage, the egress proxy and what networkPolicy.egress.workers adds (ADR 0155).
Fails unless each of those names somewhere specific.
*/}}
{{- define "iki.checkWorkerEgress" -}}
{{- $np := .Values.networkPolicy -}}
{{- $workers := .Values.backendWorkers.enabled -}}
{{- $runs := .Values.containerTier.enabled -}}
{{- if and $np.enabled (or $workers $runs) -}}
{{- $egress := $np.egress -}}
{{- if or $workers (not .Values.containerTier.serverInCluster) -}}
{{- if not (include "iki.serverPeers" . | fromJsonArray) -}}
{{- fail "networkPolicy.egress.server.to: workers and run pods reach the server only where it says: list your load balancer's addresses, or an ingress controller in the cluster (ADR 0155)" -}}
{{- end -}}
{{- include "iki.checkNarrowPeers" (dict "path" "networkPolicy.egress.server.to" "peers" ($egress.server.to | default list)) -}}
{{- end -}}
{{- if .Values.files.bucket -}}
{{- include "iki.checkNarrowPeers" (dict "path" "networkPolicy.egress.objectStorage.to" "peers" ($egress.objectStorage.to | default list)) -}}
{{- end -}}
{{- range $i, $rule := $egress.workers | default list -}}
{{- $path := printf "networkPolicy.egress.workers[%d].to" $i -}}
{{- if not $rule.to -}}
{{- fail (printf "%s: list where workers and run pods may go; a rule without it lets them reach anywhere (ADR 0155)" $path) -}}
{{- end -}}
{{- include "iki.checkNarrowPeers" (dict "path" $path "peers" $rule.to) -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{/*
The iki-worker image run pods copy the binary from.
*/}}
{{- define "iki.runsWorkerImage" -}}
{{- $w := .Values.containerTier.workerImage -}}
{{- if $w.digest -}}
{{- printf "%s@%s" $w.repository $w.digest -}}
{{- else -}}
{{- printf "%s:%s" $w.repository ($w.tag | default .Chart.AppVersion) -}}
{{- end -}}
{{- end -}}


{{- define "iki.recoveryInit" -}}
{{- if and .Values.recoveryMode (not .Values.recoveryVerificationOnly) }}
initContainers:
  - name: enter-recovery
    image: {{ include "iki.image" . }}
    imagePullPolicy: {{ .Values.image.pullPolicy }}
    args:
      - recovery_mode
      - enable
      - --reason
      - {{ .Values.recoveryReason | quote }}
      - --operator
      - {{ .Values.recoveryOperator | quote }}
    env:
      {{- include "iki.env" (dict "ctx" . "service" "iki-recovery" "poolMaxSize" 1) | nindent 6 }}
    securityContext:
      {{- include "iki.containerSecurityContext" . | nindent 6 }}
    volumeMounts:
      {{- include "iki.volumeMounts" . | nindent 6 }}
{{- end }}
{{- end -}}

{{- define "iki.backendWorkerCPU" -}}
{{- $resources := .Values.backendWorkers.resources -}}
{{- $cpu := toString ($resources.limits.cpu | default $resources.requests.cpu | default "") -}}
{{- if hasSuffix "m" $cpu -}}
{{- divf (trimSuffix "m" $cpu | float64) 1000 -}}
{{- else -}}
{{- $cpu -}}
{{- end -}}
{{- end -}}

{{- define "iki.backendWorkerBytes" -}}
{{- $size := toString . -}}
{{- if not (regexMatch "^[1-9][0-9]*(Ki|Mi|Gi|Ti)?$" $size) -}}
{{- fail "backendWorkers.activation needs worker memory and scratch specified in bytes, Ki, Mi, Gi or Ti" -}}
{{- end -}}
{{- $units := dict "" 1 "Ki" 1024 "Mi" 1048576 "Gi" 1073741824 "Ti" 1099511627776 -}}
{{- mul (regexFind "^[0-9]+" $size | int64) (get $units (regexFind "[A-Za-z]+$" $size)) -}}
{{- end -}}

{{/*
A size, such as 20Gi, in bytes. Called with the size and the setting it's from.
*/}}
{{- define "iki.bytes" -}}
{{- $size := toString (index . 0) -}}
{{- if not (regexMatch "^[1-9][0-9]*(Ki|Mi|Gi|Ti)?$" $size) -}}
{{- fail (printf "%s must be a size in bytes, Ki, Mi, Gi or Ti, such as 20Gi" (index . 1)) -}}
{{- end -}}
{{- $units := dict "" 1 "Ki" 1024 "Mi" 1048576 "Gi" 1073741824 "Ti" 1099511627776 -}}
{{- mul (regexFind "^[0-9]+" $size | int64) (get $units (regexFind "[A-Za-z]+$" $size)) -}}
{{- end -}}

{{/*
The task runner's scratch volume holds what all its threads may write at once (ADR 0431):
1Gi for each, for a workbook, a record export or an inspection copy, and twice
bundles.maxBytes more for each that takes long tasks, for a bundle's archive beside one
of its files or its checks' working copy. An explicit size may reserve more.
*/}}
{{- define "iki.tasksScratch" -}}
{{- $t := .Values.tasks -}}
{{- $bundle := include "iki.bytes" (list .Values.bundles.maxBytes "bundles.maxBytes") | int64 -}}
{{- $threads := int64 $t.concurrency -}}
{{- $long := max (div $threads 2) 1 -}}
{{- $need := add (mul $threads 1073741824) (mul $long 2 $bundle) -}}
{{- $minimum := toString $need -}}
{{- if eq (mod $need 1073741824) 0 -}}
{{- $minimum = printf "%dGi" (div $need 1073741824) -}}
{{- end -}}
{{- $size := $t.scratch.sizeLimit | default $minimum -}}
{{- if lt (include "iki.bytes" (list $size "tasks.scratch.sizeLimit") | int64) $need -}}
{{- fail (printf "tasks.scratch.sizeLimit must be at least %s for %d threads and %d long tasks with bundles.maxBytes (%s)" $minimum $threads $long (toString .Values.bundles.maxBytes)) -}}
{{- end -}}
{{- $size -}}
{{- end -}}

{{- define "iki.backendWorkerDemandCapacity" -}}
{{- $w := .Values.backendWorkers -}}
{{- $cpu := include "iki.backendWorkerCPU" . | float64 -}}
{{- if le $cpu 0.0 -}}
{{- fail "backendWorkers.activation needs a worker CPU limit or request" -}}
{{- end -}}
{{- $memory := include "iki.backendWorkerBytes" (required "backendWorkers.activation needs a worker memory limit" $w.resources.limits.memory) | int64 -}}
{{- $disk := include "iki.backendWorkerBytes" $w.scratch.sizeLimit | int64 -}}
{{- dict "cpu" $cpu "memory" $memory "scratch_disk" $disk | toJson -}}
{{- end -}}
