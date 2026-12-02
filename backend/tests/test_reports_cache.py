"""Cache de los reportes del panel admin (reports.py).

Admin → `_REPORTS_SHARED` (compartido entre workers, sirve vencido mientras
recalcula). Managers → `_REPORTS_CACHE` (TTL en memoria, por usuario)."""
from datetime import datetime, timezone

from app.auth import create_access_token
from app.models import User as UserModel, Role as RoleModel, UserRole as UserRoleModel


def _spy(monkeypatch, cache):
    calls = []
    original = cache.get_or_build

    def spy(key, build, **kw):
        def counted():
            calls.append(key)
            return build()
        return original(key, counted, **kw)

    monkeypatch.setattr(cache, "get_or_build", spy)
    return calls


def test_summary_segunda_llamada_cacheada(client, monkeypatch):
    from app.routers import reports as r
    calls = _spy(monkeypatch, r._REPORTS_SHARED)

    assert client.get("/reports/summary", params={"year": 2026, "month": 7}).status_code == 200
    assert client.get("/reports/summary", params={"year": 2026, "month": 7}).status_code == 200
    assert len(calls) == 1  # segunda fue cache-hit

    assert client.get("/reports/summary", params={"year": 2026, "month": 6}).status_code == 200
    assert len(calls) == 2  # otro mes = otra key


def test_sin_params_comparte_entrada_con_mes_actual(client, monkeypatch):
    from app.routers import reports as r
    calls = _spy(monkeypatch, r._REPORTS_SHARED)
    now = datetime.now(timezone.utc)

    first = client.get("/reports/summary")
    second = client.get("/reports/summary", params={"year": now.year, "month": now.month})
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert calls == [("report_summary", now.year, now.month)]


def test_perfect_store_cacheado(client):
    from app.routers import reports as r
    first = client.get("/reports/perfect-store")
    assert first.status_code == 200
    assert r._REPORTS_SHARED.get(("perfect_store_scores", None)) is not None
    assert len(r._REPORTS_CACHE._data) == 0  # admin no usa el cache por usuario
    second = client.get("/reports/perfect-store")
    assert second.status_code == 200
    assert second.json() == first.json()


def test_admin_vencido_se_sirve_y_recalcula_atras(client, monkeypatch):
    """Pasado el TTL, el admin recibe YA el valor guardado (no espera el
    cálculo) y el recálculo queda lanzado en segundo plano."""
    from app.routers import reports as r
    assert client.get("/reports/smart-alerts").status_code == 200
    key = ("smart_alerts", None)
    written_at, value = r._REPORTS_SHARED._memory[key]

    refreshed = []
    monkeypatch.setattr(r._REPORTS_SHARED, "_refresh_in_background",
                        lambda k, build, timeout: refreshed.append(k))
    monkeypatch.setattr(r._REPORTS_SHARED, "_clock",
                        lambda: written_at + r._REPORTS_SHARED.ttl_seconds + 60)

    resp = client.get("/reports/smart-alerts")
    assert resp.status_code == 200
    assert resp.json() == value
    assert refreshed == [key]


def test_prewarm_deja_armado_lo_que_abre_el_dashboard(client, monkeypatch):
    from app.routers import reports as r
    r.prewarm_admin_reports()
    now = datetime.now(timezone.utc)
    for key in (
        ("report_summary", now.year, now.month),
        ("vendor_ranking", now.year, now.month),
        ("channel_coverage", now.year, now.month),
        ("perfect_store_scores", 5),
        ("trending_report", 3),
        ("trending_report", 6),
        ("smart_alerts", 12),
        ("report_gps_alerts", 7, None),
    ):
        assert r._REPORTS_SHARED.get(key) is not None, key

    # Las llamadas reales del Dashboard caen en esas mismas entradas.
    calls = _spy(monkeypatch, r._REPORTS_SHARED)
    for path, params in (
        ("/reports/summary", {}), ("/reports/vendor-ranking", {}), ("/reports/channel-coverage", {}),
        ("/reports/perfect-store", {"top": 5}), ("/reports/trending", {"months": 3}),
        ("/reports/smart-alerts", {"top": 12}), ("/reports/gps-alerts", {"days": 7}),
    ):
        assert client.get(path, params=params).status_code == 200
    assert calls == []


def test_manager_usa_cache_por_usuario(client, _db_session):
    from app.routers import reports as r
    db = _db_session
    role = db.query(RoleModel).filter(RoleModel.Name == "territory_manager").first()
    if not role:
        role = RoleModel(Name="territory_manager")
        db.add(role)
        db.flush()
    user = UserModel(Email=f"tm_{datetime.now(timezone.utc).timestamp()}@cache.test",
                     DisplayName="TM cache", PasswordHash="x", IsActive=True)
    db.add(user)
    db.flush()
    db.add(UserRoleModel(UserId=user.UserId, RoleId=role.RoleId))
    db.commit()

    token = create_access_token(subject=user.UserId, role="territory_manager")
    resp = client.get("/reports/summary", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    assert any(k[:2] == ("report_summary", user.UserId) for k in r._REPORTS_CACHE._data)
    assert r._REPORTS_SHARED.peek(("report_summary",) + tuple(
        [datetime.now(timezone.utc).year, datetime.now(timezone.utc).month])) is None


def test_recalculo_no_guarda_si_el_usuario_ya_no_es_admin(client, _db_session):
    """El recálculo en segundo plano no escribe bajo la entrada compartida de
    admins un reporte armado para alguien que no es admin."""
    import pytest
    from app.routers import reports as r
    db = _db_session
    user = UserModel(Email=f"ex_{datetime.now(timezone.utc).timestamp()}@cache.test",
                     DisplayName="Ex admin", PasswordHash="x", IsActive=True)
    db.add(user)
    db.commit()
    build = r._ADMIN_BUILDERS["smart_alerts"](user.UserId, {"top": None})
    with pytest.raises(RuntimeError):
        build()
    with pytest.raises(RuntimeError):
        r._ADMIN_BUILDERS["smart_alerts"](10_000_000, {"top": None})()


def test_top_and_critical_equivale_a_la_lista_completa():
    """Con `top`, lo que muestran las pantallas (los N mejores y los N primeros
    críticos) sale igual que recortando la lista completa."""
    from app.routers.reports import _top_and_critical
    full = [{"pdvId": i, "score": s} for i, s in enumerate([95, 90, 80, 70, 60, 50, 39, 30, 20, 10, 5, 0, 0])]
    cut = _top_and_critical(full, 5)
    assert cut[:5] == full[:5]
    assert [p for p in cut if p["score"] < 40][:5] == [p for p in full if p["score"] < 40][:5]
    assert len(cut) == 10
    # Todos críticos: no se duplican
    low = [{"pdvId": i, "score": 10} for i in range(8)]
    assert _top_and_critical(low, 5) == low[:5]
