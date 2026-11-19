"""KPI 2 (efectividad) con días de ruta PRESTADOS desde el tablero.

Dos garantías, porque este motor liquida la variable mensual:

1. Sin días prestados el resultado es IDÉNTICO al de la implementación anterior
   (golden: la selección de días vieja, copiada tal cual acá abajo, enchufada al
   mismo motor), incluso con datos "raros" que ya existen en producción: rutas
   reasignadas cuyos días pasados conservan al trade anterior.
2. Un día prestado cuenta (numerador y denominador) para el trade que lo tiene a
   su nombre y deja de contar para el dueño de la ruta.
"""
import random
from datetime import date, datetime, timedelta

import pytest

from app.models import PDV, Route, RouteDay, RouteDayPdv, RoutePdv
from app.models.app_setting import AppSetting
from app.models.route import route_is_live
from app.services import kpi_engine
from app.services.kpi_engine import _month_range, compute_kpis, focus_universe
from app.services.route_lending import LENT_PREFIX, clear_lent, lent_day_owners, mark_lent

from tests.test_kpi_engine import (  # noqa: F401  (db es el fixture)
    MONTH, MONTH_YEAR, db, _action, _coverage, _kpi_config, _kpi_definitions, _pdv, _pop_item, _product,
    _route, _route_day, _route_day_pdv, _route_pdv, _user, _visit,
)


def _legacy_planned_route_days(db, user_id, year, month):
    """Selección de días del KPI 2 tal como estaba en kpi_engine antes del 19-11-2026
    (commit afd6ee3, `effective_visit_ids` y `_kpi2_efectividad`): solo por dueño de la ruta."""
    start, end = _month_range(year, month)
    return [
        (rd_id, wd) for rd_id, wd in
        db.query(RouteDay.RouteDayId, RouteDay.WorkDate)
        .join(Route, Route.RouteId == RouteDay.RouteId)
        .filter(
            Route.IsFocus == True, route_is_live(), Route.AssignedUserId == user_id,  # noqa: E712
            RouteDay.WorkDate >= start, RouteDay.WorkDate < end,
        )
        .all()
    ]


def _legacy_focus_universe(db, user_id, year, month):
    """`focus_universe` tal como estaba en afd6ee3: PDVs activos de las rutas foco vigentes del usuario."""
    return {
        r[0] for r in
        db.query(RoutePdv.PdvId)
        .join(Route, Route.RouteId == RoutePdv.RouteId)
        .join(PDV, PDV.PdvId == RoutePdv.PdvId)
        .filter(
            Route.IsFocus == True, route_is_live(), Route.AssignedUserId == user_id,  # noqa: E712
            PDV.IsActive == True,  # noqa: E712
        )
        .distinct()
        .all()
    }


def _legacy(monkeypatch):
    """Context manager: el motor con las dos únicas piezas que cambiaron vueltas a afd6ee3."""
    m = monkeypatch.context()
    ctx = m.__enter__()
    ctx.setattr(kpi_engine, "planned_route_days", _legacy_planned_route_days)
    ctx.setattr(kpi_engine, "focus_universe", _legacy_focus_universe)
    return m


def _numbers(result):
    return {k.key: (k.numerator, k.denominator, k.actual, k.achieved) for k in result.kpis}


def _effective_visit(db, product, pdv, user, day, route_day):
    v = _visit(db, pdv.PdvId, user.UserId, datetime(2026, MONTH, day, 15, 0), route_day_id=route_day.RouteDayId)
    _coverage(db, v.VisitId, product.ProductId)
    _pop_item(db, v.VisitId, "Afiche")
    _action(db, v.VisitId, "promo")
    return v


@pytest.fixture()
def world(db):
    """A y B con rutas foco propias; C es el dueño anterior de una ruta que hoy es de A
    (los días viejos siguen a nombre de C, como deja PATCH /routes/{id})."""
    db.query(AppSetting).filter(AppSetting.Key.like(LENT_PREFIX + "%")).delete(synchronize_session=False)
    db.info.clear()
    defs = _kpi_definitions(db)
    a, b, c = _user(db), _user(db), _user(db)
    weights = {"cobertura_skus": 30, "efectividad_visitas": 10, "penetracion_sueltos": 10, "pop_colocado": 30, "activaciones_promo": 20}
    for u in (a, b, c):
        for key, w in weights.items():
            _kpi_config(db, defs[key].KpiDefinitionId, w, 50, scope_id=u.UserId)
    prod = _product(db, "Milenio Test")

    def pdvs(n):
        return [_pdv(db, SellsLooseCigarettes=(i % 2 == 0)) for i in range(n)]

    def day(route, user, d, day_pdvs):
        rd = _route_day(db, route.RouteId, user.UserId, date(2026, MONTH, d))
        for p in day_pdvs:
            _route_day_pdv(db, rd.RouteDayId, p.PdvId)
        return rd

    # Ruta 1 (de A): dos días propios.
    r1, p1 = _route(db, a.UserId), pdvs(4)
    for p in p1:
        _route_pdv(db, r1.RouteId, p.PdvId)
    a_d1 = day(r1, a, 3, p1[:2])
    a_d2 = day(r1, a, 10, p1[2:])
    _effective_visit(db, prod, p1[0], a, 3, a_d1)
    _effective_visit(db, prod, p1[2], a, 10, a_d2)
    # Ruta 2 (hoy de A, antes de C): el día 5 quedó a nombre de C con su visita; el 19 es de A.
    r2, p2 = _route(db, a.UserId), pdvs(3)
    for p in p2:
        _route_pdv(db, r2.RouteId, p.PdvId)
    c_old = day(r2, c, 5, p2[:2])
    a_d3 = day(r2, a, 19, p2[1:])
    _effective_visit(db, prod, p2[0], c, 5, c_old)
    _effective_visit(db, prod, p2[1], a, 19, a_d3)
    # Ruta 3 (de B).
    r3, p3 = _route(db, b.UserId), pdvs(3)
    for p in p3:
        _route_pdv(db, r3.RouteId, p.PdvId)
    b_d1 = day(r3, b, 4, p3)
    _effective_visit(db, prod, p3[0], b, 4, b_d1)
    db.commit()
    yield dict(db=db, a=a, b=b, c=c, prod=prod, r1=r1, p1=p1, a_d1=a_d1, a_d2=a_d2, r2=r2, p2=p2,
               c_old=c_old, a_d3=a_d3, r3=r3, p3=p3, b_d1=b_d1)
    db.query(AppSetting).filter(AppSetting.Key.like(LENT_PREFIX + "%")).delete(synchronize_session=False)
    db.commit()


def _golden(db, user, monkeypatch):
    """(nuevo, viejo): los 5 KPIs con el motor actual y con la selección de días anterior."""
    new = compute_kpis(db, user.UserId, MONTH_YEAR, MONTH)
    m = _legacy(monkeypatch)
    try:
        old = compute_kpis(db, user.UserId, MONTH_YEAR, MONTH)
    finally:
        m.__exit__(None, None, None)
    return new, old


def test_sin_dias_prestados_los_5_kpis_son_identicos_al_motor_anterior(world, monkeypatch):
    db = world["db"]
    assert lent_day_owners(db) == {}
    for name in ("a", "b", "c"):
        new, old = _golden(db, world[name], monkeypatch)
        print(f"\n[golden sin préstamos] {name}: {_numbers(new)}")
        assert _numbers(new) == _numbers(old)
        assert new.variable_total == old.variable_total
    # Los números en sí (para que el golden no sea "igual de roto"): A tiene 3 días de
    # rutas propias con 7 PDVs planificados; el día viejo a nombre de C sigue en SU
    # denominador (regla histórica) y la visita de C no le cuenta a nadie.
    a = _numbers(compute_kpis(db, world["a"].UserId, MONTH_YEAR, MONTH))
    assert a["efectividad_visitas"][:2] == (3, 7)
    assert _numbers(compute_kpis(db, world["b"].UserId, MONTH_YEAR, MONTH))["efectividad_visitas"][:2] == (1, 3)
    assert _numbers(compute_kpis(db, world["c"].UserId, MONTH_YEAR, MONTH))["efectividad_visitas"][:2] == (0, 0)


def test_marcas_que_no_son_prestamo_no_cambian_nada(world, monkeypatch):
    """Marca vieja sobre un día que hoy es del dueño de la ruta, y marcas de días de
    OTROS trades: los números de A, B y C siguen idénticos al motor anterior."""
    db = world["db"]
    mark_lent(db, world["a_d1"].RouteDayId, world["a"].UserId)   # el día volvió al dueño: sin efecto
    mark_lent(db, 987654321, 1)                                   # día inexistente
    db.commit()
    for name in ("a", "b", "c"):
        new, old = _golden(db, world[name], monkeypatch)
        assert _numbers(new) == _numbers(old)


def _all(db, world, names=("a", "b", "c")):
    out = {}
    for n in names:
        r = compute_kpis(db, world[n].UserId, MONTH_YEAR, MONTH)
        out[n] = {k.key: (k.numerator, k.denominator) for k in r.kpis}
    return out


def test_dia_prestado_cuenta_en_los_5_kpis_para_el_que_lo_hace(world, monkeypatch):
    """Decisión de Davor (19-11-2026, opción 1): el día prestado cuenta para quien lo hace
    en los 5 KPIs. A presta a B el único día del mes de dos PDVs de su ruta 1."""
    db, a, b = world["db"], world["a"], world["b"]
    before = _all(db, world)
    assert before["a"] == {"cobertura_skus": (3, 7), "efectividad_visitas": (3, 7), "penetracion_sueltos": (0, 4), "pop_colocado": (0, 7), "activaciones_promo": (3, 7)}
    assert before["b"] == {"cobertura_skus": (1, 3), "efectividad_visitas": (1, 3), "penetracion_sueltos": (0, 2), "pop_colocado": (0, 3), "activaciones_promo": (1, 3)}

    lent = world["a_d2"]                       # día 10: PDVs p1[2] y p1[3], solo planificados ese día
    db.query(kpi_engine.Visit).filter(kpi_engine.Visit.RouteDayId == lent.RouteDayId).delete()  # el tablero no presta días ya trabajados
    lent.AssignedUserId = b.UserId
    mark_lent(db, lent.RouteDayId, a.UserId)
    _effective_visit(db, world["prod"], world["p1"][3], b, 10, lent)
    db.commit()

    after = _all(db, world)
    print(f"\n[préstamo, 5 KPIs] A antes {before['a']}\n[préstamo, 5 KPIs] A después {after['a']}")
    print(f"[préstamo, 5 KPIs] B antes {before['b']}\n[préstamo, 5 KPIs] B después {after['b']}")
    # Dueño: los 2 PDVs que no tuvo ningún día propio para visitar salen de su universo.
    assert after["a"] == {"cobertura_skus": (2, 5), "efectividad_visitas": (2, 5), "penetracion_sueltos": (0, 3), "pop_colocado": (0, 5), "activaciones_promo": (2, 5)}
    # El que lo recibió: +2 PDVs en su universo y su visita cuenta en cobertura, efectividad y promo.
    assert after["b"] == {"cobertura_skus": (2, 5), "efectividad_visitas": (2, 5), "penetracion_sueltos": (0, 3), "pop_colocado": (0, 5), "activaciones_promo": (2, 5)}
    assert after["c"] == before["c"]
    assert focus_universe(db, a.UserId, MONTH_YEAR, MONTH).isdisjoint({world["p1"][2].PdvId, world["p1"][3].PdvId})
    assert {world["p1"][2].PdvId, world["p1"][3].PdvId} <= focus_universe(db, b.UserId, MONTH_YEAR, MONTH)
    # Otro mes: el préstamo de marzo no mueve el universo de abril.
    assert focus_universe(db, a.UserId, MONTH_YEAR, MONTH + 1) == _legacy_focus_universe(db, a.UserId, MONTH_YEAR, MONTH + 1)
    assert focus_universe(db, b.UserId, MONTH_YEAR, MONTH + 1) == _legacy_focus_universe(db, b.UserId, MONTH_YEAR, MONTH + 1)

    # Con el motor anterior: el día seguía en el denominador de A y la visita de B no contaba para nadie.
    m = _legacy(monkeypatch)
    try:
        old = _all(db, world)
    finally:
        m.__exit__(None, None, None)
    assert old["a"]["efectividad_visitas"] == (2, 7) and old["a"]["cobertura_skus"] == (2, 7)
    assert old["b"] == before["b"]

    # Devolverlo al dueño deja todo como en el motor anterior.
    lent.AssignedUserId = a.UserId
    clear_lent(db, [lent.RouteDayId])
    db.commit()
    assert _all(db, world) == old


def test_el_dueno_conserva_el_pdv_si_le_queda_un_dia_propio(world):
    """Ruta 2 de A: el día 5 (p2[0], p2[1]) se le presta a C; A conserva el 19 (p2[1], p2[2]).
    p2[0] sale del universo de A (no tuvo día propio); p2[1] se queda. C suma los dos."""
    db, a, c = world["db"], world["a"], world["c"]
    p2 = [p.PdvId for p in world["p2"]]
    assert _all(db, world, ("c",))["c"]["efectividad_visitas"] == (0, 0)
    mark_lent(db, world["c_old"].RouteDayId, a.UserId)
    db.commit()
    ua, uc = focus_universe(db, a.UserId, MONTH_YEAR, MONTH), focus_universe(db, c.UserId, MONTH_YEAR, MONTH)
    assert p2[0] not in ua and p2[1] in ua and p2[2] in ua and len(ua) == 6
    assert uc == {p2[0], p2[1]}
    after = _all(db, world)
    assert after["a"]["efectividad_visitas"] == (3, 6) and after["a"]["cobertura_skus"] == (3, 6)
    # La visita de C del día 5 (que antes no contaba para nadie) ahora es de C en todos los KPIs.
    assert after["c"] == {"cobertura_skus": (1, 2), "efectividad_visitas": (1, 2), "penetracion_sueltos": (0, 1), "pop_colocado": (0, 2), "activaciones_promo": (1, 2)}
    # C no tiene ruta foco propia: igual entra en la lista del equipo y en el cierre de mes.
    from app.routers.kpi import _lent_holders
    assert c.UserId in _lent_holders(db, MONTH_YEAR, MONTH)


def test_pdv_en_otra_ruta_del_dueno_no_sale_de_su_universo(world):
    db, a, b = world["db"], world["a"], world["b"]
    lent = world["a_d2"]
    shared = world["p1"][2]
    _route_pdv(db, world["r2"].RouteId, shared.PdvId)   # también está en la ruta 2 de A
    lent.AssignedUserId = b.UserId
    mark_lent(db, lent.RouteDayId, a.UserId)
    db.commit()
    ua = focus_universe(db, a.UserId, MONTH_YEAR, MONTH)
    assert shared.PdvId in ua and world["p1"][3].PdvId not in ua


def test_dia_a_nombre_de_otro_sin_marca_no_es_prestamo(world, monkeypatch):
    """Ruta reasignada: el día viejo a nombre de C NO pasa a contarle a C (no tiene marca)."""
    db = world["db"]
    for name in ("a", "c"):
        new, old = _golden(db, world[name], monkeypatch)
        assert _numbers(new) == _numbers(old)
    assert focus_universe(db, world["c"].UserId, MONTH_YEAR, MONTH) == set()


def test_ruta_no_foco_o_de_campana_prestada_no_cuenta(world, monkeypatch):
    db, a, b = world["db"], world["a"], world["b"]
    lent = world["a_d2"]
    db.query(kpi_engine.Visit).filter(kpi_engine.Visit.RouteDayId == lent.RouteDayId).delete()
    lent.AssignedUserId = b.UserId
    mark_lent(db, lent.RouteDayId, a.UserId)
    world["r1"].RouteType = "campaign"          # campaña: la marca no tiene ningún efecto
    db.commit()
    for name in ("a", "b"):
        new, old = _golden(db, world[name], monkeypatch)
        assert _numbers(new) == _numbers(old)
    world["r1"].RouteType = "regular"
    world["r1"].IsFocus = False                  # no foco: fuera de todos los KPIs, como siempre
    db.commit()
    db.info.clear()
    assert _all(db, world, ("b",))["b"]["efectividad_visitas"] == (1, 3)
    assert len(focus_universe(db, b.UserId, MONTH_YEAR, MONTH)) == 3


# ---------------------------------------------------------------------------
# Diferencial sobre fixtures aleatorios (idea del arnés del revisor): motor actual
# vs. las piezas de afd6ee3, con rutas traspasadas, campañas, vencidas y bordes de mes.
# ---------------------------------------------------------------------------

Y = 2026


def _nums(db, uid, m):
    r = compute_kpis(db, uid, Y, m)
    return ({k.key: (k.numerator, k.denominator, k.actual, k.achieved) for k in r.kpis}, r.variable_total,
            sorted(kpi_engine.effective_visit_ids(db, uid, Y, m, require_planned_day=True)))


def _build_random(db, seed):
    rnd = random.Random(seed)
    db.query(AppSetting).filter(AppSetting.Key.like(LENT_PREFIX + "%")).delete(synchronize_session=False)
    db.info.clear()
    defs = _kpi_definitions(db)
    users = [_user(db) for _ in range(7)]
    weights = {"cobertura_skus": 30, "efectividad_visitas": 10, "penetracion_sueltos": 10, "pop_colocado": 30, "activaciones_promo": 20}
    for u in users:
        for key, w in weights.items():
            _kpi_config(db, defs[key].KpiDefinitionId, w, 50, scope_id=u.UserId)
    prod = _product(db, "Milenio Diff")
    today = date.today()
    days_all = []
    dates = [date(Y, 2, 28), date(Y, 3, 1), date(Y, 3, 2), date(Y, 3, 15), date(Y, 3, 31), date(Y, 4, 1), date(Y, 4, 2)]
    shared_pool = [_pdv(db, SellsLooseCigarettes=True) for _ in range(4)]   # PDVs en más de una ruta
    for _i in range(22):
        owner = rnd.choice(users + [None])
        r = _route(db, owner.UserId if owner else None, is_focus=rnd.random() > 0.2, is_active=rnd.random() > 0.15)
        kind = rnd.random()
        if kind < 0.15:
            r.EndDate = today - timedelta(days=5)           # vencida
        elif kind < 0.3:
            r.EndDate = today + timedelta(days=30)
        if rnd.random() < 0.15:
            r.RouteType = "campaign"
        pdvs = [_pdv(db, SellsLooseCigarettes=bool(j % 2), IsActive=rnd.random() > 0.1) for j in range(rnd.randint(2, 5))]
        pdvs += rnd.sample(shared_pool, rnd.randint(0, 2))
        for p in pdvs:
            _route_pdv(db, r.RouteId, p.PdvId)
        for d in rnd.sample(dates, rnd.randint(2, 6)):
            holders = [owner] if owner else []
            if rnd.random() < 0.45 or not holders:
                holders = holders + [rnd.choice(users)]        # día a nombre de otro (traspaso / activador)
                if rnd.random() < 0.5 and owner:
                    holders = holders[1:]
            for h in {x.UserId: x for x in holders}.values():
                rd = _route_day(db, r.RouteId, h.UserId, d)
                for p in rnd.sample(pdvs, rnd.randint(1, len(pdvs))):
                    _route_day_pdv(db, rd.RouteDayId, p.PdvId)
                days_all.append((rd, r, h))
                for p in pdvs:
                    if rnd.random() < 0.55:
                        visitor = rnd.choice([h, h, owner or h, rnd.choice(users)])
                        vd = d if rnd.random() < 0.85 else d + timedelta(days=1)
                        v = _visit(db, p.PdvId, visitor.UserId, datetime(vd.year, vd.month, vd.day, rnd.choice([1, 2, 12, 15, 23]), 30),
                                   status=rnd.choice(["CLOSED", "CLOSED", "CLOSED", "OPEN"]),
                                   route_day_id=rd.RouteDayId if rnd.random() < 0.9 else None)
                        if rnd.random() < 0.85:
                            _coverage(db, v.VisitId, prod.ProductId)
                        if rnd.random() < 0.85:
                            _pop_item(db, v.VisitId, "Afiche")
                        if rnd.random() < 0.85:
                            _action(db, v.VisitId, rnd.choice(["promo", "canje_sueltos"]))
    db.commit()
    return users, days_all


def _lendable(r, h):
    return (r.AssignedUserId is not None and r.AssignedUserId != h.UserId and r.IsFocus and r.IsActive
            and not (r.EndDate and r.EndDate < date.today()) and (r.RouteType or "regular") != "campaign")


@pytest.mark.parametrize("seed", [1, 2, 3, 4, 5, 6])
def test_diferencial_sin_marcas_identico_y_con_marcas_sin_doble_credito(db, seed, monkeypatch):
    users, days_all = _build_random(db, seed)
    months = (2, 3, 4)

    def legacy_all():
        m = _legacy(monkeypatch)
        try:
            return {(u.UserId, mo): _nums(db, u.UserId, mo) for u in users for mo in months}
        finally:
            m.__exit__(None, None, None)

    # 1) Sin marcas: los 5 KPIs, la variable y las visitas efectivas, idénticos a afd6ee3.
    assert lent_day_owners(db) == {}
    base = legacy_all()
    for u in users:
        for mo in months:
            assert _nums(db, u.UserId, mo) == base[(u.UserId, mo)], (seed, u.UserId, mo)
            assert focus_universe(db, u.UserId, Y, mo) == _legacy_focus_universe(db, u.UserId, Y, mo)
    assert any(v[0]["efectividad_visitas"][1] for v in base.values()) and any(v[1] for v in base.values())

    # 2) Marcas que no son préstamos (día del dueño, día inexistente, ruta no foco / inactiva /
    #    vencida / sin dueño / de campaña): nada cambia.
    n = 0
    for rd, r, h in days_all:
        if not _lendable(r, h):
            mark_lent(db, rd.RouteDayId, r.AssignedUserId)
            n += 1
    db.add(AppSetting(Key=f"{LENT_PREFIX}99999999", Value="1"))
    db.commit(); db.info.clear()
    assert n
    for u in users:
        for mo in months:
            assert _nums(db, u.UserId, mo) == base[(u.UserId, mo)], ("stale", seed, u.UserId, mo)

    # 3) Se marcan TODOS los días a nombre de otro en rutas foco vigentes con dueño.
    lent = [(rd, r, h) for rd, r, h in days_all if _lendable(r, h)]
    for rd, r, h in lent:
        mark_lent(db, rd.RouteDayId, r.AssignedUserId)
    db.commit(); db.info.clear()
    holder = {rd.RouteDayId: h.UserId for rd, _, h in lent}
    owner_of_lent = {rd.RouteDayId: r.AssignedUserId for rd, r, _ in lent}
    for mo in months:
        start, end = _month_range(Y, mo)
        # KPI 2: cada día planificado es de un solo usuario; los prestados, de quien los tiene.
        seen = {}
        for u in users:
            ids = [i for i, _ in kpi_engine.planned_route_days(db, u.UserId, Y, mo)]
            assert len(ids) == len(set(ids))
            for i in ids:
                assert i not in seen, ("día en dos usuarios", i)
                seen[i] = u.UserId
        legacy_days = {i for u in users for i, _ in _legacy_planned_route_days(db, u.UserId, Y, mo)}
        assert set(seen) == legacy_days            # ningún día se pierde ni aparece
        assert all(seen[i] == holder[i] for i in seen if i in holder)
        eff = {}
        for u in users:
            for v in kpi_engine.effective_visit_ids(db, u.UserId, Y, mo, require_planned_day=True):
                assert v not in eff, ("visita efectiva en dos usuarios", v)
                eff[v] = u.UserId
        # Universo (KPIs 1, 3, 4, 5) contra una implementación independiente de la regla.
        month_lent = {i for i in holder if any(rd.RouteDayId == i and start <= rd.WorkDate < end for rd, _, _ in lent)}
        for u in users:
            legacy_u = _legacy_focus_universe(db, u.UserId, Y, mo)
            expected = set(legacy_u)
            for pid in legacy_u:
                keeps = False
                for (rid,) in db.query(RoutePdv.RouteId).join(Route, Route.RouteId == RoutePdv.RouteId).filter(
                        RoutePdv.PdvId == pid, Route.AssignedUserId == u.UserId, Route.IsFocus == True, route_is_live()):  # noqa: E712
                    days = {i for (i,) in db.query(RouteDay.RouteDayId).join(RouteDayPdv, RouteDayPdv.RouteDayId == RouteDay.RouteDayId).filter(
                        RouteDay.RouteId == rid, RouteDayPdv.PdvId == pid, RouteDay.WorkDate >= start, RouteDay.WorkDate < end)}
                    if not days or not days <= month_lent:
                        keeps = True
                if not keeps:
                    expected.discard(pid)
            mine = [i for i in month_lent if holder[i] == u.UserId]
            if mine:
                expected |= {pid for (pid,) in db.query(RouteDayPdv.PdvId).join(PDV, PDV.PdvId == RouteDayPdv.PdvId).filter(
                    RouteDayPdv.RouteDayId.in_(mine), PDV.IsActive == True)}  # noqa: E712
            assert focus_universe(db, u.UserId, Y, mo) == expected, (seed, u.UserId, mo)
    # Usuarios que ningún día prestado toca: idénticos al motor anterior.
    touched = set(holder.values()) | set(owner_of_lent.values())
    untouched = [u for u in users if u.UserId not in touched]
    for u in untouched:
        for mo in months:
            assert _nums(db, u.UserId, mo) == base[(u.UserId, mo)]
    changed = sum(1 for u in users for mo in months if _nums(db, u.UserId, mo) != base[(u.UserId, mo)])
    print(f"\n[diferencial] seed {seed}: {len(days_all)} días, {len(lent)} prestados, {len(untouched)} usuarios sin tocar, {changed}/{len(users) * len(months)} usuario-mes cambian")


def test_r8_las_marcas_se_leen_una_sola_vez_por_calculo(world):
    """compute_kpis consulta días prestados desde el universo y desde el KPI 2: una sola
    lectura de marcas y una sola búsqueda de días por (sesión, mes)."""
    from sqlalchemy import event

    db, a, b = world["db"], world["a"], world["b"]
    world["a_d2"].AssignedUserId = b.UserId
    mark_lent(db, world["a_d2"].RouteDayId, a.UserId)
    db.commit(); db.info.clear()
    seen = []

    def on_sql(conn, cursor, statement, parameters, context, executemany):
        if "AppSetting" in statement and statement.lstrip().upper().startswith("SELECT"):
            seen.append(statement)

    bind = db.get_bind()
    event.listen(bind, "before_cursor_execute", on_sql)
    try:
        compute_kpis(db, a.UserId, MONTH_YEAR, MONTH)
        compute_kpis(db, b.UserId, MONTH_YEAR, MONTH)
    finally:
        event.remove(bind, "before_cursor_execute", on_sql)
    assert len(seen) == 1, seen
