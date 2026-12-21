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

output "security_group_id" {
  description = "The database's security group."
  value       = aws_security_group.database.id
}

output "parameter_group_arn" {
  description = "The parameter group for the active database."
  value       = aws_db_parameter_group.this.arn
}
