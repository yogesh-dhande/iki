output "identifier" {
  description = "The replica's identifier, <name>-dr: what recovery promotes, and Backup Health reads (backupHealth.replicaInstance)."
  value       = aws_db_instance.this.identifier
}

output "arn" {
  description = "The replica's ARN, which the backup-health collector may describe."
  value       = aws_db_instance.this.arn
}

output "region" {
  description = "The Region it's in."
  value       = local.region
}

output "vpc_id" {
  description = "Its network, which nothing is routed to or from."
  value       = aws_vpc.this.id
}

output "source_arn" {
  description = "The database it replicates."
  value       = aws_db_instance.this.replicate_source_db
}

output "kms_key_arn" {
  description = "The key its storage is encrypted with, in its Region: a database restored from it after promotion is given this key (docs/disaster-recovery.md)."
  value       = aws_db_instance.this.kms_key_id
}

output "instance_class" {
  description = "Its instance class."
  value       = aws_db_instance.this.instance_class
}

output "multi_az" {
  description = "Whether it's in two zones."
  value       = aws_db_instance.this.multi_az
}

output "parameter_family" {
  description = "Its parameter group's family: the major version it runs."
  value       = aws_db_parameter_group.this.family
}

output "deletion_protection" {
  description = "Whether it refuses deletion."
  value       = aws_db_instance.this.deletion_protection
}
