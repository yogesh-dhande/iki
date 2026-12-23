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
with a 1 GiB limit. Its minimum stays at 8 GiB of available RAM. With bundled
PostgreSQL, file storage and scanning, the running application pods request
3,548 MiB. Their individual limits add up to 10.75 GiB. Size the server for
the load you expect if several services can peak together.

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

## Independent audit archive

Budget by monthly log volume after framing and collector metadata. These
illustrative sizes use the regions above, a full year of steady traffic and
365 days of retention. Reprice with actual bytes and uploads. The estimates
exclude credits, free allowances, taxes, transfers, reads, key rotations
and S3 access logs.

| Monthly archive volume | Google Cloud locked log bucket | AWS S3 Standard storage | EKS nodes | Fluent Bit requests across nodes |
| ---------------------- | -----------------------------: | ----------------------: | --------: | -------------------------------- |
| 1 GiB                  |                          $0.61 |                   $0.28 |         2 | 100 millicores, 128 MiB          |
| 10 GiB                 |                          $6.10 |                   $2.76 |         4 | 200 millicores, 256 MiB          |
| 100 GiB                |                         $61.00 |                  $27.60 |         8 | 400 millicores, 512 MiB          |

[Cloud Logging](https://cloud.google.com/stackdriver/pricing) charges
$0.50/GiB into each bucket and $0.01/GiB-month beyond 30 days. Allow
about eleven months of extra storage. During route verification, add
another $0.50/GiB for the copy in `_Default`. After verification, exclude
only the routed stream there. GKE uses the managed workload collector and
the deployment's existing logs key.

[S3 Standard in us-east-1](https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AmazonS3/current/us-east-1/index.csv)
costs $0.023/GB-month in the first 50 TB. Allow twelve months of objects,
plus lifecycle processing time. Add $0.005 per thousand PUTs, and for
[the dedicated KMS key](https://aws.amazon.com/kms/pricing/), $1 per
month plus $0.03 per 10,000 key requests. At one upload a minute for one
busy publisher, 43,800 uploads and data key requests add about $0.35 a
month. Check actual batch counts across nodes. The collector flushes at
5 MiB or one minute. Each eligible Linux node needs another 50 millicores,
64 MiB requested memory, room for a 256 MiB limit, a 1 GiB S3 buffer and
space for its input queue. Node prices stay the same where those fit.

For the single-server installer allow the archive's cumulative bytes on
local disk, a temporary copy during backup, and retained encrypted
snapshots. Restic deduplicates unchanged content. At 1 GiB a month, after
a year allow about 24 GiB locally during a backup plus repository space.
