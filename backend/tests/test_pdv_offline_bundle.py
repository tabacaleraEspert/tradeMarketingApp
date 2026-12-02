"""GET /pdvs/offline-bundle: lo que la app precachea por PDV, de varios PDVs en
un pedido. Cada entrada tiene que ser EXACTAMENTE lo que devuelven los tres
endpoints individuales, para quien sea que pregunte."""
import uuid

from sqlalchemy import event

from app.database import engine


def _uid():
    return uuid.uuid4().hex[:8]


def _post(client, path, body, **kw):
    r = client.post(path, json=body, **kw)
    assert r.status_code in (200, 201), r.text
    return r.json()


def _login(client, email):
    r = client.post("/auth/login", json={"email": email, "password": "Pass123!"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _world(client):
    ch = _post(client, "/channels", {"Name": f"Ch_{_uid()}"})
    z1 = _post(client, "/zones", {"Name": f"Z1_{_uid()}"})
    z2 = _post(client, "/zones", {"Name": f"Z2_{_uid()}"})
    email = f"rep_{_uid()}@bundle.test"
    rep = _post(client, "/users", {"Email": email, "DisplayName": email, "Password": "Pass123!", "ZoneId": z1["ZoneId"]})
    pdvs = []
    for i, zone in enumerate((z1, z1, z2)):
        p = _post(client, "/pdvs", {
            "Name": f"PDV_{_uid()}", "ChannelId": ch["ChannelId"], "IsActive": True,
            "ZoneId": zone["ZoneId"], "AssignedUserId": rep["UserId"] if i < 2 else None,
            "Contacts": [{"ContactName": f"Contacto {i}", "ContactPhone": "111"}],
        })
        pdvs.append(p)
        pid = p["PdvId"]
        # Proveedores en la zona del rep, en la otra y sin zona; uno inactivo.
        for name, zid in (("beta", z1["ZoneId"]), ("Alfa", z2["ZoneId"]), ("gamma", None)):
            _post(client, f"/pdvs/{pid}/suppliers", {"Name": f"{name} {i}", "Phone": "123", "ZoneId": zid})
        r = client.put(f"/pdvs/{pid}/product-categories", json={"categories": [
            {"Category": "Vapers", "Status": "trabaja"},
            {"Category": "Cigarrillos", "Status": "no_trabaja"},
        ]})
        assert r.status_code == 200, r.text
    return rep, email, [p["PdvId"] for p in pdvs]


def _individual(client, pdv_ids, headers):
    out = {"pdvs": {}, "suppliers": {}, "categories": {}}
    for pid in pdv_ids:
        r = client.get(f"/pdvs/{pid}", headers=headers)
        if r.status_code == 200:
            out["pdvs"][str(pid)] = r.json()
        else:
            assert r.status_code in (403, 404)
        out["suppliers"][str(pid)] = client.get(f"/pdvs/{pid}/suppliers", headers=headers).json()
        out["categories"][str(pid)] = client.get(f"/pdvs/{pid}/product-categories", headers=headers).json()
    return out


def test_bundle_igual_a_los_endpoints_individuales_admin_y_rep(client):
    rep, email, pdv_ids = _world(client)
    ids = pdv_ids + [99_999_999]  # uno inexistente
    q = {"ids": ",".join(map(str, ids))}

    admin = client.get("/pdvs/offline-bundle", params=q)
    assert admin.status_code == 200, admin.text
    assert admin.json() == _individual(client, ids, None)
    assert set(admin.json()["pdvs"]) == {str(p) for p in pdv_ids}
    assert all(len(v) == 3 for k, v in admin.json()["suppliers"].items() if int(k) in pdv_ids)

    hdr = _login(client, email)
    as_rep = client.get("/pdvs/offline-bundle", params=q, headers=hdr)
    assert as_rep.status_code == 200, as_rep.text
    assert as_rep.json() == _individual(client, ids, hdr)
    # El rep no ve lo mismo que el admin (zona / jerarquía): el test compara algo real.
    assert as_rep.json() != admin.json()


def test_bundle_no_escala_las_consultas_con_la_cantidad_de_pdvs(client):
    _, _, pdv_ids = _world(client)

    def count(ids):
        n = {"q": 0}
        listener = lambda *a, **k: n.__setitem__("q", n["q"] + 1)
        event.listen(engine, "before_cursor_execute", listener)
        try:
            r = client.get("/pdvs/offline-bundle", params={"ids": ",".join(map(str, ids))})
        finally:
            event.remove(engine, "before_cursor_execute", listener)
        assert r.status_code == 200, r.text
        return n["q"]

    assert count(pdv_ids) == count(pdv_ids[:1])


def test_bundle_valida_ids(client):
    assert client.get("/pdvs/offline-bundle", params={"ids": "1,x"}).status_code == 422
    assert client.get("/pdvs/offline-bundle", params={"ids": ",".join(map(str, range(1, 202)))}).status_code == 422
    assert client.get("/pdvs/offline-bundle", params={"ids": ""}).json() == {"pdvs": {}, "suppliers": {}, "categories": {}}
