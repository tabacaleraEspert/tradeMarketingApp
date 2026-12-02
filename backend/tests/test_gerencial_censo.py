"""Tests de `gerencial_censo.py` y `gerencial_variable.py` (vista gerencial,
solapas que salen del último censo y la variable mensual).

La base de tests es compartida: todo se mira filtrado por el rep creado en el
test (`user_id`), y los productos llevan nombre único.
"""
from datetime import datetime

from app.models import Product as ProductModel, VisitCoverage as VisitCoverageModel
from app.services import gerencial as G
from app.services import gerencial_censo as C
from app.services import gerencial_variable as GV
from tests.test_gerencial import _pdv, _rep, _route, _uid, _visit, _zone, db  # noqa: F401

OLD = datetime(2026, 2, 10, 15, 0, 0)
NEW = datetime(2026, 4, 15, 15, 0, 0)


def _product(db, brand, capsule=False, own=True):
    p = ProductModel(
        Name=f"{brand} T{_uid()}", Brand=brand if own else None, Category="Cigarrillos",
        IsOwn=own, IsActive=True, IsCapsule=capsule,
    )
    db.add(p)
    db.flush()
    return p


def _cov(db, visit, product, works=True, price=None, availability=None):
    db.add(VisitCoverageModel(
        VisitId=visit.VisitId, ProductId=product.ProductId, Works=works,
        Price=price, Availability=availability,
    ))
    db.flush()


def _censo(db, rep=None, zone_id=None):
    base = G.Base(db)
    return C.build_censo(base, C.load_census(db, base), zone_id, rep.UserId if rep else None)


def _card(out, key):
    return next(c for c in out["marcas"]["cards"] if c["key"] == key)


def _marca(out, brand):
    return next(m for m in out["producto"]["marcas"] if m["marca"] == brand)


def test_cobertura_por_familia_sobre_pdvs_en_ruta_foco(db):
    rep = _rep(db)
    milenio, mill = _product(db, "Milenio", capsule=True), _product(db, "Mill")
    rival = _product(db, "Rival", own=False)
    a, b, c, sin_censo, fuera_de_ruta = (_pdv(db, rep) for _ in range(5))
    _route(db, rep, [a, b, c, sin_censo])
    va, vb, vc, vf = (_visit(db, p, rep) for p in (a, b, c, fuera_de_ruta))
    _cov(db, va, milenio)
    _cov(db, va, mill)
    _cov(db, vb, milenio)
    _cov(db, vc, rival)  # censado, pero sin Espert
    _cov(db, vf, milenio)  # censado con Espert, pero fuera de ruta foco: no cuenta

    out = _censo(db, rep)
    # El denominador es la ruta foco: entra el PDV sin censo, no el de fuera de ruta.
    assert (out["enRutaFoco"], out["censados"]) == (4, 3)
    assert (_card(out, "Espert")["pdvs"], _card(out, "Espert")["pct"]) == (2, 50.0)
    assert _card(out, "Milenio")["pdvs"] == 2 and _card(out, "Mill")["pdvs"] == 1
    assert _card(out, "Cápsulas")["pdvs"] == 2 and _card(out, "Bold")["pdvs"] == 0
    row = next(r for r in out["coberturaReps"] if r["id"] == rep.UserId)
    assert (row["enRutaFoco"], row["Milenio"], row["Mill"]) == (4, 50.0, 25.0)
    # Mismo número que "En ruta foco" del embudo de Universo.
    assert G.build_universo(db, [(2026, 4)], None, rep.UserId)["embudo"]["enRutaFoco"] == 4


def test_manda_el_ultimo_dato_de_cada_pdv_y_producto(db):
    rep = _rep(db)
    milenio = _product(db, "Milenio")
    dejo, empezo = _pdv(db, rep), _pdv(db, rep)
    _route(db, rep, [dejo, empezo])
    _cov(db, _visit(db, dejo, rep, opened=OLD), milenio, works=True)
    _cov(db, _visit(db, dejo, rep, opened=NEW), milenio, works=False)
    _cov(db, _visit(db, empezo, rep, opened=OLD), milenio, works=False)
    _cov(db, _visit(db, empezo, rep, opened=NEW), milenio, works=True)
    out = _censo(db, rep)
    assert out["enRutaFoco"] == 2 and _card(out, "Milenio")["pdvs"] == 1


def test_producto_cobertura_quiebre_y_precio_por_sku(db):
    rep = _rep(db)
    s1, s2 = _product(db, "Bold"), _product(db, "Bold")
    pdvs = [_pdv(db, rep) for _ in range(4)]
    _route(db, rep, pdvs)
    v = [_visit(db, p, rep) for p in pdvs]
    _cov(db, v[0], s1, price=1000, availability="disponible")
    _cov(db, v[1], s1, price=2000, availability="quiebre")
    _cov(db, v[2], s2, price=3000, availability="disponible")
    _cov(db, v[3], s1, works=False)

    bold = _marca(_censo(db, rep), "Bold")
    assert bold["todos"]["pdvs"] == 3 and bold["todos"]["coberturaPct"] == 75.0
    # Quiebre sobre los PDVs que trabajan la marca, no sobre los censados.
    assert (bold["todos"]["quiebrePdvs"], bold["todos"]["quiebrePct"]) == (1, 33.3)
    assert bold["todos"]["precio"] == 2000
    sku1 = next(s for s in bold["skus"] if s["id"] == s1.ProductId)
    assert (sku1["pdvs"], sku1["quiebrePct"], sku1["precio"]) == (2, 50.0, 1500)


def test_categorizacion_suma_los_pdvs_en_ruta_foco(db):
    rep = _rep(db)  # rúbrica propia: regular = 1 Milenio … excelente = 4
    skus = [_product(db, "Milenio") for _ in range(4)]
    rival = _product(db, "Rival", own=False)
    excelente, regular, nada, sin_rubrica, sin_censo = (_pdv(db, rep) for _ in range(5))
    _route(db, rep, [excelente, regular, nada, sin_rubrica, sin_censo])
    v = _visit(db, excelente, rep)
    for s in skus:
        _cov(db, v, s)
    _cov(db, _visit(db, regular, rep), skus[0])
    _cov(db, _visit(db, nada, rep), skus[0], works=False)
    _cov(db, _visit(db, sin_rubrica, rep), rival)  # no se le relevó ninguna marca de la rúbrica

    out = _censo(db, rep)
    row = next(r for r in out["categorizacion"]["reps"] if r["id"] == rep.UserId)
    assert row["enRutaFoco"] == 5
    # Sin censo también es "No cuenta".
    assert row["conteo"] == {"no_cuenta": 3, "regular": 1, "bueno": 0, "muy_bueno": 0, "excelente": 1}
    assert sum(row["conteo"].values()) == row["enRutaFoco"]
    assert (row["buenoOMas"], row["buenoOMasPct"]) == (1, 20.0)


def test_filtro_de_area_corta_por_la_zona_del_pdv(db):
    z1, z2 = _zone(db), _zone(db)
    rep = _rep(db, zone_id=z1.ZoneId)
    milenio = _product(db, "Milenio")
    adentro, afuera = _pdv(db, rep, zone_id=z1.ZoneId), _pdv(db, rep, zone_id=z2.ZoneId)
    _route(db, rep, [adentro, afuera])
    for p in (adentro, afuera):
        _cov(db, _visit(db, p, rep), milenio)
    out = _censo(db, zone_id=z1.ZoneId)
    assert out["enRutaFoco"] == 1
    assert [a["zoneId"] for a in out["marcas"]["areas"]] == [z1.ZoneId]
    # Con rep elegido la zona no recorta (mismo criterio que Universo).
    base = G.Base(db)
    both = C.build_censo(base, C.load_census(db, base), z2.ZoneId, rep.UserId)
    assert both["enRutaFoco"] == 2


def test_variable_es_la_del_motor_y_omite_reps_sin_universo(db, monkeypatch):
    rep, vacio = _rep(db), _rep(db)
    base = G.Base(db)

    def fake(_db, user_id, year, month):
        den = 10 if user_id == rep.UserId else 0
        item = GV.E.KpiResultItem(
            key="cobertura_skus", name="Cobertura", actual=50.0 if den else 0.0, target=80.0, weight=30,
            achieved=False, numerator=den // 2, denominator=den, scope_applied="global",
        )
        return GV.E.KpiResult(user_id=user_id, year=year, month=month, partial=True, day=5,
                              days_in_month=30, kpis=[item], variable_total=0)

    monkeypatch.setattr(GV.E, "compute_kpis", fake)
    rows = {u.UserId: GV.compute_row(db, u.UserId, 2026, 11) for u in (rep, vacio)}
    assert rows[rep.UserId]["kpis"][0] == {
        "key": "cobertura_skus", "name": "Cobertura", "actual": 50.0, "target": 80.0, "weight": 30,
        "achieved": False, "numerator": 5, "denominator": 10,
    }
    out = GV.build_variable(base, 2026, 11, rows, pending=3)
    assert [r["id"] for r in out["reps"]] == [rep.UserId]  # sin universo no hay variable que mostrar
    assert (out["pendientes"], out["day"], out["daysInMonth"]) == (3, 5, 30)


def test_variable_alcance_del_filtro(db):
    z = _zone(db)
    rep, otro = _rep(db, zone_id=z.ZoneId), _rep(db)
    base = G.Base(db)
    assert GV.rep_ids_in_scope(base, z.ZoneId, None) == [rep.UserId]
    assert GV.rep_ids_in_scope(base, z.ZoneId, otro.UserId) == [otro.UserId]  # el rep manda


def test_test_y_pdv_inactivo_no_cuentan_y_el_snapshot_se_puede_guardar(db):
    import pickle
    rep = _rep(db)
    milenio = _product(db, "Milenio")
    prueba = ProductModel(Name=f"TEST_{_uid()}", Category="Cigarrillos", IsOwn=False, IsActive=True)
    db.add(prueba)
    db.flush()
    real, solo_test, baja = _pdv(db, rep), _pdv(db, rep), _pdv(db, rep)
    _route(db, rep, [real, solo_test, baja])
    _cov(db, _visit(db, real, rep), milenio)
    _cov(db, _visit(db, solo_test, rep), prueba)
    _cov(db, _visit(db, baja, rep), milenio)
    baja.IsActive = False
    db.flush()
    base = G.Base(db)
    snap = pickle.loads(pickle.dumps(C.load_census(db, base)))  # lo que hace el cache en disco
    out = C.build_censo(base, snap, None, rep.UserId)
    assert (out["enRutaFoco"], out["censados"]) == (2, 1)  # el de baja sale; el de solo TEST no está censado
    # Dado de baja después de armar el censo: tampoco aparece.
    real.IsActive = False
    db.flush()
    assert C.build_censo(G.Base(db), snap, None, rep.UserId)["censados"] == 0


def test_sku_repetido_en_la_misma_visita_gana_la_ultima_fila(db):
    rep = _rep(db)
    milenio = _product(db, "Milenio")
    pdv = _pdv(db, rep)
    _route(db, rep, [pdv])
    v = _visit(db, pdv, rep)
    _cov(db, v, milenio, works=True)
    _cov(db, v, milenio, works=False)
    assert _card(_censo(db, rep), "Milenio")["pdvs"] == 0


def test_variable_un_rep_que_falla_no_frena_al_resto(client, db, monkeypatch):
    from app.routers import intelligence as R
    a, b = _rep(db), _rep(db)
    monkeypatch.setattr(R.GV, "rep_ids_in_scope", lambda *_: [a.UserId, b.UserId])
    ok = {"partial": True, "day": 1, "daysInMonth": 30, "variable": 30, "configWarning": None,
          "kpis": [{"key": "cobertura_skus", "name": "c", "actual": 90.0, "target": 80.0, "weight": 30,
                    "achieved": True, "numerator": 9, "denominator": 10}]}
    calls = []

    def fake(_db, uid, *_):
        calls.append(uid)
        if uid == a.UserId:
            raise RuntimeError("boom")
        return ok

    monkeypatch.setattr(R.GV, "compute_row", fake)
    out = client.get("/intelligence/gerencial/variable").json()
    assert out["pendientes"] == 0 and len(out["errores"]) == 1
    assert [r["variable"] for r in out["reps"]] == [30]
    client.get("/intelligence/gerencial/variable")
    assert calls == [a.UserId, b.UserId]  # la segunda vez sale todo del cache


def test_endpoints_censo_y_variable(client, monkeypatch):
    from app.routers import intelligence as R
    r = client.get("/intelligence/gerencial/censo")
    assert r.status_code == 200 and {"marcas", "producto", "coberturaReps", "categorizacion"} <= set(r.json())
    # Sin presupuesto de tiempo calcula una sola fila por pedido y avisa cuántas faltan.
    monkeypatch.setattr(R, "_VARIABLE_BUDGET_SECONDS", 0.0)
    monkeypatch.setattr(R.GV, "rep_ids_in_scope", lambda *_: [1, 2, 3])
    monkeypatch.setattr(R.GV, "compute_row", lambda *_: {"kpis": [], "variable": 0, "day": 1, "daysInMonth": 30})
    assert [client.get("/intelligence/gerencial/variable").json()["pendientes"] for _ in range(3)] == [2, 1, 0]
