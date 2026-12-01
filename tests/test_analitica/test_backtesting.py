"""
test_backtesting.py
===================
Pruebas unitarias para el backtesting walk-forward (Ingenuo Estacional,
SARIMA y GRU simple) y la Cadena de Markov del ciclo de vida del cliente.
"""

import numpy as np
import pandas as pd
import pytest

from services.analitica.backtesting import (
    ESTADOS_MARKOV,
    backtest_walk_forward,
    cadena_markov_clientes,
    serie_operativa_diaria,
)


@pytest.fixture
def df_operativo_sintetico():
    """Genera pedidos sintéticos de 120 días calendario (~85 días operativos Mar–Sáb)."""
    rng = np.random.default_rng(7)
    fechas = pd.date_range("2024-01-02", periods=120, freq="D")
    clientes = [f"cli_{i:02d}" for i in range(25)]
    filas = []
    pid = 0
    for f in fechas:
        if f.dayofweek not in {1, 2, 3, 4, 5}:
            continue
        base = 45 if f.day in {1, 15, 16, 30} else 25
        n_ped = max(10, int(base + rng.normal(0, 3)))
        for _ in range(n_ped):
            pid += 1
            filas.append({
                "pedido_id": f"p_{pid}",
                "cliente_id": str(rng.choice(clientes)),
                "fecha_hora": f + pd.Timedelta(hours=8),
                "total": 40.0,
            })
    return pd.DataFrame(filas)


def test_serie_operativa_excluye_domingo_y_lunes(df_operativo_sintetico):
    """La serie operativa solo debe contener martes a sábado."""
    serie = serie_operativa_diaria(df_operativo_sintetico)
    assert not serie.empty
    assert set(serie.index.dayofweek.unique()).issubset({1, 2, 3, 4, 5})


def test_backtest_walk_forward_modelos_y_metricas(df_operativo_sintetico):
    """Valida que walk-forward compare IngenuoEstacional, SARIMA y GRU_Simple con MAE/RMSE/MAPE."""
    serie = serie_operativa_diaria(df_operativo_sintetico)
    res = backtest_walk_forward(serie, test_size=15, periodo_estacional=5, incluir_gru=True)

    assert res["n_test"] == 15
    assert set(res["modelos"].keys()) == {"IngenuoEstacional", "SARIMA", "GRU_Simple"}
    for nombre, m in res["modelos"].items():
        assert m["MAE"] >= 0
        assert m["RMSE"] >= m["MAE"] - 1e-6
        assert "MAPE_pct" in m
        assert "skill_vs_ingenuo_pct" in m
    assert len(res["y_real"]) == 15
    assert len(res["pred_sarima"]) == 15
    assert len(res["pred_gru"]) == 15


def test_cadena_markov_matriz_estocastica(df_operativo_sintetico):
    """Valida que las filas de la matriz de transición sumen 1.0 y pi sume 1.0."""
    mk = cadena_markov_clientes(df_operativo_sintetico, dias_ventana=14)
    assert mk["estados"] == ESTADOS_MARKOV
    matriz = np.array(mk["matriz_transicion"])
    assert matriz.shape == (5, 5)
    assert np.allclose(matriz.sum(axis=1), 1.0, atol=1e-3)
    suma_pi = sum(mk["distribucion_estacionaria"].values())
    assert abs(suma_pi - 1.0) < 1e-3
