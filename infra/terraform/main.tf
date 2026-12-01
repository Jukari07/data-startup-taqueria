# ==============================================================================
# main.tf — Infraestructura en AWS para Tacos Las Cazuelitas
# Aprovisiona KMS, Secrets Manager, Security Group HTTPS (solo 443), S3 (raw/clean),
# colas SQS (principal + DLQ) y roles IAM con principio de mínimo privilegio.
# ==============================================================================

terraform {
  required_version = ">= 1.5.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
  }
}

provider "aws" {
  region = var.aws_region
  default_tags {
    tags = var.common_tags
  }
}

# ------------------------------------------------------------------------------
# 1. GESTIÓN DE LLAVES Y SECRETOS (KMS + Secrets Manager)
# ------------------------------------------------------------------------------

# Llave KMS administrada por el cliente con rotación anual automática
resource "aws_kms_key" "taqueria_kms" {
  description             = "Llave KMS para cifrado de S3, SQS y Secrets Manager de Las Cazuelitas"
  deletion_window_in_days = 7
  enable_key_rotation     = true
}

resource "aws_kms_alias" "taqueria_kms_alias" {
  name          = "alias/${var.project_name}-${var.environment}-kms"
  target_key_id = aws_kms_key.taqueria_kms.key_id
}

# Secreto centralizado en AWS Secrets Manager (los valores se cargan fuera de Terraform)
resource "aws_secretsmanager_secret" "taqueria_secrets" {
  name                    = "${var.project_name}/${var.environment}/app-secrets"
  description             = "Secretos operativos: API_TOKEN, API_SECRET_KEY y credenciales RDS"
  kms_key_id              = aws_kms_key.taqueria_kms.arn
  recovery_window_in_days = 0
}

# ------------------------------------------------------------------------------
# 2. SEGURIDAD DE RED (Security Group restringido exclusivamente al puerto 443)
# ------------------------------------------------------------------------------

resource "aws_security_group" "api_https_sg" {
  name        = "${var.project_name}-api-https-sg-${var.environment}"
  description = "Permite unicamente trafico HTTPS entrante en el puerto 443"
  vpc_id      = var.vpc_id

  ingress {
    description = "Trafico HTTPS cifrado TLS (puerto 443 unicamente)"
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }

  egress {
    description = "Salida HTTPS hacia servicios AWS (S3, SQS, Secrets Manager)"
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

# ------------------------------------------------------------------------------
# 3. ALMACENAMIENTO S3 (Data Lake: Zonas Raw y Clean cifradas con KMS)
# ------------------------------------------------------------------------------

resource "aws_s3_bucket" "raw_bucket" {
  bucket        = "${var.project_name}-raw-${var.environment}"
  force_destroy = true
}

resource "aws_s3_bucket_versioning" "raw_versioning" {
  bucket = aws_s3_bucket.raw_bucket.id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "raw_encryption" {
  bucket = aws_s3_bucket.raw_bucket.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm     = "aws:kms"
      kms_master_key_id = aws_kms_key.taqueria_kms.arn
    }
    bucket_key_enabled = true
  }
}

resource "aws_s3_bucket" "clean_bucket" {
  bucket        = "${var.project_name}-clean-${var.environment}"
  force_destroy = true
}

resource "aws_s3_bucket_versioning" "clean_versioning" {
  bucket = aws_s3_bucket.clean_bucket.id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "clean_encryption" {
  bucket = aws_s3_bucket.clean_bucket.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm     = "aws:kms"
      kms_master_key_id = aws_kms_key.taqueria_kms.arn
    }
    bucket_key_enabled = true
  }
}

# ------------------------------------------------------------------------------
# 4. COLAS SQS (Mensajería cifrada con KMS + Dead-Letter Queue)
# ------------------------------------------------------------------------------

resource "aws_sqs_queue" "pedidos_dlq" {
  name                      = "${var.project_name}-pedidos-dlq"
  message_retention_seconds = 1209600 # 14 días
  kms_master_key_id         = aws_kms_key.taqueria_kms.arn
}

resource "aws_sqs_queue" "pedidos_queue" {
  name                       = "${var.project_name}-pedidos"
  visibility_timeout_seconds = 60
  receive_wait_time_seconds  = 20
  kms_master_key_id          = aws_kms_key.taqueria_kms.arn

  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.pedidos_dlq.arn
    maxReceiveCount     = 3
  })
}

# ------------------------------------------------------------------------------
# 5. SEGURIDAD IAM (Rol y Políticas de Mínimo Privilegio para el Worker)
# ------------------------------------------------------------------------------

resource "aws_iam_role" "worker_role" {
  name = "${var.project_name}-worker-role"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Action = "sts:AssumeRole"
        Effect = "Allow"
        Principal = {
          Service = [
            "lambda.amazonaws.com",
            "ecs-tasks.amazonaws.com"
          ]
        }
      }
    ]
  })
}

resource "aws_iam_policy" "worker_policy" {
  name        = "${var.project_name}-worker-policy"
  description = "Politica de minimo privilegio para procesar pedidos de raw a clean con KMS"

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "LeerRawS3"
        Effect = "Allow"
        Action = [
          "s3:GetObject",
          "s3:ListBucket"
        ]
        Resource = [
          aws_s3_bucket.raw_bucket.arn,
          "${aws_s3_bucket.raw_bucket.arn}/*"
        ]
      },
      {
        Sid    = "EscribirCleanS3"
        Effect = "Allow"
        Action = [
          "s3:PutObject",
          "s3:AbortMultipartUpload"
        ]
        Resource = [
          "${aws_s3_bucket.clean_bucket.arn}/*"
        ]
      },
      {
        Sid    = "ConsumirSQS"
        Effect = "Allow"
        Action = [
          "sqs:ReceiveMessage",
          "sqs:DeleteMessage",
          "sqs:GetQueueAttributes",
          "sqs:ChangeMessageVisibility"
        ]
        Resource = aws_sqs_queue.pedidos_queue.arn
      },
      {
        Sid    = "CifradoKMS"
        Effect = "Allow"
        Action = [
          "kms:Decrypt",
          "kms:GenerateDataKey"
        ]
        Resource = aws_kms_key.taqueria_kms.arn
      },
      {
        Sid    = "LecturaSecretos"
        Effect = "Allow"
        Action = [
          "secretsmanager:GetSecretValue"
        ]
        Resource = aws_secretsmanager_secret.taqueria_secrets.arn
      },
      {
        Sid    = "LogsCloudWatch"
        Effect = "Allow"
        Action = [
          "logs:CreateLogGroup",
          "logs:CreateLogStream",
          "logs:PutLogEvents"
        ]
        Resource = "arn:aws:logs:*:*:*"
      }
    ]
  })
}

resource "aws_iam_role_policy_attachment" "attach_worker_policy" {
  role       = aws_iam_role.worker_role.name
  policy_arn = aws_iam_policy.worker_policy.arn
}
