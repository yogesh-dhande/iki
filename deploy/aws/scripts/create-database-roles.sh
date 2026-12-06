#!/usr/bin/env bash
# Creates Iki's two database roles on RDS (ADR 0025), once, before the chart is first
# installed: `iki`, which owns the schema, and `iki_app`, which the migrate Job grants
# what the app may do. Their passwords are the ones put-secrets.sh put in Secrets
# Manager. Also stores RDS's CA as the iki-database-ca Secret, so Iki verifies the
# database's certificate (sslmode=verify-full).
#
#   deploy/aws/scripts/create-database-roles.sh <deployment>
#
# It runs psql in a pod in namespace iki (the database admits only the cluster), as RDS's
# master user, which signs in with IAM tokens alone (ADR 0371): no password of it is kept
# anywhere. The first time, the master has only the random password RDS was made with,
# which nobody knows: this sets another, held only in this script's memory, signs in with
# it once to grant the master rds_iam, and then shows it no longer signs in. Set with
# modify-db-instance, it's recorded in CloudTrail. Everything else runs with a token, so
# your identity needs rds-db:connect on the master (production's database_master_user_arn
# output). A restored database keeps its source's grant and needs no password at all.
# Safe to run again: it only creates what's missing. Needs aws, kubectl, jq and curl, with
# kubectl pointed at the cluster.
set -euo pipefail

if [[ $# -ne 1 ]]; then
  sed -n '8p' "$0" >&2
  exit 2
fi
deployment=$1
namespace=iki
region=$(aws configure get region || true)
region=${AWS_REGION:-${region:?Set AWS_REGION}}
pod=iki-create-database-roles

secret() { aws secretsmanager get-secret-value --secret-id "$1" --query SecretString --output text; }
# postgres://user:password@host:5432/iki: put-secrets.sh's passwords are hex, so this is safe.
password_of() { sed -E 's#^postgres://[^:]+:([0-9a-f]+)@.*#\1#'; }
host_of() { sed -E 's#^postgres://[^@]+@([^:/]+).*#\1#'; }
fail() { printf '%s\n' "$*" >&2; exit 1; }

owner_uri=$(secret "$deployment/database-migrator")
app_uri=$(secret "$deployment/database")
host=$(host_of <<<"$owner_uri")
OWNER_PASSWORD=$(password_of <<<"$owner_uri")
APP_PASSWORD=$(password_of <<<"$app_uri")
export OWNER_PASSWORD APP_PASSWORD

read -r user iam port resource <<<"$(aws rds describe-db-instances --db-instance-identifier "$deployment" \
  --query 'DBInstances[0].[MasterUsername, IAMDatabaseAuthenticationEnabled, Endpoint.Port, DbiResourceId]' --output text)"
[[ $iam == True ]] || fail "Database $deployment has IAM authentication off: its master signs in with IAM tokens alone (ADR 0371)."
account=$(aws sts get-caller-identity --query Account --output text)
master_arn="arn:$(aws sts get-caller-identity --query Arn --output text | cut -d: -f2):rds-db:$region:$account:dbuser:$resource/$user"
# 15 minutes long, and signed here with your credentials: it never leaves this script
# but for the pod's Secret, deleted after.
token() { aws rds generate-db-auth-token --hostname "$host" --port "$port" --username "$user" --region "$region"; }

kubectl get namespace "$namespace" >/dev/null 2>&1 || kubectl create namespace "$namespace"
kubectl label --overwrite namespace "$namespace" pod-security.kubernetes.io/enforce=restricted >/dev/null

# RDS's CA for this region, which signed the database's certificate.
curl -fsSL "https://truststore.pki.rds.amazonaws.com/$region/$region-bundle.pem" |
  kubectl -n "$namespace" create secret generic iki-database-ca --from-file=ca.crt=/dev/stdin \
    --dry-run=client -o yaml | kubectl apply -f - >/dev/null
echo "Secret iki-database-ca: RDS's CA for $region."

cleanup() {
  kubectl -n "$namespace" delete pod "$pod" --ignore-not-found --wait=false >/dev/null
  kubectl -n "$namespace" delete secret "$pod" --ignore-not-found >/dev/null
}
trap cleanup EXIT

# Runs SQL in a pod as the master, signing in with $1 (a token or a password), which goes
# from the environment into a Secret the pod reads, never onto a command line. psql's
# output is left in $log; the status is psql's.
log=''
as_master() { # <token-or-password> <sql>
  local phase image=public.ecr.aws/docker/library/postgres:17
  kubectl -n "$namespace" delete pod "$pod" --ignore-not-found --wait=true >/dev/null
  SIGN_IN=$1 jq -n --arg pod "$pod" --arg user "$user" '{apiVersion: "v1", kind: "Secret",
    metadata: {name: $pod}, type: "Opaque", stringData: {PGUSER: $user, PGPASSWORD: $ENV.SIGN_IN,
    OWNER_PASSWORD: $ENV.OWNER_PASSWORD, APP_PASSWORD: $ENV.APP_PASSWORD}}' |
    kubectl -n "$namespace" apply -f - >/dev/null
  # The pod as PodSecurity "restricted" asks, verifying the database's certificate.
  kubectl -n "$namespace" run "$pod" --restart=Never --quiet --image="$image" \
    --overrides="$(jq -n --arg pod "$pod" --arg image "$image" --arg host "$host" --arg port "$port" --arg sql "$2" '{spec: {
      automountServiceAccountToken: false,
      securityContext: {runAsNonRoot: true, runAsUser: 70, seccompProfile: {type: "RuntimeDefault"}},
      volumes: [{name: "ca", secret: {secretName: "iki-database-ca"}}],
      containers: [{
        name: $pod, image: $image,
        command: ["sh", "-c", "printf %s \"$SQL\" | psql -X"],
        envFrom: [{secretRef: {name: $pod}}],
        env: [
          {name: "PGHOST", value: $host}, {name: "PGPORT", value: $port}, {name: "PGDATABASE", value: "iki"},
          {name: "PGSSLMODE", value: "verify-full"}, {name: "PGSSLROOTCERT", value: "/ca/ca.crt"},
          {name: "SQL", value: $sql}
        ],
        volumeMounts: [{name: "ca", mountPath: "/ca", readOnly: true}],
        securityContext: {allowPrivilegeEscalation: false, readOnlyRootFilesystem: true, capabilities: {drop: ["ALL"]}}
      }]}}')" >/dev/null
  for _ in $(seq 1 90); do
    phase=$(kubectl -n "$namespace" get pod "$pod" -o jsonpath='{.status.phase}')
    [[ $phase == Succeeded || $phase == Failed ]] && break
    sleep 2
  done
  log=$(kubectl -n "$namespace" logs "$pod" 2>&1 || true)
  kubectl -n "$namespace" delete secret "$pod" --ignore-not-found >/dev/null
  [[ $phase == Succeeded ]]
}

# Sets the master's password to $1, from a file only this user can read, deleted at once
# (not a command line), and waits until RDS has applied it.
set_master_password() { # <password>
  local work status pending seen='' waited=0
  work=$(umask 077 && mktemp -d)
  (umask 077 && NEW_PASSWORD=$1 jq -n --arg id "$deployment" \
    '{DBInstanceIdentifier: $id, MasterUserPassword: $ENV.NEW_PASSWORD, ApplyImmediately: true}' >"$work/request.json")
  if ! aws rds modify-db-instance --cli-input-json "file://$work/request.json" >/dev/null; then
    rm -rf "$work"
    fail "Setting the master's one-time password failed (above)."
  fi
  rm -rf "$work"
  # RDS lists the change as pending until it's applied.
  while ((waited < 900)); do
    read -r status pending <<<"$(aws rds describe-db-instances --db-instance-identifier "$deployment" \
      --query 'DBInstances[0].[DBInstanceStatus, PendingModifiedValues.MasterUserPassword]' --output text)"
    if [[ $status == available && $pending == None ]]; then
      [[ -n $seen || $waited -ge 60 ]] && return 0
    else
      seen=1
    fi
    sleep 10
    waited=$((waited + 10))
  done
  fail "RDS hadn't applied the master's one-time password after 15 minutes."
}

refused_as_iam_only() { grep -q 'PAM authentication failed' <<<"$log"; }
refused_password() { grep -q 'password authentication failed' <<<"$log"; }
probe="SELECT pg_has_role(current_user, 'rds_iam', 'member') AS iam_only;"

if as_master "$(token)" "$probe"; then
  echo "The master signs in with an IAM token."
elif refused_as_iam_only; then
  fail "The master signs in only with IAM tokens, and yours was refused. Allow your identity rds-db:connect on $master_arn."
elif refused_password; then
  # Not yet granted rds_iam: sign in once with a password only this script knows.
  echo "Granting the master rds_iam with a one-time password (recorded in CloudTrail)."
  once=$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n')
  set_master_password "$once"
  as_master "$once" "\\set ON_ERROR_STOP on
GRANT rds_iam TO CURRENT_USER;" || { printf '%s\n' "$log" >&2; fail "Granting the master rds_iam failed (above)."; }
  # IAM authentication now comes first for the master, whatever its password.
  if as_master "$once" "SELECT 1;"; then
    fail "The master's password still signs in after it was granted rds_iam."
  fi
  refused_as_iam_only || { printf '%s\n' "$log" >&2; fail "Signing in with the one-time password failed, but not as expected (above)."; }
  unset once
  echo "The one-time password no longer signs in: the master signs in with IAM tokens alone."
else
  printf '%s\n' "$log" >&2
  fail "Signing in as the master failed (above)."
fi

# Created only if missing; the database handed to its owner, so migrations own the
# schema; pgaudit's extension, for the logging the parameter group turns on.
read -r -d '' sql <<'SQL' || true
\set ON_ERROR_STOP on
\getenv owner_password OWNER_PASSWORD
\getenv app_password APP_PASSWORD
SELECT format('CREATE ROLE iki LOGIN PASSWORD %L', :'owner_password')
  WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'iki') \gexec
SELECT format('CREATE ROLE iki_app LOGIN PASSWORD %L', :'app_password')
  WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'iki_app') \gexec
GRANT iki TO CURRENT_USER;
ALTER DATABASE iki OWNER TO iki;
REVOKE iki FROM CURRENT_USER;
CREATE EXTENSION IF NOT EXISTS pgaudit;
SELECT rolname, rolsuper, rolcreaterole, rolcreatedb FROM pg_roles WHERE rolname IN ('iki', 'iki_app');
SELECT pg_has_role(current_user, 'rds_iam', 'member') AS master_signs_in_with_iam_only;
SQL

as_master "$(token)" "$sql" || {
  printf '%s\n' "$log" >&2
  fail "Creating the roles failed: the log above says why."
}
printf '%s\n' "$log"
grep -Eq 'master_signs_in_with_iam_only *-+ *t' <<<"$(tr '\n' ' ' <<<"$log")" ||
  fail "The master isn't a member of rds_iam: it would sign in with a password."
echo "Roles iki and iki_app are ready. Install the chart next."
