# Runs against a mocked AWS provider: no account, no credentials. Each run checks a
# property ADR 0097 promises.

mock_provider "aws" {
  mock_data "aws_ssm_parameter" {
    defaults = { insecure_value = "1.70.0-01234567" }
  }
  mock_data "aws_ami" {
    defaults = {
      block_device_mappings = [
        { device_name = "/dev/xvda", ebs = { volume_size = "4" }, no_device = "", virtual_name = "" },
        { device_name = "/dev/xvdb", ebs = { volume_size = "16" }, no_device = "", virtual_name = "" },
      ]
    }
  }
  mock_data "aws_region" {
    defaults = { region = "eu-west-1" }
  }
  mock_data "aws_caller_identity" {
    defaults = { account_id = "123456789012" }
  }
  mock_data "aws_partition" {
    defaults = { partition = "aws" }
  }
  mock_data "aws_iam_policy_document" {
    defaults = { json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}" }
  }
  # The provider checks ARNs it's given, so mocked ones must look real.
  mock_resource "aws_kms_key" {
    defaults = { arn = "arn:aws:kms:eu-west-1:123456789012:key/00000000-0000-0000-0000-000000000000" }
  }
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::123456789012:role/iki-test" }
  }
  mock_resource "aws_eks_cluster" {
    defaults = {
      arn                   = "arn:aws:eks:eu-west-1:123456789012:cluster/iki-test"
      certificate_authority = [{ data = "LS0tLS1CRUdJTg==" }]
    }
  }
  mock_resource "aws_launch_template" {
    defaults = { id = "lt-0123456789abcdef0", latest_version = 1 }
  }
}

variables {
  name               = "iki-test"
  kubernetes_version = "1.37"
  vpc_id             = "vpc-0123"
  subnet_ids         = ["subnet-a", "subnet-b", "subnet-c"]
}

run "kubernetes_secrets_are_encrypted_with_a_rotated_key_of_their_own" {
  assert {
    condition     = one(aws_eks_cluster.this.encryption_config).resources == toset(["secrets"])
    error_message = "Kubernetes Secrets should be envelope-encrypted."
  }
  assert {
    condition     = aws_kms_key.secrets[0].enable_key_rotation
    error_message = "The Secrets key should rotate."
  }
}

run "every_control_plane_log_is_kept_encrypted" {
  assert {
    condition     = aws_eks_cluster.this.enabled_cluster_log_types == toset(["api", "audit", "authenticator", "controllerManager", "scheduler"])
    error_message = "All five control-plane logs should be on, the audit log above all."
  }
  assert {
    condition     = aws_cloudwatch_log_group.cluster.kms_key_id == aws_kms_key.logs[0].arn && aws_cloudwatch_log_group.cluster.retention_in_days == 365
    error_message = "Control-plane logs should be encrypted and kept a year."
  }
}

run "the_api_is_private_by_default" {
  assert {
    condition     = one(aws_eks_cluster.this.vpc_config).endpoint_private_access && !one(aws_eks_cluster.this.vpc_config).endpoint_public_access
    error_message = "With no public_access_cidrs, the Kubernetes API should be reachable only inside the VPC."
  }
}

run "the_api_opens_only_to_the_networks_listed" {
  variables {
    public_access_cidrs = ["203.0.113.0/24"]
  }
  assert {
    condition     = one(aws_eks_cluster.this.vpc_config).endpoint_public_access && one(aws_eks_cluster.this.vpc_config).public_access_cidrs == toset(["203.0.113.0/24"])
    error_message = "The public endpoint should admit only the networks listed."
  }
}

run "refuses_to_open_the_api_to_everyone" {
  command = plan
  variables {
    public_access_cidrs = ["0.0.0.0/0"]
  }
  expect_failures = [var.public_access_cidrs]
}

run "only_the_admins_named_get_in" {
  variables {
    admin_principal_arns = ["arn:aws:iam::123456789012:role/platform"]
  }
  assert {
    condition     = one(aws_eks_cluster.this.access_config).authentication_mode == "API" && !one(aws_eks_cluster.this.access_config).bootstrap_cluster_creator_admin_permissions
    error_message = "Access should be through access entries only, and the cluster's creator shouldn't become its admin."
  }
  assert {
    condition     = keys(aws_eks_access_policy_association.admin) == ["arn:aws:iam::123456789012:role/platform"]
    error_message = "Each named admin should get cluster-admin, and nobody else."
  }
  assert {
    condition     = endswith(aws_eks_access_policy_association.admin["arn:aws:iam::123456789012:role/platform"].policy_arn, "/AmazonEKSClusterAdminPolicy")
    error_message = "Admins should get EKS's cluster-admin access policy."
  }
}

run "pods_cant_take_the_nodes_role" {
  assert {
    condition = alltrue([
      for t in aws_launch_template.node :
      one(t.metadata_options).http_tokens == "required" && one(t.metadata_options).http_put_response_hop_limit == 1
    ])
    error_message = "Nodes should require IMDSv2 with a hop limit of 1, so pods can't reach the node's credentials."
  }
}

run "node_disks_are_encrypted_with_their_own_key" {
  assert {
    condition = alltrue(flatten([
      for t in aws_launch_template.node : [
        for d in t.block_device_mappings : one(d.ebs).encrypted == "true" && one(d.ebs).kms_key_id == aws_kms_key.nodes[0].arn
      ]
    ]))
    error_message = "Every node disk should be encrypted with the node-disks key."
  }
}

run "plugins_code_gets_nodes_of_its_own" {
  assert {
    condition     = length(aws_eks_node_group.this["system"].taint) == 0
    error_message = "The system pool runs Iki itself: no taint."
  }
  assert {
    condition = alltrue([
      for name in ["runs", "gpu"] :
      one(aws_eks_node_group.this[name].taint).key == "iki.ikisci.org/pool" && one(aws_eks_node_group.this[name].taint).value == name && one(aws_eks_node_group.this[name].taint).effect == "NO_SCHEDULE"
    ])
    error_message = "Dedicated pools should be tainted, so only runs that tolerate them land there."
  }
  assert {
    condition     = output.node_pools["runs"].tolerations[0].value == "runs" && length(output.node_pools["system"].tolerations) == 0
    error_message = "The node_pools output should give the toleration each dedicated pool needs."
  }
  assert {
    condition     = aws_eks_node_group.this["gpu"].ami_type == "BOTTLEROCKET_x86_64_NVIDIA" && aws_eks_node_group.this["runs"].ami_type == "BOTTLEROCKET_x86_64"
    error_message = "GPU nodes should run Bottlerocket's NVIDIA variant, the others plain Bottlerocket."
  }
}

run "mixed_node_pools_size_their_two_bottlerocket_volumes" {
  command = plan

  variables {
    node_pools = {
      system    = { instance_types = ["m7i.xlarge"], min_size = 2, max_size = 4, disk_size_gib = 50 }
      gpu       = { instance_types = ["g6.xlarge"], min_size = 0, max_size = 2, disk_size_gib = 1, gpu = true }
      gpu_large = { instance_types = ["g6.xlarge"], min_size = 0, max_size = 2, disk_size_gib = 120, gpu = true }
    }
    kms_key_arns = {
      nodes = "arn:aws:kms:eu-west-1:222222222222:key/22222222-2222-4222-8222-222222222222"
    }
  }

  override_data {
    target = module.external_keys.data.aws_kms_key.external["nodes"]
    values = {
      arn         = "arn:aws:kms:eu-west-1:222222222222:key/22222222-2222-4222-8222-222222222222"
      enabled     = true
      key_state   = "Enabled"
      key_manager = "CUSTOMER"
      key_spec    = "SYMMETRIC_DEFAULT"
      key_usage   = "ENCRYPT_DECRYPT"
    }
  }

  assert {
    condition = {
      for name, group in aws_eks_node_group.this : name => group.ami_type
      } == {
      system    = "BOTTLEROCKET_x86_64"
      gpu       = "BOTTLEROCKET_x86_64_NVIDIA"
      gpu_large = "BOTTLEROCKET_x86_64_NVIDIA"
    }
    error_message = "EKS should select the proper Bottlerocket variant for each pool."
  }

  assert {
    condition = {
      for name, template in aws_launch_template.node : name => {
        for mapping in template.block_device_mappings : mapping.device_name => one(mapping.ebs).volume_size
      }
      } == {
      system    = { "/dev/xvda" = 4, "/dev/xvdb" = 50 }
      gpu       = { "/dev/xvda" = 6, "/dev/xvdb" = 16 }
      gpu_large = { "/dev/xvda" = 6, "/dev/xvdb" = 120 }
    }
    error_message = "CPU disk sizes should stay the same. NVIDIA boot and data volumes must meet their image minima and retain a larger requested data size."
  }

  assert {
    condition = alltrue(flatten([
      for template in aws_launch_template.node : [
        for mapping in template.block_device_mappings :
        one(mapping.ebs).encrypted == "true" &&
        one(mapping.ebs).kms_key_id == var.kms_key_arns.nodes &&
        one(mapping.ebs).delete_on_termination == "true"
      ]
    ]))
    error_message = "Both devices should be encrypted with the supplied key and deleted on termination."
  }
}

run "the_selected_bottlerocket_release_can_require_larger_volumes" {
  command = plan

  variables {
    node_pools = {
      system = { instance_types = ["m7i.xlarge"], min_size = 2, max_size = 4, disk_size_gib = 50 }
      gpu    = { instance_types = ["g6.xlarge"], min_size = 0, max_size = 2, disk_size_gib = 20, gpu = true }
    }
  }

  override_data {
    target = data.aws_ssm_parameter.bottlerocket_release["nvidia"]
    values = { insecure_value = "1.71.0-89abcdef" }
  }

  override_data {
    target = data.aws_ssm_parameter.bottlerocket_image["nvidia"]
    values = { insecure_value = "ami-0123456789abcdef0" }
  }

  override_data {
    target = data.aws_ami.bottlerocket["nvidia"]
    values = {
      block_device_mappings = [
        { device_name = "/dev/xvdb", ebs = { volume_size = "32" }, no_device = "", virtual_name = "" },
        { device_name = "/dev/xvda", ebs = { volume_size = "8" }, no_device = "", virtual_name = "" },
      ]
    }
  }

  assert {
    condition     = data.aws_ssm_parameter.bottlerocket_image["nvidia"].name == "/aws/service/bottlerocket/aws-k8s-1.37-nvidia/x86_64/1.71.0/image_id"
    error_message = "Look up the image ID for the selected NVIDIA release."
  }
  assert {
    condition     = one(data.aws_ami.bottlerocket["nvidia"].filter).values == toset(["ami-0123456789abcdef0"])
    error_message = "Read the mapping sizes from the AMI identified by the versioned parameter."
  }
  assert {
    condition     = aws_eks_node_group.this["gpu"].version == "1.37" && aws_eks_node_group.this["gpu"].release_version == "1.71.0-89abcdef"
    error_message = "EKS should launch the same release whose block devices were used to size the template."
  }
  assert {
    condition = {
      for mapping in aws_launch_template.node["gpu"].block_device_mappings : mapping.device_name => one(mapping.ebs).volume_size
    } == { "/dev/xvda" = 8, "/dev/xvdb" = 32 }
    error_message = "Use larger published minima for both volumes when the selected AMI requires them."
  }
}

run "nodes_hold_only_what_a_node_needs" {
  assert {
    condition     = toset(keys(aws_iam_role_policy_attachment.node)) == toset(["AmazonEKSWorkerNodePolicy", "AmazonEC2ContainerRegistryPullOnly"])
    error_message = "The node role should only join the cluster and pull images; the CNI's permissions belong to its pods."
  }
  assert {
    condition     = one(aws_eks_addon.vpc_cni.pod_identity_association).service_account == "aws-node"
    error_message = "The VPC CNI should get its permissions through Pod Identity."
  }
}

run "network_policies_are_enforced" {
  assert {
    condition     = jsondecode(aws_eks_addon.vpc_cni.configuration_values).enableNetworkPolicy == "true"
    error_message = "The VPC CNI should enforce the chart's NetworkPolicies."
  }
}

run "refuses_a_cluster_without_a_system_pool" {
  command = plan
  variables {
    node_pools = {
      runs = { instance_types = ["m7i.large"], min_size = 1, max_size = 2 }
    }
  }
  expect_failures = [var.node_pools]
}

run "refuses_a_system_pool_of_one" {
  command = plan
  variables {
    node_pools = {
      system = { instance_types = ["m7i.large"], min_size = 1, max_size = 2 }
    }
  }
  expect_failures = [var.node_pools]
}


run "externally_administered_keys_are_read_only" {
  command = plan
  variables {
    kms_key_arns = {
      secrets = "arn:aws:kms:eu-west-1:222222222222:key/11111111-1111-4111-8111-111111111111"
      nodes   = "arn:aws:kms:eu-west-1:222222222222:key/22222222-2222-4222-8222-222222222222"
      logs    = "arn:aws:kms:eu-west-1:222222222222:key/33333333-3333-4333-8333-333333333333"
    }
  }
  override_data {
    target = module.external_keys.data.aws_kms_key.external["secrets"]
    values = {
      arn         = "arn:aws:kms:eu-west-1:222222222222:key/11111111-1111-4111-8111-111111111111"
      enabled     = true
      key_state   = "Enabled"
      key_manager = "CUSTOMER"
      key_spec    = "SYMMETRIC_DEFAULT"
      key_usage   = "ENCRYPT_DECRYPT"
    }
  }
  override_data {
    target = module.external_keys.data.aws_kms_key.external["nodes"]
    values = {
      arn         = "arn:aws:kms:eu-west-1:222222222222:key/22222222-2222-4222-8222-222222222222"
      enabled     = true
      key_state   = "Enabled"
      key_manager = "CUSTOMER"
      key_spec    = "SYMMETRIC_DEFAULT"
      key_usage   = "ENCRYPT_DECRYPT"
    }
  }
  override_data {
    target = module.external_keys.data.aws_kms_key.external["logs"]
    values = {
      arn         = "arn:aws:kms:eu-west-1:222222222222:key/33333333-3333-4333-8333-333333333333"
      enabled     = true
      key_state   = "Enabled"
      key_manager = "CUSTOMER"
      key_spec    = "SYMMETRIC_DEFAULT"
      key_usage   = "ENCRYPT_DECRYPT"
    }
  }
  assert {
    condition     = one(one(aws_eks_cluster.this.encryption_config).provider).key_arn == var.kms_key_arns.secrets
    error_message = "The control plane uses the supplied secrets key."
  }
  assert {
    condition     = alltrue([for node in aws_launch_template.node : alltrue([for mapping in node.block_device_mappings : one(mapping.ebs).kms_key_id == var.kms_key_arns.nodes])])
    error_message = "All EKS node disks use the supplied disk key."
  }
  assert {
    condition     = aws_cloudwatch_log_group.cluster.kms_key_id == var.kms_key_arns.logs
    error_message = "The EKS log group uses its own supplied key."
  }
  assert {
    condition     = length(aws_kms_key.secrets) == 0 && length(aws_kms_alias.secrets) == 0 && length(aws_kms_key.nodes) == 0 && length(aws_kms_alias.nodes) == 0 && length(aws_kms_key.logs) == 0 && length(aws_kms_alias.logs) == 0
    error_message = "No cluster keys or aliases will enter state or be destroyed."
  }
}
