"""
Dashboard.py
============
Tablero Streamlit para "Las Cazuelitas" – Tacos, Tecomán, Colima.
Muestra KPIs, 6 gráficas interactivas con títulos calculados dinámicamente
sobre los datos filtrados y recomendaciones de negocio para Doña Rocío de la Cruz.
"""

import io
import math
import os

import numpy as np
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

# ── Configuración de la página ────────────────────────────────────────────────
st.set_page_config(
    page_title="Las Cazuelitas – Tablero",
    page_icon="🌮",
    layout="wide",
)

# ── Ruta local de respaldo ────────────────────────────────────────────────────
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOCAL_CLEAN = os.path.join(BASE_DIR, "..", "..", "data", "clean", "pedidos_clean.csv")


# ══════════════════════════════════════════════════════════════════════════════
# CARGA DE DATOS
# ══════════════════════════════════════════════════════════════════════════════

@st.cache_data(ttl=300)
def cargar_datos() -> pd.DataFrame:
    """
    Intenta leer el CSV limpio desde MinIO (S3).
    Si falla por cualquier motivo, cae al archivo local y muestra aviso.
    """
    endpoint = os.getenv("MINIO_ENDPOINT", "")
    access_key = os.getenv("MINIO_ACCESS_KEY", "")
    secret_key = os.getenv("MINIO_SECRET_KEY", "")
    bucket = os.getenv("MINIO_BUCKET_CLEAN", "taqueria-clean")
    clave_s3 = "clean/pedidos_clean.csv"

    if endpoint and access_key and secret_key:
        try:
            import boto3
            from botocore.client import Config

            s3 = boto3.client(
                "s3",
                endpoint_url=endpoint,
                aws_access_key_id=access_key,
                aws_secret_access_key=secret_key,
                config=Config(signature_version="s3v4"),
            )
            obj = s3.get_object(Bucket=bucket, Key=clave_s3)
            contenido = obj["Body"].read()
            df = pd.read_csv(io.BytesIO(contenido), encoding="utf-8")
            st.sidebar.success("✅ Datos cargados desde MinIO")
            return df
        except Exception as e:
            st.warning(
                f"⚠️ No se pudo conectar a MinIO ({e}). "
                "Usando archivo local como respaldo."
            )

    if os.path.exists(LOCAL_CLEAN):
        df = pd.read_csv(LOCAL_CLEAN, encoding="utf-8")
        st.sidebar.info("📂 Datos cargados desde archivo local")
        return df

    st.error("❌ No se encontró ninguna fuente de datos. Ejecuta scripts/preparar_datos.py primero.")
    st.stop()


df_raw = cargar_datos()

# ── Parsear fecha_hora si no viene parseada ───────────────────────────────────
df_raw["fecha_hora"] = pd.to_datetime(df_raw["fecha_hora"], errors="coerce")
df_raw = df_raw.dropna(subset=["fecha_hora"])
if "hora" not in df_raw.columns:
    df_raw["hora"] = df_raw["fecha_hora"].dt.hour
if "dia_semana" not in df_raw.columns:
    dias_es = {
        0: "lunes",
        1: "martes",
        2: "miércoles",
        3: "jueves",
        4: "viernes",
        5: "sábado",
        6: "domingo",
    }
    df_raw["dia_semana"] = df_raw["fecha_hora"].dt.dayofweek.map(dias_es)

# ══════════════════════════════════════════════════════════════════════════════
# SIDEBAR – Filtros
# ══════════════════════════════════════════════════════════════════════════════

st.sidebar.header("🔍 Filtros")

fecha_min = df_raw["fecha_hora"].dt.date.min()
fecha_max = df_raw["fecha_hora"].dt.date.max()
rango_fechas = st.sidebar.date_input(
    "Periodo",
    value=(fecha_min, fecha_max),
    min_value=fecha_min,
    max_value=fecha_max,
)

tipos_disponibles = ["Todos"] + sorted(df_raw["tipo_entrega"].dropna().unique().tolist())
tipo_sel = st.sidebar.selectbox("Tipo de entrega", tipos_disponibles)

categorias_disp = ["Todas"] + sorted(df_raw["categoria"].dropna().unique().tolist())
cat_sel = st.sidebar.selectbox("Categoría", categorias_disp)

# ── Aplicar filtros ───────────────────────────────────────────────────────────
df = df_raw.copy()

if len(rango_fechas) == 2:
    fecha_inicio, fecha_fin = rango_fechas
    df = df[(df["fecha_hora"].dt.date >= fecha_inicio) & (df["fecha_hora"].dt.date <= fecha_fin)]

if tipo_sel != "Todos":
    df = df[df["tipo_entrega"] == tipo_sel]

if cat_sel != "Todas":
    df = df[df["categoria"] == cat_sel]

# ══════════════════════════════════════════════════════════════════════════════
# CABECERA
# ══════════════════════════════════════════════════════════════════════════════

st.title("🌮 Las Cazuelitas – Tablero de Pedidos")
st.caption("Tecomán, Colima · Dueña: Doña Rocío de la Cruz · Horario operativo: Mar–Sáb 7:00–12:00 h")
st.divider()

if df.empty:
    st.warning("No hay registros que coincidan con los filtros seleccionados.")
    st.stop()

# ══════════════════════════════════════════════════════════════════════════════
# KPIs
# ══════════════════════════════════════════════════════════════════════════════

col1, col2, col3, col4 = st.columns(4)

total_ventas = float(df["total"].sum())
col1.metric("💰 Ventas totales", f"${total_ventas:,.2f} MXN")

ticket_por_pedido = df.groupby("pedido_id")["total"].sum()
ticket_prom = float(ticket_por_pedido.mean()) if not ticket_por_pedido.empty else 0.0
n_pedidos_totales = int(df["pedido_id"].nunique())
col2.metric(
    "🧾 Ticket promedio",
    f"${ticket_prom:,.2f} MXN",
    help=f"Basado en {n_pedidos_totales:,} pedidos únicos",
)

guisados_df = df[df["categoria"] == "guisado"]
if not guisados_df.empty:
    guisado_estrella = str(guisados_df.groupby("producto")["total"].sum().idxmax())
else:
    guisado_estrella = "N/D"
col3.metric("⭐ Guisado estrella", guisado_estrella)

hoy = df["fecha_hora"].dt.date.max()
semana_actual_start = hoy - pd.Timedelta(days=6)
semana_ant_start = semana_actual_start - pd.Timedelta(days=7)
semana_ant_end = semana_actual_start - pd.Timedelta(days=1)

ventas_actual = float(df[df["fecha_hora"].dt.date >= semana_actual_start]["total"].sum())
ventas_ant = float(
    df[
        (df["fecha_hora"].dt.date >= semana_ant_start)
        & (df["fecha_hora"].dt.date <= semana_ant_end)
    ]["total"].sum()
)

if ventas_ant > 0:
    variacion = ((ventas_actual - ventas_ant) / ventas_ant) * 100
    col4.metric("📈 Variación sem. anterior", f"{variacion:+.1f} %")
else:
    col4.metric("📈 Variación sem. anterior", "N/D")

st.divider()

# ══════════════════════════════════════════════════════════════════════════════
# GRÁFICAS (Todos los títulos calculan sus cifras directamente de `df`)
# ══════════════════════════════════════════════════════════════════════════════

ventas_diarias = (
    df.groupby(df["fecha_hora"].dt.date)["total"]
    .sum()
    .reset_index()
    .rename(columns={"fecha_hora": "fecha", "total": "ventas"})
    .sort_values("fecha")
)
ventas_diarias["rolling_7d"] = ventas_diarias["ventas"].rolling(window=7, min_periods=1).mean()

pedidos_diarios_df = (
    df.assign(
        fecha=df["fecha_hora"].dt.date,
        es_quincena_calc=df["fecha_hora"].dt.day.isin([1, 15, 16, 30]),
    )
    .groupby("fecha")
    .agg(pedidos_unicos=("pedido_id", "nunique"), es_quincena=("es_quincena_calc", "first"))
    .reset_index()
)

# ────────────────────────────────────────────────────────────────────────────
# Gráfica a: Tendencia de ventas diarias (rolling 7d)
# ────────────────────────────────────────────────────────────────────────────
prom_quincena = float(
    pedidos_diarios_df.loc[pedidos_diarios_df["es_quincena"], "pedidos_unicos"].mean()
) if pedidos_diarios_df["es_quincena"].any() else 0.0
prom_normal = float(
    pedidos_diarios_df.loc[~pedidos_diarios_df["es_quincena"], "pedidos_unicos"].mean()
) if (~pedidos_diarios_df["es_quincena"]).any() else 0.0

st.subheader(
    f"📈 a) Tendencia de ventas – {prom_quincena:.1f} pedidos/día en quincena "
    f"vs {prom_normal:.1f} en día normal"
)

fig_lineas = go.Figure()
fig_lineas.add_trace(
    go.Scatter(
        x=ventas_diarias["fecha"],
        y=ventas_diarias["ventas"],
        name="Ventas diarias ($MXN)",
        line=dict(color="#A8DADC", width=1),
        opacity=0.65,
    )
)
fig_lineas.add_trace(
    go.Scatter(
        x=ventas_diarias["fecha"],
        y=ventas_diarias["rolling_7d"],
        name="Media móvil 7 días",
        line=dict(color="#E63946", width=2.5),
    )
)
fig_lineas.update_layout(
    xaxis_title="Fecha",
    yaxis_title="Ventas ($MXN)",
    legend=dict(orientation="h"),
    hovermode="x unified",
)
st.plotly_chart(fig_lineas, use_container_width=True)
st.caption(
    f"Cálculo sobre el periodo filtrado: promedio de {prom_quincena:.1f} pedidos únicos en días "
    f"de quincena (1, 15, 16, 30) frente a {prom_normal:.1f} en días normales."
)

# ────────────────────────────────────────────────────────────────────────────
# Gráfica b: Histograma del ticket por pedido (regla de Sturges)
# ────────────────────────────────────────────────────────────────────────────
p25, p75 = ticket_por_pedido.quantile([0.25, 0.75])
st.subheader(f"🧾 b) La mitad de los pedidos cuesta entre ${p25:,.0f} y ${p75:,.0f} MXN")

n_pedidos = len(ticket_por_pedido)
n_bins_sturges = max(5, math.ceil(math.log2(n_pedidos) + 1)) if n_pedidos > 0 else 10

fig_hist = px.histogram(
    ticket_por_pedido.reset_index(),
    x="total",
    nbins=n_bins_sturges,
    labels={"total": "Ticket total por pedido ($MXN)"},
    color_discrete_sequence=["#457B9D"],
)
fig_hist.update_layout(yaxis_title="Número de pedidos únicos", bargap=0.05)
st.plotly_chart(fig_hist, use_container_width=True)
st.caption(
    f"Intervalos calculados con la regla de Sturges: k = ⌈log₂({n_pedidos:,}) + 1⌉ = {n_bins_sturges}. "
    f"Ticket mediano: ${ticket_por_pedido.median():,.2f} MXN."
)

# ────────────────────────────────────────────────────────────────────────────
# Gráfica c: Mapa de calor día de semana × hora (conteo por pedido_id único)
# ────────────────────────────────────────────────────────────────────────────
orden_dias = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
calor = df.groupby(["dia_semana", "hora"])["pedido_id"].nunique().reset_index(name="pedidos")

pedidos_unicos_hora = df.drop_duplicates(subset=["pedido_id"])
pct_matutino = (
    float(((pedidos_unicos_hora["hora"] >= 7) & (pedidos_unicos_hora["hora"] < 10)).mean() * 100)
    if not pedidos_unicos_hora.empty
    else 0.0
)
if not calor.empty:
    fila_pico = calor.loc[calor["pedidos"].idxmax()]
    dia_pico = str(fila_pico["dia_semana"])
    hora_pico = int(fila_pico["hora"])
    max_ped_celda = int(fila_pico["pedidos"])
else:
    dia_pico, hora_pico, max_ped_celda = "N/D", 0, 0

st.subheader(
    f"🗓️ c) Pedidos únicos por día y hora – Pico el {dia_pico} a las {hora_pico}:00 h "
    f"({pct_matutino:.1f}% entre 7–10 h)"
)

calor["dia_semana"] = pd.Categorical(calor["dia_semana"], categories=orden_dias, ordered=True)
calor_pivot = calor.pivot_table(
    index="dia_semana", columns="hora", values="pedidos", aggfunc="sum", observed=False
).fillna(0)

fig_calor = px.imshow(
    calor_pivot,
    labels=dict(x="Hora del día (7–12 h)", y="Día de la semana", color="Pedidos únicos"),
    color_continuous_scale="YlOrRd",
    aspect="auto",
)
fig_calor.update_layout(xaxis=dict(tickmode="linear", tick0=7, dtick=1))
st.plotly_chart(fig_calor, use_container_width=True)
st.caption(
    f"Máxima concentración observada: {max_ped_celda:,} pedidos únicos acumulados el {dia_pico} "
    f"de {hora_pico}:00 a {hora_pico + 1}:00 h."
)

# ────────────────────────────────────────────────────────────────────────────
# Gráfica d: Dispersión cantidad vs hora, por tipo_entrega
# ────────────────────────────────────────────────────────────────────────────
dist_entrega = (
    df.drop_duplicates(subset=["pedido_id"])["tipo_entrega"]
    .value_counts(normalize=True)
    .mul(100)
)
pct_aqui = float(dist_entrega.get("aqui", 0.0))
pct_dom = float(dist_entrega.get("domicilio", 0.0))
pct_llevar = float(dist_entrega.get("llevar", 0.0))

st.subheader(
    f"🚀 d) Modalidad de entrega – Comer aquí ({pct_aqui:.1f}%), "
    f"Domicilio ({pct_dom:.1f}%) y Llevar ({pct_llevar:.1f}%)"
)

fig_disp = px.scatter(
    df.sample(min(2000, len(df)), random_state=42),
    x="hora",
    y="cantidad",
    color="tipo_entrega",
    labels={
        "hora": "Hora del día",
        "cantidad": "Cantidad de tacos/bebidas",
        "tipo_entrega": "Entrega",
    },
    opacity=0.55,
    color_discrete_map={"llevar": "#2A9D8F", "aqui": "#E9C46A", "domicilio": "#E76F51"},
)
fig_disp.update_layout(xaxis=dict(tickmode="linear", tick0=7, dtick=1))
st.plotly_chart(fig_disp, use_container_width=True)
st.caption(
    f"Distribución real de pedidos únicos filtrados: {pct_aqui:.1f}% en mesa, "
    f"{pct_dom:.1f}% a domicilio y {pct_llevar:.1f}% para llevar."
)

# ────────────────────────────────────────────────────────────────────────────
# Gráfica e: Análisis espectral FFT – periodicidad de pedidos únicos
# ────────────────────────────────────────────────────────────────────────────
serie_diaria = (
    df.groupby(df["fecha_hora"].dt.date)["pedido_id"]
    .nunique()
    .reset_index(name="n_pedidos")
    .set_index("fecha_hora")
    .asfreq("D", fill_value=0)["n_pedidos"]
)

n_fft = len(serie_diaria)
if n_fft > 10:
    yf = np.fft.rfft(serie_diaria.values - serie_diaria.mean())
    xf = np.fft.rfftfreq(n_fft, d=1)
    amplitudes = np.abs(yf)

    xf_plot = xf[1:]
    amp_plot = amplitudes[1:]
    periodos_plot = 1.0 / xf_plot

    mascara_ciclos = (periodos_plot >= 2) & (periodos_plot <= 31)
    idx_dom = int(np.argmax(np.where(mascara_ciclos, amp_plot, 0)))
    periodo_dom = float(round(periodos_plot[idx_dom], 1))

    st.subheader(f"🔁 e) Ciclos de demanda (FFT) – Periodo dominante de {periodo_dom:.1f} días/ciclo")

    fig_fft = go.Figure()
    fig_fft.add_trace(
        go.Scatter(
            x=periodos_plot,
            y=amp_plot,
            mode="lines",
            name="Amplitud espectral",
            line=dict(color="#6A4C93", width=2),
        )
    )
    fig_fft.add_vline(
        x=7, line_dash="dash", line_color="#E76F51", annotation_text="7d", annotation_position="top"
    )
    fig_fft.add_vline(
        x=15, line_dash="dash", line_color="#2A9D8F", annotation_text="15d", annotation_position="top"
    )

    fig_fft.update_layout(
        xaxis_title="Periodo (días por ciclo)",
        yaxis_title="Amplitud",
        xaxis=dict(range=[1, 45]),
    )
    st.plotly_chart(fig_fft, use_container_width=True)
    st.caption(
        f"Análisis de Fourier sobre {n_fft} días calendario: la frecuencia de mayor amplitud "
        f"corresponde a un ciclo de {periodo_dom:.1f} días."
    )
else:
    st.subheader(f"🔁 e) Ciclos de demanda (FFT) – Solo {n_fft} días disponibles (se requieren > 10)")

# ────────────────────────────────────────────────────────────────────────────
# Gráfica f: Top 5 productos por ingreso total
# ────────────────────────────────────────────────────────────────────────────
top5 = (
    df.groupby("producto")["total"]
    .sum()
    .nlargest(5)
    .reset_index()
    .rename(columns={"producto": "Producto", "total": "Ingreso total ($MXN)"})
    .sort_values("Ingreso total ($MXN)", ascending=True)
)

top_desc = top5.sort_values("Ingreso total ($MXN)", ascending=False).reset_index(drop=True)
prod_1 = str(top_desc.loc[0, "Producto"]) if len(top_desc) >= 1 else "N/D"
ing_1 = float(top_desc.loc[0, "Ingreso total ($MXN)"]) if len(top_desc) >= 1 else 0.0
prod_2 = str(top_desc.loc[1, "Producto"]) if len(top_desc) >= 2 else "N/D"
ing_2 = float(top_desc.loc[1, "Ingreso total ($MXN)"]) if len(top_desc) >= 2 else 0.0

guis_pre10 = guisados_df[guisados_df["hora"] < 10]
guis_post10 = guisados_df[guisados_df["hora"] >= 10]
pct_lengua_pre = (
    float((guis_pre10["producto"] == "Lengua").mean() * 100) if not guis_pre10.empty else 0.0
)
pct_lengua_post = (
    float((guis_post10["producto"] == "Lengua").mean() * 100) if not guis_post10.empty else 0.0
)

st.subheader(
    f"🏆 f) Top productos – {prod_1} (${ing_1:,.0f}) y {prod_2} (${ing_2:,.0f}); "
    f"Lengua {pct_lengua_pre:.1f}% (<10 h) vs {pct_lengua_post:.1f}% (≥10 h)"
)

fig_bar = px.bar(
    top5,
    x="Ingreso total ($MXN)",
    y="Producto",
    orientation="h",
    color="Ingreso total ($MXN)",
    color_continuous_scale="Reds",
    text="Ingreso total ($MXN)",
)
fig_bar.update_traces(texttemplate="$%{text:,.0f}", textposition="outside")
fig_bar.update_layout(showlegend=False, coloraxis_showscale=False)
st.plotly_chart(fig_bar, use_container_width=True)
st.caption(
    f"Ingresos acumulados de los 5 productos líderes y participación de Lengua antes de las 10:00 h "
    f"({pct_lengua_pre:.1f}%) frente al horario posterior ({pct_lengua_post:.1f}%)."
)

# ══════════════════════════════════════════════════════════════════════════════
# RECOMENDACIONES DE NEGOCIO PARA DOÑA ROCÍO
# ══════════════════════════════════════════════════════════════════════════════

st.divider()
st.subheader("💡 3 Recomendaciones de Negocio para Doña Rocío")

st.markdown(
    f"""
**1. 👥 Refuerza el equipo de cocina y comal en días de quincena (15, 16, 30 y 1).**
En los datos filtrados, el promedio salta de **{prom_normal:.1f}** pedidos en día normal a **{prom_quincena:.1f}** pedidos en quincena.
Tener un ayudante adicional exclusivamente esos 4 días evitará demoras de entrega y filas en comal.

**2. 🛵 Planifica el apoyo de reparto para temporada de lluvias (junio a septiembre).**
Actualmente la modalidad a domicilio representa **{pct_dom:.1f}%** de los pedidos y en lluvias crece significativamente.
Contar con un repartidor de guardia en días nublados asegurará entregas a tiempo.

**3. 🍲 Prepara una segunda cazuela de Lengua antes de las 10:00 a.m.**
La Lengua pasa de **{pct_lengua_pre:.1f}%** de participación antes de las 10:00 h a **{pct_lengua_post:.1f}%** después de las 10:00 h por agotamiento.
Escalonar una segunda porción a las 9:30 a.m. permitirá captar la demanda de 10:00 a 12:00 h.
"""
)

st.divider()
st.caption("Tacos Las Cazuelitas · Tecomán, Colima · Plataforma de Pedidos y Analítica")
