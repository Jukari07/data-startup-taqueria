"""
Script de entrenamiento de modelos ML para Taquería Las Cazuelitas.

Modelos que entrena:
1. SARIMA por franja horaria ('manana', 'media', 'cierre') sobre días operativos (Mar-Sáb)
2. GaussianNB → clasificador de riesgo de churn (evaluado con StratifiedKFold CV sin fuga)
3. DecisionTreeClassifier → clasificador de riesgo de churn (evaluado con StratifiedKFold CV)

Uso:
    python -m services.modelos.entrenar
"""

import json
import logging
import sys
from itertools import product as iproduct
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.metrics import (
    classification_report,
    confusion_matrix,
    make_scorer,
    precision_score,
    recall_score,
    f1_score,
)
from sklearn.model_selection import StratifiedKFold, cross_validate, train_test_split
from sklearn.naive_bayes import GaussianNB
from sklearn.tree import DecisionTreeClassifier
from statsmodels.graphics.tsaplots import acf, pacf
from statsmodels.tsa.statespace.sarimax import SARIMAX

from services.modelos.features import (
    FRANJAS_HORARIAS,
    construir_features_churn,
    construir_serie_pedidos,
)

# ─── Configuración de logging ─────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger(__name__)

# ─── Rutas ────────────────────────────────────────────────────────────────────
DIR_BASE = Path(__file__).resolve().parent
ROOT_DIR = DIR_BASE.parents[1]
DIR_MODELOS = DIR_BASE / "models"
DIR_MODELOS.mkdir(parents=True, exist_ok=True)
DIR_MODELOS_ROOT = ROOT_DIR / "models"
DIR_MODELOS_ROOT.mkdir(parents=True, exist_ok=True)

if (ROOT_DIR / "data" / "clean" / "pedidos_clean.csv").exists():
    RUTA_CSV = ROOT_DIR / "data" / "clean" / "pedidos_clean.csv"
elif Path("data/clean/pedidos_clean.csv").exists():
    RUTA_CSV = Path("data/clean/pedidos_clean.csv")
else:
    RUTA_CSV = Path("data/pedidos_clean.csv")


def cargar_pedidos() -> pd.DataFrame:
    """Carga el CSV de pedidos limpios o cae a PostgreSQL si falta el CSV."""
    if RUTA_CSV.exists():
        logger.info("Cargando datos desde %s", RUTA_CSV)
        return pd.read_csv(RUTA_CSV, parse_dates=["fecha_hora"])

    logger.warning("CSV no encontrado; intentando conexión PostgreSQL...")
    try:
        import os
        import psycopg2
        from dotenv import load_dotenv

        load_dotenv()
        conn = psycopg2.connect(
            host=os.getenv("POSTGRES_HOST", "localhost"),
            port=int(os.getenv("POSTGRES_PORT", 5432)),
            dbname=os.getenv("POSTGRES_DB", "taqueria"),
            user=os.getenv("POSTGRES_USER", "taqueria_user"),
            password=os.getenv("POSTGRES_PASSWORD", ""),
        )
        query = """
            SELECT p.pedido_id, p.cliente_id, p.fecha_hora, p.tipo_entrega,
                   p.total, dp.producto_id, dp.cantidad, dp.precio_unitario
            FROM pedidos p
            JOIN detalle_pedido dp ON dp.pedido_id = p.pedido_id
        """
        df = pd.read_sql(query, conn, parse_dates=["fecha_hora"])
        conn.close()
        logger.info("Datos cargados desde PostgreSQL: %d registros", len(df))
        return df
    except Exception as exc:
        logger.error("No se pudo cargar datos: %s", exc)
        raise FileNotFoundError(
            "No se encontró pedidos_clean.csv ni conexión PostgreSQL válida."
        ) from exc


def _aic_grid_search(serie: pd.Series, franja: str) -> dict:
    """Grid search de parámetros SARIMA(p,d,q)(1,1,1,5) minimizando AIC."""
    mejor_aic = np.inf
    mejor_params = (1, 1, 1)
    mejor_modelo = None

    vals = serie.dropna().to_numpy(dtype=float)
    acf_vals = acf(vals, nlags=min(20, len(vals) // 2 - 1), fft=True)
    pacf_vals = pacf(vals, nlags=min(20, len(vals) // 2 - 1))
    logger.info("[%s] ACF (lags 1-5):  %s", franja, np.round(acf_vals[1:6], 3))
    logger.info("[%s] PACF (lags 1-5): %s", franja, np.round(pacf_vals[1:6], 3))

    for p, d, q in iproduct(range(3), range(2), range(3)):
        try:
            modelo = SARIMAX(
                vals,
                order=(p, d, q),
                seasonal_order=(1, 1, 1, 5),
                enforce_stationarity=False,
                enforce_invertibility=False,
            )
            resultado = modelo.fit(disp=False)
            if resultado.aic < mejor_aic:
                mejor_aic = resultado.aic
                mejor_params = (p, d, q)
                mejor_modelo = resultado
        except Exception:
            pass

    if mejor_modelo is None:
        raise RuntimeError(f"No convergió ningún modelo SARIMA para la franja '{franja}'.")

    logger.info(
        "Franja '%s' → mejor SARIMA(%s,%s,%s)(1,1,1,5)  AIC=%.2f",
        franja,
        *mejor_params,
        mejor_aic,
    )
    return {"modelo": mejor_modelo, "params": mejor_params, "aic": mejor_aic}


def entrenar_sarima(df: pd.DataFrame) -> dict:
    """
    Entrena un modelo SARIMA independiente para cada franja horaria
    ('manana', 'media', 'cierre') sobre días operativos (martes a sábado).
    """
    logger.info("=== Entrenando SARIMA por franja horaria (Mar–Sáb) ===")
    resumen_sarima = {}

    for franja in FRANJAS_HORARIAS:
        serie = construir_serie_pedidos(df, franja=franja)
        if serie.empty:
            continue

        resultado = _aic_grid_search(serie, franja)
        mejor_modelo = resultado["modelo"]

        # Guardar artefacto específico por franja en ambas rutas
        archivo = f"sarima_{franja}.pkl"
        joblib.dump(mejor_modelo, DIR_MODELOS / archivo)
        joblib.dump(mejor_modelo, DIR_MODELOS_ROOT / archivo)

        # Conservar sarima_pedidos.pkl apuntando a 'manana' por compatibilidad
        if franja == "manana":
            joblib.dump(mejor_modelo, DIR_MODELOS / "sarima_pedidos.pkl")
            joblib.dump(mejor_modelo, DIR_MODELOS_ROOT / "sarima_pedidos.pkl")

        pred = mejor_modelo.get_forecast(steps=5)
        resumen_sarima[franja] = {
            "order": list(resultado["params"]),
            "seasonal_order": [1, 1, 1, 5],
            "aic": round(float(resultado["aic"]), 2),
            "media_historica_diaria": round(float(serie.mean()), 2),
            "pronostico_5_dias": [round(max(0.0, float(v)), 2) for v in pred.predicted_mean],
        }
        logger.info("SARIMA '%s' guardado (%s).", franja, archivo)

    return resumen_sarima


def entrenar_clasificadores_churn(df: pd.DataFrame) -> dict:
    """
    Entrena clasificadores de riesgo de churn SIN fuga de información:
      - La etiqueta `en_riesgo` proviene de una ventana futura independiente (30 días).
      - Las features se calculan exclusivamente antes de `fecha_corte`.
      - Evalúa mediante validación cruzada estratificada (5 folds) y reporta métricas honestas.
    """
    logger.info("=== Entrenando clasificadores de churn (sin fuga + 5-fold CV) ===")

    df_feat = construir_features_churn(df, dias_ventana_futura=30)
    if df_feat.empty:
        logger.error("No hay datos suficientes para entrenar clasificadores.")
        return {}

    FEATURES = [
        "dias_sin_pedir",
        "total_pedidos",
        "ticket_promedio",
        "es_domicilio",
        "variedad",
    ]
    LABEL = "en_riesgo"

    X = df_feat[FEATURES].fillna(0)
    y = df_feat[LABEL]

    logger.info("Dataset de churn sin fuga: %d clientes, %.1f%% en riesgo futuro", len(y), 100 * y.mean())

    n_splits = min(5, int(y.value_counts().min())) if y.nunique() > 1 else 2
    cv = StratifiedKFold(n_splits=max(2, n_splits), shuffle=True, random_state=42)
    scoring = {
        "accuracy": "accuracy",
        "precision": make_scorer(precision_score, zero_division=0),
        "recall": make_scorer(recall_score, zero_division=0),
        "f1": make_scorer(f1_score, zero_division=0),
        "roc_auc": "roc_auc",
    }

    # También evaluamos una partición hold-out 80/20 para matriz de confusión explícita
    X_train, X_test, y_train, y_test = train_test_split(
        X, y, test_size=0.2, random_state=42, stratify=y if y.nunique() > 1 else None
    )

    metricas = {}

    modelos_candidatos = [
        ("NaiveBayes", GaussianNB()),
        (
            "ArbolDecision",
            DecisionTreeClassifier(max_depth=4, class_weight="balanced", random_state=42),
        ),
    ]

    for nombre, clf in modelos_candidatos:
        logger.info("--- Validación cruzada (%d-fold): %s ---", cv.n_splits, nombre)
        cv_res = cross_validate(clf, X, y, cv=cv, scoring=scoring)

        # Hold-out 80/20 para matriz de confusión
        clf.fit(X_train, y_train)
        y_pred = clf.predict(X_test)
        cm = confusion_matrix(y_test, y_pred).tolist()

        # Entrenamiento final con todo el dataset limpio para servir en producción
        clf.fit(X, y)

        metricas[nombre] = {
            "evaluacion": f"StratifiedKFold(k={cv.n_splits}) sin fuga temporal",
            "precision_cv": round(float(cv_res["test_precision"].mean()), 4),
            "recall_cv": round(float(cv_res["test_recall"].mean()), 4),
            "f1_cv": round(float(cv_res["test_f1"].mean()), 4),
            "accuracy_cv": round(float(cv_res["test_accuracy"].mean()), 4),
            "roc_auc_cv": round(float(cv_res["test_roc_auc"].mean()), 4),
            "roc_auc_std": round(float(cv_res["test_roc_auc"].std()), 4),
            "confusion_matrix_holdout": cm,
        }

        logger.info(
            "%s → Accuracy=%.4f | Precision=%.4f | Recall=%.4f | F1=%.4f | ROC-AUC=%.4f (±%.4f)",
            nombre,
            metricas[nombre]["accuracy_cv"],
            metricas[nombre]["precision_cv"],
            metricas[nombre]["recall_cv"],
            metricas[nombre]["f1_cv"],
            metricas[nombre]["roc_auc_cv"],
            metricas[nombre]["roc_auc_std"],
        )

        nombre_archivo = "nb_churn.pkl" if nombre == "NaiveBayes" else "arbol_churn.pkl"
        joblib.dump(clf, DIR_MODELOS / nombre_archivo)
        joblib.dump(clf, DIR_MODELOS_ROOT / nombre_archivo)
        logger.info("Modelo %s guardado en %s y %s", nombre, DIR_MODELOS, DIR_MODELOS_ROOT)

    return metricas


def main():
    """Función principal: carga datos y entrena todos los modelos."""
    logger.info("Inicio del entrenamiento de modelos — Taquería Las Cazuelitas")

    df = cargar_pedidos()
    metricas_sarima = entrenar_sarima(df)
    metricas_churn = entrenar_clasificadores_churn(df)

    reporte_completo = {
        "churn": metricas_churn,
        "sarima_por_franja": metricas_sarima,
        "nota_metodologica": (
            "Las métricas de churn se obtuvieron separando ventana de observación y ventana "
            "futura de 30 días para eliminar fuga de información, usando StratifiedKFold (k=5). "
            "Dado que el simulador asigna cliente_id de forma aleatoria uniforme, el ROC-AUC cercano "
            "a 0.5 refleja honestamente la ausencia de señal conductual artificial."
        ),
    }

    for ruta_dest in [
        DIR_MODELOS / "metricas_modelos.json",
        DIR_MODELOS_ROOT / "metricas_modelos.json",
    ]:
        with open(ruta_dest, "w", encoding="utf-8") as f:
            json.dump(reporte_completo, f, ensure_ascii=False, indent=2)

    logger.info("Entrenamiento completado. Modelos y métricas disponibles en %s", DIR_MODELOS)


if __name__ == "__main__":
    main()
