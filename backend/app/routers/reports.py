import functools
import logging
from datetime import datetime, timezone, timedelta
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session
from sqlalchemy import func as sqlfunc

from .. import database
from ..config import settings
from ..utils.shared_cache import SharedTTLCache
from ..utils.ttl_cache import TTLCache

from ..database import get_db
from ..auth import get_current_user, require_role
from ..models import (
    Visit as VisitModel,
    User as UserModel,
    PDV as PDVModel,
)
from ..models.route import route_is_live
from ..models.visit import VisitCheck as VisitCheckModel, VisitPhoto as VisitPhotoModel, VisitAnswer as VisitAnswerModel
from ..models.channel import Channel as ChannelModel
from ..models.route import Route as RouteModel, RoutePdv as RoutePdvModel, RouteDay as RouteDayModel, RouteDayPdv as RouteDayPdvModel
from ..models.visit_form_time import VisitFormTime as VisitFormTimeModel
from ..models.user import UserRole as UserRoleModel, Role as RoleModel
from ..models.zone import Zone as ZoneModel
from ..models.product import Product as ProductModel
from ..models.visit_coverage import VisitCoverage as VisitCoverageModel
from ..models.pdv_supplier import PdvSupplier as PdvSupplierModel
from ..models.supplier_type import SupplierType as SupplierTypeModel
from ..models.supplier import SupplierSeller as SupplierSellerModel
from ..models.visit_action import VisitAction as VisitActionModel
from ..hierarchy import get_visible_user_ids, visible_user_ids, visible_pdv_ids
from ..auth import get_user_role
import json as _json

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/reports", tags=["Reportes"], dependencies=[Depends(get_current_user)])

# Cache de los reportes del panel de inicio del admin: los 7 endpoints se
# disparan a la vez al entrar y, con la DB en S0 (10 DTU), compiten entre sí
# (p95 medido 2026-12-02: 17-86s en cache-miss simultáneo). Son analytics de
# lectura. Key por (endpoint, solicitante, params) para respetar la visibilidad
# jerárquica.
#
# Managers: TTLCache por usuario, en memoria de cada worker (10 min).
# Admins (ven todo, comparten entrada): SharedTTLCache — un solo valor para los
# 4 workers, y vencido se sirve YA mientras se recalcula en segundo plano. Con
# ~5 entradas por día al dashboard, el cache de 10 min por worker casi nunca
# estaba caliente: cada entrada pagaba el cálculo completo. Vigente 30 min;
# vencido se conserva 90 min más (lo que se ve tiene como mucho 2 h; en
# horario laboral `prewarm_admin_reports` lo rearma cada ~40 min: el ciclo de
# 20 min de main.py lo encuentra vigente una vez de cada dos).
_REPORTS_CACHE = TTLCache(ttl_seconds=600.0)


def _cache_version() -> str:
    """Huella de este archivo: lo que guardó en disco otra versión no se lee."""
    import hashlib
    with open(__file__, "rb") as fh:
        return hashlib.sha1(fh.read()).hexdigest()[:12]


_REPORTS_SHARED = SharedTTLCache(
    "reportes",
    ttl_seconds=1800.0,
    stale_seconds=5400.0,
    namespace=f"{settings.resolved_database_url}|{_cache_version()}",
)

# name -> build(user_id, params) con sesión propia; lo usa el precalentado.
_ADMIN_BUILDERS: dict = {}


def cached_report(*param_names: str):
    """Cachea el response del endpoint por (nombre, solicitante, params).

    `param_names` tienen que ser TODOS los query params del endpoint: además de
    armar la key, con ellos se lo vuelve a llamar desde el recálculo en segundo
    plano. Requiere `db` y `current_user` como kwargs (FastAPI siempre llama
    con kwargs). Solo para endpoints GET de lectura."""
    def deco(fn):
        def own_session_build(user_id: int, params: dict):
            # Corre en un thread de recálculo o en el precalentado, sin request:
            # sesión y usuario propios (los del request ya se cerraron).
            def run():
                db = database.SessionLocal()
                try:
                    # Lo que se guarda acá lo ven TODOS los admins: si el usuario
                    # ya no existe o dejó de resolver como admin, no se guarda un
                    # reporte recortado a su jerarquía bajo la entrada compartida.
                    user = db.get(UserModel, user_id)
                    if user is None or get_user_role(db, user_id) != "admin":
                        raise RuntimeError(f"reportes: el usuario {user_id} ya no es admin; no se recalcula")
                    return fn(db=db, current_user=user, **params)
                finally:
                    db.close()
            return run

        @functools.wraps(fn)
        def wrapper(**kwargs):
            # year/month por defecto = mes actual: se resuelven ANTES de armar
            # la key, así "sin params" y "mes actual explícito" comparten
            # entrada y el cambio de mes no sirve el mes anterior.
            now = datetime.now(timezone.utc)
            if "year" in param_names and not kwargs.get("year"):
                kwargs["year"] = now.year
            if "month" in param_names and not kwargs.get("month"):
                kwargs["month"] = now.month
            params = {p: kwargs.get(p) for p in param_names}
            uid = kwargs["current_user"].UserId
            if get_user_role(kwargs["db"], uid) == "admin":
                key = (fn.__name__,) + tuple(params.values())
                return _REPORTS_SHARED.get_or_build(key, own_session_build(uid, params))
            key = (fn.__name__, uid) + tuple(params.values())
            return _REPORTS_CACHE.get_or_build(key, lambda: fn(**kwargs))

        _ADMIN_BUILDERS[fn.__name__] = own_session_build
        return wrapper
    return deco


def prewarm_admin_reports() -> None:
    """Deja armados los reportes que abre el Dashboard y la pantalla Reportes
    (scope admin, params por defecto de esas pantallas). Lo llama el thread de
    precalentado de `main.py`. En serie: contra la S0 varios a la vez compiten.
    Lo que está vigente no se recalcula; el lock compartido hace que lo calcule
    un solo worker."""
    db = database.SessionLocal()
    try:
        admin_id = (
            db.query(UserModel.UserId)
            .join(UserRoleModel, UserRoleModel.UserId == UserModel.UserId)
            .join(RoleModel, RoleModel.RoleId == UserRoleModel.RoleId)
            .filter(RoleModel.Name == "admin", UserModel.IsActive == True)
            .order_by(UserModel.UserId)
            .limit(1)
            .scalar()
        )
    finally:
        db.close()
    if admin_id is None:
        return
    now = datetime.now(timezone.utc)
    ym = {"year": now.year, "month": now.month}
    for name, params in (
        ("report_summary", ym),
        ("vendor_ranking", ym),
        ("channel_coverage", ym),
        ("perfect_store_scores", {"top": 5}),
        ("trending_report", {"months": 3}),   # Dashboard
        ("trending_report", {"months": 6}),   # Reportes
        ("smart_alerts", {"top": 12}),
        ("report_gps_alerts", {"days": 7, "user_id": None}),
    ):
        key = (name,) + tuple(params.values())
        try:
            _REPORTS_SHARED.build_if_idle(key, _ADMIN_BUILDERS[name](admin_id, params))
        except Exception:  # que uno falle no deja sin precalentar al resto
            logger.exception("reportes: no se pudo precalentar %s", key)


# Columnas de Visit que usan los reportes agregados. Traer filas livianas en vez
# de objetos Visit completos: contra la S0 el tiempo se iba en transferir e
# hidratar miles de visitas enteras solo para contarlas.
_VISIT_COLS = (
    VisitModel.VisitId, VisitModel.UserId, VisitModel.PdvId,
    VisitModel.Status, VisitModel.OpenedAt, VisitModel.ClosedAt,
)


def _visit_rows(db: Session, *filters, visible=None) -> list:
    q = db.query(*_VISIT_COLS).filter(*filters)
    if visible is not None:
        q = q.filter(VisitModel.UserId.in_(visible))
    return q.all()


def _visit_ids_with(db: Session, child, *filters, visible=None) -> set[int]:
    """VisitId de las visitas (mismos filtros que `_visit_rows`) que tienen al
    menos una fila en `child` (VisitCheck, VisitPhoto, VisitAnswer). Con JOIN en
    vez de `IN (miles de ids)`."""
    q = (
        db.query(child.VisitId)
        .join(VisitModel, VisitModel.VisitId == child.VisitId)
        .filter(*filters)
    )
    if visible is not None:
        q = q.filter(VisitModel.UserId.in_(visible))
    return {r[0] for r in q.distinct().all()}


def _date_range(year: int, month: int):
    first = datetime(year, month, 1, tzinfo=timezone.utc)
    if month == 12:
        last = datetime(year + 1, 1, 1, tzinfo=timezone.utc) - timedelta(microseconds=1)
    else:
        last = datetime(year, month + 1, 1, tzinfo=timezone.utc) - timedelta(microseconds=1)
    return first, last


@router.get("/summary")
@cached_report("year", "month")
def report_summary(
    year: int = Query(default=None),
    month: int = Query(default=None),
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    """KPIs del mes (filtrados por jerarquía): visitas, cobertura, GPS, fotos, tiempos."""
    now = datetime.now(timezone.utc)
    y = year or now.year
    m = month or now.month
    first, last = _date_range(y, m)

    # Visibilidad por jerarquía: admin ve todo (None); managers su sub-árbol.
    visible = visible_user_ids(db, current_user)
    vpdv = visible_pdv_ids(db, current_user)

    in_month = (VisitModel.OpenedAt >= first, VisitModel.OpenedAt <= last)
    visits = _visit_rows(db, *in_month, visible=visible)
    total_visits = len(visits)
    closed = [v for v in visits if v.Status and v.Status.upper() in ("CLOSED", "COMPLETED")]
    total_closed = len(closed)

    # Unique PDVs visited
    pdv_ids_visited = set(v.PdvId for v in visits)
    pdv_count_q = db.query(PDVModel).filter(PDVModel.IsActive == True)
    if vpdv is not None:
        pdv_count_q = pdv_count_q.filter(PDVModel.PdvId.in_(vpdv))
    total_pdvs = pdv_count_q.count()
    coverage = round((len(pdv_ids_visited) / total_pdvs * 100) if total_pdvs > 0 else 0)

    # Visitas con GPS / con foto
    gps_count = len(_visit_ids_with(db, VisitCheckModel, *in_month, visible=visible))
    photo_count = len(_visit_ids_with(db, VisitPhotoModel, *in_month, visible=visible))

    # Average visit duration (minutes)
    durations = []
    for v in closed:
        if v.OpenedAt and v.ClosedAt:
            delta = (v.ClosedAt - v.OpenedAt).total_seconds() / 60
            if 0 < delta < 480:  # sane range
                durations.append(delta)
    avg_duration = round(sum(durations) / len(durations)) if durations else 0

    return {
        "year": y,
        "month": m,
        "totalVisits": total_visits,
        "closedVisits": total_closed,
        "totalPdvs": total_pdvs,
        "pdvsVisited": len(pdv_ids_visited),
        "coverage": coverage,
        "visitsWithGps": gps_count,
        "visitsWithPhoto": photo_count,
        "avgDurationMin": avg_duration,
    }


@router.get("/vendor-ranking")
@cached_report("year", "month")
def vendor_ranking(
    year: int = Query(default=None),
    month: int = Query(default=None),
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    """Ranking de vendedores por visitas en el mes (filtrado por jerarquía)."""
    now = datetime.now(timezone.utc)
    y = year or now.year
    m = month or now.month
    first, last = _date_range(y, m)

    visible = visible_user_ids(db, current_user)
    users_q = db.query(UserModel).filter(UserModel.IsActive == True)
    if visible is not None:
        users_q = users_q.filter(UserModel.UserId.in_(visible))
    users = users_q.all()
    in_month = (VisitModel.OpenedAt >= first, VisitModel.OpenedAt <= last)
    visits = _visit_rows(db, *in_month, visible=visible)
    gps_visits = _visit_ids_with(db, VisitCheckModel, *in_month, visible=visible)
    photo_visits = _visit_ids_with(db, VisitPhotoModel, *in_month, visible=visible)

    # Agrupado una vez (antes: por cada usuario se recorrían todas las visitas).
    visits_by_user: dict[int, list] = {}
    for v in visits:
        visits_by_user.setdefault(v.UserId, []).append(v)
    # Zonas en 1 query (antes: `u.zone` disparaba 1 query por usuario del ranking).
    zone_names = dict(db.query(ZoneModel.ZoneId, ZoneModel.Name).all())

    ranking = []
    for u in users:
        user_visits = visits_by_user.get(u.UserId)
        if not user_visits:
            continue
        total = len(user_visits)
        closed = [v for v in user_visits if v.Status and v.Status.upper() in ("CLOSED", "COMPLETED")]

        # Unique PDVs visited
        pdvs_visited = set(v.PdvId for v in user_visits)

        # Planned PDVs for this user (from routes assigned to them via RouteDays)
        planned = total  # fallback

        with_gps = sum(1 for v in user_visits if v.VisitId in gps_visits)
        with_photo = sum(1 for v in user_visits if v.VisitId in photo_visits)

        # Average duration
        durs = []
        for v in closed:
            if v.OpenedAt and v.ClosedAt:
                d = (v.ClosedAt - v.OpenedAt).total_seconds() / 60
                if 0 < d < 480:
                    durs.append(d)
        avg_time = round(sum(durs) / len(durs)) if durs else 0

        compliance = round((len(closed) / total * 100) if total > 0 else 0)

        zone_name = zone_names.get(u.ZoneId, "") if u.ZoneId else ""

        ranking.append({
            "userId": u.UserId,
            "name": u.DisplayName,
            "zone": zone_name,
            "visits": total,
            "planned": planned,
            "closed": len(closed),
            "pdvsVisited": len(pdvs_visited),
            "compliance": compliance,
            "withGps": with_gps,
            "withPhoto": with_photo,
            "avgTimeMin": avg_time,
        })

    ranking.sort(key=lambda x: x["visits"], reverse=True)
    for i, r in enumerate(ranking):
        r["rank"] = i + 1

    return ranking


@router.get("/channel-coverage")
@cached_report("year", "month")
def channel_coverage(
    year: int = Query(default=None),
    month: int = Query(default=None),
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    """Cobertura de visitas por canal (filtrada por jerarquía)."""
    now = datetime.now(timezone.utc)
    y = year or now.year
    m = month or now.month
    first, last = _date_range(y, m)

    visible = visible_user_ids(db, current_user)
    vpdv = visible_pdv_ids(db, current_user)

    channels = db.query(ChannelModel).filter(ChannelModel.IsActive == True).all()

    # Todo agregado a nivel DB por ChannelId (antes: traía TODOS los PDVs y TODAS
    # las visitas del mes como objetos completos, y por cada canal recorría esas
    # dos listas enteras en Python — O(canales × (PDVs+visitas)) además de
    # transferir las filas completas desde la DB). Mismo scoping que antes en
    # cada query: PDV activo (+ visible), visita del mes (+ usuario visible).
    total_q = db.query(PDVModel.ChannelId, sqlfunc.count()).filter(PDVModel.IsActive == True)
    if vpdv is not None:
        total_q = total_q.filter(PDVModel.PdvId.in_(vpdv))
    total_by_channel = dict(total_q.group_by(PDVModel.ChannelId).all())

    visited_q = (
        db.query(PDVModel.ChannelId, sqlfunc.count(sqlfunc.distinct(VisitModel.PdvId)))
        .join(VisitModel, VisitModel.PdvId == PDVModel.PdvId)
        .filter(PDVModel.IsActive == True, VisitModel.OpenedAt >= first, VisitModel.OpenedAt <= last)
    )
    gps_q = (
        db.query(PDVModel.ChannelId, sqlfunc.count(sqlfunc.distinct(VisitCheckModel.VisitId)))
        .join(VisitModel, VisitModel.PdvId == PDVModel.PdvId)
        .join(VisitCheckModel, VisitCheckModel.VisitId == VisitModel.VisitId)
        .filter(PDVModel.IsActive == True, VisitModel.OpenedAt >= first, VisitModel.OpenedAt <= last)
    )
    photo_q = (
        db.query(PDVModel.ChannelId, sqlfunc.count(sqlfunc.distinct(VisitPhotoModel.VisitId)))
        .join(VisitModel, VisitModel.PdvId == PDVModel.PdvId)
        .join(VisitPhotoModel, VisitPhotoModel.VisitId == VisitModel.VisitId)
        .filter(PDVModel.IsActive == True, VisitModel.OpenedAt >= first, VisitModel.OpenedAt <= last)
    )
    if vpdv is not None:
        visited_q = visited_q.filter(PDVModel.PdvId.in_(vpdv))
        gps_q = gps_q.filter(PDVModel.PdvId.in_(vpdv))
        photo_q = photo_q.filter(PDVModel.PdvId.in_(vpdv))
    if visible is not None:
        visited_q = visited_q.filter(VisitModel.UserId.in_(visible))
        gps_q = gps_q.filter(VisitModel.UserId.in_(visible))
        photo_q = photo_q.filter(VisitModel.UserId.in_(visible))

    visited_by_channel = dict(visited_q.group_by(PDVModel.ChannelId).all())
    gps_by_channel = dict(gps_q.group_by(PDVModel.ChannelId).all())
    photo_by_channel = dict(photo_q.group_by(PDVModel.ChannelId).all())

    result = []
    for ch in channels:
        total = total_by_channel.get(ch.ChannelId, 0)
        if total == 0:
            continue
        visited = visited_by_channel.get(ch.ChannelId, 0)
        cov = round((visited / total * 100) if total > 0 else 0)
        result.append({
            "channelId": ch.ChannelId,
            "channel": ch.Name,
            "total": total,
            "visited": visited,
            "coverage": cov,
            "gps": gps_by_channel.get(ch.ChannelId, 0),
            "photo": photo_by_channel.get(ch.ChannelId, 0),
        })

    result.sort(key=lambda x: x["total"], reverse=True)
    return result


@router.get("/pdv-map")
def pdv_map_data(
    zone_id: int | None = Query(default=None),
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    """PDVs con coordenadas, visitas totales, última visita, y activador asignado (filtrado por jerarquía)."""
    from ..models.route import RouteDay as RouteDayModel

    q = db.query(PDVModel).filter(PDVModel.IsActive== True)
    if zone_id:
        q = q.filter(PDVModel.ZoneId == zone_id)
    vpdv = visible_pdv_ids(db, current_user)
    if vpdv is not None:
        q = q.filter(PDVModel.PdvId.in_(vpdv))
    pdvs = q.all()

    pdv_ids = [p.PdvId for p in pdvs]
    if not pdv_ids:
        return []

    # Visit counts and last visit per PDV
    visit_stats = (
        db.query(
            VisitModel.PdvId,
            sqlfunc.count(VisitModel.VisitId),
            sqlfunc.max(VisitModel.OpenedAt),
        )
        .filter(VisitModel.PdvId.in_(pdv_ids))
        .group_by(VisitModel.PdvId)
        .all()
    )
    visit_map: dict[int, dict] = {}
    for pdv_id, count, last_visit in visit_stats:
        visit_map[pdv_id] = {"count": count, "lastVisit": last_visit.isoformat() if last_visit else None}

    # Assigned user per PDV (most recent RouteDay assignment).
    # Antes: 1 query por PDV (N+1) → luego 1 query pero con un JOIN
    # RoutePdv-Route-RouteDay-User sin cota temporal, que para cada PDV traía
    # TODOS los RouteDay de la ruta (crece sin límite con la antigüedad del
    # sistema, no con el volumen actual: con meses de historial son cientos de
    # miles de filas + ORDER BY). Ahora: 1er paso colapsa a "última fecha por
    # ruta" (GROUP BY MAX, ~cantidad de rutas filas, no de RouteDay históricos),
    # 2do paso expande de ruta a PDV en Python. Mismo resultado (para cada PDV,
    # la asignación de la ruta con la fecha más reciente entre todas las suyas).
    route_pdv_pairs = (
        db.query(RoutePdvModel.PdvId, RoutePdvModel.RouteId)
        .filter(RoutePdvModel.PdvId.in_(pdv_ids))
        .all()
    )
    pdv_ids_in_route = {pdv_id for pdv_id, _route_id in route_pdv_pairs}
    route_ids = {route_id for _pdv_id, route_id in route_pdv_pairs}

    assigned_map: dict[int, dict] = {}
    if route_ids:
        max_workdate_sq = (
            db.query(
                RouteDayModel.RouteId.label("RouteId"),
                sqlfunc.max(RouteDayModel.WorkDate).label("MaxWorkDate"),
            )
            .filter(RouteDayModel.RouteId.in_(route_ids))
            .group_by(RouteDayModel.RouteId)
            .subquery()
        )
        latest_route_rows = (
            db.query(
                RouteDayModel.RouteId,
                RouteDayModel.WorkDate,
                RouteDayModel.AssignedUserId,
                UserModel.DisplayName,
            )
            .join(
                max_workdate_sq,
                (RouteDayModel.RouteId == max_workdate_sq.c.RouteId)
                & (RouteDayModel.WorkDate == max_workdate_sq.c.MaxWorkDate),
            )
            .join(UserModel, UserModel.UserId == RouteDayModel.AssignedUserId)
            .all()
        )
        latest_by_route: dict[int, tuple] = {}
        for route_id, work_date, user_id, user_name in latest_route_rows:
            latest_by_route.setdefault(route_id, (work_date, user_id, user_name))

        best_workdate: dict[int, object] = {}
        for pdv_id, route_id in route_pdv_pairs:
            info = latest_by_route.get(route_id)
            if info is None:
                continue
            work_date, user_id, user_name = info
            if pdv_id not in best_workdate or work_date > best_workdate[pdv_id]:
                best_workdate[pdv_id] = work_date
                assigned_map[pdv_id] = {"userId": user_id, "userName": user_name}

    # Channel names
    channels_db = db.query(ChannelModel).all()
    ch_map = {c.ChannelId: c.Name for c in channels_db}

    # TM asignado directo (PDV.AssignedUserId) — semántica del dropdown de
    # Gestión de PDV; assignedUserName (route-based) se desfasa si el PDV no
    # está en una ruta.
    tm_ids = {p.AssignedUserId for p in pdvs if getattr(p, "AssignedUserId", None)}
    tm_name_map = (
        dict(db.query(UserModel.UserId, UserModel.DisplayName).filter(UserModel.UserId.in_(tm_ids)).all())
        if tm_ids else {}
    )

    result = []
    for p in pdvs:
        has_coords = p.Lat is not None and p.Lon is not None
        vs = visit_map.get(p.PdvId, {"count": 0, "lastVisit": None})
        assigned = assigned_map.get(p.PdvId)
        tm_id = getattr(p, "AssignedUserId", None)
        result.append({
            "pdvId": p.PdvId,
            "name": p.Name,
            "address": p.Address or p.City or "",
            "lat": float(p.Lat) if has_coords else None,
            "lon": float(p.Lon) if has_coords else None,
            "channel": ch_map.get(p.ChannelId, p.Channel or "Sin canal"),
            "channelId": p.ChannelId,
            "zoneId": p.ZoneId,
            "visitCount": vs["count"],
            "lastVisit": vs["lastVisit"],
            "assignedUserId": assigned["userId"] if assigned else None,
            "assignedUserName": assigned["userName"] if assigned else "Sin asignar",
            "assignedTmId": tm_id,
            "assignedTmName": tm_name_map.get(tm_id) if tm_id else None,
            "hasCoords": has_coords,
            "hasRoute": p.PdvId in pdv_ids_in_route,
        })

    return result


@router.get("/gps-alerts")
@cached_report("days", "user_id")
def report_gps_alerts(
    days: int = Query(default=30, description="Visitas de los últimos N días"),
    user_id: int | None = Query(default=None, description="Filtrar por TM Rep"),
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    """Visitas con alerta GPS (filtradas por jerarquía):
    - Sin VisitCheck IN registrado (el rep no tenía o no permitió GPS), o
    - VisitCheck IN con DistanceToPdvM > 200m (rep estaba fuera del perímetro)

    Pensado para que el supervisor vea las visitas "dudosas" para revisar.
    """
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)

    visible = visible_user_ids(db, current_user)
    q = db.query(VisitModel).filter(VisitModel.OpenedAt >= cutoff)
    if visible is not None:
        q = q.filter(VisitModel.UserId.in_(visible))
    if user_id is not None:
        # Guard: no permitir pedir un user_id fuera del sub-árbol visible
        if visible is not None and user_id not in visible:
            return []
        q = q.filter(VisitModel.UserId == user_id)
    visits = q.order_by(VisitModel.OpenedAt.desc()).all()

    if not visits:
        return []

    visit_ids = [v.VisitId for v in visits]

    # Cargar todos los VisitCheck IN de esas visitas en una query
    checks_in = (
        db.query(VisitCheckModel)
        .filter(
            VisitCheckModel.VisitId.in_(visit_ids),
            VisitCheckModel.CheckType == "IN",
        )
        .all()
    )
    check_by_visit = {c.VisitId: c for c in checks_in}

    # Lookups de user y pdv
    user_ids = {v.UserId for v in visits}
    pdv_ids = {v.PdvId for v in visits}
    users = {u.UserId: u.DisplayName for u in db.query(UserModel).filter(UserModel.UserId.in_(user_ids)).all()}
    pdvs = {p.PdvId: p for p in db.query(PDVModel).filter(PDVModel.PdvId.in_(pdv_ids)).all()}

    PERIMETER = 200  # metros
    alerts = []
    for v in visits:
        check = check_by_visit.get(v.VisitId)
        alert_type: str | None = None
        distance_m: float | None = None

        if check is None:
            alert_type = "no_gps"
        else:
            if check.DistanceToPdvM is not None:
                distance_m = float(check.DistanceToPdvM)
                if distance_m > PERIMETER:
                    alert_type = "out_of_range"
            elif check.Lat is None or check.Lon is None:
                alert_type = "no_gps"

        if alert_type is None:
            continue  # esta visita no tiene alerta

        pdv = pdvs.get(v.PdvId)
        alerts.append({
            "visitId": v.VisitId,
            "pdvId": v.PdvId,
            "pdvName": pdv.Name if pdv else f"#{v.PdvId}",
            "userId": v.UserId,
            "userName": users.get(v.UserId, f"#{v.UserId}"),
            "openedAt": v.OpenedAt.isoformat() if v.OpenedAt else None,
            "status": v.Status,
            "alertType": alert_type,  # "no_gps" | "out_of_range"
            "distanceM": round(distance_m) if distance_m is not None else None,
            "perimeterM": PERIMETER,
        })
    return alerts


@router.get("/avg-time-by-tm-pdv")
def report_avg_time_by_tm_pdv(
    user_id: int | None = Query(default=None),
    pdv_id: int | None = Query(default=None),
    days: int | None = Query(default=None, description="Sólo visitas de los últimos N días"),
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    """Tiempo promedio (en minutos) que cada TM Rep pasa en cada PDV (filtrado por jerarquía).

    Sólo cuenta visitas cerradas (con ClosedAt). Calcula los promedios en Python para
    ser portable entre SQLite y SQL Server (evita julianday/DATEDIFF).
    """
    visible = visible_user_ids(db, current_user)
    if user_id is not None and visible is not None and user_id not in visible:
        raise HTTPException(403, "No tenés acceso a los datos de este usuario")

    q = db.query(VisitModel).filter(VisitModel.ClosedAt.isnot(None))
    if visible is not None:
        q = q.filter(VisitModel.UserId.in_(visible))
    if user_id is not None:
        q = q.filter(VisitModel.UserId == user_id)
    if pdv_id is not None:
        q = q.filter(VisitModel.PdvId == pdv_id)
    if days is not None:
        cutoff = datetime.now(timezone.utc) - timedelta(days=days)
        q = q.filter(VisitModel.OpenedAt >= cutoff)

    visits = q.all()

    # Group by (UserId, PdvId), accumulate seconds + count
    buckets: dict[tuple[int, int], dict[str, float]] = {}
    for v in visits:
        if not v.ClosedAt or not v.OpenedAt:
            continue
        try:
            duration_s = (v.ClosedAt - v.OpenedAt).total_seconds()
        except Exception:
            continue
        if duration_s <= 0:
            continue
        key = (v.UserId, v.PdvId)
        b = buckets.setdefault(key, {"total": 0.0, "count": 0})
        b["total"] += duration_s
        b["count"] += 1

    if not buckets:
        return []

    user_ids = {uid for (uid, _) in buckets.keys()}
    pdv_ids = {pid for (_, pid) in buckets.keys()}
    users = {u.UserId: u.DisplayName for u in db.query(UserModel).filter(UserModel.UserId.in_(user_ids)).all()}
    pdvs = {p.PdvId: p.Name for p in db.query(PDVModel).filter(PDVModel.PdvId.in_(pdv_ids)).all()}

    result = [
        {
            "userId": uid,
            "userName": users.get(uid, f"#{uid}"),
            "pdvId": pid,
            "pdvName": pdvs.get(pid, f"#{pid}"),
            "visitCount": int(b["count"]),
            "avgMinutes": round((b["total"] / b["count"]) / 60, 1),
        }
        for (uid, pid), b in buckets.items()
    ]
    # Sort by user then highest avg
    result.sort(key=lambda r: (r["userName"], -r["avgMinutes"]))
    return result


@router.get("/form-times")
def report_form_times(
    year: int = Query(default=None),
    month: int = Query(default=None),
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    """Tiempos promedio por formulario en el mes (filtrado por jerarquía)."""
    now = datetime.now(timezone.utc)
    y = year or now.year
    m = month or now.month
    first, last = _date_range(y, m)

    visible = visible_user_ids(db, current_user)
    visit_ids_q = (
        db.query(VisitModel.VisitId)
        .filter(VisitModel.OpenedAt >= first, VisitModel.OpenedAt <= last)
    )
    if visible is not None:
        visit_ids_q = visit_ids_q.filter(VisitModel.UserId.in_(visible))
    visit_ids = [r[0] for r in visit_ids_q.all()]
    if not visit_ids:
        return []

    rows = (
        db.query(
            VisitFormTimeModel.FormId,
            sqlfunc.avg(VisitFormTimeModel.ElapsedSeconds),
            sqlfunc.count(VisitFormTimeModel.VisitFormTimeId),
            sqlfunc.sum(VisitFormTimeModel.ElapsedSeconds),
        )
        .filter(VisitFormTimeModel.VisitId.in_(visit_ids))
        .group_by(VisitFormTimeModel.FormId)
        .all()
    )

    return [
        {
            "formId": r[0],
            "avgSeconds": round(float(r[1])) if r[1] else 0,
            "count": r[2] or 0,
            "totalSeconds": int(r[3]) if r[3] else 0,
        }
        for r in rows
    ]


@router.get("/territory-overview")
def territory_overview(
    manager_user_id: int = Query(...),
    db: Session = Depends(get_db),
):
    """Complete territory overview for a Territory Manager - their reps, routes, today's status, performance."""
    from datetime import date as date_type

    today = date_type.today()
    now = datetime.now(timezone.utc)
    first_of_month, end_of_month = _date_range(now.year, now.month)

    manager = db.query(UserModel).filter(UserModel.UserId == manager_user_id).first()
    if not manager:
        return {"error": "Manager not found"}

    manager_zone = db.query(ZoneModel).filter(ZoneModel.ZoneId == manager.ZoneId).first() if manager.ZoneId else None

    # Find all subordinates via ManagerUserId hierarchy (BFS)
    from ..hierarchy import get_all_subordinate_ids
    all_sub_ids = get_all_subordinate_ids(db, manager_user_id)

    # Filter to leaf-level users (vendedor role = those who don't manage anyone, i.e. trade reps)
    # A "rep" is a subordinate who has no subordinates of their own
    managers_set = set(
        r[0] for r in db.query(UserModel.UserId).filter(
            UserModel.ManagerUserId.in_(all_sub_ids), UserModel.IsActive == True
        ).all()
    ) if all_sub_ids else set()
    all_rep_ids = [uid for uid in all_sub_ids if uid not in managers_set]
    reps = db.query(UserModel).filter(UserModel.UserId.in_(all_rep_ids), UserModel.IsActive == True).all() if all_rep_ids else []

    # Monthly visits per rep
    month_visits = (
        db.query(VisitModel)
        .filter(VisitModel.OpenedAt >= first_of_month, VisitModel.OpenedAt <= end_of_month, VisitModel.UserId.in_(all_rep_ids))
        .all()
    ) if all_rep_ids else []

    # GPS checks for month visits
    month_visit_ids = [v.VisitId for v in month_visits]
    gps_visits = set()
    if month_visit_ids:
        rows = db.query(VisitCheckModel.VisitId).filter(VisitCheckModel.VisitId.in_(month_visit_ids)).distinct().all()
        gps_visits = {r[0] for r in rows}

    # Today's route days for reps
    today_route_days = (
        db.query(RouteDayModel)
        .filter(RouteDayModel.WorkDate == today, RouteDayModel.AssignedUserId.in_(all_rep_ids))
        .all()
    ) if all_rep_ids else []

    today_rd_ids = [rd.RouteDayId for rd in today_route_days]
    today_rdp = db.query(RouteDayPdvModel).filter(RouteDayPdvModel.RouteDayId.in_(today_rd_ids)).all() if today_rd_ids else []

    # Today's visits per rep
    today_visits = (
        db.query(VisitModel)
        .filter(VisitModel.OpenedAt >= datetime(today.year, today.month, today.day, tzinfo=timezone.utc),
                VisitModel.UserId.in_(all_rep_ids))
        .all()
    ) if all_rep_ids else []

    # Ruta activa por rep, precargada en 1 query (antes: 1 query por rep → N+1).
    rep_routes_map: dict[int, RouteModel] = {}
    if all_rep_ids:
        for rt in db.query(RouteModel).filter(
            RouteModel.AssignedUserId.in_(all_rep_ids), route_is_live()
        ).all():
            if rt.AssignedUserId not in rep_routes_map:
                rep_routes_map[rt.AssignedUserId] = rt

    # Build per-rep data
    rep_data = []
    for rep in reps:
        # Monthly stats
        rep_month_visits = [v for v in month_visits if v.UserId == rep.UserId]
        rep_closed = [v for v in rep_month_visits if v.Status and v.Status.upper() in ("CLOSED", "COMPLETED")]
        rep_gps = sum(1 for v in rep_month_visits if v.VisitId in gps_visits)
        rep_durations = []
        for v in rep_closed:
            if v.OpenedAt and v.ClosedAt:
                d = (v.ClosedAt - v.OpenedAt).total_seconds() / 60
                if 0 < d < 480:
                    rep_durations.append(d)
        avg_time = round(sum(rep_durations) / len(rep_durations)) if rep_durations else 0

        # Route assigned (precargada arriba)
        rep_route = rep_routes_map.get(rep.UserId)

        # Today status
        rep_today_rds = [rd for rd in today_route_days if rd.AssignedUserId == rep.UserId]
        rep_today_rdp = []
        for rd in rep_today_rds:
            rep_today_rdp.extend([p for p in today_rdp if p.RouteDayId == rd.RouteDayId])
        planned_today = len(rep_today_rdp)
        completed_today = sum(1 for p in rep_today_rdp if p.ExecutionStatus in ("COMPLETED", "DONE"))
        rep_today_visits = [v for v in today_visits if v.UserId == rep.UserId]

        # Current status
        has_open_visit = any(v.Status == "OPEN" for v in rep_today_visits)
        last_visit_time = max((v.ClosedAt or v.OpenedAt for v in rep_today_visits), default=None) if rep_today_visits else None

        if completed_today == planned_today and planned_today > 0:
            live_status = "completed"
        elif has_open_visit:
            live_status = "visiting"
        elif len(rep_today_visits) > 0:
            live_status = "in_field"
        elif planned_today > 0:
            live_status = "not_started"
        else:
            live_status = "no_route"

        compliance = round(len(rep_closed) / len(rep_month_visits) * 100) if rep_month_visits else 0

        rep_data.append({
            "userId": rep.UserId,
            "name": rep.DisplayName,
            "email": rep.Email,
            "routeName": rep_route.Name if rep_route else None,
            "routeId": rep_route.RouteId if rep_route else None,
            "liveStatus": live_status,
            "lastActivity": last_visit_time.isoformat() if last_visit_time else None,
            "today": {
                "planned": planned_today,
                "completed": completed_today,
                "visits": len(rep_today_visits),
            },
            "month": {
                "visits": len(rep_month_visits),
                "closed": len(rep_closed),
                "compliance": compliance,
                "withGps": rep_gps,
                "avgTimeMin": avg_time,
                "pdvsVisited": len(set(v.PdvId for v in rep_month_visits)),
            },
        })

    # Sort: visiting first, then in_field, not_started, completed, no_route
    status_order = {"visiting": 0, "in_field": 1, "not_started": 2, "completed": 3, "no_route": 4}
    rep_data.sort(key=lambda r: (status_order.get(r["liveStatus"], 5), -r["month"]["visits"]))

    # Territory totals
    total_planned_today = sum(r["today"]["planned"] for r in rep_data)
    total_completed_today = sum(r["today"]["completed"] for r in rep_data)
    total_month_visits = sum(r["month"]["visits"] for r in rep_data)
    total_month_closed = sum(r["month"]["closed"] for r in rep_data)

    # PDVs in territory: count unique PDVs assigned to reps' routes
    pdv_count = 0
    if all_rep_ids:
        rep_routes = db.query(RouteModel).filter(RouteModel.AssignedUserId.in_(all_rep_ids), route_is_live()).all()
        rep_route_ids = [r.RouteId for r in rep_routes]
        if rep_route_ids:
            pdv_count = db.query(RoutePdvModel.PdvId).filter(RoutePdvModel.RouteId.in_(rep_route_ids)).distinct().count()
    if pdv_count == 0:
        # Fallback: PDVs assigned to any subordinate
        pdv_count = db.query(PDVModel).filter(PDVModel.AssignedUserId.in_(all_sub_ids), PDVModel.IsActive == True).count() if all_sub_ids else 0

    return {
        "manager": {
            "userId": manager.UserId,
            "name": manager.DisplayName,
            "zone": manager_zone.Name if manager_zone else None,
        },
        "reps": rep_data,
        "territory": {
            "totalReps": len(rep_data),
            "totalPdvs": pdv_count,
            "today": {
                "planned": total_planned_today,
                "completed": total_completed_today,
                "progress": round(total_completed_today / total_planned_today * 100) if total_planned_today > 0 else 0,
            },
            "month": {
                "totalVisits": total_month_visits,
                "closed": total_month_closed,
                "compliance": round(total_month_closed / total_month_visits * 100) if total_month_visits > 0 else 0,
            },
        },
    }


def _top_and_critical(results: list[dict], top: int) -> list[dict]:
    """Los `top` primeros (ya vienen ordenados por score desc) más los primeros
    `top` críticos (score < 40) que no estén ya entre ellos."""
    head = results[:top]
    critical = [r for r in results if r["score"] < 40][:top]
    return head + [r for r in critical if r not in head]


# ============================================================
# PERFECT STORE SCORE
# ============================================================
@router.get("/perfect-store")
@cached_report("top")
def perfect_store_scores(
    top: int | None = Query(default=None, ge=1, le=100, description="Solo los N mejores y los N primeros críticos"),
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    """
    Perfect Store Score per PDV (0-100), filtrado por jerarquía.
    Components:
    - Coverage (25pts): Has been visited in last 30 days
    - Frequency (25pts): Visit frequency vs planned
    - GPS compliance (25pts): Visits with GPS check-in
    - Data quality (25pts): Form answers submitted
    """
    now = datetime.now(timezone.utc)
    thirty_days_ago = now - timedelta(days=30)

    # Universo: PDVs activos (+ visibles). Solo las columnas que usa el reporte.
    vpdv = visible_pdv_ids(db, current_user)
    pdv_q = db.query(
        PDVModel.PdvId, PDVModel.Name, PDVModel.ChannelId, PDVModel.Channel, PDVModel.ZoneId,
    ).filter(PDVModel.IsActive == True)
    if vpdv is not None:
        pdv_q = pdv_q.filter(PDVModel.PdvId.in_(vpdv))
    pdvs = pdv_q.all()
    pdv_ids = [p.PdvId for p in pdvs]
    ch_map = {c.ChannelId: c.Name for c in db.query(ChannelModel).all()}
    zone_map = {z.ZoneId: z.Name for z in db.query(ZoneModel).all()}

    # Visitas de los últimos 30 días del universo de PDVs. El universo va como
    # subconsulta (no como `IN (miles de ids)`).
    universe = db.query(PDVModel.PdvId).filter(PDVModel.IsActive == True)
    if vpdv is not None:
        universe = universe.filter(PDVModel.PdvId.in_(vpdv))
    recent = (VisitModel.OpenedAt >= thirty_days_ago, VisitModel.PdvId.in_(universe))
    recent_visits = _visit_rows(db, *recent) if pdv_ids else []
    visit_by_pdv: dict[int, list] = {}
    for v in recent_visits:
        visit_by_pdv.setdefault(v.PdvId, []).append(v)

    # Visitas con GPS / con respuestas de formulario
    gps_visits = _visit_ids_with(db, VisitCheckModel, *recent) if recent_visits else set()
    answer_visits = _visit_ids_with(db, VisitAnswerModel, *recent) if recent_visits else set()

    # Route PDV counts (how many times a PDV should be visited = route days in 30d).
    # 1 query con JOIN, acotada a `pdv_ids` (antes: cargaba TODOS los RouteDay de
    # 30d como objetos completos solo para sacarles el Id, y agrupaba RouteDayPdv
    # sin acotar al universo de PDVs de este reporte).
    route_pdv_planned: dict[int, int] = {}
    if pdv_ids:
        rdp_rows = (
            db.query(RouteDayPdvModel.PdvId, sqlfunc.count())
            .join(RouteDayModel, RouteDayModel.RouteDayId == RouteDayPdvModel.RouteDayId)
            .filter(RouteDayModel.WorkDate >= thirty_days_ago.date(), RouteDayPdvModel.PdvId.in_(universe))
            .group_by(RouteDayPdvModel.PdvId)
            .all()
        )
        for pdv_id, count in rdp_rows:
            route_pdv_planned[pdv_id] = count

    results = []
    for p in pdvs:
        visits_list = visit_by_pdv.get(p.PdvId, [])
        closed = [v for v in visits_list if v.Status and v.Status.upper() in ("CLOSED", "COMPLETED")]
        planned = route_pdv_planned.get(p.PdvId, 0)

        # Coverage (25): visited at all in 30 days?
        coverage_score = 25 if len(visits_list) > 0 else 0

        # Frequency (25): actual visits / planned visits
        if planned > 0:
            freq_ratio = min(len(closed) / planned, 1.0)
            freq_score = round(25 * freq_ratio)
        else:
            freq_score = 25 if len(closed) > 0 else 0

        # GPS (25): % of visits with GPS
        if len(visits_list) > 0:
            gps_count = sum(1 for v in visits_list if v.VisitId in gps_visits)
            gps_score = round(25 * gps_count / len(visits_list))
        else:
            gps_score = 0

        # Data quality (25): % of visits with form answers
        if len(visits_list) > 0:
            ans_count = sum(1 for v in visits_list if v.VisitId in answer_visits)
            data_score = round(25 * ans_count / len(visits_list))
        else:
            data_score = 0

        total = coverage_score + freq_score + gps_score + data_score

        results.append({
            "pdvId": p.PdvId,
            "name": p.Name,
            "channel": ch_map.get(p.ChannelId, p.Channel or ""),
            "zone": zone_map.get(p.ZoneId, "") if p.ZoneId else "",
            "score": total,
            "components": {
                "coverage": coverage_score,
                "frequency": freq_score,
                "gps": gps_score,
                "dataQuality": data_score,
            },
            "visits30d": len(visits_list),
            "planned30d": planned,
        })

    results.sort(key=lambda x: x["score"], reverse=True)

    # Aggregations
    scores = [r["score"] for r in results]
    avg = round(sum(scores) / len(scores)) if scores else 0
    perfect = sum(1 for s in scores if s >= 90)
    good = sum(1 for s in scores if 70 <= s < 90)
    needs_work = sum(1 for s in scores if 40 <= s < 70)
    critical = sum(1 for s in scores if s < 40)

    # By channel
    by_channel: dict[str, list[int]] = {}
    for r in results:
        by_channel.setdefault(r["channel"], []).append(r["score"])
    channel_avg = [
        {"channel": ch, "avgScore": round(sum(sc) / len(sc)), "count": len(sc)}
        for ch, sc in sorted(by_channel.items(), key=lambda x: -sum(x[1]) / len(x[1]))
    ]

    return {
        "summary": {"avgScore": avg, "perfect": perfect, "good": good, "needsWork": needs_work, "critical": critical, "total": len(results)},
        "byChannel": channel_avg,
        # `top`: las pantallas muestran el resumen, los N mejores y los N
        # primeros críticos (score < 40), no los miles de PDVs. Se arma de modo
        # que `pdvs[:N]` y `[p for p in pdvs if p.score < 40][:N]` den lo mismo
        # que sobre la lista completa.
        "pdvs": results if top is None else _top_and_critical(results, top),
    }


# ============================================================
# TRENDING (month over month)
# ============================================================
@router.get("/trending")
@cached_report("months")
def trending_report(
    months: int = Query(default=3, ge=2, le=12),
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    """Month-over-month comparison of key metrics (filtrado por jerarquía)."""
    now = datetime.now(timezone.utc)
    data = []

    visible = visible_user_ids(db, current_user)
    vpdv = visible_pdv_ids(db, current_user)
    total_pdvs = db.query(PDVModel).filter(PDVModel.IsActive == True)
    if vpdv is not None:
        total_pdvs = total_pdvs.filter(PDVModel.PdvId.in_(vpdv))
    total_pdvs = total_pdvs.count()

    month_specs: list[tuple[int, int, datetime, datetime]] = []
    for i in range(months - 1, -1, -1):
        # Calculate month
        m = now.month - i
        y = now.year
        while m <= 0:
            m += 12
            y -= 1
        first, last = _date_range(y, m)
        month_specs.append((y, m, first, last))

    # Visitas de TODO el rango de meses en 1 query + 1 query de GPS (antes: hasta
    # 2 queries POR MES dentro del for -> O(months) round-trips; con months=12
    # (el máximo permitido) eran 24 queries). Agrupamos por (año, mes) en Python.
    overall_first = month_specs[0][2]
    overall_last = month_specs[-1][3]
    in_range = (VisitModel.OpenedAt >= overall_first, VisitModel.OpenedAt <= overall_last)
    visits_by_month: dict[tuple[int, int], list] = {}
    for v in _visit_rows(db, *in_range, visible=visible):
        visits_by_month.setdefault((v.OpenedAt.year, v.OpenedAt.month), []).append(v)

    gps_visit_ids = _visit_ids_with(db, VisitCheckModel, *in_range, visible=visible) if visits_by_month else set()

    month_names = ["", "Ene", "Feb", "Mar", "Abr", "May", "Jun", "Jul", "Ago", "Sep", "Oct", "Nov", "Dic"]
    for y, m, _first, _last in month_specs:
        visits = visits_by_month.get((y, m), [])

        total = len(visits)
        closed = [v for v in visits if v.Status and v.Status.upper() in ("CLOSED", "COMPLETED")]
        pdv_ids = set(v.PdvId for v in visits)
        coverage = round(len(pdv_ids) / total_pdvs * 100) if total_pdvs > 0 else 0

        # GPS
        gps_count = sum(1 for v in visits if v.VisitId in gps_visit_ids)

        # Duration
        durations = []
        for v in closed:
            if v.OpenedAt and v.ClosedAt:
                d = (v.ClosedAt - v.OpenedAt).total_seconds() / 60
                if 0 < d < 480:
                    durations.append(d)
        avg_dur = round(sum(durations) / len(durations)) if durations else 0

        data.append({
            "month": f"{month_names[m]} {y}",
            "monthNum": m,
            "year": y,
            "visits": total,
            "closed": len(closed),
            "coverage": coverage,
            "pdvsVisited": len(pdv_ids),
            "gpsRate": round(gps_count / total * 100) if total > 0 else 0,
            "avgDuration": avg_dur,
        })

    return data


# ============================================================
# SMART ALERTS
# ============================================================
@router.get("/smart-alerts")
@cached_report("top")
def smart_alerts(
    top: int | None = Query(default=None, ge=1, le=500, description="Solo las N primeras alertas (los totales no cambian)"),
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    """Auto-generated alerts based on data patterns (filtrado por jerarquía)."""
    now = datetime.now(timezone.utc)
    alerts = []

    visible = visible_user_ids(db, current_user)
    vpdv = visible_pdv_ids(db, current_user)

    # 1. PDVs not visited in 14+ days
    fourteen_days_ago = now - timedelta(days=14)
    active_pdv_q = db.query(PDVModel.PdvId, PDVModel.Name, PDVModel.Channel).filter(PDVModel.IsActive == True)
    if vpdv is not None:
        active_pdv_q = active_pdv_q.filter(PDVModel.PdvId.in_(vpdv))
    active_pdvs = active_pdv_q.all()
    active_pdv_ids = [p.PdvId for p in active_pdvs]
    # Última visita por PDV en una sola query (antes era 1 query por PDV → N+1).
    # El GROUP BY colapsa toda la tabla a ~#PDVs filas (usa el índice de Visit.PdvId).
    # Acotada a `active_pdv_ids` (antes escaneaba TODA la tabla Visit sin filtro:
    # crece sin límite con la antigüedad del sistema, incluyendo visitas de PDVs
    # inactivos/fuera de jerarquía que acá nunca se leen — solo se consulta con
    # `.get(p.PdvId)` para `p in active_pdvs`).
    last_visit_map = dict(
        db.query(VisitModel.PdvId, sqlfunc.max(VisitModel.OpenedAt))
        .filter(VisitModel.PdvId.in_(active_pdv_ids))
        .group_by(VisitModel.PdvId)
        .all()
    ) if active_pdv_ids else {}
    for p in active_pdvs:
        last_visit = last_visit_map.get(p.PdvId)
        if last_visit is None:
            alerts.append({
                "type": "never_visited",
                "severity": "high",
                "title": f"{p.Name} nunca fue visitado",
                "detail": f"PDV activo sin ninguna visita registrada",
                "pdvId": p.PdvId,
                "channel": p.Channel,
            })
            continue
        # Make timezone-aware for comparison
        lv = last_visit if last_visit.tzinfo else last_visit.replace(tzinfo=timezone.utc)
        if lv < fourteen_days_ago:
            days_ago = (now - lv).days
            alerts.append({
                "type": "not_visited_recently",
                "severity": "high" if days_ago > 30 else "medium",
                "title": f"{p.Name} sin visita hace {days_ago} días",
                "detail": f"Última visita: {last_visit.strftime('%d/%m/%Y')}",
                "pdvId": p.PdvId,
                "channel": p.Channel,
            })

    # 2. Reps with declining compliance (this month vs last month)
    this_month_first, this_month_last = _date_range(now.year, now.month)
    prev_month = now.month - 1 if now.month > 1 else 12
    prev_year = now.year if now.month > 1 else now.year - 1
    prev_month_first, prev_month_last = _date_range(prev_year, prev_month)

    users_q = db.query(UserModel).filter(UserModel.IsActive == True)
    if visible is not None:
        users_q = users_q.filter(UserModel.UserId.in_(visible))
    users = users_q.all()
    # Conteos de visitas por usuario en 2 queries agrupadas (antes: 2 queries por usuario → N+1).
    this_counts = dict(
        db.query(VisitModel.UserId, sqlfunc.count(VisitModel.VisitId))
        .filter(VisitModel.OpenedAt >= this_month_first, VisitModel.OpenedAt <= this_month_last)
        .group_by(VisitModel.UserId)
        .all()
    )
    prev_counts = dict(
        db.query(VisitModel.UserId, sqlfunc.count(VisitModel.VisitId))
        .filter(VisitModel.OpenedAt >= prev_month_first, VisitModel.OpenedAt <= prev_month_last)
        .group_by(VisitModel.UserId)
        .all()
    )
    for u in users:
        this_visits = this_counts.get(u.UserId, 0)
        prev_visits = prev_counts.get(u.UserId, 0)
        if prev_visits >= 5 and this_visits < prev_visits * 0.5:
            alerts.append({
                "type": "declining_rep",
                "severity": "medium",
                "title": f"{u.DisplayName}: actividad en baja",
                "detail": f"Este mes: {this_visits} visitas vs {prev_visits} el mes anterior (-{round((1 - this_visits/prev_visits)*100)}%)",
                "userId": u.UserId,
            })

    # 3. Channels losing coverage
    ch_map = {c.ChannelId: c.Name for c in db.query(ChannelModel).all()}
    # PDVs activos visibles agrupados por canal, en 1 query (antes: 1 query por canal).
    ch_pdv_q = db.query(PDVModel.PdvId, PDVModel.ChannelId).filter(PDVModel.IsActive == True)
    if vpdv is not None:
        ch_pdv_q = ch_pdv_q.filter(PDVModel.PdvId.in_(vpdv))
    pdvs_by_channel: dict[int, list[int]] = {}
    for pdv_id, channel_id in ch_pdv_q.all():
        if channel_id is not None:
            pdvs_by_channel.setdefault(channel_id, []).append(pdv_id)
    # PdvId distintos visitados este mes / mes previo, en 1 query c/u (antes: 2 por canal).
    # Traemos los visitados del período (distinct PdvId ≤ #PDVs) e intersectamos en Python
    # con los PDVs de cada canal — equivalente al filtro por canal del original.
    this_visited_set = {
        r[0] for r in db.query(VisitModel.PdvId)
        .filter(VisitModel.OpenedAt >= this_month_first).distinct().all()
    }
    prev_visited_set = {
        r[0] for r in db.query(VisitModel.PdvId)
        .filter(VisitModel.OpenedAt >= prev_month_first, VisitModel.OpenedAt <= prev_month_last).distinct().all()
    }
    for ch_id, ch_name in ch_map.items():
        ch_pdv_ids = pdvs_by_channel.get(ch_id, [])
        if len(ch_pdv_ids) < 3:
            continue
        this_visited = sum(1 for pid in ch_pdv_ids if pid in this_visited_set)
        prev_visited = sum(1 for pid in ch_pdv_ids if pid in prev_visited_set)
        this_cov = round(this_visited / len(ch_pdv_ids) * 100)
        if prev_visited > 0 and this_cov < 50:
            alerts.append({
                "type": "low_channel_coverage",
                "severity": "high",
                "title": f"Canal {ch_name}: cobertura {this_cov}%",
                "detail": f"{this_visited}/{len(ch_pdv_ids)} PDVs visitados este mes",
                "channel": ch_name,
            })

    # Sort by severity
    sev_order = {"high": 0, "medium": 1, "low": 2}
    alerts.sort(key=lambda a: sev_order.get(a["severity"], 3))

    return {
        "total": len(alerts),
        "high": sum(1 for a in alerts if a["severity"] == "high"),
        "medium": sum(1 for a in alerts if a["severity"] == "medium"),
        "low": sum(1 for a in alerts if a["severity"] == "low"),
        "alerts": alerts if top is None else alerts[:top],
    }


# ─── Product Analytics ───────────────────────────────────────────────

@router.get("/product-analytics")
def product_analytics(
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    """Analytics de productos basado en datos de cobertura de visitas (filtrado por jerarquía).

    Para cada producto, calcula métricas del último relevamiento por PDV
    (evita duplicar si un PDV fue visitado múltiples veces).

    Censo de 3 estados: las filas "sin dato" (No anterior al corte histórico,
    ver coverage_semantics) se excluyen ANTES de elegir el último relevamiento,
    así un "Sí" viejo no queda tapado por un "No" ambiguo más nuevo.
    """
    import statistics
    from sqlalchemy import or_
    from ..services.coverage_semantics import get_coverage_cutoff

    visible = visible_user_ids(db, current_user)
    vpdv = visible_pdv_ids(db, current_user)
    cutoff = get_coverage_cutoff(db)

    # Subquery: último VisitCoverageId por (ProductId, PdvId)
    # = la entrada de cobertura más reciente para cada producto en cada PDV
    latest_sq = (
        db.query(
            VisitCoverageModel.ProductId,
            VisitModel.PdvId,
            sqlfunc.max(VisitCoverageModel.VisitCoverageId).label("latest_id"),
        )
        .join(VisitModel, VisitModel.VisitId == VisitCoverageModel.VisitId)
    )
    if visible is not None:
        latest_sq = latest_sq.filter(VisitModel.UserId.in_(visible))
    if cutoff is not None:
        # Misma regla que row_is_known(), en SQL
        latest_sq = latest_sq.filter(
            or_(VisitCoverageModel.Works == True, VisitCoverageModel.CreatedAt >= cutoff)
        )
    latest_sq = latest_sq.group_by(VisitCoverageModel.ProductId, VisitModel.PdvId).subquery()

    # Fetch all latest coverage rows with product info
    rows = (
        db.query(
            VisitCoverageModel.ProductId,
            VisitCoverageModel.Works,
            VisitCoverageModel.Price,
            VisitCoverageModel.Availability,
            VisitModel.PdvId,
            VisitCoverageModel.CreatedAt,
        )
        .join(latest_sq, VisitCoverageModel.VisitCoverageId == latest_sq.c.latest_id)
        .join(VisitModel, VisitModel.VisitId == VisitCoverageModel.VisitId)
        .all()
    )

    # Group by product
    product_data: dict[int, list] = {}
    for r in rows:
        product_data.setdefault(r.ProductId, []).append(r)

    # Load all products
    products = {p.ProductId: p for p in db.query(ProductModel).all()}

    by_product = []
    for pid, entries in product_data.items():
        p = products.get(pid)
        if not p:
            continue
        pdv_count = len(entries)
        works_entries = [e for e in entries if e.Works]
        works_count = len(works_entries)
        prices = [float(e.Price) for e in works_entries if e.Price is not None and float(e.Price) > 0]
        available_count = sum(1 for e in works_entries if e.Availability == "disponible")
        out_of_stock_count = sum(1 for e in works_entries if e.Availability == "quiebre")
        last_seen = max((e.CreatedAt for e in entries), default=None)

        avg_price = round(statistics.mean(prices), 2) if prices else None
        median_price = round(statistics.median(prices), 2) if prices else None
        min_price = round(min(prices), 2) if prices else None
        max_price = round(max(prices), 2) if prices else None
        std_dev = round(statistics.stdev(prices), 2) if len(prices) >= 2 else None

        by_product.append({
            "ProductId": pid,
            "Name": p.Name,
            "Category": p.Category,
            "IsOwn": p.IsOwn,
            "Manufacturer": p.Manufacturer,
            "pdvCount": pdv_count,
            "worksCount": works_count,
            "avgPrice": avg_price,
            "medianPrice": median_price,
            "minPrice": min_price,
            "maxPrice": max_price,
            "stdDev": std_dev,
            "availableCount": available_count,
            "outOfStockCount": out_of_stock_count,
            "lastSeen": last_seen.isoformat() if last_seen else None,
        })

    by_product.sort(key=lambda x: (x["Category"] or "", x["Name"]))

    # Category summary
    cat_map: dict[str, list] = {}
    for bp in by_product:
        cat_map.setdefault(bp["Category"] or "Sin categoría", []).append(bp)

    # Denominador consistente con `pdvCount` por producto: PDVs con dato
    # conocido (Sí o No explícito) en >=1 producto de la categoría, no todos
    # los PDVs activos — "sin dato" no cuenta como "no trabaja".
    by_category = []
    for cat, items in sorted(cat_map.items()):
        pdvs_known = set()
        pdvs_with_cat = set()
        for item in items:
            for e in product_data.get(item["ProductId"], []):
                pdvs_known.add(e.PdvId)
                if e.Works:
                    pdvs_with_cat.add(e.PdvId)
        avg_coverage = round(len(pdvs_with_cat) / len(pdvs_known) * 100, 1) if pdvs_known else 0
        by_category.append({
            "Category": cat,
            "productCount": len(items),
            "pdvCount": len(pdvs_known),
            "avgCoverage": avg_coverage,
        })

    # Totals
    all_pdv_ids = set()
    for entries in product_data.values():
        for e in entries:
            all_pdv_ids.add(e.PdvId)

    # PDVs activos visibles sin ninguna fila conocida: hace visible la pérdida
    # de información del corte histórico.
    active_q = db.query(PDVModel.PdvId).filter(PDVModel.IsActive == True)
    if vpdv is not None:
        active_q = active_q.filter(PDVModel.PdvId.in_(vpdv))
    active_ids = {r[0] for r in active_q.all()}
    pdvs_sin_dato = len(active_ids - all_pdv_ids)

    tv_q = db.query(sqlfunc.count(sqlfunc.distinct(VisitCoverageModel.VisitId))).join(
        VisitModel, VisitModel.VisitId == VisitCoverageModel.VisitId
    )
    if visible is not None:
        tv_q = tv_q.filter(VisitModel.UserId.in_(visible))
    total_visits_with_coverage = tv_q.scalar() or 0

    return {
        "byProduct": by_product,
        "byCategory": by_category,
        "totalPdvsWithCoverage": len(all_pdv_ids),
        "totalVisitsWithCoverage": total_visits_with_coverage,
        "pdvsSinDato": pdvs_sin_dato,
        "coverageCutoff": cutoff.isoformat() if cutoff else None,
    }


# ─── Supplier Analytics ──────────────────────────────────────────────

@router.get("/supplier-analytics")
def supplier_analytics(
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    """Analytics de proveedores censados por PDV (filtrado por jerarquía)."""
    import json as _json

    vpdv = visible_pdv_ids(db, current_user)
    suppliers_q = db.query(PdvSupplierModel).filter(PdvSupplierModel.IsActive == True)
    if vpdv is not None:
        # PdvId NULL = entrada de catálogo de zona (no censa un PDV puntual, se deja visible)
        suppliers_q = suppliers_q.filter(
            (PdvSupplierModel.PdvId.in_(vpdv)) | (PdvSupplierModel.PdvId.is_(None))
        )
    suppliers = suppliers_q.all()
    types = {t.SupplierTypeId: t.Name for t in db.query(SupplierTypeModel).all()}
    zones = {z.ZoneId: z.Name for z in db.query(ZoneModel).all()}

    total = len(suppliers)
    # PdvId NULL = entrada de catálogo de zona, no cuenta como PDV censado
    pdv_ids = set(s.PdvId for s in suppliers if s.PdvId is not None)
    total_pdvs = len(pdv_ids)

    # By type
    by_type: dict[str, int] = {}
    for s in suppliers:
        tname = types.get(s.SupplierTypeId, "Sin tipo")
        by_type[tname] = by_type.get(tname, 0) + 1

    # By zone
    by_zone: dict[str, int] = {}
    for s in suppliers:
        zname = zones.get(s.ZoneId, "Sin zona") if s.ZoneId else "Sin zona"
        by_zone[zname] = by_zone.get(zname, 0) + 1

    # By product
    by_product: dict[str, int] = {}
    for s in suppliers:
        if s.Products:
            try:
                prods = _json.loads(s.Products)
                for p in prods:
                    by_product[p] = by_product.get(p, 0) + 1
            except (ValueError, TypeError):
                pass

    # Top suppliers (most PDVs). Vinculados (0026): clave = SupplierId;
    # legacy (SupplierId NULL): teléfono, y sin teléfono el nombre.
    seller_ids = {s.SupplierSellerId for s in suppliers if s.SupplierSellerId}
    seller_names = (
        {se.SupplierSellerId: se.Name for se in db.query(SupplierSellerModel).filter(SupplierSellerModel.SupplierSellerId.in_(seller_ids)).all()}
        if seller_ids else {}
    )
    supplier_pdv_count: dict[str, dict] = {}
    for s in suppliers:
        if s.SupplierId:
            key = f"sid:{s.SupplierId}"
        else:
            key = s.Phone or f"name:{s.Name.strip().lower()}"
        entry = supplier_pdv_count.setdefault(key, {
            "supplierId": s.SupplierId, "name": s.Name, "phone": s.Phone or "",
            "pdvs": set(), "type": types.get(s.SupplierTypeId, "-"), "sellers": set(),
        })
        if not entry["phone"] and s.Phone:
            entry["phone"] = s.Phone
        if s.SupplierSellerId and s.SupplierSellerId in seller_names:
            entry["sellers"].add(seller_names[s.SupplierSellerId])
        if s.PdvId is not None:
            entry["pdvs"].add(s.PdvId)

    top_suppliers = sorted(
        [
            {
                "supplierId": v["supplierId"], "name": v["name"], "phone": v["phone"], "type": v["type"],
                "pdvCount": len(v["pdvs"]), "sellers": sorted(v["sellers"]),
            }
            for v in supplier_pdv_count.values()
        ],
        key=lambda x: -x["pdvCount"],
    )[:20]

    return {
        "totalSuppliers": total,
        "totalPdvsWithSuppliers": total_pdvs,
        "byType": [{"type": k, "count": v} for k, v in sorted(by_type.items(), key=lambda x: -x[1])],
        "byZone": [{"zone": k, "count": v} for k, v in sorted(by_zone.items(), key=lambda x: -x[1])],
        "byProduct": [{"product": k, "count": v} for k, v in sorted(by_product.items(), key=lambda x: -x[1])],
        "topSuppliers": top_suppliers,
    }


# ─── Route Analytics ─────────────────────────────────────────────────

@router.get("/route-analytics")
def route_analytics(
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    """Analytics de rutas (filtrado por jerarquía): cumplimiento, cobertura, días."""
    today = datetime.now(timezone.utc).date()
    thirty_days_ago = today - timedelta(days=30)

    routes_q = db.query(RouteModel).filter(route_is_live())
    visible = visible_user_ids(db, current_user)
    if visible is not None:
        # Solo rutas asignadas a usuarios del sub-árbol (las sin asignar quedan para admin)
        routes_q = routes_q.filter(RouteModel.AssignedUserId.in_(visible))
    routes = routes_q.all()
    zones = {z.ZoneId: z.Name for z in db.query(ZoneModel).all()}
    users = {u.UserId: u.DisplayName for u in db.query(UserModel).all()}

    # ---- Precarga batch para evitar N+1 (antes: ~5 queries por ruta) ----
    route_ids = [r.RouteId for r in routes]
    thirty_days_dt = datetime.combine(thirty_days_ago, datetime.min.time()).replace(tzinfo=timezone.utc)

    # PDVs por ruta (RouteId -> [PdvId])
    route_pdv_map: dict[int, list[int]] = {}
    if route_ids:
        for route_id, pdv_id in db.query(RoutePdvModel.RouteId, RoutePdvModel.PdvId).filter(RoutePdvModel.RouteId.in_(route_ids)).all():
            route_pdv_map.setdefault(route_id, []).append(pdv_id)

    # RouteDays últimos 30 días por ruta
    days_by_route: dict[int, list] = {}
    if route_ids:
        for rd in db.query(RouteDayModel).filter(
            RouteDayModel.RouteId.in_(route_ids),
            RouteDayModel.WorkDate >= thirty_days_ago,
            RouteDayModel.WorkDate <= today,
        ).all():
            days_by_route.setdefault(rd.RouteId, []).append(rd)

    # Días futuros planificados por ruta (RouteId -> count)
    future_days_map: dict[int, int] = {}
    if route_ids:
        future_days_map = dict(
            db.query(RouteDayModel.RouteId, sqlfunc.count(RouteDayModel.RouteDayId)).filter(
                RouteDayModel.RouteId.in_(route_ids),
                RouteDayModel.WorkDate > today,
                RouteDayModel.Status == "PLANNED",
            ).group_by(RouteDayModel.RouteId).all()
        )

    # Visitas cerradas (30d) por PdvId — luego se suman por ruta
    visit_counts_by_pdv = dict(
        db.query(VisitModel.PdvId, sqlfunc.count(VisitModel.VisitId)).filter(
            VisitModel.OpenedAt >= thirty_days_dt,
            VisitModel.Status.in_(["CLOSED", "COMPLETED"]),
        ).group_by(VisitModel.PdvId).all()
    )

    result = []
    for r in routes:
        route_pdv_ids = route_pdv_map.get(r.RouteId, [])
        pdv_count = len(route_pdv_ids)

        days = days_by_route.get(r.RouteId, [])
        total_days = len(days)
        completed_days = sum(1 for d in days if d.Status in ("COMPLETED", "CLOSED"))

        future_days = future_days_map.get(r.RouteId, 0)

        visit_count = sum(visit_counts_by_pdv.get(pid, 0) for pid in route_pdv_ids)

        compliance = round(completed_days / total_days * 100) if total_days > 0 else 0

        result.append({
            "RouteId": r.RouteId,
            "Name": r.Name,
            "Zone": zones.get(r.ZoneId, "-") if r.ZoneId else "-",
            "AssignedUser": users.get(r.AssignedUserId, "Sin asignar") if r.AssignedUserId else "Sin asignar",
            "FrequencyType": r.FrequencyType or "-",
            "pdvCount": pdv_count,
            "totalDays30d": total_days,
            "completedDays30d": completed_days,
            "compliance30d": compliance,
            "futurePlannedDays": future_days,
            "visits30d": visit_count,
        })

    result.sort(key=lambda x: -x["compliance30d"])

    total_routes = len(routes)
    total_pdvs_in_routes = sum(r["pdvCount"] for r in result)
    avg_compliance = round(sum(r["compliance30d"] for r in result) / total_routes) if total_routes else 0

    return {
        "totalRoutes": total_routes,
        "totalPdvsInRoutes": total_pdvs_in_routes,
        "avgCompliance": avg_compliance,
        "routes": result,
    }


# ─── PDV Analytics ───────────────────────────────────────────────────

@router.get("/pdv-analytics")
def pdv_analytics(
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    """Analytics de PDVs (filtrado por jerarquía): estado, distribución, actividad."""
    # Solo las columnas que se cuentan: traer los ~10.600 PDVs como objetos
    # completos (todas las columnas + armado ORM) era casi todo el tiempo.
    pdv_q = db.query(
        PDVModel.PdvId, PDVModel.IsActive, PDVModel.Lat, PDVModel.Lon, PDVModel.AssignedUserId,
        PDVModel.ChannelId, PDVModel.Channel, PDVModel.ZoneId, PDVModel.Category,
    )
    vpdv = visible_pdv_ids(db, current_user)
    if vpdv is not None:
        pdv_q = pdv_q.filter(PDVModel.PdvId.in_(vpdv))
    pdvs = pdv_q.all()
    zones = {z.ZoneId: z.Name for z in db.query(ZoneModel).all()}
    channels = {c.ChannelId: c.Name for c in db.query(ChannelModel).all()}

    total = len(pdvs)
    active = sum(1 for p in pdvs if p.IsActive)
    inactive = total - active
    with_coords = sum(1 for p in pdvs if p.Lat and p.Lon)
    assigned = sum(1 for p in pdvs if p.AssignedUserId)

    # By channel
    by_channel: dict[str, int] = {}
    for p in pdvs:
        ch = channels.get(p.ChannelId, p.Channel or "Sin canal")
        by_channel[ch] = by_channel.get(ch, 0) + 1

    # By zone
    by_zone: dict[str, int] = {}
    for p in pdvs:
        z = zones.get(p.ZoneId, "Sin zona") if p.ZoneId else "Sin zona"
        by_zone[z] = by_zone.get(z, 0) + 1

    # By category (volume)
    by_category: dict[str, int] = {}
    for p in pdvs:
        cat = p.Category or "Sin categorizar"
        by_category[cat] = by_category.get(cat, 0) + 1

    # Recent visit activity (last 30 days)
    thirty_days_ago = datetime.now(timezone.utc) - timedelta(days=30)
    visit_counts = dict(
        db.query(VisitModel.PdvId, sqlfunc.count(VisitModel.VisitId))
        .filter(VisitModel.OpenedAt >= thirty_days_ago, VisitModel.Status.in_(["CLOSED", "COMPLETED"]))
        .group_by(VisitModel.PdvId)
        .all()
    )
    visited_30d = len(visit_counts)
    never_visited = sum(1 for p in pdvs if p.IsActive and p.PdvId not in visit_counts)

    return {
        "total": total,
        "active": active,
        "inactive": inactive,
        "withCoords": with_coords,
        "assigned": assigned,
        "visited30d": visited_30d,
        "neverVisited": never_visited,
        "byChannel": [{"channel": k, "count": v} for k, v in sorted(by_channel.items(), key=lambda x: -x[1])],
        "byZone": [{"zone": k, "count": v} for k, v in sorted(by_zone.items(), key=lambda x: -x[1])],
        "byCategory": [{"category": k, "count": v} for k, v in sorted(by_category.items(), key=lambda x: -x[1])],
    }


# ── Product deliveries report (canje, promo, juego actions) ──────────

_DELIVERY_ACTION_TYPES = {"canje_sueltos", "promo", "juego"}


@router.get("/product-deliveries")
def product_deliveries(
    date_from: str | None = None,
    date_to: str | None = None,
    user_id: int | None = None,
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    """Actions that involve product delivery (canje, promo, juego), filtered by hierarchy."""
    role = get_user_role(db, current_user.UserId)
    visible = get_visible_user_ids(db, current_user, role)

    q = (
        db.query(
            VisitActionModel,
            VisitModel.OpenedAt,
            UserModel.DisplayName.label("UserName"),
            UserModel.Email.label("UserEmail"),
            PDVModel.Name.label("PdvName"),
            PDVModel.Address.label("PdvAddress"),
            ZoneModel.Name.label("ZoneName"),
        )
        .join(VisitModel, VisitActionModel.VisitId == VisitModel.VisitId)
        .join(UserModel, VisitModel.UserId == UserModel.UserId)
        .join(PDVModel, VisitModel.PdvId == PDVModel.PdvId)
        .outerjoin(ZoneModel, PDVModel.ZoneId == ZoneModel.ZoneId)
        .filter(VisitActionModel.ActionType.in_(_DELIVERY_ACTION_TYPES))
    )

    # Hierarchy filter
    if visible is not None:
        q = q.filter(VisitModel.UserId.in_(visible))
    if user_id is not None:
        q = q.filter(VisitModel.UserId == user_id)

    # Date filter
    if date_from:
        try:
            q = q.filter(VisitModel.OpenedAt >= datetime.fromisoformat(date_from))
        except ValueError:
            pass
    if date_to:
        try:
            end = datetime.fromisoformat(date_to) + timedelta(days=1)
            q = q.filter(VisitModel.OpenedAt < end)
        except ValueError:
            pass

    q = q.order_by(VisitModel.OpenedAt.desc())
    rows = q.all()

    result = []
    for action, opened_at, user_name, user_email, pdv_name, pdv_address, zone_name in rows:
        details = {}
        if action.DetailsJson:
            try:
                details = _json.loads(action.DetailsJson)
            except _json.JSONDecodeError:
                details = {}

        result.append({
            "VisitActionId": action.VisitActionId,
            "VisitId": action.VisitId,
            "Date": opened_at.isoformat() if opened_at else None,
            "UserName": user_name,
            "UserEmail": user_email,
            "PdvName": pdv_name,
            "PdvAddress": pdv_address or "",
            "ZoneName": zone_name or "",
            "ActionType": action.ActionType,
            "Description": action.Description or "",
            "Details": details,
        })

    return result


@router.get("/pop-placements")
def pop_placements_report(
    date_from: str | None = None,
    date_to: str | None = None,
    zone_id: int | None = None,
    user_id: int | None = None,
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(require_role("ejecutivo")),
):
    """Colocaciones de material POP (renglón por artículo colocado). Admin ve
    todo; managers solo visitas de su sub-árbol (`visible_user_ids`). Una sola
    query con joins (DB S0). `date_to` inclusive (día completo)."""
    from ..models.pop_material import PopMaterial as PopMaterialModel, VisitPOPPlacement as PlacementModel

    try:
        dt_from = datetime.fromisoformat(date_from) if date_from else None
        dt_to = datetime.fromisoformat(date_to) + timedelta(days=1) if date_to else None
    except ValueError:
        raise HTTPException(status_code=422, detail="Fecha inválida (usar YYYY-MM-DD)")

    q = (
        db.query(
            PlacementModel.VisitId, VisitModel.OpenedAt, VisitModel.UserId,
            UserModel.DisplayName, VisitModel.PdvId, PDVModel.Name, ZoneModel.Name,
            PlacementModel.MaterialCode, PlacementModel.MaterialName,
            PopMaterialModel.Line, PopMaterialModel.Type,
            PlacementModel.Quantity, PlacementModel.Location,
        )
        .join(VisitModel, VisitModel.VisitId == PlacementModel.VisitId)
        .join(UserModel, UserModel.UserId == VisitModel.UserId)
        .join(PDVModel, PDVModel.PdvId == VisitModel.PdvId)
        .outerjoin(ZoneModel, ZoneModel.ZoneId == PDVModel.ZoneId)
        .outerjoin(PopMaterialModel, PopMaterialModel.Code == PlacementModel.MaterialCode)
    )
    visible = visible_user_ids(db, current_user)
    if visible is not None:
        q = q.filter(VisitModel.UserId.in_(visible))
    if user_id is not None:
        q = q.filter(VisitModel.UserId == user_id)
    if zone_id is not None:
        q = q.filter(PDVModel.ZoneId == zone_id)
    if dt_from:
        q = q.filter(VisitModel.OpenedAt >= dt_from)
    if dt_to:
        q = q.filter(VisitModel.OpenedAt < dt_to)

    rows = q.order_by(VisitModel.OpenedAt.desc(), PlacementModel.VisitPOPPlacementId).all()

    # Fotos de la acción "pop" (se suben por visita con PhotoType action_pop_<id>, o "pop"
    # desde la pantalla de fotos). Chunks por el límite de 2100 parámetros de SQL Server.
    from ..models.file import File as FileModel
    from ..storage import storage
    photos: dict[int, list[str]] = {}
    visit_ids = list({r[0] for r in rows})
    for i in range(0, len(visit_ids), 1000):
        for vp, f in (
            db.query(VisitPhotoModel, FileModel)
            .join(FileModel, FileModel.FileId == VisitPhotoModel.FileId)
            .filter(
                VisitPhotoModel.VisitId.in_(visit_ids[i:i + 1000]),
                (VisitPhotoModel.PhotoType == "pop") | VisitPhotoModel.PhotoType.like("action_pop_%"),
            )
            .order_by(VisitPhotoModel.VisitId, VisitPhotoModel.SortOrder)
            .all()
        ):
            url = storage.get_url(f.BlobKey) if f.BlobKey else (f.Url or "")
            if url:
                photos.setdefault(vp.VisitId, []).append(url)

    return [
        {
            "VisitId": visit_id, "Date": opened_at.isoformat() if opened_at else None,
            "UserId": uid, "UserName": user_name, "PdvId": pdv_id, "PdvName": pdv_name,
            "ZoneName": zone_name or "", "MaterialCode": code, "MaterialName": name,
            "Line": line, "Type": mtype, "Quantity": qty, "Location": location,
            "Photos": photos.get(visit_id, []),
        }
        for (visit_id, opened_at, uid, user_name, pdv_id, pdv_name, zone_name,
             code, name, line, mtype, qty, location) in rows
    ]
