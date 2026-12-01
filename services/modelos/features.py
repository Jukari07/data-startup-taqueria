"""
Módulo de ingeniería de features para los modelos ML de Taquería Las Cazuelitas.

Funciones:
- construir_features_churn(df_pedidos, dias_ventana_futura=30)
    → DataFrame sin fuga de información (corte temporal estricto)
- construir_serie_pedidos(df_pedidos, franja)
    → Serie diaria de días operativos (martes a sábado) para SARIMA
"""

import logging

import pandas as pd

logger = logging.getLogger(__name__)

# ─── Definición de franjas horarias ──────────────────────────────────────────
FRANJAS_HORARIAS = {
    "manana": (7, 9),    # 07:00 – 09:00
    "media":  (9, 11),   # 09:00 – 11:00
    "cierre": (11, 12),  # 11:00 – 12:00
}

# Días operativos de la taquería: martes (1) a sábado (5) en pandas dayofweek
DIAS_OPERATIVOS_DOW = {1, 2, 3, 4, 5}


def construir_features_churn(
    df_pedidos: pd.DataFrame,
    dias_ventana_futura: int = 30,
) -> pd.DataFrame:
    """
    Construye el dataset de features para el clasificador de riesgo de churn
    EVITANDO fuga de información (data leakage) mediante separación temporal:

      1. Ventana de observación: pedidos con fecha_hora <= fecha_corte
         (fecha_corte = max_fecha - dias_ventana_futura).
      2. Ventana futura (etiqueta): pedidos en (fecha_corte, max_fecha].
         - en_riesgo = 1 si el cliente NO realizó ningún pedido en la ventana futura.
         - en_riesgo = 0 si volvió a pedir en la ventana futura.

    Features calculadas exclusivamente sobre la ventana de observación:
      - dias_sin_pedir   : recencia al momento del corte (fecha_corte - ultimo_pedido_obs)
      - total_pedidos    : número de pedidos en la ventana de observación
      - ticket_promedio  : gasto promedio por pedido (columna 'total')
      - tipo_entrega_dominante : canal de entrega más frecuente
      - es_domicilio     : 1 si tipo_entrega_dominante == 'domicilio'
      - variedad         : número de productos distintos pedidos
    """
    cols_requeridas = {"cliente_id", "fecha_hora", "tipo_entrega", "total"}
    cols_faltantes = cols_requeridas - set(df_pedidos.columns)
    if cols_faltantes:
        logger.error("Columnas faltantes en df_pedidos: %s", cols_faltantes)
        return pd.DataFrame()

    col_prod = "producto_id" if "producto_id" in df_pedidos.columns else "producto"
    if col_prod not in df_pedidos.columns:
        logger.error("Se requiere 'producto_id' o 'producto' en df_pedidos.")
        return pd.DataFrame()

    df = df_pedidos.copy()
    df["fecha_hora"] = pd.to_datetime(df["fecha_hora"])
    max_fecha = df["fecha_hora"].max()
    fecha_corte = max_fecha - pd.Timedelta(days=dias_ventana_futura)

    df_obs = df[df["fecha_hora"] <= fecha_corte].copy()
    df_fut = df[df["fecha_hora"] > fecha_corte].copy()

    if df_obs.empty:
        logger.warning(
            "Historial menor a %d días; no hay suficientes datos para corte temporal sin fuga.",
            dias_ventana_futura,
        )
        return pd.DataFrame()

    activos_en_ventana_futura = set(df_fut["cliente_id"].unique())

    pedidos_unicos_obs = (
        df_obs.drop_duplicates(subset=["pedido_id", "cliente_id"])
        if "pedido_id" in df_obs.columns
        else df_obs.drop_duplicates(subset=["cliente_id", "fecha_hora"])
    )

    ultimo_pedido = (
        pedidos_unicos_obs.groupby("cliente_id")["fecha_hora"]
        .max()
        .rename("ultimo_pedido")
    )
    total_pedidos = (
        pedidos_unicos_obs.groupby("cliente_id")["fecha_hora"]
        .count()
        .rename("total_pedidos")
    )
    ticket_prom = (
        pedidos_unicos_obs.groupby("cliente_id")["total"]
        .mean()
        .rename("ticket_promedio")
    )
    tipo_dominante = (
        df_obs.groupby("cliente_id")["tipo_entrega"]
        .agg(lambda x: x.mode().iloc[0] if not x.empty else "desconocido")
        .rename("tipo_entrega_dominante")
    )
    variedad = (
        df_obs.groupby("cliente_id")[col_prod]
        .nunique()
        .rename("variedad")
    )

    df_feat = pd.concat(
        [ultimo_pedido, total_pedidos, ticket_prom, tipo_dominante, variedad],
        axis=1,
    )

    # Recencia medida estrictamente hasta fecha_corte (sin ver la ventana futura)
    df_feat["dias_sin_pedir"] = (fecha_corte - df_feat["ultimo_pedido"]).dt.days
    df_feat["es_domicilio"] = (df_feat["tipo_entrega_dominante"] == "domicilio").astype(int)

    # Etiqueta objetivo definida sobre la ventana futura independiente
    df_feat["en_riesgo"] = (~df_feat.index.isin(activos_en_ventana_futura)).astype(int)
    df_feat["fecha_corte"] = fecha_corte

    logger.info(
        "Features de churn sin fuga (corte=%s): %d clientes, %.1f%% en riesgo futuro",
        fecha_corte.date(),
        len(df_feat),
        100 * df_feat["en_riesgo"].mean(),
    )
    return df_feat.reset_index()


def construir_serie_pedidos(
    df_pedidos: pd.DataFrame,
    franja: str = "manana",
) -> pd.Series:
    """
    Construye una serie temporal de conteo de pedidos únicos para una franja horaria,
    filtrada estrictamente a los días operativos de la taquería (martes a sábado).

    Domingo y lunes permanecen cerrados y no se incluyen en la serie de entrenamiento,
    de modo que el ciclo semanal es exactamente s=5 días operativos.
    """
    if franja not in FRANJAS_HORARIAS:
        raise ValueError(
            f"Franja '{franja}' no válida. Opciones: {list(FRANJAS_HORARIAS.keys())}"
        )

    hora_ini, hora_fin = FRANJAS_HORARIAS[franja]

    df = df_pedidos.copy()
    df["fecha_hora"] = pd.to_datetime(df["fecha_hora"])

    # Filtrar por franja horaria
    mask = (df["fecha_hora"].dt.hour >= hora_ini) & (df["fecha_hora"].dt.hour < hora_fin)
    df_franja = df.loc[mask].copy()

    if df_franja.empty:
        logger.warning("Sin datos para franja '%s'", franja)
        return pd.Series(dtype=float)

    df_franja["fecha"] = df_franja["fecha_hora"].dt.normalize()

    if "pedido_id" in df_franja.columns:
        serie_diaria = df_franja.groupby("fecha")["pedido_id"].nunique()
    else:
        serie_diaria = df_franja.groupby("fecha").size()

    serie_diaria.index = pd.DatetimeIndex(serie_diaria.index)

    # Rellenar todo el rango calendario y conservar SOLO martes a sábado
    rango_completo = pd.date_range(
        serie_diaria.index.min(), serie_diaria.index.max(), freq="D"
    )
    serie_diaria = serie_diaria.reindex(rango_completo, fill_value=0)
    serie_operativa = serie_diaria[serie_diaria.index.dayofweek.isin(DIAS_OPERATIVOS_DOW)].copy()
    serie_operativa.name = f"pedidos_{franja}"

    logger.info(
        "Serie operativa '%s' (Mar-Sáb): %d días, media=%.1f, máx=%d pedidos/día",
        franja,
        len(serie_operativa),
        serie_operativa.mean(),
        serie_operativa.max(),
    )
    return serie_operativa
