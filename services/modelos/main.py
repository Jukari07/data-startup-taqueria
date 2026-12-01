"""
API FastAPI para los modelos de Machine Learning de Tacos Las Cazuelitas.

Endpoints disponibles:
- GET  /pronostico  → serie de pedidos pronosticados por franja horaria (solo Mar–Sáb)
- POST /clasificar  → clasifica si un cliente está en riesgo de no volver
- GET  /health      → verificación de salud del servicio
"""

import logging
import os
import threading
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Deque, Dict, Literal

import joblib
import numpy as np
import pandas as pd
from fastapi import FastAPI, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

# ─── Configuración de logging ────────────────────────────────────────────────
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

# ─── Rutas de modelos ────────────────────────────────────────────────────────
DIR_MODELOS = Path(__file__).parent / "models"

FRANJAS = {
    "manana": (7, 9),    # 07:00 – 09:00
    "media":  (9, 11),   # 09:00 – 11:00
    "cierre": (11, 12),  # 11:00 – 12:00
}

DIAS_ES = {
    0: "lunes",
    1: "martes",
    2: "miércoles",
    3: "jueves",
    4: "viernes",
    5: "sábado",
    6: "domingo",
}
# Martes (1) a Sábado (5) — cerrado domingo y lunes
DIAS_OPERATIVOS = {1, 2, 3, 4, 5}


# ─── Rate Limiter para proteger endpoints de inferencia ─────────────────────
class RateLimiter:
    """Limitador de tasa por IP con ventana deslizante."""

    def __init__(self, max_requests: int = 60, window_seconds: int = 60):
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._registros: Dict[str, Deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def permitir(self, clave: str) -> tuple[bool, int]:
        ahora = time.monotonic()
        limite_inf = ahora - self.window_seconds
        with self._lock:
            cola = self._registros[clave]
            while cola and cola[0] <= limite_inf:
                cola.popleft()
            if len(cola) >= self.max_requests:
                espera = max(1, int(cola[0] + self.window_seconds - ahora) + 1)
                return False, espera
            cola.append(ahora)
            return True, 0

    def resetear(self) -> None:
        with self._lock:
            self._registros.clear()


# ─── Carga de modelos al arrancar ────────────────────────────────────────────
modelos_cargados: dict = {}


def _cargar_modelos() -> None:
    """Carga los modelos SARIMA por franja y los clasificadores de churn."""
    modelos_cargados.clear()
    rutas_obligatorias = {
        "nb_churn": DIR_MODELOS / "nb_churn.pkl",
        "arbol":    DIR_MODELOS / "arbol_churn.pkl",
    }
    for nombre, ruta in rutas_obligatorias.items():
        if not ruta.exists():
            logger.warning("Modelo no encontrado: %s", ruta)
            modelos_cargados.clear()
            return
        modelos_cargados[nombre] = joblib.load(ruta)
        logger.info("Modelo '%s' cargado desde %s", nombre, ruta)

    # Cargar modelos SARIMA específicos por franja (con fallback a sarima_pedidos.pkl)
    sarima_fallback = DIR_MODELOS / "sarima_pedidos.pkl"
    for franja in FRANJAS:
        ruta_franja = DIR_MODELOS / f"sarima_{franja}.pkl"
        if ruta_franja.exists():
            modelos_cargados[f"sarima_{franja}"] = joblib.load(ruta_franja)
            logger.info("Modelo SARIMA '%s' cargado desde %s", franja, ruta_franja)
        elif sarima_fallback.exists():
            modelos_cargados[f"sarima_{franja}"] = joblib.load(sarima_fallback)
            logger.warning("Usando fallback sarima_pedidos.pkl para franja '%s'", franja)
        else:
            logger.warning("Modelo SARIMA no encontrado para franja '%s'", franja)
            modelos_cargados.clear()
            return

    logger.info("Todos los modelos cargados correctamente.")


def _generar_fechas_operativas(desde: pd.Timestamp, cantidad: int) -> list[pd.Timestamp]:
    """
    Genera exactamente `cantidad` fechas futuras en días operativos de la taquería
    (martes a sábado), excluyendo lunes y domingos.
    """
    fechas = []
    cursor = desde.normalize() + pd.Timedelta(days=1)
    while len(fechas) < cantidad:
        if cursor.dayofweek in DIAS_OPERATIVOS:
            fechas.append(cursor)
        cursor += pd.Timedelta(days=1)
    return fechas


# ─── Aplicación FastAPI ──────────────────────────────────────────────────────
app = FastAPI(
    title="API de Modelos ML – Taquería Las Cazuelitas",
    description="Servicio de pronóstico de pedidos (Mar–Sáb) y clasificación de riesgo de churn.",
    version="3.1.0",
)

app.state.rate_limiter = RateLimiter(
    max_requests=int(os.getenv("RATE_LIMIT_REQUESTS", "60")),
    window_seconds=int(os.getenv("RATE_LIMIT_WINDOW_SECONDS", "60")),
)


@app.middleware("http")
async def middleware_rate_limit(request: Request, call_next):
    if request.url.path == "/health":
        return await call_next(request)
    ip_cliente = request.client.host if request.client else "desconocido"
    permitido, retry_after = request.app.state.rate_limiter.permitir(ip_cliente)
    if not permitido:
        return JSONResponse(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            content={"detail": "Límite de peticiones excedido en servicio de modelos."},
            headers={"Retry-After": str(retry_after)},
        )
    return await call_next(request)


@app.on_event("startup")
async def startup_event():
    """Se ejecuta al iniciar el servidor: carga modelos en memoria."""
    _cargar_modelos()


def _verificar_modelos():
    """Lanza 503 si los modelos no están cargados."""
    if not modelos_cargados:
        raise HTTPException(
            status_code=503,
            detail="Modelos no entrenados: ejecuta scripts/entrenar_modelos.py",
        )


# ─── Endpoint: Health ────────────────────────────────────────────────────────
@app.get("/health", summary="Verificación de salud")
async def health():
    """Retorna el estado del servicio e indica si los modelos están listos."""
    listos = bool(modelos_cargados)
    return {
        "status": "ok" if listos else "degradado",
        "modelos_listos": listos,
        "modelos_cargados": list(modelos_cargados.keys()),
    }


# ─── Endpoint: Pronóstico ────────────────────────────────────────────────────
@app.get("/pronostico", summary="Pronóstico de pedidos por franja horaria (Mar–Sáb)")
async def pronostico(
    franja: Literal["manana", "media", "cierre"] = Query(
        "manana", description="Franja horaria a pronosticar"
    ),
    dias: int = Query(7, ge=1, le=30, description="Número de días operativos a pronosticar"),
):
    """
    Retorna el pronóstico para la franja horaria elegida ('manana', 'media' o 'cierre').
    Cada franja utiliza su propio modelo SARIMA entrenado exclusivamente sobre
    días operativos (martes a sábado), excluyendo lunes y domingos cerrados.
    """
    _verificar_modelos()

    modelo_sarima = modelos_cargados.get(f"sarima_{franja}")
    if modelo_sarima is None:
        raise HTTPException(
            status_code=503,
            detail=f"Modelo SARIMA no disponible para franja '{franja}'.",
        )

    try:
        pred = modelo_sarima.get_forecast(steps=dias)
        media = np.asarray(pred.predicted_mean)
        ic = np.asarray(pred.conf_int(alpha=0.05))
        ic_inf = ic[:, 0]
        ic_sup = ic[:, 1]
    except Exception as exc:
        logger.error("Error generando pronóstico SARIMA (%s): %s", franja, exc)
        raise HTTPException(status_code=500, detail=f"Error en pronóstico: {exc}")

    hoy = pd.Timestamp.today().normalize()
    fechas = _generar_fechas_operativas(hoy, dias)

    serie = []
    for i, fecha in enumerate(fechas):
        serie.append({
            "dia":        i + 1,
            "fecha":      fecha.strftime("%Y-%m-%d"),
            "dia_semana": DIAS_ES[fecha.dayofweek],
            "pedidos":    max(0, round(float(media[i]), 1)),
            "ic_inf":     max(0, round(float(ic_inf[i]), 1)),
            "ic_sup":     max(0, round(float(ic_sup[i]), 1)),
        })

    return {
        "franja":        franja,
        "rango_horario": f"{FRANJAS[franja][0]:02d}:00 – {FRANJAS[franja][1]:02d}:00",
        "dias":          dias,
        "dias_operativos": "martes a sábado",
        "pronostico":    serie,
    }


# ─── Schema: clasificación de cliente ────────────────────────────────────────
class DatosCliente(BaseModel):
    """Datos de entrada para clasificar el riesgo de churn de un cliente."""
    cliente_id:             str = Field(..., min_length=1, max_length=120)
    dias_sin_pedir:         float = Field(..., ge=0, le=3650)
    total_pedidos:          int = Field(..., ge=0, le=10000)
    ticket_promedio:        float = Field(..., ge=0, le=50000)
    tipo_entrega_dominante: Literal["llevar", "aqui", "domicilio"]
    variedad:               int = Field(default=3, ge=0, le=20)


# ─── Endpoint: Clasificación de riesgo ──────────────────────────────────────
@app.post("/clasificar", summary="Clasifica el riesgo de churn de un cliente")
async def clasificar(datos: DatosCliente):
    """
    Clasifica si un cliente está en riesgo de no volver a pedir en los próximos 30 días.
    """
    _verificar_modelos()

    es_domicilio = 1 if datos.tipo_entrega_dominante == "domicilio" else 0

    X = np.array([[
        datos.dias_sin_pedir,
        datos.total_pedidos,
        datos.ticket_promedio,
        es_domicilio,
        datos.variedad,
    ]])

    try:
        modelo = modelos_cargados["arbol"]
        nombre_modelo = "ArbolDecision"
        prob = float(modelo.predict_proba(X)[0][1])
    except Exception as exc:
        logger.error("Error en clasificación con árbol: %s — intenta Naive Bayes", exc)
        modelo = modelos_cargados["nb_churn"]
        nombre_modelo = "NaiveBayes"
        prob = float(modelo.predict_proba(X)[0][1])

    if prob > 0.65:
        nivel = "alto"
    elif prob > 0.35:
        nivel = "medio"
    else:
        nivel = "bajo"

    logger.info(
        "Cliente %s → riesgo %s (%.2f) con modelo %s",
        datos.cliente_id, nivel, prob, nombre_modelo,
    )

    return {
        "cliente_id":   datos.cliente_id,
        "riesgo":       nivel,
        "probabilidad": round(prob, 4),
        "modelo":       nombre_modelo,
    }
