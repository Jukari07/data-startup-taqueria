"""
test_pedidos.py
===============
Pruebas para la API de pedidos, autenticación, rate limiting y validación
anti-envenenamiento en la ingesta CSV de Las Cazuelitas.
"""

import io
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from jose import jwt

# Configurar secretos de prueba antes de importar la aplicación
os.environ.setdefault("API_TOKEN", "pytest_token_ingesta_seguro_2026")
os.environ.setdefault("API_SECRET_KEY", "pytest_jwt_secreto_seguro_2026")

from services.pedidos.main import (
    API_TOKEN,
    CrearPedido,
    ItemPedido,
    JWT_ALGORITHM,
    JWT_SECRET,
    RateLimiter,
    app,
    crear_token_jwt,
    hashear_password,
    obtener_secreto_obligatorio,
    verificar_password,
)

client = TestClient(app)


@pytest.fixture(autouse=True)
def limpiar_rate_limiter():
    """Reinicia el contador del rate limiter antes de cada prueba."""
    app.state.rate_limiter.resetear()
    app.state.rate_limiter = RateLimiter(max_requests=60, window_seconds=60)
    yield
    app.state.rate_limiter.resetear()


def test_health_check():
    """Valida que el endpoint /health responda status 200 y status ok."""
    response = client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert "version" in data


def test_api_no_arranca_sin_api_token(monkeypatch):
    """Valida que obtener_secreto_obligatorio impida arrancar sin API_TOKEN o con placeholder."""
    monkeypatch.delenv("API_TOKEN", raising=False)
    with pytest.raises(RuntimeError, match="API_TOKEN"):
        obtener_secreto_obligatorio("API_TOKEN")

    monkeypatch.setenv("API_TOKEN", "CAMBIA_ESTO_EN_PRODUCCION")
    with pytest.raises(RuntimeError, match="API_TOKEN"):
        obtener_secreto_obligatorio("API_TOKEN")


def test_hashear_y_verificar_password():
    """Valida el hashing seguro con bcrypt y su verificación."""
    password = "TacosDeliciosos123!"
    hashed = hashear_password(password)

    assert hashed != password
    assert verificar_password(password, hashed) is True
    assert verificar_password("PasswordErroneo", hashed) is False


def test_crear_y_decodificar_jwt():
    """Valida la generación de tokens JWT con expiración."""
    payload = {"sub": "user-12345", "email": "rocio@cazuelitas.mx", "rol": "admin"}
    token = crear_token_jwt(payload)

    assert isinstance(token, str)
    decodificado = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
    assert decodificado["sub"] == "user-12345"
    assert decodificado["email"] == "rocio@cazuelitas.mx"
    assert "exp" in decodificado


def test_modelos_pydantic_validos():
    """Valida la estructura de los modelos Pydantic de pedidos."""
    item = ItemPedido(producto_id=1, cantidad=3, salsa="verde")
    assert item.producto_id == 1
    assert item.cantidad == 3
    assert item.salsa == "verde"

    pedido = CrearPedido(
        tipo_entrega="domicilio",
        notas="Poner bastante limón y salsa verde",
        items=[item],
    )
    assert pedido.tipo_entrega == "domicilio"
    assert len(pedido.items) == 1


def test_crear_pedido_sin_auth_falla():
    """Valida que el endpoint protegido /pedidos rechace solicitudes sin token Bearer."""
    payload = {
        "tipo_entrega": "llevar",
        "items": [{"producto_id": 1, "cantidad": 2, "salsa": "roja"}],
    }
    response = client.post("/pedidos", json=payload)
    assert response.status_code in {401, 403}


def test_ingesta_csv_sin_token_falla():
    """Valida que /ingesta/csv rechace solicitudes con token inválido."""
    archivo_csv = io.BytesIO(b"folio,fecha,total\n1,2024-01-01,100")
    response = client.post(
        "/ingesta/csv",
        files={"archivo": ("pedidos.csv", archivo_csv, "text/csv")},
        headers={"X-API-Token": "token_invalido"},
    )
    assert response.status_code == 401


def test_rate_limiting_api():
    """Valida que el rate limiter bloquee con HTTP 429 al exceder el límite y excluya /health."""
    app.state.rate_limiter = RateLimiter(max_requests=3, window_seconds=60)

    # 3 peticiones dentro del límite (fallarán en auth 401/403 pero cuentan en el limitador)
    for _ in range(3):
        r = client.post("/pedidos", json={"tipo_entrega": "llevar", "items": []})
        assert r.status_code in {401, 403}

    # La 4ta petición debe ser bloqueada con 429 Too Many Requests
    r_bloqueada = client.post("/pedidos", json={"tipo_entrega": "llevar", "items": []})
    assert r_bloqueada.status_code == 429
    assert "Retry-After" in r_bloqueada.headers

    # /health queda excluido para no afectar sondas de salud
    r_health = client.get("/health")
    assert r_health.status_code == 200


@pytest.mark.parametrize(
    "fila_imposible,descripcion",
    [
        (
            "p1,2024-03-05 08:30:00,cli-1,aqui,Pepena,guisado,-5,20.0,verde,40.0,entregado",
            "cantidad negativa",
        ),
        (
            "p1,2024-03-05 08:30:00,cli-1,aqui,Pepena,guisado,2,-20.0,verde,40.0,entregado",
            "precio negativo",
        ),
        (
            "p1,2099-03-05 08:30:00,cli-1,aqui,Pepena,guisado,2,20.0,verde,40.0,entregado",
            "fecha futura imposible",
        ),
        (
            "p1,2024-03-05 08:30:00,cli-1,dron,Pepena,guisado,2,20.0,verde,40.0,entregado",
            "tipo_entrega fuera de dominio",
        ),
        (
            "p1,2024-03-05 08:30:00,cli-1,aqui,=CMD('calc'),guisado,2,20.0,verde,40.0,entregado",
            "inyección de fórmula CSV",
        ),
        (
            "p1,2024-03-05 08:30:00,cli-1,aqui,Pepena,guisado,500,20.0,verde,10000.0,entregado",
            "cantidad desproporcionada (>100)",
        ),
    ],
)
def test_ingesta_rechaza_registros_imposibles(fila_imposible, descripcion):
    """Valida que /ingesta/csv rechace con 422 registros imposibles o de envenenamiento."""
    encabezado = (
        "pedido_id,fecha_hora,cliente_id,tipo_entrega,producto,"
        "categoria,cantidad,precio_unitario,salsa,total,estado\n"
    )
    contenido = (encabezado + fila_imposible + "\n").encode("utf-8")
    response = client.post(
        "/ingesta/csv",
        files={"archivo": ("ataque.csv", io.BytesIO(contenido), "text/csv")},
        headers={"X-API-Token": API_TOKEN},
    )
    assert response.status_code == 422, f"Debió rechazar '{descripcion}': {response.text}"


def test_ingesta_acepta_muestra_oficial():
    """Valida que /ingesta/csv acepte la muestra oficial data/sample/pedidos_muestra.csv."""
    ruta_muestra = Path(__file__).resolve().parents[2] / "data" / "sample" / "pedidos_muestra.csv"
    contenido = ruta_muestra.read_bytes()

    mock_cola = MagicMock()
    with patch("services.pedidos.main.subir_raw", return_value="raw/2026/muestra.csv"), \
         patch("services.pedidos.main.get_cola", return_value=mock_cola):
        response = client.post(
            "/ingesta/csv",
            files={"archivo": ("pedidos_muestra.csv", io.BytesIO(contenido), "text/csv")},
            headers={"X-API-Token": API_TOKEN},
        )

    assert response.status_code == 200, response.text
    datos = response.json()
    assert datos["filas_detectadas"] == 100
    mock_cola.publicar.assert_called_once()
    mock_cola.cerrar.assert_called_once()
