# E4 – Blindaje, Seguridad, Auditoría y Validación Avanzada
## Tacos "Las Cazuelitas" · Plataforma de Pedidos en Línea y Analítica

---

## 1. Modelo de Responsabilidad Compartida (AWS vs. Tacos "Las Cazuelitas")

La seguridad de la plataforma en la nube se rige bajo el modelo de responsabilidad compartida de AWS adaptado a nuestros servicios gestionados (`S3`, `SQS`, `RDS PostgreSQL`, `Lambda`, `App Runner / ECS`, `KMS`, `Secrets Manager`):

| Capa / Dominio | Responsabilidad de AWS (Seguridad *de* la Nube) | Responsabilidad de Las Cazuelitas (Seguridad *en* la Nube) |
|---|---|---|
| **Infraestructura física y centros de datos** | Protección física, energía, climatización, destrucción de discos y redes troncales de regiones AWS. | N/A (delegado completamente al proveedor). |
| **Red y perímetro** | Protección DDoS base (AWS Shield Standard), aislamiento físico de hipervisores y VPC. | Configurar Security Groups restrictivos (**solo puerto 443 HTTPS**), cerrar puertos administrativos (`22`, `5432`, `8000`, `8501`) a internet y habilitar TLS 1.2+. |
| **Identidad y Acceso (IAM)** | Disponibilidad del motor IAM, AWS STS y autenticación federada. | Activar **MFA en la cuenta raíz**, eliminar llaves de acceso raíz, aplicar **Mínimo Privilegio (PoLP)** en `worker-policy.json` y `deployer-policy.json`. |
| **Cómputo y Contenedores** | Parches del host subyacente en AWS Lambda, App Runner y Fargate. | Construir Dockerfiles **multi-stage** con usuario **no-root (`appuser`)**, fijar dependencias (`bcrypt==4.0.1`), aplicar **Rate Limiting** y validar entradas en FastAPI. |
| **Almacenamiento y Secretos** | Durabilidad de S3 (99.999999999%), disponibilidad de KMS y Secrets Manager. | Activar **cifrado KMS con rotación anual**, versionado en buckets S3, guardar secretos en **AWS Secrets Manager** (nunca en Git ni en código) y configurar **DLQ** en SQS. |
| **Base de datos (RDS PostgreSQL)** | Parches del motor PostgreSQL, respaldo automatizado del volumen y conmutación Multi-AZ. | Definir esquema con restricciones `CHECK` e integridad referencial, contraseñas robustas hasheadas con **bcrypt** y consultas parametrizadas anti-SQLi. |
| **Datos e Inteligencia Artificial** | Ejecución aislada de las librerías en Lambda / contenedores. | **Validación anti-envenenamiento** en `/ingesta/csv`, eliminación de *data leakage*, backtesting walk-forward frente a modelos ingenuos y monitoreo de deriva. |

---

## 2. Matriz de 8 Riesgos y Mitigaciones (Infraestructura, Datos e IA)

| ID | Categoría | Riesgo | Probabilidad | Impacto | Mitigación Implementada |
|---|---|---|---|---|---|
| **R1** | **IA / Datos** | **Envenenamiento de datos en la ingesta (`Data Poisoning`):** un atacante o archivo corrupto inyecta precios negativos, cantidades absurdas (`9999`), fechas futuras (`2099`) o fórmulas CSV (`=CMD(...)`) para distorsionar modelos SARIMA/churn y reportes. | Alta | Crítico | Validación estricta previa al Data Lake en [validacion.py](file:///c:/Users/Jukari/Documents/proyecto/data-startup-taqueria/services/pedidos/validacion.py) (usada en `/ingesta/csv` e `ingesta_csv.py`): rechaza con **HTTP 422** registros imposibles, fuera de dominio o inyecciones CSV antes de subir a `raw/`. |
| **R2** | **IA / ML** | **Deriva del modelo (*Model / Data Drift*):** cambios de hábitos (nueva competencia, cambio de precios, inclusión de nuevo guisado) degradan el pronóstico SARIMA y clasificadores churn. | Media | Alto | Backtesting walk-forward continuo contra línea base estacional (`IngenuoEstacional`), monitoreo de MAE/RMSE, separación temporal en entrenamiento y reentrenamiento reproducible (`scripts/entrenar_modelos.py`). |
| **R3** | **IA / API** | **Abuso del endpoint de inferencia y DoS:** ráfagas automatizadas contra `/pronostico`, `/clasificar` o `/auth/login` agotan CPU/memoria y elevan costos. | Alta | Alto | **Rate Limiting por IP** mediante ventana deslizante en memoria en API de Pedidos (`8000`) y API de Modelos (`8001`), devolviendo **HTTP 429** con encabezado `Retry-After` (manteniendo `/health` exento para sondas). |
| **R4** | **Secretos** | **Fuga de credenciales hardcodeadas en repositorio:** tokens escritos en scripts o valores por defecto en FastAPI permiten acceso no autorizado si se filtran en GitHub. | Alta | Crítico | Eliminación de tokens fijos en `demo_e2.sh`, `main.py` y `k8s/deployment.yaml`; arranque bloqueado (`RuntimeError`) si faltan `API_TOKEN` o `API_SECRET_KEY`; migración a **Secrets Manager + KMS** en Terraform. |
| **R5** | **Acceso / Auth** | **Suplantación o fuerza bruta en autenticación:** contraseñas débiles, comparación no segura de tokens o credenciales por defecto `guest/guest` en RabbitMQ. | Media | Crítico | Contraseñas con **bcrypt (`4.0.1`)**, JWT firmado con expiración (`60 min`), comparación en tiempo constante (`hmac.compare_digest`), y eliminación de `guest/guest` obligatorio en `cola.py` y `docker-compose.yml`. |
| **R6** | **Red y Cifrado** | **Exposición de servicios internos o datos sin cifrar:** puertos abiertos (`22`, `5432`, `9000`) o buckets S3/colas sin llave KMS administrada. | Media | Alto | Security Group en Terraform (`api_https_sg`) abierto **únicamente al puerto 443 (HTTPS)**; cifrado `aws:kms` en S3, SQS y Secrets Manager con rotación anual de llave. |
| **R7** | **Resiliencia** | **Pérdida silenciosa de pedidos ante fallos del worker:** un mensaje malformado bloquea la cola en bucle infinito o desaparece sin rastro. | Media | Alto | Máximo de **3 reintentos** con desvío automático a Dead-Letter Queue (`taqueria.pedidos.dlq` en RabbitMQ / `pedidos_dlq` en SQS) y soporte de `batchItemFailures` en AWS Lambda. |
| **R8** | **FinOps** | **Sobrecostos inesperados en AWS:** salida de capa gratuita por bucles de Lambda, GPU innecesaria o instancias grandes. | Baja | Alto | Alerta de presupuesto en AWS Budgets (`$0.01 USD`), inferencia 100 % en **CPU** (descartando GPU de `$380+/mes`), y límites de réplicas HPA (`maxReplicas: 5`). |

---

## 3. Auditoría de Seguridad: 5 Hallazgos Reales (Evidencia Antes y Después)

| # | Hallazgo Detectado | Severidad | Evidencia **Antes** | Remediación **Después** |
|---|---|---|---|---|
| **H1** | **Token de ingesta escrito en texto plano y script tolerante a fallos HTTP** en [scripts/demo_e2.sh](file:///c:/Users/Jukari/Documents/proyecto/data-startup-taqueria/scripts/demo_e2.sh) | Crítica | Línea 11: `API_TOKEN="${API_TOKEN:-token_ingesta_secreto_cazuelitas}"` y `curl -s -X POST` sin verificar código HTTP (continuaba esperando aunque la API devolviera `401`). | Se eliminó el token hardcodeado; el script exige `API_TOKEN` del entorno o `.env` y aborta de inmediato (`exit 1`) si `HTTP_CODE < 200` o `>= 300`. |
| **H2** | **Token por defecto inseguro en la API** en [services/pedidos/main.py](file:///c:/Users/Jukari/Documents/proyecto/data-startup-taqueria/services/pedidos/main.py) | Crítica | Líneas 53 y 58: `JWT_SECRET = os.getenv("API_SECRET_KEY", "CAMBIA_ESTO_EN_PRODUCCION")` y `API_TOKEN = os.getenv("API_TOKEN", "CAMBIA_ESTO_EN_PRODUCCION")`. | Función `obtener_secreto_obligatorio()` que lanza `RuntimeError` e impide arrancar la API si `API_TOKEN` o `API_SECRET_KEY` faltan o contienen placeholders; `docker-compose.yml` los inyecta obligatoriamente desde `.env`. |
| **H3** | **Credenciales por defecto `guest/guest` en RabbitMQ** en `cola.py`, `k8s/deployment.yaml` y `docker-compose.yml` | Alta | `ColaRabbitMQ` usaba fallback `"amqp://guest:guest@localhost:5672/"`, `k8s/deployment.yaml` tenía `amqp://guest:guest@rabbitmq-service:5672/` en ConfigMap público. | `ColaRabbitMQ` falla con `ValueError` si `RABBITMQ_URL` no está definida; `docker-compose.yml` exige `${RABBITMQ_USER}` y `${RABBITMQ_PASSWORD}`; `k8s/deployment.yaml` mueve `RABBITMQ_URL` al `Secret` sin `guest/guest`. |
| **H4** | **Falta de Rate Limiting y validación de registros imposibles en ingesta** | Alta | Cualquier cliente podía enviar peticiones ilimitadas a `/pedidos` o `/ingesta/csv`; la ingesta solo validaba nombres de columnas, aceptando precios `-20`, cantidades `-5` o fechas `2099-01-01`. | Middleware `RateLimiter` (HTTP 429 + `Retry-After`) en ambas APIs (`8000` y `8001`); módulo compartido `validacion.py` que bloquea registros imposibles e inyección de fórmulas CSV con HTTP 422. |
| **H5** | **Fuga de datos en Churn + Infraestructura Terraform sin KMS, Secrets Manager ni SG 443** | Media-Alta | `en_riesgo = dias_sin_pedir > 30` con `dias_sin_pedir` como feature (`1.0000` artificial); `main.tf` usaba `AES256` sin KMS, sin Secrets Manager y sin Security Group. | Corte temporal estricto + 5-fold CV en Churn; `infra/terraform/main.tf` ahora aprovisiona `aws_kms_key` rotativa, `aws_secretsmanager_secret` y `aws_security_group` restringido exclusivamente al puerto `443`. |

---

## 4. Controles de Seguridad Verificados en Código y Terraform

### 4.1 Autenticación, Rate Limiting y Validación en API (`services/pedidos/`)
- **Arranque seguro:** `obtener_secreto_obligatorio("API_TOKEN")` y `obtener_secreto_obligatorio("API_SECRET_KEY")` verifican secretos en importación y en `startup`.
- **Comparación criptográfica:** `hmac.compare_digest(x_api_token, token_esperado)` mitiga ataques de temporización (*timing attacks*) en `POST /ingesta/csv`.
- **Rate Limiting:** Ventana deslizante thread-safe de `60 req / 60 s` por IP (configurable vía `RATE_LIMIT_REQUESTS` y `RATE_LIMIT_WINDOW_SECONDS`), retornando `429 Too Many Requests`.
- **Validación anti-envenenamiento ([validacion.py](file:///c:/Users/Jukari/Documents/proyecto/data-startup-taqueria/services/pedidos/validacion.py)):**
  - Tamaño máximo `5 MB` y `50,000` filas.
  - Fechas entre `1999-01-01` (año de fundación) y `hoy + 1 día`.
  - Precios unitarios `(0, 500]` MXN; cantidades `(0, 100]` unidades (tolerando vacío para imputación de limpieza E1/E2); totales `[0, 50000]` MXN.
  - Dominios cerrados en `tipo_entrega`, `categoria`, `salsa`, `estado` y bloqueo de fórmulas CSV (`=`, `+`, `-`, `@`).

### 4.2 Infraestructura Endurecida en Terraform ([infra/terraform/](file:///c:/Users/Jukari/Documents/proyecto/data-startup-taqueria/infra/terraform/))
- **KMS (`aws_kms_key.taqueria_kms`):** Cifrado gestionado por el cliente con `enable_key_rotation = true` aplicado a buckets S3 (`aws:kms`), colas SQS (`kms_master_key_id`) y Secrets Manager.
- **Secrets Manager (`aws_secretsmanager_secret.taqueria_secrets`):** Contenedor seguro para inyectar `API_TOKEN`, `API_SECRET_KEY` y contraseña RDS sin exponer valores en el código HCL.
- **Security Group (`aws_security_group.api_https_sg`):** Regla `ingress` única para protocolo `tcp` puerto **`443`** (HTTPS), manteniendo cerrados puertos HTTP planos (`80`), SSH (`22`) y bases de datos (`5432`).

---

## 5. Validación Analítica Avanzada: Backtesting, Markov y GRU

### 5.1 Backtesting Walk-Forward vs. Modelo Ingenuo Estacional y GRU Simple
Implementado en [services/analitica/backtesting.py](file:///c:/Users/Jukari/Documents/proyecto/data-startup-taqueria/services/analitica/backtesting.py) sobre la serie operativa de **martes a sábado** ($s = 5$ días operativos/semana) de `data/clean/pedidos_clean.csv` ($221$ días de entrenamiento, últimos $40$ días operativos en evaluación paso a paso sin fuga del futuro):

- **Ingenuo Estacional:** $\hat{y}_t = y_{t - 5}$ (*"el próximo martes vendo lo mismo que el martes pasado"*).
- **SARIMA Walk-Forward:** $\text{SARIMA}(1,0,1)(1,1,1)_5$ con actualización secuencial paso a paso mediante filtro de Kalman (`append(..., refit=False)`).
- **GRU Simple (NumPy puro):** Red neuronal recurrente de 1 capa (8 unidades ocultas, ventana de 5 rezagos operativos, optimizador Adam por BPTT), entrenada sobre la misma partición histórica y evaluada con las **mismas métricas**:

| Modelo Evaluado (40 días operativos Mar–Sáb) | MAE (pedidos/día) | RMSE (pedidos/día) | MAPE (%) | Mejora vs. Ingenuo (Skill MAE) |
|---|---|---|---|---|
| **Ingenuo Estacional ($y_{t-5}$)** | 8.525 | 14.166 | 24.08 % | 0.00 % (Base) |
| **SARIMA$(1,0,1)(1,1,1)_5$ Walk-Forward** | 5.991 | 8.723 | 16.47 % | +29.72 % |
| **GRU Simple (1 capa, NumPy)** | 5.931 | 8.465 | 16.40 % | +30.43 % |

**Conclusión honesta del backtesting:**
1. Tanto `SARIMA` como `GRU_Simple` superan ampliamente al modelo ingenuo estacional (`MAE ≈ 5.9–6.0` vs `8.53`, reduciendo el `RMSE` de `14.17` a `~8.5`). La razón es que la taquería duplica ventas los días de **quincena (`1, 15, 16, 30`)**: el modelo ingenuo arrastra el pico de un martes de quincena (`~60` pedidos) al martes siguiente normal (`~30`), generando errores enormes en `RMSE`.
2. La `GRU_Simple` y `SARIMA` obtienen un desempeño prácticamente empatado (`MAE 5.93` vs `5.99`, diferencia menor a `0.1` pedidos diarios). Esto demuestra honestamente que en una serie corta (~220 días), una red neuronal ligera no supera de forma sustancial a SARIMA ni justifica el costo computacional/operativo de PyTorch o GPU en producción.
3. Para bajar aún más el error restante (`~5.9` pedidos de MAE), el siguiente paso natural es incorporar una **variable exógena booleana `es_quincena`** (`SARIMAX`) que modele directamente los días calendario `1, 15, 16, 30`.

### 5.2 Cadena de Markov del Ciclo de Vida del Cliente
Estimada sobre **26 ventanas quincenales (14 días)** y **300 clientes únicos** del simulador en [backtesting.py](file:///c:/Users/Jukari/Documents/proyecto/data-startup-taqueria/services/analitica/backtesting.py), con 5 estados: `Nuevo`, `Ocasional` (1 pedido/ventana), `Frecuente` ($\ge 2$ pedidos/ventana), `En_Riesgo` (1 ventana sin pedir) y `Perdido` ($\ge 2$ ventanas consecutivas sin pedir):

**Matriz de Probabilidades de Transición Estimada ($P$):**

| Estado $t$ \ Estado $t+1$ | `Nuevo` | `Ocasional` | `Frecuente` | `En_Riesgo` | `Perdido` |
|---|---|---|---|---|---|
| **`Nuevo`** | 0.0000 | 0.3467 | 0.3233 | 0.3300 | 0.0000 |
| **`Ocasional`** | 0.0000 | 0.3595 | 0.3005 | 0.3400 | 0.0000 |
| **`Frecuente`** | 0.0000 | 0.3600 | 0.3009 | 0.3391 | 0.0000 |
| **`En_Riesgo`** | 0.0000 | 0.3284 | 0.3284 | 0.0000 | 0.3433 |
| **`Perdido`** | 0.0000 | 0.3584 | 0.3102 | 0.0000 | 0.3314 |

**Distribución Estacionaria ($\pi P = \pi$):**
- `Nuevo`: **0.00 %** (estado estrictamente transitorio inicial)
- `Ocasional`: **35.25 %**
- `Frecuente`: **30.80 %**
- `En_Riesgo`: **22.43 %**
- `Perdido`: **11.52 %**

**Lectura de negocio:** En equilibrio estacionario bajo la dinámica actual del simulador, ~66 % de la base de clientes se mantiene activa cada quincena (`35.25 %` ocasionales + `30.80 %` frecuentes), mientras un `22.43 %` transita por el estado de alerta `En_Riesgo` antes de que un `11.52 %` acumule dos quincenas seguidas sin pedir. Esto justifica activar recordatorios automáticos justo cuando un cliente pasa por `En_Riesgo`, antes de caer en `Perdido`.

---

## 6. Declaración Honesta de Verificación (Qué se probó y qué no)

### ✅ Probado y verificado en ejecución real en esta sesión:
1. **Reglas de seguridad y arranque de API ([tests/test_api/test_pedidos.py](file:///c:/Users/Jukari/Documents/proyecto/data-startup-taqueria/tests/test_api/test_pedidos.py)):**
   - Se probó que `obtener_secreto_obligatorio("API_TOKEN")` falla con `RuntimeError` si falta `API_TOKEN` o si vale `"CAMBIA_ESTO_EN_PRODUCCION"`.
   - Se probó que el `RateLimiter` bloquea la 4ª petición seguida con **HTTP 429** y `Retry-After`, manteniendo `/health` accesible.
   - Se probaron 6 casos de registros imposibles en `POST /ingesta/csv` (cantidad negativa `-5`, precio negativo `-20.0`, fecha futura `2099-03-05`, entrega `dron`, fórmula CSV `=CMD('calc')`, cantidad `500`), todos rechazados con **HTTP 422**, y se probó la aceptación de `data/sample/pedidos_muestra.csv` (100 filas).
2. **Modelos ML sin fuga y por franja ([tests/test_modelos/test_modelos.py](file:///c:/Users/Jukari/Documents/proyecto/data-startup-taqueria/tests/test_modelos/test_modelos.py)):**
   - Se ejecutó `python scripts/entrenar_modelos.py`, verificando el entrenamiento de `sarima_manana`, `sarima_media`, `sarima_cierre` y `StratifiedKFold(5)` para churn sin fuga.
   - Se probó en `TestClient` que `GET /pronostico` devuelve resultados distintos por franja y **0 fechas en lunes o domingo**, además del HTTP 429 del rate limiter en modelos.
3. **Analítica avanzada ([services/analitica/backtesting.py](file:///c:/Users/Jukari/Documents/proyecto/data-startup-taqueria/services/analitica/backtesting.py) y [tests/test_analitica/test_backtesting.py](file:///c:/Users/Jukari/Documents/proyecto/data-startup-taqueria/tests/test_analitica/test_backtesting.py)):**
   - Ejecutado sobre `pedidos_clean.csv` y verificado con pruebas unitarias de matriz estocástica y métricas walk-forward.
4. **Limpieza, calibración y colas ([tests/test_limpieza/](file:///c:/Users/Jukari/Documents/proyecto/data-startup-taqueria/tests/test_limpieza/), [tests/test_worker/](file:///c:/Users/Jukari/Documents/proyecto/data-startup-taqueria/tests/test_worker/)):**
   - Se verificó que `ColaRabbitMQ` rechaza operar sin `RABBITMQ_URL` explícita (eliminando `guest/guest`).

### ⏳ No probado en ejecución real en esta sesión (con explicación honesta):
1. **`terraform validate` / `terraform apply`:** El ejecutable `terraform` no está instalado en el PATH de esta máquina Windows (`terraform: not found`), por lo que la sintaxis HCL en [infra/terraform/](file:///c:/Users/Jukari/Documents/proyecto/data-startup-taqueria/infra/terraform/) fue revisada manualmente pero **no validada por el CLI oficial de Terraform** ni aplicada en AWS.
2. **Ejecución en vivo de `docker compose up --build` y `scripts/demo_e2.sh`:** Los cambios en `docker-compose.yml`, `Dashboard.py` y `demo_e2.sh` fueron revisados y cubiertos por pruebas unitarias de API/modelos, pero en esta sesión **no se levantaron los contenedores Docker ni se ejecutó Streamlit en navegador**.
3. **Sitio web (`./sitio-web`):** Se verificó en disco que la carpeta `./sitio-web` no existe en este workspace, por lo que la sección C se omitió según la instrucción explícita.

---

## 7. Uso de IA Generativa

| Herramienta | Aplicación en E4 |
|---|---|
| **Antigravity (Google Gemini)** | Diseño del módulo `validacion.py` contra envenenamiento de datos, implementación del `RateLimiter` por ventana deslizante, desarrollo del backtesting walk-forward con `GRUSimpleNumPy`, estimación de la cadena de Markov de clientes, endurecimiento HCL de Terraform (KMS/Secrets Manager/SG 443) y redacción de este informe de auditoría. |
