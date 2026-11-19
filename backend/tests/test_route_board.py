"""Tablero de control de rutas (2026-11-19): GET /routes/board, mover un día
(PATCH /routes/days/{id} con WorkDate / AssignedUserId), quitar un PDV de un día,
guarda de duplicados al crear días y cambio de día de la semana de toda la ruta."""
import json

import pytest
import uuid
from datetime import timedelta

from sqlalchemy import event
from sqlalchemy.orm import sessionmaker

from app.database import engine
from app.models import AuditEvent, Route as RouteModel, RouteDay as RouteDayModel, RouteDayPdv as RouteDayPdvModel
from app.models.route import today_ar
from app.models.visit import Visit as VisitModel

TODAY = today_ar()
# Lunes de una semana enteramente futura (evita depender de qué día corre el test).
MONDAY = TODAY + timedelta(days=(7 - TODAY.weekday()) % 7 + 7)
SATURDAY = MONDAY + timedelta(days=5)


def _uid():
    return uuid.uuid4().hex[:8]


def _db():
    return sessionmaker(bind=engine)()


def _login(client, email, password="Pass123!"):
    resp = client.post("/auth/login", json={"email": email, "password": password})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _user(client, role="vendedor", manager_id=None):
    email = f"board_{role}_{_uid()}@test.com"
    payload = {"Email": email, "DisplayName": f"Board {role} {_uid()}", "Password": "Pass123!", "RoleName": role}
    if manager_id is not None:
        payload["ManagerUserId"] = manager_id
    resp = client.post("/users", json=payload)
    assert resp.status_code == 201, resp.text
    return resp.json()


# Pocos usuarios compartidos por todo el módulo (cada test arma sus propias rutas y
# días): GET /users tiene tope 500 y test_users_list_perf depende de no pasarlo.
_POOL: dict[str, dict] = {}


def _team(client):
    """regional → mgr (territory_manager) → mine y mine2; other es un trade sin manager;
    outsider (territory_manager), ejecutivo y regional_out no tienen a nadie a cargo."""
    if not _POOL:
        _POOL["regional"] = _user(client, "regional_manager")
        _POOL["mgr"] = _user(client, "territory_manager", manager_id=_POOL["regional"]["UserId"])
        _POOL["ejecutivo"] = _user(client, "ejecutivo")
        _POOL["regional_out"] = _user(client, "regional_manager")
        _POOL["mine"] = _user(client, "vendedor", manager_id=_POOL["mgr"]["UserId"])
        _POOL["mine2"] = _user(client, "vendedor", manager_id=_POOL["mgr"]["UserId"])
        _POOL["other"] = _user(client, "vendedor")
        _POOL["outsider"] = _user(client, "territory_manager")
    return _POOL


def _trade(client):
    return _team(client)["other"]


def _pdv(client):
    ch = client.post("/channels", json={"Name": f"BoardCh_{_uid()}"}).json()
    resp = client.post("/pdvs", json={"Name": f"BoardPDV_{_uid()}", "ChannelId": ch["ChannelId"], "IsActive": True})
    assert resp.status_code == 201, resp.text
    return resp.json()


def _route(client, assigned, pdvs=0, **kw):
    resp = client.post("/routes", json={"Name": f"BR_{_uid()}", "IsActive": True, "AssignedUserId": assigned, **kw})
    assert resp.status_code == 201, resp.text
    route = resp.json()
    route["pdvIds"] = []
    for i in range(pdvs):
        p = _pdv(client)
        r = client.post(f"/routes/{route['RouteId']}/pdvs", json={"PdvId": p["PdvId"], "SortOrder": i + 1})
        assert r.status_code == 201, r.text
        route["pdvIds"].append(p["PdvId"])
    return route


def _day(client, route_id, work_date, expect=201, **kw):
    resp = client.post(f"/routes/{route_id}/days", json={"WorkDate": work_date.isoformat(), **kw})
    assert resp.status_code == expect, resp.text
    return resp.json()


def _board(client, headers=None, date_from=MONDAY, date_to=SATURDAY):
    resp = client.get("/routes/board", params={"date_from": date_from.isoformat(), "date_to": date_to.isoformat()}, headers=headers or {})
    assert resp.status_code == 200, resp.text
    return resp.json()


def _add_visit(day_id, pdv_id, user_id):
    db = _db()
    db.add(VisitModel(PdvId=pdv_id, UserId=user_id, RouteDayId=day_id, Status="OPEN"))
    db.commit()
    db.close()


def _audit_actions(route_id):
    db = _db()
    ev = db.query(AuditEvent).filter(AuditEvent.Entity == "Route", AuditEvent.EntityId == str(route_id)).order_by(AuditEvent.AuditEventId).all()
    out = [(e.Action, json.loads(e.PayloadJson)) for e in ev]
    db.close()
    return out


# ---------------------------------------------------------------------------
# GET /routes/board
# ---------------------------------------------------------------------------

def test_board_devuelve_trades_dias_y_rutas(client):
    mgr, t = _team(client)["mgr"], _team(client)["mine"]
    a = _route(client, t["UserId"], pdvs=2)
    b = _route(client, t["UserId"], pdvs=1, RouteType="campaign", EndDate=(MONDAY + timedelta(days=30)).isoformat())
    da = _day(client, a["RouteId"], MONDAY)
    _day(client, b["RouteId"], MONDAY)  # mismo trade, mismo día: permitido
    _day(client, a["RouteId"], MONDAY + timedelta(days=7))  # fuera del rango

    body = _board(client)
    rep = next(r for r in body["reps"] if r["userId"] == t["UserId"])
    assert rep["managerId"] == mgr["UserId"] and rep["managerName"] == mgr["DisplayName"] and rep["role"] == "vendedor"
    mine = [d for d in body["days"] if d["routeId"] in (a["RouteId"], b["RouteId"])]
    assert len(mine) == 2 and {d["workDate"] for d in mine} == {MONDAY.isoformat()}
    assert {d["userId"] for d in mine} == {t["UserId"]}
    by_route = {d["routeId"]: d for d in mine}
    assert by_route[a["RouteId"]]["pdvCount"] == 2 and by_route[a["RouteId"]]["routeDayId"] == da["RouteDayId"]
    assert by_route[a["RouteId"]]["hasVisits"] is False and by_route[a["RouteId"]]["locked"] is False
    assert by_route[b["RouteId"]]["routeType"] == "campaign"
    routes = {r["routeId"]: r for r in body["routes"]}
    assert routes[a["RouteId"]]["pdvCount"] == 2 and routes[a["RouteId"]]["isLive"] is True
    assert body["today"] == TODAY.isoformat()


def test_board_marca_visitas_y_avance(client):
    t = _trade(client)
    r = _route(client, t["UserId"], pdvs=2)
    d = _day(client, r["RouteId"], MONDAY)
    _add_visit(d["RouteDayId"], r["pdvIds"][0], t["UserId"])
    client.patch(f"/routes/days/{d['RouteDayId']}/pdvs/{r['pdvIds'][0]}", json={"ExecutionStatus": "DONE"})
    row = next(x for x in _board(client)["days"] if x["routeDayId"] == d["RouteDayId"])
    assert row["hasVisits"] is True and row["locked"] is True and row["doneCount"] == 1 and row["pdvCount"] == 2


def test_board_dia_pasado_queda_bloqueado(client):
    t = _trade(client)
    r = _route(client, t["UserId"], pdvs=1)
    past = TODAY - timedelta(days=3)
    d = _day(client, r["RouteId"], past)
    row = next(x for x in _board(client, date_from=past, date_to=past)["days"] if x["routeDayId"] == d["RouteDayId"])
    assert row["locked"] is True and row["hasVisits"] is False


def test_board_respeta_jerarquia_y_rol(client):
    team = _team(client)
    mgr, mine, other = team["mgr"], team["mine"], team["other"]
    r1 = _route(client, mine["UserId"], pdvs=1)
    r2 = _route(client, other["UserId"], pdvs=1)
    _day(client, r1["RouteId"], MONDAY)
    _day(client, r2["RouteId"], MONDAY)

    body = _board(client, headers=_login(client, mgr["Email"]))
    rep_ids = {r["userId"] for r in body["reps"]}
    assert mine["UserId"] in rep_ids and other["UserId"] not in rep_ids
    assert mine["UserId"] in {d["userId"] for d in body["days"]}
    assert {d["userId"] for d in body["days"]} <= {mgr["UserId"], mine["UserId"], team["mine2"]["UserId"]}
    assert r2["RouteId"] not in {r["routeId"] for r in body["routes"]}

    # Un vendedor no entra al tablero.
    resp = client.get("/routes/board", params={"date_from": MONDAY.isoformat(), "date_to": SATURDAY.isoformat()}, headers=_login(client, mine["Email"]))
    assert resp.status_code == 403


def test_board_valida_rango(client):
    p = {"date_from": MONDAY.isoformat(), "date_to": (MONDAY + timedelta(days=14)).isoformat()}
    assert client.get("/routes/board", params=p).status_code == 400
    p = {"date_from": SATURDAY.isoformat(), "date_to": MONDAY.isoformat()}
    assert client.get("/routes/board", params=p).status_code == 400
    p = {"date_from": MONDAY.isoformat(), "date_to": (MONDAY + timedelta(days=13)).isoformat()}
    assert client.get("/routes/board", params=p).status_code == 200


def test_board_sin_n_mas_1(client):
    """La cantidad de queries no crece con la cantidad de trades / días."""
    def count_queries():
        n = [0]

        def before(conn, cursor, statement, parameters, context, executemany):
            n[0] += 1

        event.listen(engine, "before_cursor_execute", before)
        try:
            _board(client)
        finally:
            event.remove(engine, "before_cursor_execute", before)
        return n[0]

    t = _trade(client)
    r = _route(client, t["UserId"], pdvs=1)
    _day(client, r["RouteId"], MONDAY)
    base = count_queries()
    team = _team(client)
    for i in range(6):
        t2 = team[("mine", "mine2", "other")[i % 3]]
        r2 = _route(client, t2["UserId"], pdvs=2)
        _day(client, r2["RouteId"], MONDAY + timedelta(days=i % 6))
    assert count_queries() == base
    assert base <= 12


# ---------------------------------------------------------------------------
# Panel del día
# ---------------------------------------------------------------------------

def test_detalle_del_dia_y_candidatos(client):
    t = _trade(client)
    r = _route(client, t["UserId"], pdvs=3)
    d = _day(client, r["RouteId"], MONDAY)
    det = client.get(f"/routes/days/{d['RouteDayId']}/detail").json()
    assert det["routeId"] == r["RouteId"] and det["userId"] == t["UserId"] and det["workDate"] == MONDAY.isoformat()
    assert [p["pdvId"] for p in det["pdvs"]] == r["pdvIds"] and det["locked"] is False
    assert all(p["executionStatus"] == "PENDING" and p["hasVisit"] is False and p["name"] for p in det["pdvs"])

    # Quitar uno del día → vuelve como candidato (es de la ruta); los que siguen en el día no.
    assert client.delete(f"/routes/days/{d['RouteDayId']}/pdvs/{r['pdvIds'][1]}").status_code == 204
    cands = client.get(f"/routes/days/{d['RouteDayId']}/pdv-candidates").json()
    assert [c["pdvId"] for c in cands if c["inRoute"]] == [r["pdvIds"][1]]
    assert not {c["pdvId"] for c in cands} & {r["pdvIds"][0], r["pdvIds"][2]}


# ---------------------------------------------------------------------------
# DELETE /routes/days/{id}/pdvs/{pdv_id}
# ---------------------------------------------------------------------------

def test_quitar_pdv_de_un_dia_no_toca_la_ruta_ni_otros_dias(client):
    t = _trade(client)
    r = _route(client, t["UserId"], pdvs=2)
    d1 = _day(client, r["RouteId"], MONDAY)
    d2 = _day(client, r["RouteId"], MONDAY + timedelta(days=7))
    pid = r["pdvIds"][0]
    assert client.delete(f"/routes/days/{d1['RouteDayId']}/pdvs/{pid}").status_code == 204
    assert [p["PdvId"] for p in client.get(f"/routes/days/{d1['RouteDayId']}/pdvs").json()] == [r["pdvIds"][1]]
    assert len(client.get(f"/routes/days/{d2['RouteDayId']}/pdvs").json()) == 2
    assert len(client.get(f"/routes/{r['RouteId']}/pdvs").json()) == 2
    assert client.delete(f"/routes/days/{d1['RouteDayId']}/pdvs/{pid}").status_code == 404
    actions = _audit_actions(r["RouteId"])
    assert actions[-1][0] == "ROUTE_DAY_PDV_DEL" and actions[-1][1]["pdvId"] == pid

    # Volver a sumarlo (solo a ese día) y no duplicar.
    body = {"RouteDayId": d1["RouteDayId"], "PdvId": pid, "PlannedOrder": 9}
    assert client.post(f"/routes/days/{d1['RouteDayId']}/pdvs", json=body).status_code == 201
    assert client.post(f"/routes/days/{d1['RouteDayId']}/pdvs", json=body).status_code == 409
    assert _audit_actions(r["RouteId"])[-1][0] == "ROUTE_DAY_PDV_ADD"


def test_quitar_pdv_con_visita_409(client):
    t = _trade(client)
    r = _route(client, t["UserId"], pdvs=2)
    d = _day(client, r["RouteId"], MONDAY)
    _add_visit(d["RouteDayId"], r["pdvIds"][0], t["UserId"])
    resp = client.delete(f"/routes/days/{d['RouteDayId']}/pdvs/{r['pdvIds'][0]}")
    assert resp.status_code == 409 and "visita" in resp.json()["detail"]
    # El otro PDV del mismo día (sin visita) sí se puede quitar.
    assert client.delete(f"/routes/days/{d['RouteDayId']}/pdvs/{r['pdvIds'][1]}").status_code == 204


def test_quitar_pdv_de_dia_ajeno_403(client):
    mgr, other = _team(client)["mgr"], _team(client)["other"]
    r = _route(client, other["UserId"], pdvs=1)
    d = _day(client, r["RouteId"], MONDAY)
    resp = client.delete(f"/routes/days/{d['RouteDayId']}/pdvs/{r['pdvIds'][0]}", headers=_login(client, mgr["Email"]))
    assert resp.status_code == 403


# ---------------------------------------------------------------------------
# POST /routes/{id}/days — duplicados
# ---------------------------------------------------------------------------

def test_crear_dia_duplicado_409_y_no_duplica(client):
    t = _trade(client)
    r = _route(client, t["UserId"], pdvs=1)
    _day(client, r["RouteId"], MONDAY, Origin="board")
    resp = client.post(f"/routes/{r['RouteId']}/days", json={"WorkDate": MONDAY.isoformat()})
    assert resp.status_code == 409 and "ya tiene un día" in resp.json()["detail"]
    assert len(client.get(f"/routes/{r['RouteId']}/days").json()) == 1
    # Otra fecha: se crea normal. Solo el alta con Origin deja rastro (los editores generan en lote).
    _day(client, r["RouteId"], MONDAY + timedelta(days=1))
    creates = [p for a, p in _audit_actions(r["RouteId"]) if a == "ROUTE_DAY_CREATE"]
    assert len(creates) == 1 and creates[0]["origen"] == "board" and creates[0]["despues"]["WorkDate"] == MONDAY.isoformat()


def test_crear_dia_para_otro_trade_es_un_prestamo_dentro_de_la_jerarquia(client):
    team = _team(client)
    mgr, mine, mine2, other = team["mgr"], team["mine"], team["mine2"], team["other"]
    r = _route(client, mine["UserId"], pdvs=1)
    hdr = _login(client, mgr["Email"])
    # Fuera del equipo: no.
    assert client.post(f"/routes/{r['RouteId']}/days", json={"WorkDate": MONDAY.isoformat(), "AssignedUserId": other["UserId"]}, headers=hdr).status_code == 403
    # Dentro del equipo: día prestado, auditado con los dos trades.
    resp = client.post(f"/routes/{r['RouteId']}/days", json={"WorkDate": MONDAY.isoformat(), "AssignedUserId": mine2["UserId"], "Origin": "board"}, headers=hdr)
    assert resp.status_code == 201 and resp.json()["AssignedUserId"] == mine2["UserId"]
    action, payload = _audit_actions(r["RouteId"])[-1]
    assert action == "ROUTE_DAY_CREATE" and payload["prestado"] == {"de": mine["UserId"], "a": mine2["UserId"]}
    row = next(x for x in _board(client)["days"] if x["routeDayId"] == resp.json()["RouteDayId"])
    assert row["lent"] is True and row["userId"] == mine2["UserId"] and row["ownerUserId"] == mine["UserId"] and row["ownerName"]
    # El dueño puede tener su propio día esa misma fecha (la clave es ruta + fecha + trade).
    own = client.post(f"/routes/{r['RouteId']}/days", json={"WorkDate": MONDAY.isoformat(), "AssignedUserId": mine["UserId"]}, headers=hdr)
    assert own.status_code == 201
    assert next(x for x in _board(client)["days"] if x["routeDayId"] == own.json()["RouteDayId"])["lent"] is False
    # Ruta de un trade ajeno al equipo: no se presta, ni siquiera a alguien del equipo.
    foreign = _route(client, other["UserId"], pdvs=1)
    assert client.post(f"/routes/{foreign['RouteId']}/days", json={"WorkDate": MONDAY.isoformat(), "AssignedUserId": mine["UserId"]}, headers=hdr).status_code == 403
    # Ruta sin asignar (comportamiento previo): el día va a nombre de un trade del equipo.
    free = client.post("/routes", json={"Name": f"BR_{_uid()}", "IsActive": True}, headers=hdr).json()
    assert client.post(f"/routes/{free['RouteId']}/days", json={"WorkDate": MONDAY.isoformat(), "AssignedUserId": other["UserId"]}, headers=hdr).status_code == 403
    assert client.post(f"/routes/{free['RouteId']}/days", json={"WorkDate": MONDAY.isoformat(), "AssignedUserId": mine["UserId"]}, headers=hdr).status_code == 201
    # Un trade no presta sus propios días.
    assert client.post(f"/routes/{r['RouteId']}/days", json={"WorkDate": (MONDAY + timedelta(days=1)).isoformat(), "AssignedUserId": mine2["UserId"]}, headers=_login(client, mine["Email"])).status_code == 403


def test_borrar_dia_desde_tablero_audita(client):
    t = _trade(client)
    r = _route(client, t["UserId"], pdvs=1)
    d = _day(client, r["RouteId"], MONDAY)
    assert client.delete(f"/routes/days/{d['RouteDayId']}", params={"origin": "board"}).status_code == 204
    action, payload = _audit_actions(r["RouteId"])[-1]
    assert action == "ROUTE_DAY_DELETE" and payload["antes"]["WorkDate"] == MONDAY.isoformat()


# ---------------------------------------------------------------------------
# PATCH /routes/days/{id} — mover solo este día
# ---------------------------------------------------------------------------

def test_mover_dia_de_fecha(client):
    a = _team(client)["mine"]
    r = _route(client, a["UserId"], pdvs=2)
    d = _day(client, r["RouteId"], MONDAY)
    wed = MONDAY + timedelta(days=2)
    resp = client.patch(f"/routes/days/{d['RouteDayId']}", json={"WorkDate": wed.isoformat(), "AssignedUserId": a["UserId"]})
    assert resp.status_code == 200, resp.text
    assert resp.json()["WorkDate"] == wed.isoformat() and resp.json()["AssignedUserId"] == a["UserId"]
    assert len(client.get(f"/routes/days/{d['RouteDayId']}/pdvs").json()) == 2  # los PDVs del día no se pierden
    action, payload = _audit_actions(r["RouteId"])[-1]
    assert action == "ROUTE_DAY_MOVE" and payload["routeDayId"] == d["RouteDayId"]
    assert payload["antes"] == {"WorkDate": MONDAY.isoformat()} and payload["despues"] == {"WorkDate": wed.isoformat()}
    row = next(x for x in _board(client)["days"] if x["routeDayId"] == d["RouteDayId"])
    assert row["userId"] == a["UserId"] and row["workDate"] == wed.isoformat()


def _close_open_visits():
    """Un usuario no puede abrir otra visita con una OPEN: se cierran por DB entre pasos."""
    db = _db()
    db.query(VisitModel).filter(VisitModel.Status.in_(["OPEN", "IN_PROGRESS"])).update({"Status": "CLOSED"}, synchronize_session=False)
    db.commit(); db.close()


def _lent_marks():
    from app.services.route_lending import lent_day_owners
    db = _db()
    try:
        return dict(lent_day_owners(db))
    finally:
        db.close()


def test_prestar_un_dia_a_otro_trade_y_devolverlo(client):
    team = _team(client)
    mgr, a, b, other = team["mgr"], team["mine"], team["mine2"], team["other"]
    hdr = _login(client, mgr["Email"])
    r = _route(client, a["UserId"], pdvs=2)
    d = _day(client, r["RouteId"], MONDAY)
    did = d["RouteDayId"]
    # Fuera de la jerarquía del que opera: ni el destino ni la ruta.
    assert client.patch(f"/routes/days/{did}", json={"AssignedUserId": other["UserId"]}, headers=hdr).status_code == 403
    foreign = _route(client, other["UserId"], pdvs=1)
    fd = _day(client, foreign["RouteId"], MONDAY)
    assert client.patch(f"/routes/days/{fd['RouteDayId']}", json={"AssignedUserId": a["UserId"]}, headers=hdr).status_code == 403
    for who in (team["ejecutivo"], team["regional_out"]):  # roles que _assert_route_access deja pasar
        assert client.patch(f"/routes/days/{did}", json={"AssignedUserId": b["UserId"]}, headers=_login(client, who["Email"])).status_code == 403
    assert did not in _lent_marks()

    # Préstamo dentro del equipo (y de paso cambia de fecha): queda marcado y auditado con ambos trades.
    tue = MONDAY + timedelta(days=1)
    resp = client.patch(f"/routes/days/{did}", json={"WorkDate": tue.isoformat(), "AssignedUserId": b["UserId"]}, headers=hdr)
    assert resp.status_code == 200 and resp.json()["AssignedUserId"] == b["UserId"]
    assert _lent_marks()[did] == a["UserId"]
    action, payload = _audit_actions(r["RouteId"])[-1]
    assert action == "ROUTE_DAY_MOVE"
    assert payload["antes"] == {"WorkDate": MONDAY.isoformat(), "AssignedUserId": a["UserId"]}
    assert payload["despues"] == {"WorkDate": tue.isoformat(), "AssignedUserId": b["UserId"]}
    assert payload["prestado"] == {"duenoRuta": a["UserId"], "antes": False, "despues": True}
    row = next(x for x in _board(client)["days"] if x["routeDayId"] == did)
    assert row["lent"] is True and row["userId"] == b["UserId"] and row["ownerUserId"] == a["UserId"]
    assert client.get(f"/routes/{r['RouteId']}").json()["AssignedUserId"] == a["UserId"]  # la ruta sigue siendo de A
    # La marca no se toca por la API genérica de settings (impacta en el KPI 2).
    assert client.put(f"/settings/routeday_lent:{did}", json={"Value": "1"}).status_code == 403
    assert not any(x["Key"].startswith("routeday_lent:") for x in client.get("/settings").json())

    # Devolverlo al dueño saca la marca.
    resp = client.patch(f"/routes/days/{did}", json={"AssignedUserId": a["UserId"]}, headers=hdr)
    assert resp.status_code == 200 and did not in _lent_marks()
    payload = _audit_actions(r["RouteId"])[-1][1]
    assert payload["prestado"] == {"duenoRuta": a["UserId"], "antes": True, "despues": False}
    assert next(x for x in _board(client)["days"] if x["routeDayId"] == did)["lent"] is False


def test_prestamo_se_limpia_al_borrar_el_dia_o_reasignar_la_ruta(client):
    team = _team(client)
    a, b, c = team["mine"], team["mine2"], team["other"]
    r = _route(client, a["UserId"], pdvs=1)
    d1 = _day(client, r["RouteId"], MONDAY)
    d2 = _day(client, r["RouteId"], MONDAY + timedelta(days=1))
    for d in (d1, d2):
        assert client.patch(f"/routes/days/{d['RouteDayId']}", json={"AssignedUserId": b["UserId"]}).status_code == 200
    assert {d1["RouteDayId"], d2["RouteDayId"]} <= set(_lent_marks())
    assert client.delete(f"/routes/days/{d1['RouteDayId']}", params={"origin": "board"}).status_code == 204
    assert d1["RouteDayId"] not in _lent_marks()
    # "Toda la ruta de acá en adelante": los días futuros (también el prestado) pasan al nuevo dueño.
    assert client.patch(f"/routes/{r['RouteId']}", json={"AssignedUserId": c["UserId"]}).status_code == 200
    assert client.get(f"/routes/days/{d2['RouteDayId']}").json()["AssignedUserId"] == c["UserId"]
    assert d2["RouteDayId"] not in _lent_marks()


def test_el_trade_que_recibe_el_dia_lo_puede_trabajar(client):
    """Flujo de campo de punta a punta para un día prestado HOY: lo ve en su ruta del día,
    abre el PDV, hace check-in / visita atada al día, cambia el estado del día y ve los
    formularios de la ruta. El dueño ya no lo tiene ese día (pero conserva la ruta)."""
    from app.models.form import Form as FormModel
    from app.models.route import RouteForm as RouteFormModel

    team = _team(client)
    a, b = team["mine"], team["mine2"]
    ha, hb = _login(client, a["Email"]), _login(client, b["Email"])
    r = _route(client, a["UserId"], pdvs=2)
    db = _db()
    form = FormModel(Name=f"F_{_uid()}", Version=1, IsActive=True)
    db.add(form); db.flush()
    db.add(RouteFormModel(RouteId=r["RouteId"], FormId=form.FormId, SortOrder=1))
    db.commit(); form_id = form.FormId; db.close()
    d = _day(client, r["RouteId"], TODAY)
    did, p0, p1 = d["RouteDayId"], r["pdvIds"][0], r["pdvIds"][1]

    def today_pdvs(user, hdr):
        rows = client.get("/routes/day-detail", params={"date": TODAY.isoformat(), "user_id": user["UserId"]}, headers=hdr).json()
        return {x["PdvId"] for x in rows if x["RouteDayId"] == did}

    # Antes del préstamo: B no ve ni el día ni los PDVs.
    assert today_pdvs(a, ha) == {p0, p1} and today_pdvs(b, hb) == set()
    assert client.get(f"/pdvs/{p0}", headers=hb).status_code in (403, 404)
    assert form_id not in {f["FormId"] for f in client.get("/routes/my-forms", headers=hb).json()}

    assert client.patch(f"/routes/days/{did}", json={"AssignedUserId": b["UserId"]}).status_code == 200

    # Después: el día es de B hoy; A ya no lo tiene (conserva la ruta y sus PDVs).
    assert today_pdvs(b, hb) == {p0, p1} and today_pdvs(a, ha) == set()
    assert did in {x["RouteDayId"] for x in client.get("/routes/all-days", params={"user_id": b["UserId"]}, headers=hb).json()}
    assert did not in {x["RouteDayId"] for x in client.get("/routes/all-days", params={"user_id": a["UserId"]}, headers=ha).json()}
    assert client.get(f"/pdvs/{p0}", headers=hb).status_code == 200
    assert client.get(f"/pdvs/{p0}", headers=ha).status_code == 200
    assert client.get(f"/routes/{r['RouteId']}", headers=ha).json()["AssignedUserId"] == a["UserId"]
    assert [f["FormId"] for f in client.get(f"/routes/days/{did}/forms", headers=hb).json()] == [form_id]
    assert form_id in {f["FormId"] for f in client.get("/routes/my-forms", headers=hb).json()}
    # B arranca el día y registra una visita: queda atada al día prestado.
    resp = client.patch(f"/routes/days/{did}", json={"Status": "IN_PROGRESS"}, headers=hb)
    assert resp.status_code == 200 and resp.json()["Status"] == "IN_PROGRESS"
    _close_open_visits()
    v = client.post("/visits", json={"PdvId": p0, "UserId": b["UserId"], "RouteDayId": did, "Status": "OPEN"}, headers=hb)
    assert v.status_code == 201 and v.json()["RouteDayId"] == did
    statuses = {x["PdvId"]: x["ExecutionStatus"] for x in client.get(f"/routes/days/{did}/pdvs", headers=hb).json()}
    assert statuses[p0] == "IN_PROGRESS"
    assert client.patch(f"/routes/days/{did}/pdvs/{p0}", json={"ExecutionStatus": "DONE"}, headers=hb).status_code == 200
    # Sin RouteDayId (celular con datos viejos): el servidor lo resuelve al día prestado.
    _close_open_visits()
    v2 = client.post("/visits", json={"PdvId": p1, "UserId": b["UserId"], "Status": "OPEN"}, headers=hb)
    assert v2.status_code == 201 and v2.json()["RouteDayId"] == did
    # El dueño no puede cargar visitas contra ese día: la suya queda sin día.
    va = client.post("/visits", json={"PdvId": p1, "UserId": a["UserId"], "RouteDayId": did, "Status": "OPEN"}, headers=ha)
    assert va.status_code == 201 and va.json()["RouteDayId"] is None
    # Un tercero no puede cambiarle el estado al día.
    assert client.patch(f"/routes/days/{did}", json={"Status": "COMPLETED"}, headers=_login(client, team["other"]["Email"])).status_code == 403
    _close_open_visits()


def test_dia_prestado_que_ya_paso_solo_deja_ver_lo_que_se_visito(client):
    from app.services.route_lending import mark_lent

    team = _team(client)
    a, b = team["mine"], team["mine2"]
    hb = _login(client, b["Email"])
    r = _route(client, a["UserId"], pdvs=2)
    past = _day(client, r["RouteId"], TODAY - timedelta(days=3))
    db = _db()
    db.query(RouteDayModel).filter(RouteDayModel.RouteDayId == past["RouteDayId"]).update({"AssignedUserId": b["UserId"]})
    mark_lent(db, past["RouteDayId"], a["UserId"])
    db.commit(); db.close()
    _add_visit(past["RouteDayId"], r["pdvIds"][0], b["UserId"])
    assert client.get(f"/pdvs/{r['pdvIds'][0]}", headers=hb).status_code == 200      # su historial
    assert client.get(f"/pdvs/{r['pdvIds'][1]}", headers=hb).status_code in (403, 404)  # no lo visitó


def test_mover_solo_status_no_audita_ni_cambia_nada_mas(client):
    t = _trade(client)
    r = _route(client, t["UserId"], pdvs=1)
    d = _day(client, r["RouteId"], MONDAY)
    resp = client.patch(f"/routes/days/{d['RouteDayId']}", json={"Status": "IN_PROGRESS"})
    assert resp.status_code == 200 and resp.json()["Status"] == "IN_PROGRESS" and resp.json()["WorkDate"] == MONDAY.isoformat()
    assert "ROUTE_DAY_MOVE" not in [a for a, _ in _audit_actions(r["RouteId"])]
    # En curso: ya no se mueve.
    resp = client.patch(f"/routes/days/{d['RouteDayId']}", json={"WorkDate": (MONDAY + timedelta(days=1)).isoformat()})
    assert resp.status_code == 409


def test_mover_dia_con_visitas_409(client):
    t = _trade(client)
    r = _route(client, t["UserId"], pdvs=1)
    d = _day(client, r["RouteId"], MONDAY)
    _add_visit(d["RouteDayId"], r["pdvIds"][0], t["UserId"])
    resp = client.patch(f"/routes/days/{d['RouteDayId']}", json={"WorkDate": (MONDAY + timedelta(days=1)).isoformat()})
    assert resp.status_code == 409 and "visitas" in resp.json()["detail"]
    assert client.get(f"/routes/days/{d['RouteDayId']}").json()["WorkDate"] == MONDAY.isoformat()


def test_mover_dia_despues_de_fecha_fin_400(client):
    t = _trade(client)
    r = _route(client, t["UserId"], pdvs=1, EndDate=(MONDAY + timedelta(days=2)).isoformat())
    d = _day(client, r["RouteId"], MONDAY)
    resp = client.patch(f"/routes/days/{d['RouteDayId']}", json={"WorkDate": (MONDAY + timedelta(days=3)).isoformat()})
    assert resp.status_code == 400 and "termina" in resp.json()["detail"]
    assert client.patch(f"/routes/days/{d['RouteDayId']}", json={"WorkDate": (MONDAY + timedelta(days=2)).isoformat()}).status_code == 200


def test_mover_dia_a_fecha_con_otro_dia_de_la_misma_ruta_409(client):
    t = _trade(client)
    r = _route(client, t["UserId"], pdvs=1)
    d1 = _day(client, r["RouteId"], MONDAY)
    _day(client, r["RouteId"], MONDAY + timedelta(days=1))
    resp = client.patch(f"/routes/days/{d1['RouteDayId']}", json={"WorkDate": (MONDAY + timedelta(days=1)).isoformat()})
    assert resp.status_code == 409 and "ya tiene un día" in resp.json()["detail"]
    # Otra ruta del mismo trade ese día NO bloquea (el solapamiento solo se avisa).
    r2 = _route(client, t["UserId"], pdvs=1)
    d2 = _day(client, r2["RouteId"], MONDAY + timedelta(days=3))
    assert client.patch(f"/routes/days/{d2['RouteDayId']}", json={"WorkDate": MONDAY.isoformat()}).status_code == 200


def test_mover_dia_pasado_o_a_fecha_pasada_400(client):
    t = _trade(client)
    r = _route(client, t["UserId"], pdvs=1)
    past = _day(client, r["RouteId"], TODAY - timedelta(days=2))
    assert client.patch(f"/routes/days/{past['RouteDayId']}", json={"WorkDate": MONDAY.isoformat()}).status_code == 400
    fut = _day(client, r["RouteId"], MONDAY)
    assert client.patch(f"/routes/days/{fut['RouteDayId']}", json={"WorkDate": (TODAY - timedelta(days=1)).isoformat()}).status_code == 400


def test_mover_dia_respeta_jerarquia(client):
    team = _team(client)
    mgr, mine, other = team["mgr"], team["mine"], team["other"]
    hdr = _login(client, mgr["Email"])
    r = _route(client, mine["UserId"], pdvs=1)
    d = _day(client, r["RouteId"], MONDAY)
    assert client.patch(f"/routes/days/{d['RouteDayId']}", json={"WorkDate": (MONDAY + timedelta(days=1)).isoformat()}, headers=hdr).status_code == 200
    # Día de una ruta ajena: 403.
    r2 = _route(client, other["UserId"], pdvs=1)
    d2 = _day(client, r2["RouteId"], MONDAY)
    assert client.patch(f"/routes/days/{d2['RouteDayId']}", json={"WorkDate": (MONDAY + timedelta(days=1)).isoformat()}, headers=hdr).status_code == 403
    # Usuario inexistente: 400.
    assert client.patch(f"/routes/days/{d['RouteDayId']}", json={"AssignedUserId": 99999999}).status_code == 400


# ---------------------------------------------------------------------------
# Regresiones de la revisión independiente (2026-11-19)
# ---------------------------------------------------------------------------

def test_rev1_vendedor_no_mueve_ni_recorta_sus_dias(client):
    """Un trade no reprograma ni achica sus propios días (denominador del KPI 2);
    el cambio de estado del día sigue siendo suyo."""
    v = _team(client)["mine"]
    h = _login(client, v["Email"])
    r = _route(client, v["UserId"], pdvs=3)
    past = _day(client, r["RouteId"], TODAY - timedelta(days=2))
    today = _day(client, r["RouteId"], TODAY)
    _add_visit(past["RouteDayId"], r["pdvIds"][0], v["UserId"])
    for day in (past, today):
        for p in r["pdvIds"][1:]:
            assert client.delete(f"/routes/days/{day['RouteDayId']}/pdvs/{p}", headers=h).status_code == 403
    assert client.patch(f"/routes/days/{today['RouteDayId']}", json={"WorkDate": (TODAY + timedelta(days=9)).isoformat()}, headers=h).status_code == 403
    assert client.delete(f"/routes/days/{today['RouteDayId']}", params={"origin": "board"}, headers=h).status_code == 403
    assert len(client.get(f"/routes/days/{past['RouteDayId']}/pdvs").json()) == 3
    assert client.get(f"/routes/days/{today['RouteDayId']}").json()["WorkDate"] == TODAY.isoformat()
    # Lo que ya hacía: estado del día (PATCH solo Status).
    resp = client.patch(f"/routes/days/{today['RouteDayId']}", json={"Status": "IN_PROGRESS"}, headers=h)
    assert resp.status_code == 200 and resp.json()["Status"] == "IN_PROGRESS"


def test_rev2_ejecutivo_y_regional_respetan_jerarquia(client):
    """_assert_route_access deja pasar a ejecutivo / regional_manager: las mutaciones del
    tablero validan con visible_user_ids."""
    team = _team(client)
    owner = team["other"]  # fuera de la jerarquía de ejecutivo y de regional_out
    r = _route(client, owner["UserId"], pdvs=2)
    d = _day(client, r["RouteId"], MONDAY)
    extra = _pdv(client)
    for who in (team["ejecutivo"], team["regional_out"]):
        h = _login(client, who["Email"])
        assert client.patch(f"/routes/days/{d['RouteDayId']}", json={"WorkDate": (MONDAY + timedelta(days=1)).isoformat()}, headers=h).status_code == 403
        assert client.delete(f"/routes/days/{d['RouteDayId']}/pdvs/{r['pdvIds'][0]}", headers=h).status_code == 403
        body = {"RouteDayId": d["RouteDayId"], "PdvId": extra["PdvId"], "PlannedOrder": 9}
        assert client.post(f"/routes/days/{d['RouteDayId']}/pdvs", json=body, headers=h).status_code == 403
        assert client.delete(f"/routes/days/{d['RouteDayId']}", params={"origin": "board"}, headers=h).status_code == 403
        assert client.post(f"/routes/days/{d['RouteDayId']}/shift-weekday", json={"WorkDate": (MONDAY + timedelta(days=1)).isoformat()}, headers=h).status_code == 403
    assert client.get(f"/routes/days/{d['RouteDayId']}").json()["WorkDate"] == MONDAY.isoformat()
    assert len(client.get(f"/routes/days/{d['RouteDayId']}/pdvs").json()) == 2
    # Un regional con el trade en su sub-árbol (regional → mgr → mine) sí puede.
    r2 = _route(client, team["mine"]["UserId"], pdvs=2)
    d2 = _day(client, r2["RouteId"], MONDAY)
    h = _login(client, team["regional"]["Email"])
    assert client.patch(f"/routes/days/{d2['RouteDayId']}", json={"WorkDate": (MONDAY + timedelta(days=1)).isoformat()}, headers=h).status_code == 200
    assert client.delete(f"/routes/days/{d2['RouteDayId']}/pdvs/{r2['pdvIds'][0]}", headers=h).status_code == 204
    assert client.delete(f"/routes/days/{d2['RouteDayId']}", params={"origin": "board"}, headers=h).status_code == 204


def test_rev4_dia_bloqueado_no_se_edita(client):
    """La guarda `locked` vive en el servidor: día pasado → ni sumar ni quitar PDVs ni
    borrarlo desde el tablero; borrar exige además PLANIFICADO y sin ejecución."""
    t = _trade(client)
    r = _route(client, t["UserId"], pdvs=2)
    past = _day(client, r["RouteId"], TODAY - timedelta(days=5))
    extra = _pdv(client)
    assert client.delete(f"/routes/days/{past['RouteDayId']}/pdvs/{r['pdvIds'][0]}").status_code == 409
    body = {"RouteDayId": past["RouteDayId"], "PdvId": extra["PdvId"], "PlannedOrder": 9}
    assert client.post(f"/routes/days/{past['RouteDayId']}/pdvs", json=body).status_code == 409
    assert client.delete(f"/routes/days/{past['RouteDayId']}", params={"origin": "board"}).status_code == 409
    assert len(client.get(f"/routes/days/{past['RouteDayId']}/pdvs").json()) == 2
    # Futuro pero empezado (un PDV ya no está PENDING) o en curso: no se borra desde el tablero.
    started = _day(client, r["RouteId"], MONDAY)
    client.patch(f"/routes/days/{started['RouteDayId']}/pdvs/{r['pdvIds'][0]}", json={"ExecutionStatus": "DONE"})
    assert client.delete(f"/routes/days/{started['RouteDayId']}", params={"origin": "board"}).status_code == 409
    running = _day(client, r["RouteId"], MONDAY + timedelta(days=1))
    client.patch(f"/routes/days/{running['RouteDayId']}", json={"Status": "IN_PROGRESS"})
    assert client.delete(f"/routes/days/{running['RouteDayId']}", params={"origin": "board"}).status_code == 409
    # El borrado de los editores (sin origin) no cambia: un día pasado sin visitas se borra.
    assert client.delete(f"/routes/days/{past['RouteDayId']}").status_code == 204


def test_rev4_sumar_pdv_a_un_dia_aplica_reglas_de_campana(client):
    team = _team(client)
    t = team["mine"]
    camp = _route(client, t["UserId"], pdvs=1, RouteType="campaign", EndDate=(MONDAY + timedelta(days=30)).isoformat())
    d = _day(client, camp["RouteId"], MONDAY)
    extra = _pdv(client)
    body = {"RouteDayId": d["RouteDayId"], "PdvId": extra["PdvId"], "PlannedOrder": 9}
    assert client.post(f"/routes/days/{d['RouteDayId']}/pdvs", json=body, headers=_login(client, t["Email"])).status_code == 403
    assert client.post(f"/routes/days/{d['RouteDayId']}/pdvs", json=body, headers=_login(client, team["outsider"]["Email"])).status_code == 403
    assert client.post(f"/routes/days/{d['RouteDayId']}/pdvs", json=body).status_code == 201


def test_rev5_visita_con_routeday_viejo_no_ata_dia_futuro(client):
    """Celular con datos viejos: manda el RouteDayId de un día que el tablero ya movió.
    La visita se crea igual (no se pierde) pero no queda atada al día futuro."""
    _close_open_visits()
    t = _team(client)["mine2"]
    h = _login(client, t["Email"])
    r = _route(client, t["UserId"], pdvs=2)
    d = _day(client, r["RouteId"], TODAY)
    assert client.patch(f"/routes/days/{d['RouteDayId']}", json={"WorkDate": (TODAY + timedelta(days=6)).isoformat()}).status_code == 200
    v = client.post("/visits", json={"PdvId": r["pdvIds"][0], "UserId": t["UserId"], "RouteDayId": d["RouteDayId"], "Status": "OPEN"}, headers=h)
    assert v.status_code == 201, v.text
    assert v.json()["RouteDayId"] is None
    statuses = {p["PdvId"]: p["ExecutionStatus"] for p in client.get(f"/routes/days/{d['RouteDayId']}/pdvs").json()}
    assert set(statuses.values()) == {"PENDING"}
    row = next(x for x in _board(client, date_from=TODAY + timedelta(days=6), date_to=TODAY + timedelta(days=6))["days"] if x["routeDayId"] == d["RouteDayId"])
    assert row["hasVisits"] is False and row["locked"] is False
    db = _db()
    db.query(VisitModel).filter(VisitModel.VisitId == v.json()["VisitId"]).update({"Status": "CLOSED"})
    db.commit(); db.close()

    # El día de OTRO usuario tampoco se ata.
    other = _team(client)["other"]
    r2 = _route(client, other["UserId"], pdvs=1)
    d2 = _day(client, r2["RouteId"], TODAY)
    v2 = client.post("/visits", json={"PdvId": r["pdvIds"][1], "UserId": t["UserId"], "RouteDayId": d2["RouteDayId"], "Status": "OPEN"}, headers=h)
    assert v2.status_code == 201 and v2.json()["RouteDayId"] is None
    db = _db()
    db.query(VisitModel).filter(VisitModel.VisitId == v2.json()["VisitId"]).update({"Status": "CLOSED"})
    db.commit(); db.close()


def test_rev5_visita_con_routeday_de_hoy_o_pasado_se_respeta(client):
    """Casos legítimos intactos: el día de hoy, y un día pasado (visita offline que
    sincroniza después)."""
    _close_open_visits()
    t = _team(client)["mine2"]
    h = _login(client, t["Email"])
    r = _route(client, t["UserId"], pdvs=2)
    today = _day(client, r["RouteId"], TODAY)
    past = _day(client, r["RouteId"], TODAY - timedelta(days=1))
    v = client.post("/visits", json={"PdvId": r["pdvIds"][0], "UserId": t["UserId"], "RouteDayId": today["RouteDayId"], "Status": "OPEN"}, headers=h)
    assert v.status_code == 201 and v.json()["RouteDayId"] == today["RouteDayId"]
    statuses = {p["PdvId"]: p["ExecutionStatus"] for p in client.get(f"/routes/days/{today['RouteDayId']}/pdvs").json()}
    assert statuses[r["pdvIds"][0]] == "IN_PROGRESS"
    db = _db()
    db.query(VisitModel).filter(VisitModel.VisitId == v.json()["VisitId"]).update({"Status": "CLOSED"})
    db.commit(); db.close()
    v2 = client.post("/visits", json={"PdvId": r["pdvIds"][1], "UserId": t["UserId"], "RouteDayId": past["RouteDayId"], "Status": "OPEN"}, headers=h)
    assert v2.status_code == 201 and v2.json()["RouteDayId"] == past["RouteDayId"]
    db = _db()
    db.query(VisitModel).filter(VisitModel.VisitId == v2.json()["VisitId"]).update({"Status": "CLOSED"})
    db.commit(); db.close()


def _other_users_day(route_id, work_date, user_id):
    """Como start-today: otro usuario con su propio día de la misma ruta y fecha."""
    db = _db()
    rd = RouteDayModel(RouteId=route_id, WorkDate=work_date, AssignedUserId=user_id, Status="PLANNED")
    db.add(rd); db.commit()
    rid = rd.RouteDayId
    db.close()
    return rid


def test_rev6_dias_de_otro_usuario_en_la_misma_ruta_y_fecha(client):
    team = _team(client)
    a, b = team["mine"], team["other"]
    r = _weekly_route(client, a["UserId"], weeks=2)
    wed = MONDAY + timedelta(days=2)
    # b (activador) tiene su propio día el lunes y el miércoles de la 1ª semana.
    b_mon = _other_users_day(r["RouteId"], MONDAY, b["UserId"])
    b_wed = _other_users_day(r["RouteId"], wed, b["UserId"])
    # Mover / correr los días de a no borra ni mueve los de b, y el miércoles de b no cuenta como choque.
    res = client.post(f"/routes/days/{r['days'][0]['RouteDayId']}/shift-weekday", json={"WorkDate": wed.isoformat()})
    assert res.status_code == 200, res.text
    assert res.json()["moved"] == 2 and res.json()["removed"] == 0
    db = _db()
    days = {d.RouteDayId: (d.WorkDate, d.AssignedUserId) for d in db.query(RouteDayModel).filter(RouteDayModel.RouteId == r["RouteId"])}
    db.close()
    assert days[b_mon] == (MONDAY, b["UserId"]) and days[b_wed] == (wed, b["UserId"])
    assert days[r["days"][0]["RouteDayId"]] == (wed, a["UserId"])
    # Alta y movimiento: el duplicado es por (ruta, fecha, trade).
    thu = MONDAY + timedelta(days=3)
    b_thu = _other_users_day(r["RouteId"], thu, b["UserId"])
    created = client.post(f"/routes/{r['RouteId']}/days", json={"WorkDate": thu.isoformat()})
    assert created.status_code == 201
    assert client.post(f"/routes/{r['RouteId']}/days", json={"WorkDate": thu.isoformat()}).status_code == 409
    fri = MONDAY + timedelta(days=4)
    _other_users_day(r["RouteId"], fri, b["UserId"])
    assert client.patch(f"/routes/days/{created.json()['RouteDayId']}", json={"WorkDate": fri.isoformat()}).status_code == 200
    assert b_thu in {d["RouteDayId"] for d in client.get(f"/routes/{r['RouteId']}/days").json()}


def test_rev7_candidatos_ruta_primero_y_zona_por_jerarquia(client):
    from app.models import PDV as PDVModel
    from app.models.zone import Zone as ZoneModel

    team = _team(client)
    mgr, mine, other = team["mgr"], team["mine"], team["other"]
    db = _db()
    z = ZoneModel(Name=f"Z_{_uid()}"); db.add(z); db.commit(); zid = z.ZoneId
    ch = client.post("/channels", json={"Name": f"C_{_uid()}"}).json()["ChannelId"]
    for i in range(120):  # ajenos al equipo de mgr
        db.add(PDVModel(Name=f"AAA zona {i:03d}", ChannelId=ch, ZoneId=zid, IsActive=True, AssignedUserId=other["UserId"]))
    own = PDVModel(Name="MMM del equipo", ChannelId=ch, ZoneId=zid, IsActive=True, AssignedUserId=mine["UserId"])
    db.add(own); db.commit()
    own_id = own.PdvId
    foreign_id = db.query(PDVModel.PdvId).filter(PDVModel.ZoneId == zid, PDVModel.AssignedUserId == other["UserId"]).first()[0]
    db.close()
    r = _route(client, mine["UserId"], pdvs=0, ZoneId=zid)
    p = client.post("/pdvs", json={"Name": "ZZZ de la ruta", "ChannelId": ch, "IsActive": True}).json()
    assert client.post(f"/routes/{r['RouteId']}/pdvs", json={"PdvId": p["PdvId"], "SortOrder": 1}).status_code == 201
    d = _day(client, r["RouteId"], MONDAY)
    assert client.delete(f"/routes/days/{d['RouteDayId']}/pdvs/{p['PdvId']}").status_code == 204

    # Admin: el PDV de la ruta va primero aunque la zona tenga 120 que ordenan antes.
    c = client.get(f"/routes/days/{d['RouteDayId']}/pdv-candidates").json()
    assert len(c) == 30 and c[0]["pdvId"] == p["PdvId"] and c[0]["inRoute"] is True
    assert sum(1 for x in c if x["inRoute"]) == 1
    # Manager: de la zona solo ve los PDVs de su jerarquía.
    hdr = _login(client, mgr["Email"])
    c = client.get(f"/routes/days/{d['RouteDayId']}/pdv-candidates", headers=hdr).json()
    assert [x["pdvId"] for x in c] == [p["PdvId"], own_id]
    # Y no puede sumar al día un PDV fuera de su visibilidad (sí uno propio o de la ruta).
    def add(pid):
        return client.post(f"/routes/days/{d['RouteDayId']}/pdvs", json={"RouteDayId": d["RouteDayId"], "PdvId": pid, "PlannedOrder": 5}, headers=hdr).status_code
    assert add(foreign_id) == 403
    assert add(own_id) == 201 and add(p["PdvId"]) == 201


def test_rev8_toda_la_ruta_dia_y_trade_en_una_sola_operacion(client):
    team = _team(client)
    mgr, a, b, other = team["mgr"], team["mine"], team["mine2"], team["other"]
    hdr = _login(client, mgr["Email"])
    r = _weekly_route(client, a["UserId"], weeks=3)
    first = r["days"][0]["RouteDayId"]
    thu = MONDAY + timedelta(days=3)
    # Trade fuera del equipo: falla ENTERO (ni la frecuencia ni los días cambian).
    bad = client.post(f"/routes/days/{first}/shift-weekday", json={"WorkDate": thu.isoformat(), "AssignedUserId": other["UserId"]}, headers=hdr)
    assert bad.status_code == 403
    route = client.get(f"/routes/{r['RouteId']}").json()
    assert json.loads(route["FrequencyConfig"])["day"] == 1 and route["AssignedUserId"] == a["UserId"]
    assert {d["WorkDate"] for d in client.get(f"/routes/{r['RouteId']}/days").json()} == {(MONDAY + timedelta(days=7 * i)).isoformat() for i in range(3)}
    # Dentro del equipo: día de la semana + reasignación en la misma transacción.
    ok = client.post(f"/routes/days/{first}/shift-weekday", json={"WorkDate": thu.isoformat(), "AssignedUserId": b["UserId"]}, headers=hdr)
    assert ok.status_code == 200, ok.text
    assert ok.json()["moved"] == 3 and ok.json()["assignedUserId"] == b["UserId"]
    route = client.get(f"/routes/{r['RouteId']}").json()
    assert json.loads(route["FrequencyConfig"])["day"] == 4 and route["AssignedUserId"] == b["UserId"]
    days = client.get(f"/routes/{r['RouteId']}/days").json()
    assert {d["WorkDate"] for d in days} == {(thu + timedelta(days=7 * i)).isoformat() for i in range(3)}
    assert {d["AssignedUserId"] for d in days} == {b["UserId"]}
    # Ruta regular: los PDVs pasan al nuevo trade (mismo efecto que PATCH /routes/{id}).
    assert client.get(f"/pdvs/{r['pdvIds'][0]}").json()["AssignedUserId"] == b["UserId"]
    action, payload = _audit_actions(r["RouteId"])[-1]
    assert action == "ROUTE_SHIFT_WEEKDAY"
    assert payload["antes"]["AssignedUserId"] == a["UserId"] and payload["despues"]["AssignedUserId"] == b["UserId"]


def test_mover_dia_de_campana_reglas_de_campana(client):
    team = _team(client)
    mgr, outsider, t = team["mgr"], team["outsider"], team["mine"]
    camp = _route(client, t["UserId"], pdvs=1, RouteType="campaign", EndDate=(MONDAY + timedelta(days=30)).isoformat())
    d = _day(client, camp["RouteId"], MONDAY)
    body = {"WorkDate": (MONDAY + timedelta(days=1)).isoformat()}
    # El trade asignado la ejecuta (estado) pero no la mueve; un manager ajeno tampoco.
    assert client.patch(f"/routes/days/{d['RouteDayId']}", json=body, headers=_login(client, t["Email"])).status_code == 403
    assert client.patch(f"/routes/days/{d['RouteDayId']}", json=body, headers=_login(client, outsider["Email"])).status_code == 403
    assert client.patch(f"/routes/days/{d['RouteDayId']}", json=body, headers=_login(client, mgr["Email"])).status_code == 200


# ---------------------------------------------------------------------------
# POST /routes/days/{id}/shift-weekday — toda la ruta de acá en adelante
# ---------------------------------------------------------------------------

def _js(d):
    return (d.weekday() + 1) % 7


def _weekly_route(client, uid, weeks=4, freq="weekly", **cfg):
    config = {"day": 1, "startDate": TODAY.isoformat(), **cfg}
    r = _route(client, uid, pdvs=2, FrequencyType=freq, FrequencyConfig=json.dumps(config))
    step = 14 if freq == "biweekly" else 7
    r["days"] = [_day(client, r["RouteId"], MONDAY + timedelta(days=step * i)) for i in range(weeks)]
    return r


def test_shift_semanal_corre_config_y_dias_futuros(client):
    t = _trade(client)
    r = _weekly_route(client, t["UserId"])
    second = r["days"][1]  # se arrastra el 2º lunes al jueves: el 1º no se toca
    thu = MONDAY + timedelta(days=7 + 3)
    resp = client.post(f"/routes/days/{second['RouteDayId']}/shift-weekday", json={"WorkDate": thu.isoformat()})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["moved"] == 3 and body["removed"] == 0 and body["kept"] == 0
    assert json.loads(body["frequencyConfig"])["day"] == 4
    dates = sorted(d["WorkDate"] for d in client.get(f"/routes/{r['RouteId']}/days").json())
    assert dates == [MONDAY.isoformat()] + [(MONDAY + timedelta(days=7 * i + 3)).isoformat() for i in (1, 2, 3)]
    # Mismos RouteDay (se movieron, no se recrearon): conservan sus PDVs.
    assert len(client.get(f"/routes/days/{second['RouteDayId']}/pdvs").json()) == 2
    assert json.loads(client.get(f"/routes/{r['RouteId']}").json()["FrequencyConfig"])["day"] == 4
    action, payload = _audit_actions(r["RouteId"])[-1]
    assert action == "ROUTE_SHIFT_WEEKDAY"
    assert json.loads(payload["antes"]["FrequencyConfig"])["day"] == 1 and json.loads(payload["despues"]["FrequencyConfig"])["day"] == 4
    assert len(payload["despues"]["dias"]) == 3


def test_shift_no_toca_dias_con_visitas_ni_empezados(client):
    t = _trade(client)
    r = _weekly_route(client, t["UserId"])
    _add_visit(r["days"][2]["RouteDayId"], r["pdvIds"][0], t["UserId"])
    client.patch(f"/routes/days/{r['days'][3]['RouteDayId']}/pdvs/{r['pdvIds'][0]}", json={"ExecutionStatus": "DONE"})
    resp = client.post(f"/routes/days/{r['days'][0]['RouteDayId']}/shift-weekday", json={"WorkDate": (MONDAY + timedelta(days=1)).isoformat()})
    assert resp.status_code == 200, resp.text
    assert resp.json()["moved"] == 2 and resp.json()["kept"] == 2
    by_id = {d["RouteDayId"]: d["WorkDate"] for d in client.get(f"/routes/{r['RouteId']}/days").json()}
    assert by_id[r["days"][0]["RouteDayId"]] == (MONDAY + timedelta(days=1)).isoformat()
    assert by_id[r["days"][2]["RouteDayId"]] == (MONDAY + timedelta(days=14)).isoformat()
    assert by_id[r["days"][3]["RouteDayId"]] == (MONDAY + timedelta(days=21)).isoformat()
    # El día arrastrado con visitas: 409.
    resp = client.post(f"/routes/days/{r['days'][2]['RouteDayId']}/shift-weekday", json={"WorkDate": (MONDAY + timedelta(days=16)).isoformat()})
    assert resp.status_code == 409


def test_shift_elimina_los_que_pasan_la_fecha_fin_o_chocan(client):
    t = _trade(client)
    end = MONDAY + timedelta(days=15)  # martes de la 3ª semana
    r = _weekly_route(client, t["UserId"], weeks=3)
    assert client.patch(f"/routes/{r['RouteId']}", json={"EndDate": end.isoformat()}).status_code == 200
    # Día cargado a mano el miércoles de la 2ª semana: el lunes de esa semana chocaría.
    manual = _day(client, r["RouteId"], MONDAY + timedelta(days=9))
    resp = client.post(f"/routes/days/{r['days'][0]['RouteDayId']}/shift-weekday", json={"WorkDate": (MONDAY + timedelta(days=2)).isoformat()})
    assert resp.status_code == 200, resp.text
    assert resp.json()["moved"] == 1 and resp.json()["removed"] == 2
    days = {d["RouteDayId"]: d["WorkDate"] for d in client.get(f"/routes/{r['RouteId']}/days").json()}
    assert days == {
        r["days"][0]["RouteDayId"]: (MONDAY + timedelta(days=2)).isoformat(),
        manual["RouteDayId"]: (MONDAY + timedelta(days=9)).isoformat(),
    }


def test_shift_quincenal_mantiene_la_fase(client):
    from app.routers.routes import planned_dates

    t = _trade(client)
    r = _weekly_route(client, t["UserId"], weeks=3, freq="biweekly", startDate=MONDAY.isoformat())
    fri = MONDAY + timedelta(days=4)
    resp = client.post(f"/routes/days/{r['days'][0]['RouteDayId']}/shift-weekday", json={"WorkDate": fri.isoformat()})
    assert resp.status_code == 200, resp.text
    cfg = json.loads(resp.json()["frequencyConfig"])
    assert cfg["day"] == 5 and cfg["startDate"] == fri.isoformat()
    dates = sorted(d["WorkDate"] for d in client.get(f"/routes/{r['RouteId']}/days").json())
    assert dates == [(fri + timedelta(days=14 * i)).isoformat() for i in range(3)]
    # Regenerar desde la frecuencia cae en las mismas semanas que los días corridos.
    planned = planned_dates("biweekly", resp.json()["frequencyConfig"])
    assert {fri + timedelta(days=14 * i) for i in range(3)} <= planned
    assert fri + timedelta(days=7) not in planned


def test_shift_dias_especificos(client):
    t = _trade(client)
    cfg = json.dumps({"days": [1, 3], "startDate": TODAY.isoformat()})
    r = _route(client, t["UserId"], pdvs=1, FrequencyType="specific_days", FrequencyConfig=cfg)
    mon = _day(client, r["RouteId"], MONDAY)
    wed = _day(client, r["RouteId"], MONDAY + timedelta(days=2))
    mon2 = _day(client, r["RouteId"], MONDAY + timedelta(days=7))
    # Lunes → miércoles: la ruta ya se visita los miércoles.
    resp = client.post(f"/routes/days/{mon['RouteDayId']}/shift-weekday", json={"WorkDate": (MONDAY + timedelta(days=2)).isoformat()})
    assert resp.status_code == 409
    # Lunes → viernes.
    resp = client.post(f"/routes/days/{mon['RouteDayId']}/shift-weekday", json={"WorkDate": (MONDAY + timedelta(days=4)).isoformat()})
    assert resp.status_code == 200, resp.text
    assert json.loads(resp.json()["frequencyConfig"])["days"] == [3, 5] and resp.json()["moved"] == 2
    days = {d["RouteDayId"]: d["WorkDate"] for d in client.get(f"/routes/{r['RouteId']}/days").json()}
    assert days[wed["RouteDayId"]] == (MONDAY + timedelta(days=2)).isoformat()
    assert days[mon2["RouteDayId"]] == (MONDAY + timedelta(days=11)).isoformat()


def test_shift_no_aplica(client):
    t = _trade(client)
    # Sin frecuencia semanal.
    r = _route(client, t["UserId"], pdvs=1, FrequencyType="monthly", FrequencyConfig=json.dumps({"startDate": TODAY.isoformat()}))
    d = _day(client, r["RouteId"], MONDAY)
    resp = client.post(f"/routes/days/{d['RouteDayId']}/shift-weekday", json={"WorkDate": (MONDAY + timedelta(days=1)).isoformat()})
    assert resp.status_code == 400 and "solo este día" in resp.json()["detail"]
    # Semanal, pero el día arrastrado no es el de la frecuencia (cargado a mano un martes).
    w = _weekly_route(client, t["UserId"], weeks=1)
    manual = _day(client, w["RouteId"], MONDAY + timedelta(days=1))
    resp = client.post(f"/routes/days/{manual['RouteDayId']}/shift-weekday", json={"WorkDate": (MONDAY + timedelta(days=3)).isoformat()})
    assert resp.status_code == 400
    # Otra semana o mismo día.
    day = w["days"][0]["RouteDayId"]
    assert client.post(f"/routes/days/{day}/shift-weekday", json={"WorkDate": (MONDAY + timedelta(days=8)).isoformat()}).status_code == 400
    assert client.post(f"/routes/days/{day}/shift-weekday", json={"WorkDate": MONDAY.isoformat()}).status_code == 400
    # Nada cambió.
    assert json.loads(client.get(f"/routes/{w['RouteId']}").json()["FrequencyConfig"])["day"] == 1


def test_shift_respeta_jerarquia(client):
    mgr, other = _team(client)["mgr"], _team(client)["other"]
    r = _weekly_route(client, other["UserId"], weeks=1)
    resp = client.post(
        f"/routes/days/{r['days'][0]['RouteDayId']}/shift-weekday",
        json={"WorkDate": (MONDAY + timedelta(days=1)).isoformat()},
        headers=_login(client, mgr["Email"]),
    )
    assert resp.status_code == 403
    db = _db()
    assert db.query(RouteDayModel).filter(RouteDayModel.RouteId == r["RouteId"]).one().WorkDate == MONDAY
    assert db.query(RouteDayPdvModel).filter(RouteDayPdvModel.RouteDayId == r["days"][0]["RouteDayId"]).count() == 2
    assert json.loads(db.query(RouteModel).filter(RouteModel.RouteId == r["RouteId"]).one().FrequencyConfig)["day"] == 1
    db.close()


# ---------------------------------------------------------------------------
# Revisión del préstamo de días (19-11-2026): R1, R3, R4, R5, R6/R7, R9
# ---------------------------------------------------------------------------

def _lend(client, day_id, to_user_id, headers=None):
    resp = client.patch(f"/routes/days/{day_id}", json={"AssignedUserId": to_user_id}, headers=headers or {})
    assert resp.status_code == 200, resp.text
    return resp.json()


def _day_users(route_id, work_date=None):
    db = _db()
    q = db.query(RouteDayModel.RouteDayId, RouteDayModel.WorkDate, RouteDayModel.AssignedUserId).filter(RouteDayModel.RouteId == route_id)
    if work_date is not None:
        q = q.filter(RouteDayModel.WorkDate == work_date)
    out = [tuple(x) for x in q.all()]
    db.close()
    return out


def test_r1_la_marca_de_prestamo_no_se_puede_falsificar_por_settings(client):
    from app.models.app_setting import AppSetting
    from app.services.route_lending import is_reserved_setting_key

    team = _team(client)
    hdr = _login(client, team["mgr"]["Email"])
    r = _route(client, team["mine"]["UserId"], pdvs=1)
    did = _day(client, r["RouteId"], MONDAY)["RouteDayId"]
    owner = str(team["mine"]["UserId"])
    # `_` es comodín en LIKE y la collation de prod no distingue mayúsculas: todo eso está reservado.
    for key in (f"routeday_lent:{did}", f"routeday-lent:{did}", f"ROUTEDAY_LENT:{did}", f"RouteDayXlent:{did}", "routeday_lent:"):
        assert is_reserved_setting_key(key)
        assert client.put(f"/settings/{key}", json={"Value": owner}, headers=hdr).status_code == 403, key
        assert client.put(f"/settings/{key}", json={"Value": owner}).status_code == 403, key   # admin tampoco
    assert did not in _lent_marks()
    assert not is_reserved_setting_key("routeday_lentitud") and not is_reserved_setting_key("otra_clave")

    # Aunque una fila parecida exista en la tabla (escrita por fuera), el lector no la toma.
    db = _db()
    for key in (f"routeday-lent:{did}", f"routedayXlent:{did}", f"routeday_lent:0{did}", f"routeday_lent:{did}abc", f"routeday_lent: {did}"):
        db.add(AppSetting(Key=key, Value=owner))
    db.commit(); db.close()
    assert did not in _lent_marks()
    listed = [x["Key"] for x in client.get("/settings").json()]
    assert not any(is_reserved_setting_key(k) for k in listed)

    # La marca real: no se lee ni se lista por la API de settings.
    _lend(client, did, team["mine2"]["UserId"], hdr)
    assert _lent_marks()[did] == team["mine"]["UserId"]
    assert client.get(f"/settings/routeday_lent:{did}").status_code == 404
    assert not any(is_reserved_setting_key(x["Key"]) for x in client.get("/settings").json())
    db = _db()
    db.query(AppSetting).filter(AppSetting.Key.like("routeday%lent:%"), AppSetting.Key != f"routeday_lent:{did}").delete(synchronize_session=False)
    db.commit(); db.close()


def test_r3_el_dueno_con_el_celular_viejo_no_quema_el_dia_prestado(client):
    _close_open_visits()
    team = _team(client)
    a, b = team["mine"], team["mine2"]
    ha, hb, hm = _login(client, a["Email"]), _login(client, b["Email"]), _login(client, team["mgr"]["Email"])
    r = _route(client, a["UserId"], pdvs=2)
    did = _day(client, r["RouteId"], TODAY)["RouteDayId"]
    p0, p1 = r["pdvIds"]
    _lend(client, did, b["UserId"])

    # El dueño ya no puede cambiar el estado del día ni el avance de sus PDVs…
    assert client.patch(f"/routes/days/{did}", json={"Status": "DONE"}, headers=ha).status_code == 403
    assert client.patch(f"/routes/days/{did}/pdvs/{p0}", json={"ExecutionStatus": "DONE"}, headers=ha).status_code == 403
    # …ni alguien de otro equipo.
    assert client.patch(f"/routes/days/{did}/pdvs/{p0}", json={"ExecutionStatus": "DONE"}, headers=_login(client, team["outsider"]["Email"])).status_code == 403

    # Su visita se guarda igual (nunca se rechaza un dato de campo), sin tocar el día, y la app se entera.
    resp = client.post("/visits", json={"PdvId": p0, "UserId": a["UserId"], "RouteDayId": did, "Status": "OPEN"}, headers=ha)
    assert resp.status_code in (200, 201), resp.text
    assert resp.json()["RouteDayReassigned"] is True and resp.json()["RouteDayId"] is None
    db = _db()
    assert {x.ExecutionStatus for x in db.query(RouteDayPdvModel).filter(RouteDayPdvModel.RouteDayId == did)} == {"PENDING"}
    assert db.query(RouteDayModel).get(did).Status == "PLANNED"
    db.close()
    # El día sigue intacto: se puede devolver / volver a prestar.
    _lend(client, did, a["UserId"]); _lend(client, did, b["UserId"])

    # El que lo recibió lo trabaja normal; su responsable también puede.
    resp = client.post("/visits", json={"PdvId": p1, "UserId": b["UserId"], "RouteDayId": did, "Status": "OPEN"}, headers=hb)
    assert resp.status_code in (200, 201) and resp.json()["RouteDayReassigned"] is False and resp.json()["RouteDayId"] == did
    assert client.patch(f"/routes/days/{did}/pdvs/{p1}", json={"ExecutionStatus": "DONE"}, headers=hb).status_code == 200
    assert client.patch(f"/routes/days/{did}", json={"Status": "IN_PROGRESS"}, headers=hb).status_code == 200
    assert client.patch(f"/routes/days/{did}/pdvs/{p0}", json={"ExecutionStatus": "PENDING"}, headers=hm).status_code == 200
    _close_open_visits()

    # Día propio (no prestado): el trade lo sigue manejando como siempre.
    own = _day(client, _route(client, a["UserId"], pdvs=1)["RouteId"], TODAY)["RouteDayId"]
    assert client.patch(f"/routes/days/{own}", json={"Status": "IN_PROGRESS"}, headers=ha).status_code == 200


def test_r4_reasignar_no_deja_dos_dias_del_mismo_trade_en_la_misma_fecha(client):
    team = _team(client)
    a, b = team["mine"], team["mine2"]
    tue = MONDAY + timedelta(days=1)

    def setup():
        r = _route(client, a["UserId"], pdvs=2)
        lent = _day(client, r["RouteId"], MONDAY)["RouteDayId"]
        _lend(client, lent, b["UserId"])
        own = _day(client, r["RouteId"], MONDAY)["RouteDayId"]       # el dueño se arma su propio día esa fecha
        other = _day(client, r["RouteId"], tue)["RouteDayId"]
        return r, lent, own, other

    # 1) PATCH /routes/{id}: toda la ruta pasa a B, que ya tenía el día prestado.
    r, lent, own, other = setup()
    assert client.patch(f"/routes/{r['RouteId']}", json={"AssignedUserId": b["UserId"]}).status_code == 200
    days = _day_users(r["RouteId"])
    assert sorted((d[1], d[2]) for d in days) == [(MONDAY, b["UserId"]), (tue, b["UserId"])]
    assert lent not in _lent_marks() and own not in _lent_marks()

    # 2) Igual, pero el día prestado ya tiene avance: se conserva ese y se borra el vacío.
    r, lent, own, other = setup()
    db = _db()
    db.query(RouteDayPdvModel).filter(RouteDayPdvModel.RouteDayId == lent).update({"ExecutionStatus": "DONE"}, synchronize_session=False)
    db.commit(); db.close()
    assert client.patch(f"/routes/{r['RouteId']}", json={"AssignedUserId": b["UserId"]}).status_code == 200
    assert {d[0] for d in _day_users(r["RouteId"], MONDAY)} == {lent}

    # 3) Traspaso de cartera completa de A a B.
    r, lent, own, other = setup()
    resp = client.post("/routes/transfer-portfolio", json={"from_user_id": a["UserId"], "to_user_id": b["UserId"], "dry_run": False})
    assert resp.status_code == 200, resp.text
    days = _day_users(r["RouteId"])
    assert sorted((d[1], d[2]) for d in days) == [(MONDAY, b["UserId"]), (tue, b["UserId"])]
    assert not (_lent_marks().keys() & {d[0] for d in days})
    # vuelve todo a A para no dejar al resto del módulo sin rutas de `mine`
    assert client.post("/routes/transfer-portfolio", json={"from_user_id": b["UserId"], "to_user_id": a["UserId"], "dry_run": False}).status_code == 200


def test_r4_integrity_error_al_guardar_dias_es_409():
    from fastapi import HTTPException
    from sqlalchemy.exc import IntegrityError
    from app.routers.routes import _commit_days

    class _Db:
        rolled = False
        def commit(self):
            raise IntegrityError("insert", {}, Exception("UNIQUE ux_routeday_route_workdate_user"))
        def rollback(self):
            self.rolled = True

    fake = _Db()
    with pytest.raises(HTTPException) as exc:
        _commit_days(fake)
    assert exc.value.status_code == 409 and fake.rolled


def test_r5_ciclo_de_vida_de_la_marca(client):
    team = _team(client)
    mgr, a, b = team["mgr"], team["mine"], team["mine2"]
    hdr = _login(client, mgr["Email"])

    # (c) mover SOLO de fecha un día que quedó a nombre de otro por un traspaso viejo no lo marca.
    r = _route(client, a["UserId"], pdvs=1)
    old = _other_users_day(r["RouteId"], MONDAY, b["UserId"])
    wed = MONDAY + timedelta(days=2)
    assert client.patch(f"/routes/days/{old}", json={"WorkDate": wed.isoformat()}, headers=hdr).status_code == 200
    assert old not in _lent_marks()
    # …y mover de fecha uno prestado conserva la marca.
    did = _day(client, r["RouteId"], MONDAY)["RouteDayId"]
    _lend(client, did, b["UserId"], hdr)
    thu = MONDAY + timedelta(days=3)
    assert client.patch(f"/routes/days/{did}", json={"WorkDate": thu.isoformat()}, headers=hdr).status_code == 200
    assert _lent_marks()[did] == a["UserId"]

    # (d) no se crea un día prestado en una fecha que ya pasó.
    past = TODAY - timedelta(days=3)
    assert client.post(f"/routes/{r['RouteId']}/days", json={"WorkDate": past.isoformat(), "AssignedUserId": b["UserId"]}).status_code == 400
    assert client.patch(f"/routes/days/{did}", json={"WorkDate": past.isoformat()}).status_code == 400

    # (e) borrar la ruta limpia sus marcas.
    assert client.delete(f"/routes/{r['RouteId']}").status_code == 204
    assert did not in _lent_marks()

    # (f) marcas de días que ya no existen se podan al escribir la próxima.
    from app.models.app_setting import AppSetting
    db = _db()
    db.add(AppSetting(Key="routeday_lent:987654321", Value="1")); db.commit(); db.close()
    assert 987654321 in _lent_marks()
    r2 = _route(client, a["UserId"], pdvs=1)
    d2 = _day(client, r2["RouteId"], MONDAY)["RouteDayId"]
    _lend(client, d2, b["UserId"], hdr)
    assert 987654321 not in _lent_marks() and d2 in _lent_marks()

    # (b) se desactiva el trade que TENÍA días prestados: los futuros vuelven al dueño.
    tmp = _user(client, "vendedor", manager_id=mgr["UserId"])
    d3 = _day(client, r2["RouteId"], MONDAY + timedelta(days=1))["RouteDayId"]
    d4 = _day(client, r2["RouteId"], MONDAY + timedelta(days=2))["RouteDayId"]
    _lend(client, d3, tmp["UserId"], hdr)
    _lend(client, d4, tmp["UserId"], hdr)
    own_same_date = _day(client, r2["RouteId"], MONDAY + timedelta(days=2))["RouteDayId"]
    assert client.patch(f"/users/{tmp['UserId']}", json={"IsActive": False}).status_code == 200
    users = {d[0]: d[2] for d in _day_users(r2["RouteId"])}
    assert users[d3] == a["UserId"] and d3 not in _lent_marks()
    assert d4 not in users and users[own_same_date] == a["UserId"]      # el dueño ya tenía su día: el prestado sobra
    assert users[d2] == b["UserId"] and d2 in _lent_marks()             # los de otros trades no se tocan

    # (a) se BORRA un usuario con días prestados: los futuros vuelven al dueño, no al manager.
    tmp2 = _user(client, "vendedor", manager_id=mgr["UserId"])
    d5 = _day(client, r2["RouteId"], MONDAY + timedelta(days=3))["RouteDayId"]
    _lend(client, d5, tmp2["UserId"], hdr)
    assert client.delete(f"/users/{tmp2['UserId']}").status_code == 204
    users = {d[0]: d[2] for d in _day_users(r2["RouteId"])}
    assert users[d5] == a["UserId"] and d5 not in _lent_marks()
    assert client.delete(f"/users/{tmp['UserId']}").status_code == 204


def test_r9_prestamo_entre_equipos_en_el_tablero(client):
    team = _team(client)
    a, other, mgr = team["mine"], team["other"], team["mgr"]
    r = _route(client, a["UserId"], pdvs=1)
    did = _day(client, r["RouteId"], MONDAY)["RouteDayId"]
    _lend(client, did, other["UserId"])            # admin presta a un trade de otro equipo

    # El responsable del DUEÑO lo sigue viendo, en la fila del dueño, solo lectura y sin el nombre del otro.
    board = _board(client, _login(client, mgr["Email"]))
    row = next(x for x in board["days"] if x["routeDayId"] == did)
    assert row["lent"] is True and row["lentOut"] is True and row["locked"] is True
    assert row["rowUserId"] == a["UserId"] and row["userId"] == other["UserId"] and row["userName"] == "otro equipo"
    assert other["UserId"] not in {u["userId"] for u in board["reps"]}

    # Quien solo ve al que lo recibió: el día está en su fila y el dueño es "otro equipo".
    solo = _user(client, "territory_manager")
    assert client.patch(f"/users/{other['UserId']}", json={"ManagerUserId": solo["UserId"]}).status_code == 200
    try:
        board = _board(client, _login(client, solo["Email"]))
        row = next(x for x in board["days"] if x["routeDayId"] == did)
        assert row["lentOut"] is False and row["rowUserId"] == other["UserId"]
        assert row["ownerUserId"] == a["UserId"] and row["ownerName"] == "otro equipo"
        detail = client.get(f"/routes/days/{did}/detail", headers=_login(client, solo["Email"]))
        if detail.status_code == 200:
            assert detail.json()["ownerName"] == "otro equipo"
    finally:
        client.patch(f"/users/{other['UserId']}", json={"ManagerUserId": None})
        client.delete(f"/users/{solo['UserId']}")
    # Admin ve los nombres reales.
    row = next(x for x in _board(client)["days"] if x["routeDayId"] == did)
    assert row["ownerName"] == a["DisplayName"] and row["userName"] == other["DisplayName"] and row["lentOut"] is False


def test_r6_r7_resumenes_y_listas_coinciden_con_lo_que_paga(client):
    team = _team(client)
    a, mgr = team["mine"], team["mgr"]
    nuevo = _user(client, "vendedor", manager_id=mgr["UserId"])     # sin ninguna ruta foco propia
    r = _route(client, a["UserId"], pdvs=2)
    tomorrow = TODAY + timedelta(days=1)
    d_today = _day(client, r["RouteId"], TODAY)["RouteDayId"]
    d_next = _day(client, r["RouteId"], tomorrow)["RouteDayId"]
    y, m = TODAY.year, TODAY.month

    def summary(uid=None):
        params = {"year": y, "month": m, **({"user_id": uid} if uid else {})}
        resp = client.get("/kpi/route-summary", params=params)
        assert resp.status_code == 200, resp.text
        return [x for x in resp.json() if x["routeId"] == r["RouteId"]]

    before = summary()
    assert len(before) == 1 and before[0]["userId"] == a["UserId"] and before[0]["lent"] is False and before[0]["planned"] == 2
    _lend(client, d_today, nuevo["UserId"])
    rows = {x["userId"]: x for x in summary()}
    assert set(rows) == {a["UserId"], nuevo["UserId"]}
    assert rows[nuevo["UserId"]]["lent"] is True and rows[nuevo["UserId"]]["planned"] == 2 and rows[nuevo["UserId"]]["pdvs"] == 2
    assert rows[nuevo["UserId"]]["ownerName"] == a["DisplayName"]
    assert rows[a["UserId"]]["lent"] is False
    if tomorrow.month == m:
        assert rows[a["UserId"]]["planned"] == 2        # le queda su día de mañana
    assert [x["userId"] for x in summary(nuevo["UserId"])] == [nuevo["UserId"]]

    # El que recibió el día aparece en la lista del equipo aunque no tenga ruta foco.
    from app.routers.kpi import _KPI_VARIABLE_CACHE, _lent_holders
    _KPI_VARIABLE_CACHE.clear()
    db = _db()
    assert nuevo["UserId"] in _lent_holders(db, y, m)
    db.close()
    team_rows = client.get("/kpi/variable", params={"year": y, "month": m}, headers=_login(client, mgr["Email"]))
    assert team_rows.status_code == 200, team_rows.text
    body = team_rows.json()
    listed = {x["userId"] for x in (body if isinstance(body, list) else body.get("users", body.get("rows", [])))}
    assert nuevo["UserId"] in listed

    # nextDay del dueño saltea el día prestado.
    mine = next(x for x in client.get("/routes/my-routes-detail", params={"user_id": a["UserId"]}).json() if x["RouteId"] == r["RouteId"])
    assert mine["nextDay"] == tomorrow.isoformat()
    _lend(client, d_today, a["UserId"])
    mine = next(x for x in client.get("/routes/my-routes-detail", params={"user_id": a["UserId"]}).json() if x["RouteId"] == r["RouteId"])
    assert mine["nextDay"] == TODAY.isoformat()
    assert len(summary()) == 1
    client.delete(f"/routes/{r['RouteId']}")
    client.delete(f"/users/{nuevo['UserId']}")
    _ = d_next
