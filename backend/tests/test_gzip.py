"""Las respuestas grandes salen comprimidas; las chicas y el SSE no."""


def test_respuesta_grande_sale_gzip(client):
    r = client.get("/openapi.json", headers={"Accept-Encoding": "gzip"})
    assert r.status_code == 200
    assert r.headers.get("content-encoding") == "gzip"
    assert "paths" in r.json()  # el cliente la descomprime igual que el navegador


def test_respuesta_chica_no_se_comprime(client):
    r = client.get("/health", headers={"Accept-Encoding": "gzip"})
    assert r.status_code == 200
    assert "content-encoding" not in r.headers


def test_sin_accept_encoding_no_se_comprime(client):
    r = client.get("/openapi.json", headers={"Accept-Encoding": "identity"})
    assert "content-encoding" not in r.headers


def test_cors_sigue_respondiendo_con_gzip(client):
    r = client.get("/openapi.json", headers={"Accept-Encoding": "gzip", "Origin": "http://localhost:5173"})
    assert r.headers.get("content-encoding") == "gzip"
    assert "access-control-allow-origin" in r.headers
