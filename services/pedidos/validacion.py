"""
validacion.py
=============
Reglas de validación y defensa contra envenenamiento de datos (data poisoning)
para la ingesta de pedidos de Tacos "Las Cazuelitas".

Rechaza registros imposibles antes de enviarlos al Data Lake (raw/) o a la cola:
  - Archivos vacíos o demasiado grandes (> 5 MB o > 50,000 filas).
  - Columnas obligatorias faltantes.
  - Fechas no parseables, anteriores a la fundación (1999) o futuras.
  - Valores fuera de dominio en tipo_entrega, categoria, salsa y estado.
  - Precios negativos, nulos o imposibles (<= 0 o > 500 MXN).
  - Cantidades negativas, cero o desproporcionadas (> 100 por línea).
  - Totales negativos o irreales (> 50,000 MXN).
  - Inyección de fórmulas CSV (=, +, -, @ al inicio del nombre del producto).
"""

import csv
import io
from datetime import datetime, timedelta
from typing import Dict, List, Set

# ---------------------------------------------------------------------------
# Constantes de dominio de Tacos "Las Cazuelitas"
# ---------------------------------------------------------------------------
MAX_TAMANO_BYTES = 5 * 1024 * 1024  # 5 MB
MAX_FILAS_CSV = 50_000
ANIO_FUNDACION = 1999
MAX_PRECIO_UNITARIO = 500.0
MAX_CANTIDAD_LINEA = 100.0
MAX_TOTAL_LINEA = 50_000.0

COLUMNAS_INGESTA_API: Set[str] = {
    "pedido_id",
    "fecha_hora",
    "cliente_id",
    "tipo_entrega",
    "producto",
    "categoria",
    "cantidad",
    "precio_unitario",
    "salsa",
    "total",
    "estado",
}

TIPOS_ENTREGA_VALIDOS: Set[str] = {"llevar", "aqui", "domicilio"}
CATEGORIAS_VALIDAS: Set[str] = {"guisado", "bebida", "extra"}
SALSAS_VALIDAS: Set[str] = {"verde", "roja", "sin_salsa"}
ESTADOS_VALIDOS: Set[str] = {
    "pendiente",
    "en_preparacion",
    "listo",
    "entregado",
    "cancelado",
}

PREFIJOS_INYECCION_CSV = ("=", "+", "@")


def _parsear_fecha(valor: str) -> datetime:
    """Parsea formatos ISO o estándar de fecha_hora."""
    texto = (valor or "").strip()
    if not texto:
        raise ValueError("fecha_hora vacía")
    # Soportar 'YYYY-MM-DD HH:MM:SS' y formato ISO con 'T' o 'Z'
    texto_norm = texto.replace("Z", "+00:00")
    dt = datetime.fromisoformat(texto_norm)
    if dt.tzinfo is not None:
        dt = dt.replace(tzinfo=None)
    return dt


def validar_contenido_csv(
    contenido: bytes,
    columnas_requeridas: Set[str] = COLUMNAS_INGESTA_API,
) -> Dict[str, int]:
    """
    Valida sintaxis UTF-8, columnas y reglas de negocio anti-envenenamiento
    sobre el contenido crudo de un archivo CSV.

    Lanza ValueError con el detalle de los registros imposibles si falla.
    Retorna un resumen con el número de filas validadas.
    """
    if not contenido:
        raise ValueError("El archivo CSV está vacío.")

    if len(contenido) > MAX_TAMANO_BYTES:
        raise ValueError(
            f"El archivo excede el límite permitido de {MAX_TAMANO_BYTES // (1024 * 1024)} MB."
        )

    try:
        texto = contenido.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("El archivo debe estar codificado en UTF-8.") from exc

    reader = csv.DictReader(io.StringIO(texto))
    columnas_archivo = set(reader.fieldnames or [])
    faltantes = columnas_requeridas - columnas_archivo
    if faltantes:
        raise ValueError(f"Faltan columnas requeridas: {sorted(faltantes)}")

    fecha_minima = datetime(ANIO_FUNDACION, 1, 1)
    fecha_maxima = datetime.now() + timedelta(days=1)

    errores: List[str] = []
    n_filas = 0

    for num_linea, fila in enumerate(reader, start=2):
        n_filas += 1
        if n_filas > MAX_FILAS_CSV:
            raise ValueError(
                f"El archivo excede el máximo de {MAX_FILAS_CSV:,} filas por lote."
            )

        # 1. Identificadores obligatorios
        if not (fila.get("pedido_id") or "").strip():
            errores.append(f"Línea {num_linea}: pedido_id vacío")
        if not (fila.get("cliente_id") or "").strip():
            errores.append(f"Línea {num_linea}: cliente_id vacío")

        # 2. Producto: longitud y protección contra inyección de fórmulas CSV
        producto = (fila.get("producto") or "").strip()
        if not producto or len(producto) > 120:
            errores.append(f"Línea {num_linea}: nombre de producto inválido o demasiado largo")
        elif producto.startswith(PREFIJOS_INYECCION_CSV) or (
            producto.startswith("-") and not producto[1:].replace(".", "", 1).isdigit()
        ):
            errores.append(
                f"Línea {num_linea}: posible inyección de fórmula en producto ('{producto[:20]}')"
            )

        # 3. Fecha imposible (anterior a 1999 o futura)
        try:
            dt = _parsear_fecha(fila.get("fecha_hora", ""))
            if dt < fecha_minima or dt > fecha_maxima:
                errores.append(
                    f"Línea {num_linea}: fecha_hora fuera de rango operativo ({dt.date()})"
                )
        except ValueError:
            errores.append(
                f"Línea {num_linea}: fecha_hora inválida ('{fila.get('fecha_hora', '')}')"
            )

        # 4. Dominios categóricos permitidos
        tipo_entrega = (fila.get("tipo_entrega") or "").strip()
        if tipo_entrega not in TIPOS_ENTREGA_VALIDOS:
            errores.append(
                f"Línea {num_linea}: tipo_entrega imposible ('{tipo_entrega}')"
            )

        categoria = (fila.get("categoria") or "").strip()
        if categoria not in CATEGORIAS_VALIDAS:
            errores.append(f"Línea {num_linea}: categoria imposible ('{categoria}')")

        if "salsa" in columnas_requeridas:
            salsa = (fila.get("salsa") or "").strip()
            if salsa not in SALSAS_VALIDAS:
                errores.append(f"Línea {num_linea}: salsa imposible ('{salsa}')")

        if "estado" in columnas_requeridas:
            estado = (fila.get("estado") or "").strip()
            if estado not in ESTADOS_VALIDOS:
                errores.append(f"Línea {num_linea}: estado imposible ('{estado}')")

        # 5. Precio unitario imposible
        try:
            precio = float(fila.get("precio_unitario", ""))
            if not (0.0 < precio <= MAX_PRECIO_UNITARIO):
                errores.append(
                    f"Línea {num_linea}: precio_unitario imposible ({precio})"
                )
        except (TypeError, ValueError):
            errores.append(
                f"Línea {num_linea}: precio_unitario no numérico ('{fila.get('precio_unitario', '')}')"
            )

        # 6. Cantidad imposible (permite celda vacía para imputación en worker, pero rechaza <= 0 o > 100)
        cant_raw = (fila.get("cantidad") or "").strip()
        if cant_raw != "":
            try:
                cantidad = float(cant_raw)
                if not (0.0 < cantidad <= MAX_CANTIDAD_LINEA):
                    errores.append(
                        f"Línea {num_linea}: cantidad imposible ({cantidad})"
                    )
            except ValueError:
                errores.append(
                    f"Línea {num_linea}: cantidad no numérica ('{cant_raw}')"
                )

        # 7. Total imposible
        try:
            total = float(fila.get("total", ""))
            if not (0.0 <= total <= MAX_TOTAL_LINEA):
                errores.append(f"Línea {num_linea}: total imposible ({total})")
        except (TypeError, ValueError):
            errores.append(
                f"Línea {num_linea}: total no numérico ('{fila.get('total', '')}')"
            )

        # Cortar temprano si hay demasiados errores para evitar mensajes gigantes
        if len(errores) >= 10:
            break

    if n_filas == 0:
        raise ValueError("El archivo CSV no contiene registros de pedidos.")

    if errores:
        resumen_err = "; ".join(errores[:5])
        raise ValueError(
            f"Se detectaron registros imposibles en el lote: {resumen_err}"
        )

    return {"filas_detectadas": n_filas}
