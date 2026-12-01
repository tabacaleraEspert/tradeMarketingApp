"""Cambiar la ruta regular de un PDV desde Gestión + re-optimización automática (2026-11-12)."""
from datetime import timedelta

from app.models import PDV as PDVModel, Route as RouteModel
from app.models import RouteDayPdv as RouteDayPdvModel, RoutePdv as RoutePdvModel
from app.models.route import today_ar

from tests.test_route_campaign import _db, _login, _route, _uid, _user


def _pdv_at(client, ch, lat, lon):
    r = client.post("/pdvs", json={"Name": f"Mv_{_uid()}", "ChannelId": ch, "IsActive": True, "Lat": lat, "Lon": lon})
    assert r.status_code == 201, r.text
    return r.json()["PdvId"]


def _order(route_id):
    db = _db()
    try:
        return [r.PdvId for r in db.query(RoutePdvModel).filter_by(RouteId=route_id).order_by(RoutePdvModel.SortOrder)]
    finally:
        db.close()


def test_move_reoptimiza_y_cambia_dueno(client):
    a, b = _user(client, "vendedor"), _user(client, "vendedor")
    ch = client.post("/channels", json={"Name": f"MvCh_{_uid()}"}).json()["ChannelId"]
    ra, rb = _route(client, a["UserId"]), _route(client, b["UserId"])
    # Ruta B sobre una línea: 0, 2, 4 (en ese orden). Ruta A: el PDV a mover (cae en 1) + otro.
    b0, b2, b4 = (_pdv_at(client, ch, -34.60, -58.40 + d * 0.01) for d in (0, 2, 4))
    mover, a_otro = _pdv_at(client, ch, -34.60, -58.39), _pdv_at(client, ch, -34.70, -58.50)
    for i, p in enumerate((b0, b2, b4)):
        assert client.post(f"/routes/{rb['RouteId']}/pdvs", json={"PdvId": p, "SortOrder": i}).status_code == 201
    for i, p in enumerate((mover, a_otro)):
        assert client.post(f"/routes/{ra['RouteId']}/pdvs", json={"PdvId": p, "SortOrder": i}).status_code == 201
    camp = _route(client, a["UserId"], "campaign", end=today_ar() + timedelta(days=30))
    assert client.post(f"/routes/{camp['RouteId']}/pdvs", json={"PdvId": mover, "SortOrder": 0}).status_code == 201
    day = client.post(f"/routes/{rb['RouteId']}/days", json={
        "WorkDate": (today_ar() + timedelta(days=2)).isoformat(), "AssignedUserId": b["UserId"]}).json()

    r = client.post("/routes/move-pdv", json={"pdv_id": mover, "to_route_id": rb["RouteId"]})
    assert r.status_code == 200, r.text
    assert r.json() == {"changed": True, "from": [ra["Name"]], "to": rb["Name"]}
    assert _order(rb["RouteId"]) == [b0, mover, b2, b4]          # entra en su lugar, no al final
    assert _order(ra["RouteId"]) == [a_otro]
    assert _order(camp["RouteId"]) == [mover]                     # campaña intacta
    db = _db()
    try:
        assert db.query(PDVModel).get(mover).AssignedUserId == b["UserId"]
        assert db.query(RouteModel).get(rb["RouteId"]).IsOptimized is True
        planned = [x.PdvId for x in db.query(RouteDayPdvModel).filter_by(RouteDayId=day["RouteDayId"]).order_by(RouteDayPdvModel.PlannedOrder)]
        assert planned == [b0, mover, b2, b4]                    # el día futuro toma el orden nuevo
    finally:
        db.close()
    item = next(i for i in client.get("/pdvs/admin-list", params={"q": "Mv_", "page_size": 200}).json()["items"] if i["PdvId"] == mover)
    assert (item["RouteId"], item["RouteName"]) == (rb["RouteId"], rb["Name"])

    # Repetir no cambia nada; sacar de ruta lo deja sin ruta regular
    assert client.post("/routes/move-pdv", json={"pdv_id": mover, "to_route_id": rb["RouteId"]}).json()["changed"] is False
    assert client.post("/routes/move-pdv", json={"pdv_id": mover, "to_route_id": None}).json()["changed"] is True
    assert _order(rb["RouteId"]) == [b0, b2, b4]


def test_move_validaciones_y_permisos(client):
    a = _user(client, "vendedor")
    ch = client.post("/channels", json={"Name": f"MvCh_{_uid()}"}).json()["ChannelId"]
    p = _pdv_at(client, ch, -34.6, -58.4)
    reg = _route(client, a["UserId"])
    camp = _route(client, a["UserId"], "campaign", end=today_ar() + timedelta(days=30))
    assert client.post("/routes/move-pdv", json={"pdv_id": 99999999, "to_route_id": reg["RouteId"]}).status_code == 404
    assert client.post("/routes/move-pdv", json={"pdv_id": p, "to_route_id": 99999999}).status_code == 404
    h = _login(client, a["Email"])
    assert client.post("/routes/move-pdv", json={"pdv_id": p, "to_route_id": reg["RouteId"]}, headers=h).status_code == 403
    outsider = _user(client, "territory_manager")
    ho = _login(client, outsider["Email"])
    assert client.post("/routes/move-pdv", json={"pdv_id": p, "to_route_id": reg["RouteId"]}, headers=ho).status_code == 403


def test_manager_suma_y_mueve_pdv_en_campanas_de_su_equipo(client):
    """01/12: el TM (Santiago) suma PDVs a las campañas de cadenas de su trade (Martín)
    desde Gestión; sin exclusividad: no toca rutas regulares ni el dueño del PDV."""
    tm = _user(client, "territory_manager")
    rep = _user(client, "vendedor", manager_id=tm["UserId"])
    owner = _user(client, "vendedor")
    ch = client.post("/channels", json={"Name": f"MvCh_{_uid()}"}).json()["ChannelId"]
    p = _pdv_at(client, ch, -34.6, -58.4)
    end = today_ar() + timedelta(days=30)
    c1, c2 = (_route(client, rep["UserId"], "campaign", end=end) for _ in range(2))
    reg = _route(client, owner["UserId"])
    assert client.post(f"/routes/{reg['RouteId']}/pdvs", json={"PdvId": p, "SortOrder": 0}).status_code == 201
    client.patch(f"/pdvs/{p}", json={"AssignedUserId": owner["UserId"]})
    h = _login(client, tm["Email"])

    r = client.post("/routes/move-pdv", json={"pdv_id": p, "to_route_id": c1["RouteId"]}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json() == {"changed": True, "from": [], "to": c1["Name"]}
    assert _order(c1["RouteId"]) == [p] and _order(reg["RouteId"]) == [p]

    r = client.post("/routes/move-pdv", json={"pdv_id": p, "to_route_id": c2["RouteId"], "from_route_id": c1["RouteId"]}, headers=h)
    assert r.json() == {"changed": True, "from": [c1["Name"]], "to": c2["Name"]}
    assert _order(c1["RouteId"]) == [] and _order(c2["RouteId"]) == [p] and _order(reg["RouteId"]) == [p]
    db = _db()
    try:
        assert db.query(PDVModel).get(p).AssignedUserId == owner["UserId"]
    finally:
        db.close()

    # Un TM ajeno no puede
    outsider = _user(client, "territory_manager")
    ho = _login(client, outsider["Email"])
    assert client.post("/routes/move-pdv", json={"pdv_id": p, "to_route_id": c1["RouteId"]}, headers=ho).status_code == 403


def test_gestion_muestra_campana_si_no_hay_regular(client):
    a = _user(client, "vendedor")
    ch = client.post("/channels", json={"Name": f"MvCh_{_uid()}"}).json()["ChannelId"]
    p = _pdv_at(client, ch, -34.6, -58.4)
    camp = _route(client, a["UserId"], "campaign", end=today_ar() + timedelta(days=30))
    assert client.post("/routes/move-pdv", json={"pdv_id": p, "to_route_id": camp["RouteId"]}).status_code == 200
    item = next(i for i in client.get("/pdvs/admin-list", params={"q": "Mv_", "page_size": 200}).json()["items"] if i["PdvId"] == p)
    assert (item["RouteId"], item["RouteName"], item["RouteIsCampaign"]) == (camp["RouteId"], camp["Name"], True)
    # Pasarlo a una regular desde la campaña mostrada lo saca de la campaña
    reg = _route(client, a["UserId"])
    r = client.post("/routes/move-pdv", json={"pdv_id": p, "to_route_id": reg["RouteId"], "from_route_id": camp["RouteId"]})
    assert r.json()["from"] == [camp["Name"]] and _order(camp["RouteId"]) == []


def test_optimizar_todas(client):
    """01/12: "Optimizar todas" reordena en bloque lo que muestra la lista; el TM no toca
    campañas ajenas a su equipo."""
    a = _user(client, "vendedor")
    ch = client.post("/channels", json={"Name": f"MvCh_{_uid()}"}).json()["ChannelId"]
    r1, r2 = _route(client, a["UserId"]), _route(client, a["UserId"], "campaign", end=today_ar() + timedelta(days=30))
    p0, p2, p1 = (_pdv_at(client, ch, -34.60, -58.40 + d * 0.01) for d in (0, 2, 1))
    for rid in (r1["RouteId"], r2["RouteId"]):
        for i, p in enumerate((p0, p2, p1)):
            assert client.post(f"/routes/{rid}/pdvs", json={"PdvId": p, "SortOrder": i}).status_code == 201
    other = _route(client, a["UserId"])  # fuera del filtro: no se toca
    q0, q2, q1 = (_pdv_at(client, ch, -34.70, -58.40 + d * 0.01) for d in (0, 2, 1))
    for i, p in enumerate((q0, q2, q1)):
        assert client.post(f"/routes/{other['RouteId']}/pdvs", json={"PdvId": p, "SortOrder": i}).status_code == 201

    res = client.post("/routes/optimize-all", json={"q": r1["Name"]})
    assert res.status_code == 200, res.text
    assert res.json() == {"optimized": 1, "skipped": 0}
    assert _order(r1["RouteId"]) == [p0, p1, p2]
    assert _order(other["RouteId"]) == [q0, q2, q1]

    assert client.post("/routes/optimize-all", json={"q": r2["Name"], "route_type": "campaign"}).json()["optimized"] == 1
    assert _order(r2["RouteId"]) == [p0, p1, p2]

    tm = _user(client, "territory_manager")
    h = _login(client, tm["Email"])
    assert client.post("/routes/optimize-all", json={}, headers=h).json()["optimized"] == 0
    assert client.post("/routes/optimize-all", json={}, headers=_login(client, a["Email"])).status_code == 403
