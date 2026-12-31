# Local development on kind. Run `make dev-up` once, then `tilt up`.
# `tilt ci` brings everything up headless and exits when it's healthy (CI uses it).

allow_k8s_contexts('kind-iki')
update_settings(k8s_upsert_timeout_secs=300)

if k8s_context() != 'kind-iki':
    fail("Tilt must run against the kind-iki cluster. Run `make dev-up` first.")

fixtures = os.getenv('IKI_DEV_FIXTURES', '0')
if fixtures not in ['0', '1']:
    fail('IKI_DEV_FIXTURES must be 0 (product) or 1 (CI fixtures).')

# `make dev-slurm` writes 1 here, and `make dev-slurm-down` 0: the images are built with
# the container Slurm cluster's template and binding (deploy/dev/slurm/compute.yaml), or
# without. Tilt reads the file again when it changes, and rebuilds. IKI_DEV_SLURM, if set,
# says instead (`make dev-ci` sets 0).
slurm = os.getenv('IKI_DEV_SLURM') or str(read_file('build/dev/slurm/enabled', '0')).strip()
if slurm not in ['0', '1']:
    fail('build/dev/slurm/enabled must say 0 or 1.')

# Resolve each local source beside the lock that declares it, as config.py does.
# Reading the lock here also refreshes the watches when a plugin moves.
def plugin_inputs(directory):
    lock = os.path.join(directory, 'plugins.lock.yaml')
    inputs = [lock, os.path.join(directory, 'compute.yaml')]
    for pin in decode_yaml(read_file(lock))['plugins']:
        for key in ['local', 'settings']:
            if key in pin:
                inputs.append(os.path.join(directory, pin[key]))
    return inputs

plugin_deps = ['deploy/dev/build-plugins.sh', 'deploy/dev/config.py'] + plugin_inputs('deploy/dev')
if slurm == '1':
    plugin_deps.append('deploy/dev/slurm/compute.yaml')
overlays = 'IKI_DEV_FIXTURES=' + fixtures + ' IKI_DEV_SLURM=' + slurm
chart_values = ['deploy/dev/values-dev.yaml']
if fixtures == '1':
    plugin_deps += plugin_inputs('deploy/dev/fixtures')
    chart_values.append('deploy/dev/fixtures/values.yaml')

# --- Dependencies -------------------------------------------------------------

postgres_major = os.getenv('IKI_DEV_POSTGRES_MAJOR', '18')
postgres_images = decode_json(read_file('deploy/dev/postgres-images.json'))
if postgres_major not in postgres_images:
    fail('IKI_DEV_POSTGRES_MAJOR must be 17 or 18.')
postgres = decode_yaml(read_file('deploy/dev/manifests/postgres.yaml'))
postgres['spec']['imageName'] = postgres_images[postgres_major]['cluster']
k8s_yaml(encode_yaml(postgres))


k8s_yaml([
    'deploy/dev/manifests/namespace.yaml',
    'deploy/dev/manifests/seaweedfs.yaml',
    'deploy/dev/manifests/keycloak.yaml',
    'deploy/dev/manifests/shibboleth.yaml',
    'deploy/dev/manifests/otel-lgtm.yaml',
    'deploy/dev/manifests/mailpit.yaml',
    'deploy/dev/manifests/webhook-receiver.yaml',
])
if fixtures == '1':
    k8s_yaml([
        'deploy/dev/fixtures/namespaces.yaml',
        'deploy/dev/fixtures/fake-lims.yaml',
        'deploy/dev/fixtures/fake-foldcloud.yaml',
        'deploy/dev/fixtures/fake-pubchem.yaml',
        'deploy/dev/manifests/shared-filesystem.yaml',
        'deploy/dev/manifests/bucket.yaml',
    ])

k8s_kind('Cluster', api_version='postgresql.cnpg.io/v1', pod_readiness='wait')
k8s_resource(
    'iki-db',
    extra_pod_selectors=[{'cnpg.io/cluster': 'iki-db'}],
    labels=['deps'],
)
k8s_resource('seaweedfs', port_forwards=['8333:8333'], labels=['deps'])
k8s_resource(
    'keycloak',
    port_forwards=['8080:8080'],
    labels=['deps'],
    links=[link('http://keycloak.iki.localhost:8080/admin/', 'Keycloak admin')],
)
docker_build('iki-shibboleth', 'deploy/dev/shibboleth')
k8s_resource(
    'shibboleth',
    port_forwards=['8081:8081'],
    labels=['deps'],
    links=[link('http://shibboleth.iki.localhost:8081/idp/shibboleth', 'Shibboleth IdP metadata')],
)
k8s_resource(
    'mailpit',
    objects=['iki-email:secret'],
    port_forwards=['8025:8025'],
    labels=['deps'],
    links=[link('http://localhost:8025', 'Mailpit (email)')],
)
k8s_resource(
    'webhook-receiver',
    objects=['webhook-receiver:configmap'],
    port_forwards=['8090:8080'],
    labels=['deps'],
    links=[link('http://localhost:8090/requests', 'Webhooks received')],
)
if fixtures == '1':
    k8s_resource(
        'fake-lims',
        objects=['fake-lims:configmap'],
        port_forwards=['8091:8080'],
        labels=['deps'],
        links=[link('http://localhost:8091/requests', 'Fake LIMS requests')],
    )
    k8s_resource(
        'fake-foldcloud',
        objects=['fake-foldcloud:configmap'],
        port_forwards=['8092:8080'],
        labels=['deps'],
        links=[link('http://localhost:8092/requests', 'Fake FoldCloud requests')],
    )
    watch_file('deploy/dev/fixtures/pubchem')
    k8s_yaml(local(
        'kubectl create configmap fake-pubchem --namespace iki'
        + ' --from-file=deploy/dev/fixtures/pubchem --dry-run=client -o yaml',
        quiet=True,
    ))
    k8s_resource('fake-pubchem', objects=['fake-pubchem:configmap'], labels=['deps'])
# Iki's Grafana dashboard (ADR 0098), from the chart's own file, for otel-lgtm to load.
watch_file('deploy/helm/iki/files/dashboards')
k8s_yaml(local(
    'kubectl create configmap iki-dashboards --namespace iki'
    + ' --from-file=deploy/helm/iki/files/dashboards --dry-run=client -o yaml',
    quiet=True,
))
k8s_resource(
    'otel-lgtm',
    objects=['grafana-iki-dashboards:configmap', 'iki-dashboards:configmap'],
    port_forwards=['3300:3000'],
    labels=['observability'],
    links=[link('http://localhost:3300', 'Grafana')],
)

# --- Iki ------------------------------------------------------------------------

# Both images watch source files and skip tests and generated output.
image_ignores = [
    'server/tests', 'cli/tests', 'codegen/tests', '**/__pycache__', '**/node_modules',
    'server/src/iki_server/web/static/app',
    # deploy/dev/build-wasm.sh stages the modules and the plugin runtime wheel.
    '**/iki_spec/iki_wasm*', '**/oligo-measurement.wasm',
    '**/iki_spec/rust-standard-library.html', '**/iki_spec/modules/*.wasm',
    '**/iki_spec/modules/*.wasm.notices.html',
    '**/iki_spec/plugin_runtime/.build.*', '**/iki_spec/plugin_runtime/*.whl',
    # Plugins' export writers and the modules built from them.
    '**/writers/*/target', '**/writers/*.wasm',
]

# The server image, then the dev cluster's plugins on top (deploy/dev/plugins.lock.yaml),
# the way a deployment builds its own image.
custom_build(
    'iki-server',
    overlays + ' deploy/dev/build-server.sh $EXPECTED_REF',
    deps=plugin_deps + [
        'pyproject.toml', 'uv.lock', 'LICENSE', 'NOTICE', 'server', 'cli', 'codegen',
        'spec/pyproject.toml', 'spec/README.md', 'spec/LICENSE', 'spec/NOTICE', 'spec/backend',
        'spec/src',
        # The web app, built in the image's own stage.
        'package.json', 'pnpm-lock.yaml', 'pnpm-workspace.yaml', 'tsconfig.base.json', 'web',
        # iki-wasm, built in the image's own stage, and for `iki deploy build` (ADR 0127).
        'worker/Cargo.toml', 'worker/Cargo.lock', 'worker/rust-toolchain.toml',
        'worker/crates', 'worker/.cargo', 'deploy/dev/build-wasm.sh', 'scripts/build-wasm-image.sh',
        'scripts/build-oligo-wasm.sh', 'scripts/build-dna-annotation-wasm.sh',
        'scripts/verify-server-wasm.sh',
        'scripts/build-server-aot.sh', 'scripts/verify-server-aot.py',
        # The plugins' modules, built in the same stage and checked against their digests.
        'scripts/build-plasmid-tools-wasm.sh', 'scripts/build-oligo-checks-wasm.sh',
        'plugins/plasmid/data/plasmid-tools.wasm.sha256', 'plugins/dna/data/oligo-checks.wasm.sha256',
        'deploy/dev/build-server.sh', 'deploy/plugins.Dockerfile',
        # The plugin runtime, whose wheel the image builds (ADR 0288).
        'runtime', 'scripts/build-plugin-runtime.sh',
    ],
    ignore=image_ignores,
)

# The worker image, then the dev cluster's plugins and their environments on top.
custom_build(
    'iki-worker',
    overlays + ' deploy/dev/build-worker.sh $EXPECTED_REF',
    deps=plugin_deps + [
        'worker/Cargo.toml', 'worker/Cargo.lock', 'worker/rust-toolchain.toml',
        'worker/crates', 'worker/.cargo', 'worker/Dockerfile', 'deploy/worker.Dockerfile',
        'deploy/dev/build-worker.sh', 'deploy/dev/build-wasm.sh', 'scripts/build-wasm-image.sh',
        'server/Dockerfile', 'scripts/build-oligo-wasm.sh', 'scripts/build-dna-annotation-wasm.sh',
        'scripts/verify-server-wasm.sh', 'server/iki_wasm.wasm.sha256',
        'scripts/build-plasmid-tools-wasm.sh', 'scripts/build-oligo-checks-wasm.sh',
        # What `iki deploy build --workers` reads and runs, and the plugin runtime it installs.
        'cli', 'spec/src', 'runtime', 'scripts/build-plugin-runtime.sh',
    ],
    ignore=image_ignores,
)

# Tilt builds a resource's image only once the resource may start, and the worker waits for its
# registration token (worker-registration, after the web pod): its image then builds after
# everything else, 8 to 12 minutes at the end of `tilt ci` on the test VM (2026-12-05). With
# the CPUs to spare, a Job that waits for nothing builds it beside the server's, and the worker
# deploys what it built. Without them the two builds share the CPUs the cluster starts on: on
# GitHub's 4-CPU runner the worker's build took 630 seconds instead of 278, `tilt ci` was no
# faster, and Shibboleth's JVM, starting beside both builds, wasn't ready in Tilt's five
# minutes (2026-12-06). There the worker's image builds once the cluster has started.
# The CPUs are Docker's, which builds the images and runs the cluster.
build_cpus = int(str(local("docker info --format '{{.NCPU}}'", quiet=True, echo_off=True)).strip())
if build_cpus >= 16:
    k8s_yaml(encode_yaml({
        'apiVersion': 'batch/v1',
        'kind': 'Job',
        'metadata': {'name': 'iki-worker-image', 'namespace': 'iki'},
        'spec': {
            'backoffLimit': 0,
            'template': {'spec': {
                'restartPolicy': 'Never',
                'automountServiceAccountToken': False,
                'securityContext': {'runAsNonRoot': True, 'seccompProfile': {'type': 'RuntimeDefault'}},
                'containers': [{
                    'name': 'image',
                    'image': 'iki-worker',
                    'command': ['true'],
                    'resources': {
                        'requests': {'cpu': '10m', 'memory': '16Mi'},
                        'limits': {'cpu': '100m', 'memory': '64Mi'},
                    },
                    'securityContext': {
                        'allowPrivilegeEscalation': False,
                        'capabilities': {'drop': ['ALL']},
                    },
                }],
            }},
        },
    }))
    k8s_resource('iki-worker-image', labels=['iki'])

k8s_yaml(helm(
    'deploy/helm/iki',
    name='iki',
    namespace='iki',
    values=chart_values,
))

k8s_resource(
    'iki-clamd',
    objects=['iki-clamd:configmap', 'iki-clamd:networkpolicy', 'iki-clamd:serviceaccount'],
    labels=['deps'],
)
k8s_resource('iki-migrate', resource_deps=['iki-db'], labels=['iki'])
k8s_resource(
    'iki-web',
    resource_deps=['iki-migrate', 'otel-lgtm'],
    port_forwards=['8000:8000'],
    labels=['iki'],
    links=[
        link('http://localhost:8000/', 'Iki'),
        link('http://localhost:8000/healthz/ready', 'Readiness'),
    ],
)
k8s_resource('iki-tasks', resource_deps=['iki-migrate', 'otel-lgtm'], labels=['iki'])
# Tilt applies the CronJob directly. Its app role needs the migration's grants.
k8s_resource('iki-maintenance', resource_deps=['iki-migrate'], labels=['iki'])
if fixtures == '1':
    # Runs the fixture plugins' export writers (ADR 0230); nothing reaches it but web
    # pods and task runners, and it reaches nothing.
    k8s_resource(
        'iki-sandbox',
        objects=[
            'iki-sandbox:serviceaccount',
            'iki-sandbox:networkpolicy',
            'iki-sandbox-clients:networkpolicy',
        ],
        labels=['iki'],
    )
k8s_resource(
    'iki-egress-proxy',
    objects=['iki-egress-proxy:serviceaccount', 'iki-egress-proxy:networkpolicy'],
    resource_deps=['iki-migrate'],
    labels=['iki'],
)

# Starts a pod in iki-runs for each container-tier run (ADR 0061).
k8s_resource(
    'iki-provisioner',
    objects=[
        'iki-provisioner:serviceaccount:iki',
        'iki-provisioner:role:iki-runs',
        'iki-provisioner:rolebinding:iki-runs',
        'iki-run:serviceaccount:iki-runs',
        'iki-runs:networkpolicy:iki-runs',
        'iki-provisioner-kubernetes-api:networkpolicy',
        'iki-web-from-runs:networkpolicy',
        'iki-egress-proxy-from-runs:networkpolicy',
    ],
    resource_deps=['iki-migrate', 'iki-worker'],
    labels=['iki'],
)

# A backend-tier registration token for the workers, made in the cluster.
local_resource(
    'worker-registration',
    cmd='deploy/dev/worker-registration.sh',
    deps=['deploy/dev/worker-registration.sh'],
    resource_deps=['iki-web'],
    labels=['iki'],
)
k8s_resource(
    'iki-worker',
    objects=['iki-worker:serviceaccount', 'iki-worker-egress:networkpolicy'],
    resource_deps=['worker-registration'],
    labels=['iki'],
)

# Gives the dev bucket the CORS and lifecycle rules Iki needs (browser
# uploads from localhost:8000 and the web dev server), once the web pod is up.
local_resource(
    'storage-setup',
    # Iki's bucket, and a versioned lab bucket to try registering files in place from.
    cmd='kubectl --context kind-iki -n iki exec deploy/iki-web -c web -- '
    + 'python -m iki_server.manage setup_storage --enable-versioning && '
    + 'kubectl --context kind-iki -n iki exec deploy/iki-web -c web -- '
    + 'python -m iki_server.manage shell -c "'
    + 'from iki_server.files import storage; s3 = storage.client(); '
    + 'names = [b[\'Name\'] for b in s3.list_buckets()[\'Buckets\']]; '
    + '\'lab-data\' in names or s3.create_bucket(Bucket=\'lab-data\'); '
    + 's3.put_bucket_versioning(Bucket=\'lab-data\', '
    + 'VersioningConfiguration={\'Status\': \'Enabled\'}); '
    + 'print(\'Bucket lab-data keeps versions; register files from s3://lab-data/runs/.\')"',
    resource_deps=['iki-web', 'seaweedfs'],
    labels=['iki'],
)
