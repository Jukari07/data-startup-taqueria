"""
backtesting.py
==============
Módulo de validación rigurosa y modelado estocástico para E4 (Blindaje):
  1. Serie operativa diaria (martes a sábado, s = 5 días/semana).
  2. Backtesting walk-forward (expanding window) comparando:
       - Modelo Ingenuo Estacional: y_hat(t) = y(t - 5) ("mismo día de la semana pasada").
       - Modelo SARIMA(1,0,1)(1,1,1,5) con actualización paso a paso sin mirar el futuro.
       - Modelo GRU simple (Gated Recurrent Unit en NumPy puro) entrenado en la ventana
         histórica y evaluado paso a paso sobre el mismo horizonte de prueba.
  3. Cadena de Markov discreta del ciclo de vida del cliente estimada sobre ventanas
     quincenales del simulador, incluyendo matriz de transición P y distribución estacionaria pi.

Uso directo:
    python -m services.analitica.backtesting
"""

from typing import Any, Dict, List
import numpy as np
import pandas as pd
from statsmodels.tsa.statespace.sarimax import SARIMAX

# Martes (1) a Sábado (5)
DIAS_OPERATIVOS_DOW = {1, 2, 3, 4, 5}
ESTADOS_MARKOV = ["Nuevo", "Ocasional", "Frecuente", "En_Riesgo", "Perdido"]


def serie_operativa_diaria(df: pd.DataFrame) -> pd.Series:
    """
    Construye la serie diaria de pedidos únicos (pedido_id.nunique())
    exclusivamente sobre días operativos (martes a sábado).
    """
    if "fecha_hora" not in df.columns or "pedido_id" not in df.columns:
        raise ValueError("Se requieren columnas 'fecha_hora' y 'pedido_id'.")

    copia = df.copy()
    copia["fecha_hora"] = pd.to_datetime(copia["fecha_hora"], errors="coerce")
    copia = copia.dropna(subset=["fecha_hora"])

    serie = copia.groupby(copia["fecha_hora"].dt.normalize())["pedido_id"].nunique()
    serie.index = pd.DatetimeIndex(serie.index)
    rango = pd.date_range(serie.index.min(), serie.index.max(), freq="D")
    serie = serie.reindex(rango, fill_value=0)
    serie_op = serie[serie.index.dayofweek.isin(DIAS_OPERATIVOS_DOW)].astype(float)
    serie_op.name = "pedidos_unicos"
    return serie_op


def _calcular_metricas(y_real: np.ndarray, y_pred: np.ndarray) -> Dict[str, float]:
    """Calcula MAE, RMSE y MAPE (%) sobre un mismo conjunto de prueba."""
    errores = y_real - y_pred
    mae = float(np.mean(np.abs(errores)))
    rmse = float(np.sqrt(np.mean(errores ** 2)))
    mascara_pos = y_real > 0
    mape = (
        float(np.mean(np.abs(errores[mascara_pos] / y_real[mascara_pos])) * 100.0)
        if mascara_pos.any()
        else 0.0
    )
    return {
        "MAE": round(mae, 3),
        "RMSE": round(rmse, 3),
        "MAPE_pct": round(mape, 2),
    }


class GRUSimpleNumPy:
    """
    Red neuronal recurrente GRU (Gated Recurrent Unit) simple de 1 capa
    implementada en NumPy puro para series univariadas cortas.
    Se entrena por BPTT con optimización Adam usando ventanas de `seq_len` rezagos.
    """

    def __init__(self, hidden_size: int = 8, seq_len: int = 5, seed: int = 42):
        self.hidden_size = hidden_size
        self.seq_len = seq_len
        self.rng = np.random.default_rng(seed)

        h = hidden_size
        # Pesos de compuertas: update (z), reset (r), candidato (h_tilde)
        escala = 0.25
        self.Wz = self.rng.normal(0, escala, (h, 1))
        self.Uz = self.rng.normal(0, escala, (h, h))
        self.bz = np.zeros((h, 1))

        self.Wr = self.rng.normal(0, escala, (h, 1))
        self.Ur = self.rng.normal(0, escala, (h, h))
        self.br = np.zeros((h, 1))

        self.Wh = self.rng.normal(0, escala, (h, 1))
        self.Uh = self.rng.normal(0, escala, (h, h))
        self.bh = np.zeros((h, 1))

        # Capa de salida lineal
        self.Wy = self.rng.normal(0, escala, (1, h))
        self.by = np.zeros((1, 1))

        self.min_val = 0.0
        self.max_val = 1.0

    @staticmethod
    def _sigmoid(x: np.ndarray) -> np.ndarray:
        x_clip = np.clip(x, -15.0, 15.0)
        return 1.0 / (1.0 + np.exp(-x_clip))

    def _forward_seq(self, x_seq: np.ndarray):
        """Propagación hacia adelante para una secuencia (seq_len,)."""
        h = np.zeros((self.hidden_size, 1))
        estados = []
        for t in range(len(x_seq)):
            xt = np.array([[x_seq[t]]])
            z = self._sigmoid(self.Wz @ xt + self.Uz @ h + self.bz)
            r = self._sigmoid(self.Wr @ xt + self.Ur @ h + self.br)
            h_tilde = np.tanh(self.Wh @ xt + self.Uh @ (r * h) + self.bh)
            h_next = (1.0 - z) * h + z * h_tilde
            estados.append((xt, h, z, r, h_tilde, h_next))
            h = h_next
        y_hat = float((self.Wy @ h + self.by)[0, 0])
        return y_hat, estados

    def fit(self, serie_train: np.ndarray, epochs: int = 80, lr: float = 0.02) -> None:
        """Entrena la GRU mediante BPTT truncado con descenso de gradiente."""
        self.min_val = float(np.min(serie_train))
        self.max_val = float(np.max(serie_train))
        rango = max(1.0, self.max_val - self.min_val)
        serie_norm = (serie_train - self.min_val) / rango

        muestras_x = []
        muestras_y = []
        for i in range(self.seq_len, len(serie_norm)):
            muestras_x.append(serie_norm[i - self.seq_len : i])
            muestras_y.append(serie_norm[i])

        if not muestras_x:
            return

        params = [
            self.Wz, self.Uz, self.bz,
            self.Wr, self.Ur, self.br,
            self.Wh, self.Uh, self.bh,
            self.Wy, self.by,
        ]
        m_adam = [np.zeros_like(p) for p in params]
        v_adam = [np.zeros_like(p) for p in params]
        paso = 0

        for _ in range(epochs):
            grads_acum = [np.zeros_like(p) for p in params]
            for x_seq, y_true in zip(muestras_x, muestras_y):
                y_hat, estados = self._forward_seq(x_seq)
                dy = np.array([[2.0 * (y_hat - y_true) / len(muestras_x)]])
                h_last = estados[-1][5]

                grads_acum[9] += dy @ h_last.T   # dWy
                grads_acum[10] += dy             # dby
                dh_next = self.Wy.T @ dy

                for xt, h_prev, z, r, h_tilde, _ in reversed(estados):
                    dh_tilde = dh_next * z
                    dz = dh_next * (h_tilde - h_prev)
                    dh_prev = dh_next * (1.0 - z)

                    dtanh = dh_tilde * (1.0 - h_tilde ** 2)
                    grads_acum[6] += dtanh @ xt.T            # dWh
                    grads_acum[7] += dtanh @ (r * h_prev).T  # dUh
                    grads_acum[8] += dtanh                   # dbh

                    dr_h = self.Uh.T @ dtanh
                    dh_prev += dr_h * r
                    dr = dr_h * h_prev

                    dsigr = dr * r * (1.0 - r)
                    grads_acum[3] += dsigr @ xt.T      # dWr
                    grads_acum[4] += dsigr @ h_prev.T  # dUr
                    grads_acum[5] += dsigr             # dbr
                    dh_prev += self.Ur.T @ dsigr

                    dsigz = dz * z * (1.0 - z)
                    grads_acum[0] += dsigz @ xt.T      # dWz
                    grads_acum[1] += dsigz @ h_prev.T  # dUz
                    grads_acum[2] += dsigz             # dbz
                    dh_prev += self.Uz.T @ dsigz

                    dh_next = dh_prev

            paso += 1
            for idx, (p, g) in enumerate(zip(params, grads_acum)):
                g_clip = np.clip(g, -2.0, 2.0)
                m_adam[idx] = 0.9 * m_adam[idx] + 0.1 * g_clip
                v_adam[idx] = 0.999 * v_adam[idx] + 0.001 * (g_clip ** 2)
                m_corr = m_adam[idx] / (1.0 - 0.9 ** paso)
                v_corr = v_adam[idx] / (1.0 - 0.999 ** paso)
                p -= lr * m_corr / (np.sqrt(v_corr) + 1e-8)

    def predict_one(self, ventana_raw: np.ndarray) -> float:
        """Predice el siguiente paso dada una ventana de los últimos `seq_len` valores reales."""
        rango = max(1.0, self.max_val - self.min_val)
        x_norm = (ventana_raw - self.min_val) / rango
        y_norm, _ = self._forward_seq(x_norm)
        return max(0.0, float(y_norm * rango + self.min_val))


def backtest_walk_forward(
    serie: pd.Series,
    test_size: int = 40,
    periodo_estacional: int = 5,
    incluir_gru: bool = True,
) -> Dict[str, Any]:
    """
    Ejecuta backtesting walk-forward (1 paso adelante, sin mirar el futuro) comparando:
      1. Ingenuo Estacional: y_hat(t) = y(t - s)  (mismo día operativo de la semana pasada)
      2. SARIMA(1,0,1)(1,1,1,5) con actualización Kalman paso a paso
      3. GRU Simple (NumPy) sobre la misma ventana de evaluación
    """
    valores = serie.to_numpy(dtype=float)
    n = len(valores)
    if n < test_size + periodo_estacional * 4:
        raise ValueError(
            f"Serie demasiado corta ({n} días) para backtesting walk-forward con test_size={test_size}."
        )

    n_train = n - test_size
    y_train = valores[:n_train]
    y_test = valores[n_train:]

    # 1. Modelo Ingenuo Estacional (y_hat[t] = y[t - periodo_estacional])
    pred_ingenuo = np.array([valores[n_train + i - periodo_estacional] for i in range(test_size)])

    # 2. Modelo SARIMA walk-forward (actualización paso a paso via filtro de Kalman)
    modelo_sarima = SARIMAX(
        y_train,
        order=(1, 0, 1),
        seasonal_order=(1, 1, 1, periodo_estacional),
        enforce_stationarity=False,
        enforce_invertibility=False,
    ).fit(disp=False)

    pred_sarima = []
    res_actual = modelo_sarima
    for i in range(test_size):
        fc = float(res_actual.forecast(steps=1)[0])
        pred_sarima.append(max(0.0, fc))
        res_actual = res_actual.append([y_test[i]], refit=False)
    pred_sarima_arr = np.array(pred_sarima)

    resultados: Dict[str, Any] = {
        "n_train": int(n_train),
        "n_test": int(test_size),
        "periodo_estacional": int(periodo_estacional),
        "modelos": {
            "IngenuoEstacional": _calcular_metricas(y_test, pred_ingenuo),
            "SARIMA": _calcular_metricas(y_test, pred_sarima_arr),
        },
        "fechas_test": [str(d.date()) for d in serie.index[n_train:]],
        "y_real": [round(float(v), 1) for v in y_test],
        "pred_ingenuo": [round(float(v), 1) for v in pred_ingenuo],
        "pred_sarima": [round(float(v), 1) for v in pred_sarima_arr],
    }

    # 3. GRU simple (opcional / comparativa neuronal con las mismas métricas)
    if incluir_gru:
        gru = GRUSimpleNumPy(hidden_size=8, seq_len=periodo_estacional, seed=42)
        gru.fit(y_train, epochs=80, lr=0.02)
        pred_gru = []
        for i in range(test_size):
            idx_t = n_train + i
            ventana = valores[idx_t - periodo_estacional : idx_t]
            pred_gru.append(gru.predict_one(ventana))
        pred_gru_arr = np.array(pred_gru)
        resultados["modelos"]["GRU_Simple"] = _calcular_metricas(y_test, pred_gru_arr)
        resultados["pred_gru"] = [round(float(v), 1) for v in pred_gru_arr]

    # Calcular Skill Score respecto al Ingenuo Estacional (MAE)
    mae_ing = resultados["modelos"]["IngenuoEstacional"]["MAE"]
    for nombre, m in resultados["modelos"].items():
        skill = ((mae_ing - m["MAE"]) / mae_ing * 100.0) if mae_ing > 0 else 0.0
        m["skill_vs_ingenuo_pct"] = round(float(skill), 2)

    mae_sar = resultados["modelos"]["SARIMA"]["MAE"]
    if mae_sar < mae_ing:
        resultados["conclusion"] = (
            f"SARIMA supera al modelo ingenuo estacional en MAE "
            f"({mae_sar:.2f} vs {mae_ing:.2f}, mejora de {resultados['modelos']['SARIMA']['skill_vs_ingenuo_pct']:.1f}%). "
            f"No obstante, en días de quincena (1, 15, 16, 30) la variación por día del mes "
            f"explica errores residuales que una estacionalidad fija semanal (s=5) no captura por completo."
        )
    else:
        resultados["conclusion"] = (
            f"Honestamente, el modelo ingenuo estacional (MAE={mae_ing:.2f}) iguala o supera "
            f"a SARIMA (MAE={mae_sar:.2f}) en este horizonte porque los saltos abruptos de quincena "
            f"dependen del día del calendario (1, 15, 16, 30) y no solo del día de la semana."
        )

    return resultados


def cadena_markov_clientes(
    df: pd.DataFrame,
    dias_ventana: int = 14,
) -> Dict[str, Any]:
    """
    Estima una Cadena de Markov discreta del ciclo de vida del cliente
    dividiendo el historial en ventanas consecutivas de `dias_ventana` días.

    Estados:
      0: Nuevo     (primera ventana en que aparece el cliente)
      1: Ocasional (1 pedido en la ventana, cliente recurrente)
      2: Frecuente (>= 2 pedidos en la ventana)
      3: En_Riesgo (0 pedidos en 1 ventana tras haber estado activo)
      4: Perdido   (>= 2 ventanas consecutivas con 0 pedidos)
    """
    if "fecha_hora" not in df.columns or "cliente_id" not in df.columns:
        raise ValueError("Se requieren columnas 'fecha_hora' y 'cliente_id'.")

    copia = df.copy()
    copia["fecha_hora"] = pd.to_datetime(copia["fecha_hora"], errors="coerce")
    copia = copia.dropna(subset=["fecha_hora"])

    if "pedido_id" in copia.columns:
        pedidos = copia.drop_duplicates(subset=["pedido_id", "cliente_id"])
    else:
        pedidos = copia.drop_duplicates(subset=["cliente_id", "fecha_hora"])

    f_min = pedidos["fecha_hora"].min().normalize()
    f_max = pedidos["fecha_hora"].max().normalize()
    cortes = pd.date_range(f_min, f_max + pd.Timedelta(days=dias_ventana), freq=f"{dias_ventana}D")
    if len(cortes) < 3:
        raise ValueError("El historial no abarca suficientes ventanas para estimar transiciones Markov.")

    n_estados = len(ESTADOS_MARKOV)
    idx_estado = {nombre: i for i, nombre in enumerate(ESTADOS_MARKOV)}
    conteos_trans = np.zeros((n_estados, n_estados), dtype=int)

    # Contar pedidos por (cliente, ventana)
    pedidos = pedidos.copy()
    pedidos["ventana"] = pd.cut(
        pedidos["fecha_hora"],
        bins=cortes,
        labels=False,
        include_lowest=True,
        right=False,
    )
    pedidos = pedidos.dropna(subset=["ventana"])
    pedidos["ventana"] = pedidos["ventana"].astype(int)

    n_ventanas = int(pedidos["ventana"].max()) + 1
    tabla_frec = (
        pedidos.groupby(["cliente_id", "ventana"])
        .size()
        .unstack(fill_value=0)
        .reindex(columns=range(n_ventanas), fill_value=0)
    )

    for _, fila in tabla_frec.iterrows():
        conteos_vec = fila.to_numpy()
        primera_aparicion = int(np.argmax(conteos_vec > 0))
        estado_anterior = idx_estado["Nuevo"]
        ventanas_cero = 0

        for w in range(primera_aparicion + 1, n_ventanas):
            cnt = int(conteos_vec[w])
            if cnt == 0:
                ventanas_cero += 1
                estado_actual = idx_estado["En_Riesgo"] if ventanas_cero == 1 else idx_estado["Perdido"]
            elif cnt == 1:
                ventanas_cero = 0
                estado_actual = idx_estado["Ocasional"]
            else:
                ventanas_cero = 0
                estado_actual = idx_estado["Frecuente"]

            conteos_trans[estado_anterior, estado_actual] += 1
            estado_anterior = estado_actual

    # Normalizar filas para obtener matriz estocástica P
    matriz_p = np.zeros((n_estados, n_estados), dtype=float)
    for i in range(n_estados):
        suma_fila = conteos_trans[i].sum()
        if suma_fila > 0:
            matriz_p[i] = conteos_trans[i] / suma_fila
        else:
            # Estado sin transiciones salientes observadas: permanece en sí mismo
            matriz_p[i, i] = 1.0

    # Distribución estacionaria por iteración de potencias sobre P^T (excluyendo Nuevo si es transitorio)
    pi = np.ones(n_estados) / n_estados
    for _ in range(500):
        pi_next = pi @ matriz_p
        if np.allclose(pi, pi_next, atol=1e-10):
            pi = pi_next
            break
        pi = pi_next

    return {
        "estados": ESTADOS_MARKOV,
        "dias_ventana": dias_ventana,
        "n_ventanas": n_ventanas,
        "n_clientes": int(len(tabla_frec)),
        "total_transiciones": int(conteos_trans.sum()),
        "matriz_conteos": conteos_trans.tolist(),
        "matriz_transicion": np.round(matriz_p, 4).tolist(),
        "distribucion_estacionaria": {
            ESTADOS_MARKOV[i]: round(float(pi[i]), 4) for i in range(n_estados)
        },
    }


if __name__ == "__main__":
    import json
    from pathlib import Path

    ruta = Path(__file__).resolve().parents[2] / "data" / "clean" / "pedidos_clean.csv"
    df_clean = pd.read_csv(ruta, parse_dates=["fecha_hora"])
    serie = serie_operativa_diaria(df_clean)
    bt = backtest_walk_forward(serie, test_size=40, periodo_estacional=5, incluir_gru=True)
    mk = cadena_markov_clientes(df_clean, dias_ventana=14)

    print("=== BACKTESTING WALK-FORWARD (40 días operativos Mar–Sáb) ===")
    print(json.dumps(bt["modelos"], indent=2, ensure_ascii=False))
    print("Conclusión:", bt["conclusion"])
    print("\n=== CADENA DE MARKOV DEL CICLO DE VIDA (ventanas de 14 días) ===")
    print("Estados:", mk["estados"])
    for i, fila in enumerate(mk["matriz_transicion"]):
        print(f"  {mk['estados'][i]:<10}: {fila}")
    print("Distribución estacionaria:", mk["distribucion_estacionaria"])
