"""
test_modelos.py
===============
Pruebas para los modelos de ML, ingeniería de features sin fuga de información
y API de pronóstico/clasificación de Las Cazuelitas.
"""

from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from services.modelos.features import (
    construir_features_churn,
    construir_serie_pedidos,
)
from services.modelos.main import (
    RateLimiter,
    _cargar_modelos,
    _generar_fechas_operativas,
    app as modelos_app,
)

client = TestClient(modelos_app)


@pytest.fixture(autouse=True)
def reset_rate_limiter():
    modelos_app.state.rate_limiter = RateLimiter(max_requests=60, window_seconds=60)
    yield
    modelos_app.state.rate_limiter.resetear()


@pytest.fixture
def df_muestra_multimes():
    """Genera pedidos sintéticos de 90 días (Mar-Sáb) para probar sin depender de archivos externos."""
    rng = np.random.default_rng(123)
    fechas = pd.date_range("2024-01-02", "2024-04-02", freq="D")
    filas = []
    clientes = [f"cli_{i:03d}" for i in range(40)]
    pid = 0
    for f in fechas:
        # Martes (1) a Sábado (5)
        if f.dayofweek not in {1, 2, 3, 4, 5}:
            continue
        for franja_hora, n_ped in [(8, 12), (10, 8), (11, 4)]:
            for _ in range(n_ped):
                pid += 1
                # Los últimos 30 días omiten a los primeros 8 clientes para simular churn real
                if f > pd.Timestamp("2024-03-03") and rng.random() < 0.9:
                    cli = str(rng.choice(clientes[8:]))
                else:
                    cli = str(rng.choice(clientes))
                filas.append({
                    "pedido_id": f"ped_{pid}",
                    "cliente_id": cli,
                    "fecha_hora": f + pd.Timedelta(hours=franja_hora, minutes=15),
                    "tipo_entrega": str(rng.choice(["aqui", "domicilio", "llevar"])),
                    "producto": str(rng.choice(["Pepena", "Chicharrón", "Lengua", "Coca-Cola"])),
                    "total": float(rng.choice([40.0, 60.0, 85.0])),
                })
    return pd.DataFrame(filas)


def test_features_churn_sin_fuga_temporal(df_muestra_multimes):
    """
    Valida que la etiqueta en_riesgo se defina con la ventana futura de 30 días
    y NO como una función determinista de dias_sin_pedir.
    """
    feat = construir_features_churn(df_muestra_multimes, dias_ventana_futura=30)
    assert not feat.empty
    assert "en_riesgo" in feat.columns
    assert "dias_sin_pedir" in feat.columns

    # Si hubiera fuga (en_riesgo == (dias_sin_pedir > 30)), ambas columnas coincidirían al 100%
    coincidencia_fuga = (feat["en_riesgo"] == (feat["dias_sin_pedir"] > 30).astype(int)).mean()
    assert coincidencia_fuga < 1.0, "Fuga detectada: en_riesgo coincide 100% con dias_sin_pedir > 30"


def test_serie_pedidos_solo_martes_a_sabado(df_muestra_multimes):
    """Valida que las series por franja excluyan lunes (0) y domingo (6)."""
    medias = {}
    for franja in ("manana", "media", "cierre"):
        serie = construir_serie_pedidos(df_muestra_multimes, franja=franja)
        assert not serie.empty
        dows = set(serie.index.dayofweek.unique())
        assert 0 not in dows, "No debe incluir lunes (día cerrado)"
        assert 6 not in dows, "No debe incluir domingo (día cerrado)"
        assert dows.issubset({1, 2, 3, 4, 5})
        medias[franja] = float(serie.mean())

    # Las tres franjas tienen volúmenes distintos (12 vs 8 vs 4)
    assert medias["manana"] > medias["media"] > medias["cierre"]


def test_generar_fechas_operativas_excluye_lunes_y_domingo():
    """Valida que el generador de fechas operativas salte domingo y lunes."""
    fechas = _generar_fechas_operativas(pd.Timestamp("2026-11-28"), 10)
    assert len(fechas) == 10
    for f in fechas:
        assert f.dayofweek in {1, 2, 3, 4, 5}, f"Fecha no operativa generada: {f}"


def test_api_modelos_pronostico_franjas_y_fechas():
    """Valida /health y que /pronostico cambie según franja y solo devuelva Mar–Sáb."""
    _cargar_modelos()
    resp_health = client.get("/health")
    assert resp_health.status_code == 200
    assert resp_health.json()["modelos_listos"] is True

    resultados_franja = {}
    for franja in ("manana", "media", "cierre"):
        resp = client.get("/pronostico", params={"franja": franja, "dias": 7})
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["franja"] == franja
        assert len(data["pronostico"]) == 7

        # Verificar que ninguna fecha sea lunes ni domingo
        for punto in data["pronostico"]:
            assert punto["dia_semana"] not in {"lunes", "domingo"}
            dt = pd.Timestamp(punto["fecha"])
            assert dt.dayofweek in {1, 2, 3, 4, 5}

        resultados_franja[franja] = [p["pedidos"] for p in data["pronostico"]]

    # Las predicciones deben diferir entre franjas
    assert resultados_franja["manana"] != resultados_franja["cierre"]
    assert resultados_franja["media"] != resultados_franja["cierre"]


def test_api_modelos_rate_limiting():
    """Valida que la API de modelos limite peticiones excesivas con HTTP 429."""
    _cargar_modelos()
    modelos_app.state.rate_limiter = RateLimiter(max_requests=2, window_seconds=60)

    assert client.get("/pronostico", params={"franja": "manana", "dias": 3}).status_code == 200
    assert client.get("/pronostico", params={"franja": "media", "dias": 3}).status_code == 200
    resp_429 = client.get("/pronostico", params={"franja": "cierre", "dias": 3})
    assert resp_429.status_code == 429
    assert "Retry-After" in resp_429.headers

    # /health no se bloquea
    assert client.get("/health").status_code == 200
