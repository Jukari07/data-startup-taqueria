"""
Worker de procesamiento de pedidos para Las Cazuelitas.
Procesa cargas masivas y pedidos individuales desde RabbitMQ o SQS.
"""

import sys
import time
import tempfile
from pathlib import Path

# Permitir importar módulos desde la raíz del proyecto
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from services.pedidos.cola import get_cola
from services.pedidos.storage import (
    descargar_raw,
    subir_clean,
    asegurar_buckets,
)
from services.pedidos.db import get_connection
from services.worker import limpieza


MAX_RECONEXIONES = 10


def procesar_mensaje(mensaje: dict) -> None:
    """Procesa una carga masiva o un pedido individual."""

    path_raw = mensaje.get("path_raw")
    pedido_id = mensaje.get("pedido_id")
    tipo = mensaje.get("tipo")

    if not path_raw:
        raise ValueError("El mensaje no contiene path_raw.")

    print(f"[worker] Descargando: {path_raw}")

    contenido_raw = descargar_raw(path_raw)
    nombre_archivo = Path(path_raw).name

    # Procesamiento de CSV masivo
    if tipo == "ingesta_masiva":
        print("[worker] Procesando ingesta masiva...")

        with tempfile.TemporaryDirectory() as carpeta:
            raw_path = Path(carpeta) / "pedidos_raw.csv"
            clean_path = Path(carpeta) / "pedidos_clean.csv"
            reporte_path = Path(carpeta) / "reporte_limpieza.json"

            raw_path.write_bytes(contenido_raw)

            df_limpio, reporte = limpieza.limpiar_pedidos(
                str(raw_path),
                str(clean_path),
                str(reporte_path),
            )

            contenido_limpio = clean_path.read_bytes()

            print(
                f"[worker] Registros limpios: "
                f"{reporte['n_registros_clean']}"
            )

        path_clean = subir_clean(contenido_limpio, nombre_archivo)
        print(f"[worker] CSV masivo guardado: {path_clean}")

    # Procesamiento de pedido individual
    elif pedido_id:
        print(f"[worker] Procesando pedido: {pedido_id}")

        path_clean = subir_clean(contenido_raw, nombre_archivo)
        print(f"[worker] CSV individual guardado: {path_clean}")

        _actualizar_estado_pedido(pedido_id)

    else:
        raise ValueError(f"Tipo de mensaje no reconocido: {mensaje}")

    print("[worker] Mensaje procesado correctamente.")


def _actualizar_estado_pedido(pedido_id: str) -> None:
    """Actualiza el estado del pedido en PostgreSQL."""

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE pedidos
                SET estado = 'en_preparacion'
                WHERE pedido_id = %s
                  AND estado = 'pendiente'
                """,
                (pedido_id,),
            )
            filas_actualizadas = cur.rowcount

        conn.commit()

    if filas_actualizadas == 0:
        print(f"[worker] Pedido {pedido_id} no encontrado o ya procesado.")
    else:
        print(f"[worker] Pedido {pedido_id} actualizado a en_preparacion.")


def iniciar_worker() -> None:
    """Conecta con el broker y consume mensajes."""

    intentos = 0
    espera = 5

    print("[worker] Iniciando worker de Las Cazuelitas...")

    try:
        asegurar_buckets()
    except Exception as exc:
        print(f"[worker] Aviso al verificar buckets: {exc}")

    while True:
        cola = None

        try:
            cola = get_cola()
            print("[worker] Conectado. Esperando mensajes...")

            # RabbitMQ o SQS administran sus propios reintentos.
            cola.consumir(procesar_mensaje)

            # El consumo normalmente permanece activo.
            raise RuntimeError("El consumo de mensajes terminó inesperadamente.")

        except KeyboardInterrupt:
            print("[worker] Worker detenido por el usuario.")
            break

        except Exception as exc:
            intentos += 1
            print(f"[worker] Error de conexión: {exc}")

            if intentos >= MAX_RECONEXIONES:
                print("[worker] Se alcanzó el máximo de reconexiones.")
                raise SystemExit(1)

            print(f"[worker] Nuevo intento en {espera} segundos...")
            time.sleep(espera)
            espera = min(espera * 2, 60)

        finally:
            if cola is not None:
                try:
                    cola.cerrar()
                except Exception as exc:
                    print(f"[worker] Aviso al cerrar la cola: {exc}")


if __name__ == "__main__":
    iniciar_worker()
