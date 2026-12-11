output "address" {
  description = "The database's host name. Its certificate names it, for sslmode=verify-full."
  value       = aws_db_instance.this.address
}

output "port" {
  description = "Postgres's port."
  value       = aws_db_instance.this.port
}

output "name" {
  description = "The database Iki uses."
  value       = aws_db_instance.this.db_name
}

output "arn" {
  description = "The instance's ARN."
  value       = aws_db_instance.this.arn
}

output "master_user_arn" {
  description = "The master user as IAM names it, for rds-db:connect: it signs in only with IAM tokens (ADR 0371)."
  value       = "arn:${local.partition}:rds-db:${local.region}:${local.account}:dbuser:${aws_db_instance.this.resource_id}/${aws_db_instance.this.username}"
}

output "kms_key_arn" {
  description = "The database key, used to encrypt the AWS Backup source vault."
  value       = local.database_key_arn
}

output "security_group_id" {
  description = "The database's security group."
  value       = aws_security_group.database.id
}

output "dr_backups_arn" {
  description = "The automated backups in the DR region, to restore from there."
  value       = aws_db_instance_automated_backups_replication.dr.id
}

output "restored_from" {
  description = "What this database was restored from, recovering from a lost region: the automated backups' ARN or the promoted replica's identifier; null for a database made new."
  value       = one([for r in aws_db_instance.this.restore_to_point_in_time : coalesce(r.source_db_instance_automated_backups_arn, r.source_db_instance_identifier)])
}

output "backup_key_arn" {
  description = "The key in the DR Region for the database's copies there: its replicated automated backups, and its read replica if it has one."
  value       = local.backup_key_arn
}

output "parameters" {
  description = "The database's parameters, for its read replica's group (the database-replica module)."
  value       = local.parameters
}

output "parameter_family" {
  description = "Its parameter group's family, such as postgres18: the major version a replica runs."
  value       = aws_db_parameter_group.this.family
}

output "parameter_group_arn" {
  description = "The parameter group for the active database."
  value       = aws_db_parameter_group.this.arn
}

output "instance_class" {
  description = "Its instance class."
  value       = aws_db_instance.this.instance_class
}

output "max_allocated_storage_gib" {
  description = "How far RDS may grow its storage."
  value       = var.max_allocated_storage_gib
}

output "backup_window" {
  description = "When its daily snapshot is taken, in UTC."
  value       = var.backup_window
}

output "maintenance_window" {
  description = "When RDS may patch it, in UTC."
  value       = var.maintenance_window
}

output "monitoring_role_arn" {
  description = "Enhanced Monitoring's role, which a read replica in another Region can use too: IAM is global."
  value       = aws_iam_role.monitoring.arn
}
