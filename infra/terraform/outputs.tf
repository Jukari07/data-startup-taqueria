# ==============================================================================
# outputs.tf — Salidas exportadas por Terraform para configuración de la app
# ==============================================================================

output "raw_bucket_name" {
  description = "Nombre del bucket S3 para datos crudos (raw)"
  value       = aws_s3_bucket.raw_bucket.id
}

output "clean_bucket_name" {
  description = "Nombre del bucket S3 para datos limpios (clean)"
  value       = aws_s3_bucket.clean_bucket.id
}

output "queue_url" {
  description = "URL de la cola SQS principal de pedidos"
  value       = aws_sqs_queue.pedidos_queue.id
}

output "queue_arn" {
  description = "ARN de la cola SQS principal de pedidos"
  value       = aws_sqs_queue.pedidos_queue.arn
}

output "dlq_url" {
  description = "URL de la Dead Letter Queue (DLQ)"
  value       = aws_sqs_queue.pedidos_dlq.id
}

output "worker_role_arn" {
  description = "ARN del rol IAM asignado al worker"
  value       = aws_iam_role.worker_role.arn
}

output "kms_key_arn" {
  description = "ARN de la llave KMS para cifrado de datos y secretos"
  value       = aws_kms_key.taqueria_kms.arn
}

output "secrets_manager_arn" {
  description = "ARN del secreto en AWS Secrets Manager"
  value       = aws_secretsmanager_secret.taqueria_secrets.arn
}

output "https_security_group_id" {
  description = "ID del Security Group restringido exclusivamente al puerto 443"
  value       = aws_security_group.api_https_sg.id
}
