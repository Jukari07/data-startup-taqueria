
"""
Módulo de almacenamiento S3/MinIO para Las Cazuelitas.
Usa boto3 con la misma API S3 tanto para MinIO (local) como para AWS S3 (producción).
La variable de entorno MINIO_ENDPOINT determina si se usa MinIO o S3 real.
"""

import os
import uuid
from datetime import datetime

import boto3
from botocore.client import Config


# ---------------------------------------------------------------------------
# Configuración de buckets
# ---------------------------------------------------------------------------

BUCKET_RAW = os.getenv("MINIO_BUCKET_RAW", "taqueria-raw")
BUCKET_CLEAN = os.getenv("MINIO_BUCKET_CLEAN", "taqueria-clean")

# Endpoint de MinIO (solo se define en entorno local/dev)
MINIO_ENDPOINT = os.getenv("MINIO_ENDPOINT", "")
MINIO_ACCESS_KEY = os.getenv("MINIO_ACCESS_KEY", "minioadmin")
MINIO_SECRET_KEY = os.getenv("MINIO_SECRET_KEY", "minioadmin")
AWS_REGION = os.getenv("AWS_REGION", "us-east-1")


# ---------------------------------------------------------------------------
# Conexión con S3 o MinIO
# ---------------------------------------------------------------------------

def get_s3_client(asegurar: bool = True):
    """
    Retorna un cliente boto3 configurado para S3 o MinIO según el entorno.
    """
    if MINIO_ENDPOINT:
        cliente = boto3.client(
            "s3",
            endpoint_url=MINIO_ENDPOINT,
            aws_access_key_id=MINIO_ACCESS_KEY,
            aws_secret_access_key=MINIO_SECRET_KEY,
            config=Config(signature_version="s3v4"),
            region_name="us-east-1",
        )

        if asegurar:
            asegurar_buckets(cliente)

    else:
        cliente = boto3.client(
            "s3",
            region_name=AWS_REGION
        )

    return cliente


# ---------------------------------------------------------------------------
# Crear buckets
# ---------------------------------------------------------------------------

def asegurar_buckets(cliente=None) -> None:
    """
    Crea los buckets raw y clean de forma idempotente.
    """
    try:
        if cliente is None:
            cliente = get_s3_client(asegurar=False)

        buckets_existentes = {
            b["Name"]
            for b in cliente.list_buckets().get("Buckets", [])
        }

        for bucket in [BUCKET_RAW, BUCKET_CLEAN]:
            if bucket not in buckets_existentes:
                try:
                    if AWS_REGION != "us-east-1" and not MINIO_ENDPOINT:
                        cliente.create_bucket(
                            Bucket=bucket,
                            CreateBucketConfiguration={
                                "LocationConstraint": AWS_REGION
                            },
                        )
                    else:
                        cliente.create_bucket(Bucket=bucket)

                    print(f"[storage] Bucket asegurado/creado: {bucket}")

                except Exception as b_err:
                    if "BucketAlready" in str(b_err):
                        pass
                    else:
                        print(
                            f"[storage] Aviso al crear bucket {bucket}: {b_err}"
                        )

    except Exception as exc:
        print(f"[storage] Aviso al asegurar buckets: {exc}")


# Alias para compatibilidad interna
_asegurar_buckets = asegurar_buckets


# ---------------------------------------------------------------------------
# Generar rutas de almacenamiento
# ---------------------------------------------------------------------------

def _generar_path_raw(nombre_archivo: str) -> str:
    """
    Genera una ruta para archivos originales.
    Formato: raw/YYYY/MM/DD/archivo_uuid.csv
    """
    hoy = datetime.utcnow()

    nombre_base = nombre_archivo.rsplit(".", 1)[0]
    extension = (
        nombre_archivo.rsplit(".", 1)[-1]
        if "." in nombre_archivo
        else "csv"
    )

    return (
        f"raw/{hoy.year}/{hoy.month:02d}/{hoy.day:02d}/"
        f"{nombre_base}_{uuid.uuid4()}.{extension}"
    )


def _generar_path_clean(nombre_archivo: str) -> str:
    """
    Genera una ruta para archivos limpios.
    Formato: clean/YYYY/MM/DD/archivo_clean_uuid.csv
    """
    hoy = datetime.utcnow()

    nombre_base = nombre_archivo.rsplit(".", 1)[0]
    extension = (
        nombre_archivo.rsplit(".", 1)[-1]
        if "." in nombre_archivo
        else "csv"
    )

    return (
        f"clean/{hoy.year}/{hoy.month:02d}/{hoy.day:02d}/"
        f"{nombre_base}_clean_{uuid.uuid4()}.{extension}"
    )


# ---------------------------------------------------------------------------
# Subir archivos originales a RAW
# ---------------------------------------------------------------------------

def subir_raw(contenido_csv: bytes, nombre_archivo: str) -> str:
    """
    Sube un CSV al bucket raw.
    Retorna la ruta del archivo dentro del bucket.
    """
    cliente = get_s3_client()

    path = _generar_path_raw(nombre_archivo)

    cliente.put_object(
        Bucket=BUCKET_RAW,
        Key=path,
        Body=contenido_csv,
        ContentType="text/csv",
    )

    print(
        f"[storage] CSV subido a raw: s3://{BUCKET_RAW}/{path}"
    )

    return path


# ---------------------------------------------------------------------------
# Descargar archivos originales de RAW
# ---------------------------------------------------------------------------

def descargar_raw(path: str) -> bytes:
    """
    Descarga un archivo del bucket raw.
    Retorna su contenido en bytes.
    """
    cliente = get_s3_client()

    respuesta = cliente.get_object(
        Bucket=BUCKET_RAW,
        Key=path
    )

    contenido = respuesta["Body"].read()

    print(
        f"[storage] CSV descargado de raw: {path} "
        f"({len(contenido)} bytes)"
    )

    return contenido


# ---------------------------------------------------------------------------
# Subir archivos limpios a CLEAN
# ---------------------------------------------------------------------------

def subir_clean(contenido_csv: bytes, nombre_archivo: str) -> str:
    """
    Sube un CSV limpio al bucket clean.
    Retorna la ruta del archivo dentro del bucket.
    """
    cliente = get_s3_client()

    path = _generar_path_clean(nombre_archivo)

    cliente.put_object(
        Bucket=BUCKET_CLEAN,
        Key=path,
        Body=contenido_csv,
        ContentType="text/csv",
    )
    print(
        f"[storage] CSV limpio subido a clean: s3://{BUCKET_CLEAN}/{path}"
    )

    return path


# ---------------------------------------------------------------------------
# Descargar archivos limpios de CLEAN
# ---------------------------------------------------------------------------

def descargar_clean(path: str) -> bytes:
    """
    Descarga un archivo del bucket clean.
    Retorna su contenido en bytes.
    """
    cliente = get_s3_client()

    respuesta = cliente.get_object(
        Bucket=BUCKET_CLEAN,
        Key=path
    )

    contenido = respuesta["Body"].read()

    print(
        f"[storage] CSV limpio descargado de clean: {path} "
        f"({len(contenido)} bytes)"
    )

    return contenido
