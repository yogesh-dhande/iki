# Cloud deployment cost floors

For a shared lab on one Linux server, use the [signed installer](installer.md).
It runs Iki and its data services on the same machine. Use a permanent HTTPS
hostname, connect the lab's identity provider, and arrange off-machine backups
and restore tests. AWS Lightsail lists a 4-vCPU, 16 GB Linux bundle with a public
IPv4 address at **$84/month**. A 4-vCPU, 16 GiB Google Compute Engine
`e2-standard-4` in Iowa costs **$97.84/month** for compute at 730 hours. Budget
separately for Google's disk and network, and for recovery storage and operations
on both clouds. [AWS Lightsail bundles](https://docs.aws.amazon.com/lightsail/latest/userguide/amazon-lightsail-bundles.html) · [Google Compute Engine prices](https://cloud.google.com/products/compute/pricing/general-purpose)

## Managed Kubernetes and PostgreSQL

These illustrative base charges use 730 hours at on-demand USD list rates checked
on December 11, 2026, before discounts, credits, taxes, or support. They use the
small configurations exercised in the reference deployment drills. The AWS example
uses two zones and a single NAT gateway. Both examples use two system nodes, no
idle run nodes, an internal load balancer, and managed PostgreSQL with failover
within the region. Plan for the node count, database, and disaster recovery
requirements of your installation.

| Monthly item                                     |                      AWS, N. Virginia (`us-east-1`) |                 Google Cloud, Iowa (`us-central1`) |
| ------------------------------------------------ | --------------------------------------------------: | -------------------------------------------------: |
| Standard-support Kubernetes control plane        |                                              $73.00 |                                             $73.00 |
| Two system nodes                                 |                        $139.81 for `m7i-flex.large` |                        $195.67 for `e2-standard-4` |
| Regional PostgreSQL compute                      |                  $47.45 for Multi-AZ `db.t4g.small` | $369.38 for Enterprise Plus N2, 2 vCPUs and 16 GiB |
| NAT and one IPv4 address                         |                                              $36.50 |                                              $5.69 |
| Ten private interface endpoints across two zones |                                             $146.00 |                 Depends on the cloud services used |
| Internal application load balancer base          |                                              $16.43 |                  $73.00 with three minimum proxies |
| Provisioned AWS node and database disks          | $12.60 for 100 GiB of EBS and 20 GiB of RDS storage |                     Add node and Cloud SQL storage |
| **Estimated monthly base charges**               |                                      **About $472** |                                     **About $717** |

Add object storage and replication, backups, keys, logs, DNS, usage-based load
balancer charges, traffic, and compute for runs. A cross-region database replica
adds its own compute and storage. Production defaults and application load can
raise the node and database lines.

The production chart requests 896 MiB for each of its four web pods, or
**3.5 GiB of allocatable memory per deployment** for web alone. The previous
three 384 MiB web requests used 1.125 GiB. Budget the extra 2.375 GiB when
checking how many deployments fit on the chosen nodes.
[Live-update capacity and web pod sizing](adr/0030-tasks-live-updates-and-notifications.md)

Each tasks pod requests 512 MiB and has a 1 GiB limit. The two production
replicas request 1 GiB together, up from 512 MiB. With four web pods, two
egress proxies and the bundled scanner, the continuously running application
pods request **6,748 MiB** in total, up from 6,236 MiB. The node counts and
monthly charges in the examples above stay the same. When sharing nodes,
allow for that extra 512 MiB per deployment, cluster services, scheduled
jobs and spare capacity for rollouts and disruptions.

The one-server installer already reserved 512 MiB for its single tasks pod
with a 1 GiB limit. Its minimum is 10.5 GiB of RAM, with 10 GiB of it
available. With bundled PostgreSQL, file storage and scanning, the running
application pods request 6,108 MiB on the smallest machine, 2,048 MiB of it
for the worker that runs backend actions
([ADR 0402](adr/0402-a-one-machine-installation-runs-backend-actions-on-its-own-worker.md)).
The database requests its shared_buffers plus 512 MiB, and both grow with
the machine ([ADR 0360](adr/0360-a-signed-installer-runs-iki-on-one-machine.md)).
The other pods' limits add up to 10.75 GiB. The database's limit is the RAM
that Ubuntu, k3s, Iki's other pods, the restore test and the worker leave it. Size the server
for the load you expect if several services can peak together.

The AWS root uses nine VPC service endpoints and one for RDS. Pricing each at
$0.01 per hour in each of two zones accounts for the $146 line. On Google Cloud,
the regional Cloud SQL Enterprise Plus compute rate is $0.1074 per vCPU-hour
and $0.0182 per GiB-hour for this tier. Use the rates for your own region and
availability setup when estimating a rollout.

For AWS rates, see [EKS](https://aws.amazon.com/eks/pricing/), [EC2 and EBS](https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AmazonEC2/current/us-east-1/index.csv), [RDS](https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AmazonRDS/current/us-east-1/index.csv), [VPC](https://aws.amazon.com/vpc/pricing/), [PrivateLink](https://aws.amazon.com/privatelink/pricing/), and [Elastic Load Balancing](https://aws.amazon.com/elasticloadbalancing/pricing/).

For Google Cloud rates, see [GKE](https://cloud.google.com/kubernetes-engine/pricing), [Compute Engine](https://cloud.google.com/products/compute/pricing/general-purpose), [Cloud SQL](https://cloud.google.com/sql/pricing), [Cloud NAT](https://cloud.google.com/nat/pricing), and [Cloud Load Balancing](https://cloud.google.com/load-balancing/pricing).

See the [AWS production runbook](../deploy/aws/production/README.md) or the
[Google Cloud production runbook](../deploy/gcp/production/README.md) for the
managed installation steps.

## Web capacity

**Plan on two busy editors per web pod** for a page-ready p95 of one second.
With traffic evenly spread, four ready pods serve about eight busy editors,
three serve six during a disruption and ten serve twenty at the production
autoscaling ceiling. Allow time and spare node capacity to start more pods.
Count people actively moving between pages separately from people who just
[keep a live connection open](adr/0030-tasks-live-updates-and-notifications.md).

A busy editor makes about **84 API calls per minute** in this workload.
With one editor per pod, the browser made 11 calls for the record list and
a search, 10 for the runs page and 12 for a notebook entry and a save.
Loading and acting took 5.71 seconds per cycle across 134 visits. Allowing
six seconds to read each page gives `60 × (11 + 10 + 12) / (5.71 + 3 × 6)`
calls per minute. Every visit also received a live update.

The table shows the median of three warm rounds on a local test VM. Two
web pods shared the indicated CPUs with a task runner. Each had a 1 GiB
limit. Page-ready p95 covers visits across both pods. Requests per second
and CPU in millicores are averages per web pod within each round.

| Editors per pod | 2 vCPU p95 (ms) | Requests/s | CPU (m) | 4 vCPU p95 (ms) | Requests/s | CPU (m) |
| --------------: | --------------: | ---------: | ------: | --------------: | ---------: | ------: |
|               1 |             748 |       1.39 |      76 |             749 |       1.39 |      74 |
|               2 |             756 |       2.79 |     144 |             826 |       2.76 |     146 |
|               3 |             923 |       4.16 |     214 |             827 |       4.16 |     212 |
|               4 |           1,096 |       5.49 |     310 |           1,177 |       5.49 |     307 |
|               6 |           1,438 |       8.10 |     448 |           1,406 |       7.92 |     458 |
|              10 |           2,424 |      12.17 |     682 |           2,375 |      12.11 |     764 |
|              16 |           7,039 |      13.44 |     824 |           4,440 |      16.40 |   1,048 |

At one editor per pod the record list took longest to become usable, before
the search. Its p95 was 754 ms on two CPUs and 797 ms on four. The notebook
took 744 and 731 ms, and runs took 463 and 478 ms. At three editors per pod,
individual pods reached 1,135 and 1,064 ms in a round. The production web
CPU request of 250m and the horizontal pod autoscaler's 70% target put the
scaling threshold at 175m, between the measured loads for two and three
busy editors.

Repeat [the browser test](adr/0442-web-sizing-uses-independent-browser-sessions.md)
on your hardware with your expected background work. Run `make check-scale-web`
for one through three editors per pod in 90-second rounds. For the higher
loads run `IKI_SCALE_WEB_USERS=2,4,6,10,16 IKI_SCALE_WEB_SECONDS=36 make check-scale-web`.
The estimates assume warm pods, a local database and enough capacity to
schedule each replica. Check routing, network latency and scale-up time
on your deployment.
