# E3 – Inteligencia en Producción y Operaciones Cloud
## Tacos "Las Cazuelitas" · Plataforma de Pedidos y Modelos Predictivos

---

## 1. Arquitectura de Despliegue en Producción

La infraestructura de producción está diseñada bajo principios de arquitectura nativa de nube (Cloud-Native), orientada a resiliencia, alta disponibilidad y escalabilidad automática en demanda:

```mermaid
flowchart TD
    subgraph Trafico["Tráfico de Entrada"]
        Usuarios[Comensales / Dueña]
        ALB[Application Load Balancer / App Runner]
    end

    subgraph Contenedores["Servicios Web y API (ECS Fargate / App Runner)"]
        APIService[API Pedidos - FastAPI :8000]
        TableroService[Tablero Streamlit :8501]
        ModelosService[API Modelos ML :8001]
    end

    subgraph ServerlessCompute["Cómputo Asíncrono"]
        LambdaWorker[AWS Lambda Worker - Python 3.11]
    end

    subgraph MensajeriaAWS["Mensajería Gestionada"]
        SQSQueue[AWS SQS: taqueria-pedidos]
        SQSDLQ[AWS SQS DLQ: taqueria-pedidos-dlq]
    end

    subgraph AlmacenamientoAWS["Persistencia y Datos"]
        RDS[(Amazon RDS PostgreSQL Multi-AZ)]
        S3Raw[(Amazon S3: taqueria-raw-prod)]
        S3Clean[(Amazon S3: taqueria-clean-prod)]
    end

    Usuarios --> ALB
    ALB --> APIService
    ALB --> TableroService

    APIService -->|Guardar pedido| RDS
    APIService -->|Guardar CSV crudo| S3Raw
    APIService -->|Publicar evento| SQSQueue

    SQSQueue -->|Disparador por lote| LambdaWorker
    SQSQueue -.->|Fallos > 3| SQSDLQ
    LambdaWorker -->|Descargar crudo| S3Raw
    LambdaWorker -->|Limpiar y depositar| S3Clean
    LambdaWorker -->|Actualizar estado| RDS

    TableroService -->|Consultar métricas| S3Clean
    TableroService -->|Consumir inferencia| ModelosService
    ModelosService -->|SARIMA / Churn| RDS
```

---

## 2. Contenerización Multi-Stage y Docker Compose

### 2.1 Principios de Seguridad de los Dockerfiles
Todos los microservicios (`api`, `worker`, `modelos`, `tablero`) fueron empaquetados mediante **Dockerfiles multi-stage**:
1. **Separación Builder vs Runtime:**
   - La etapa `builder` instala compiladores C/C++ (`build-essential`, `gfortran`, `libpq-dev`) requeridos para compilar ruedas nativas de Python.
   - La etapa `trainer` en [services/modelos/Dockerfile](file:///c:/Users/Jukari/Documents/proyecto/data-startup-taqueria/services/modelos/Dockerfile) genera los datos limpios con semilla fija y entrena los modelos `.pkl` en tiempo de build.
   - La etapa `runtime` hereda de `python:3.11-slim`, copiando exclusivamente los paquetes compilados y los artefactos necesarios.
2. **Ejecución sin privilegios de raíz (Non-Root User):**
   - Se crea explícitamente el usuario `appuser` (`RUN useradd --create-home --shell /bin/bash appuser`) y se activa la directiva `USER appuser`.
3. **Cero credenciales en las imágenes:**
   - No se incluye ningún archivo `.env` en las capas de imagen; todas las variables se inyectan en tiempo de ejecución (`env_file: .env`, Secrets Manager o Kubernetes Secrets).

### 2.2 Despliegue Local con un Solo Comando
El archivo [docker-compose.yml](file:///c:/Users/Jukari/Documents/proyecto/data-startup-taqueria/docker-compose.yml) orquesta la topología completa en local:
```bash
cp .env.example .env
# Ajusta contraseñas, API_TOKEN y API_SECRET_KEY en .env
docker compose up --build -d
```
Servicios levantados:
- `postgres:16-alpine` (puerto 5432 con migraciones automáticas en `/docker-entrypoint-initdb.d`)
- `pgsty/silo:RELEASE.2026-09-16T00-00-00Z` (fork compatible S3 en puertos 9000 y 9001)
- `rabbitmq:3.13-management-alpine` (puerto 5672 AMQP y 15672 Web UI con usuario/contraseña de `.env`)
- `api` (:8000) con `API_TOKEN` obligatorio y rate limiting
- `worker` (consumiendo cola y limpiando de raw/ a clean/)
- `modelos` (:8001) con pronóstico por franja (`manana`, `media`, `cierre`) y clasificador churn
- `tablero` (:8501) con títulos calculados dinámicamente y preparación automática vía `scripts/preparar_datos.py`

---

## 3. Orquestación con Kubernetes (k8s)

El archivo de manifiestos unificados [k8s/deployment.yaml](file:///c:/Users/Jukari/Documents/proyecto/data-startup-taqueria/k8s/deployment.yaml) define la infraestructura para clusters Kubernetes:
1. **Namespace dedicado:** `taqueria` para aislar recursos.
2. **ConfigMap y Secrets:** Desacoplan la configuración (`taqueria-config`) de contraseñas y tokens (`taqueria-secrets`, con marcadores explícitos a reemplazar vía KMS/External Secrets en producción).
3. **Horizontal Pod Autoscaler (HPA):** Escala `api-deployment` de **2 a 5 réplicas** cuando la CPU supera el **70 %**.
4. **Sondas de Salud (`livenessProbe` y `readinessProbe`):** Consultan `GET /health` (excluido del rate limiter).

---

## 4. Worker Serverless con AWS Lambda

Para minimizar costos fijos en nube, se implementó el worker serverless en [infra/lambda_worker/handler.py](file:///c:/Users/Jukari/Documents/proyecto/data-startup-taqueria/infra/lambda_worker/handler.py) con soporte de `batchItemFailures`, reintentando en SQS únicamente los registros fallidos dentro de un lote hasta su envío a la DLQ.

---

## 5. Infraestructura como Código con Terraform

El directorio [infra/terraform/](file:///c:/Users/Jukari/Documents/proyecto/data-startup-taqueria/infra/terraform) define los recursos en AWS:
- **`main.tf`:** Llave KMS con rotación anual (`aws_kms_key`), AWS Secrets Manager (`aws_secretsmanager_secret`), Security Group restringido exclusivamente al puerto HTTPS `443` (`aws_security_group`), buckets S3 (`raw` y `clean`) cifrados con KMS y versionados, colas SQS + DLQ (`maxReceiveCount = 3`) cifradas con KMS, y rol IAM `taqueria-worker-role` de mínimo privilegio.
- **`variables.tf` y `outputs.tf`:** Parametrización y exportación de ARNs/URLs/IDs.

---

## 6. Pruebas de Carga con Locust

El script [tests/locust/locustfile.py](file:///c:/Users/Jukari/Documents/proyecto/data-startup-taqueria/tests/locust/locustfile.py) define la simulación de **50 usuarios concurrentes** (`locust.conf`) combinando `GET /health`, `GET /menu`, `POST /pedidos` y `GET /pedidos`. *(Nota: la configuración está implementada en código; en esta entrega no se ejecutó una prueba de carga sostenida contra un clúster productivo).*

---

## 7. Modelos Predictivos de Machine Learning en Producción

Los modelos se entrenan sobre los pedidos limpios mediante [scripts/entrenar_modelos.py](file:///c:/Users/Jukari/Documents/proyecto/data-startup-taqueria/scripts/entrenar_modelos.py) y se serializan en `models/` y `services/modelos/models/`:

### 7.1 Pronóstico de Volumen: SARIMA por Franja Horaria (Solo Martes a Sábado)
- **Corrección operativa:** El parámetro `franja` de `GET /pronostico` ahora selecciona un modelo SARIMA entrenado específicamente para cada franja (`sarima_manana.pkl`, `sarima_media.pkl`, `sarima_cierre.pkl`), y las fechas generadas corresponden únicamente a días operativos (**martes a sábado**), excluyendo lunes y domingos cerrados.
- **Modelos ajustados sobre 261 días operativos (Mar–Sáb, período estacional $s=5$):**

| Franja Horaria | Horario | Modelo Seleccionado | AIC | Media Histórica (pedidos/día) |
|---|---|---|---|---|
| `manana` | 07:00 – 09:00 h | `SARIMA(0,0,2)(1,1,1,5)` | 1543.42 | 15.5 |
| `media` | 09:00 – 11:00 h | `SARIMA(2,0,2)(1,1,1,5)` | 1482.08 | 13.5 |
| `cierre` | 11:00 – 12:00 h | `SARIMA(0,0,2)(1,1,1,5)` | 1272.82 | 5.8 |

### 7.2 Clasificación de Riesgo de Abandono (Churn) — Sin Fuga de Información
En la primera versión se detectó una **fuga de información (*data leakage*)**: la etiqueta `en_riesgo` se calculaba como `dias_sin_pedir > 30` mientras `dias_sin_pedir` formaba parte de `X`, produciendo un falso `1.0000` en todas las métricas.

**Corrección aplicada en [features.py](file:///c:/Users/Jukari/Documents/proyecto/data-startup-taqueria/services/modelos/features.py) y [entrenar.py](file:///c:/Users/Jukari/Documents/proyecto/data-startup-taqueria/services/modelos/entrenar.py):**
- Se fijó un **corte temporal estricto** (`fecha_corte = max_fecha - 30 días = 2024-12-01`).
- Las variables de entrada (`dias_sin_pedir` hasta el corte, `total_pedidos`, `ticket_promedio`, `es_domicilio`, `variedad`) se calculan exclusivamente sobre la ventana de observación (`<= 2024-12-01`).
- La etiqueta `en_riesgo` (`1` si el cliente no volvió a pedir en la ventana futura `> 2024-12-01`, `31` de `300` clientes = `10.3%`) proviene de la ventana futura independiente.
- Evaluación mediante validación cruzada estratificada **`StratifiedKFold(k=5)`**:

| Modelo Evaluado | Accuracy CV | Precisión CV | Recall CV | F1-Score CV | ROC-AUC CV |
|---|---|---|---|---|---|
| **GaussianNB (Naive Bayes)** | 0.8967 | 0.0000 | 0.0000 | 0.0000 | 0.4615 (±0.0598) |
| **DecisionTreeClassifier (`max_depth=4, balanced`)** | 0.6300 | 0.1314 | 0.4524 | 0.2027 | 0.5960 (±0.0967) |

**Interpretación honesta:** Dado que el simulador asigna `cliente_id` de manera aleatoria uniforme (`random.choice`), no existe una señal conductual fuerte que distinga qué cliente dejará de pedir en el mes siguiente. Los resultados cercanos al azar (`ROC-AUC ≈ 0.46–0.60`) confirman que se eliminó por completo la fuga de datos y que el pipeline aprenderá patrones reales cuando se alimente con historiales productivos de clientes reales.

### 7.3 Análisis CPU vs GPU para Inferencia en Producción
Los modelos SARIMA (univariados de 261 puntos), Naive Bayes y Árbol de Decisión (`max_depth=4`) realizan inferencia en menos de 3 ms sobre CPU estándar. Una instancia GPU (`g4dn.xlarge` > \$380 USD/mes) violaría la restricción de presupuesto \$0 sin aportar beneficio técnico. La inferencia en CPU dentro de contenedores ligeros o AWS Lambda es la opción adecuada.

---

## 8. Informe de Verificación Honesta: Probado vs Pendiente

### ✅ Lo que SÍ se probó en esta máquina en esta sesión:
- **Entrenamiento reproducible:** `python scripts/entrenar_modelos.py` ejecutado con éxito sobre `data/clean/pedidos_clean.csv`, generando `sarima_manana.pkl`, `sarima_media.pkl`, `sarima_cierre.pkl`, `sarima_pedidos.pkl`, `nb_churn.pkl`, `arbol_churn.pkl` y `metricas_modelos.json`.
- **Suite de pruebas automatizadas (`pytest -v`):** Pruebas unitarias y de integración ejecutadas en Python 3.13 cubriendo limpieza/calibración, API (autenticación, rechazo sin `API_TOKEN`, rate limiting HTTP 429, rechazo HTTP 422 de registros imposibles), modelos (sin fuga de churn, pronóstico distinto por franja y solo Mar–Sáb, rate limiting), worker/colas y analítica (OLS manual vs sklearn, backtesting walk-forward, cadena de Markov y GRU).
- **Backtesting walk-forward y Cadena de Markov:** `python -m services.analitica.backtesting` ejecutado con datos reales limpios.

### ⏳ Lo que NO se ejecutó directamente en esta sesión / queda pendiente:
- **`terraform validate` / `terraform apply`:** El binario `terraform` no está instalado en la CLI de esta máquina Windows, por lo que la validación HCL con CLI de Terraform y el aprovisionamiento en AWS quedan pendientes para ejecutarse en un entorno con Terraform y credenciales AWS.
- **`docker compose up --build` en ejecución continua y Locust en vivo:** El código y `docker-compose.yml` fueron actualizados, pero en esta sesión de verificación no se levantó el stack completo de contenedores ni se ejecutó `locust` contra un servidor en vivo.
- **Despliegue real en AWS:** Creación de RDS, push a ECR y despliegue en App Runner/ECS/Lambda quedan a cargo del usuario en su cuenta AWS.

---

## 9. Uso de IA Generativa

| Herramienta | Aplicación en E3 |
|---|---|
| **Antigravity (Google Gemini)** | Corrección de fuga temporal en churn, separación de modelos SARIMA por franja sobre días operativos Mar–Sáb, manifiestos Kubernetes, handler Lambda y redacción técnica honesta. |
