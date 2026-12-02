"""Endpoints del tablero TMR (docs/tablero-tmr-plan-fase1.md T3).

Los endpoints de consulta (`/variable`, `/pdv-scoring`, `/route-summary`) reusan el
motor de `app/services/kpi_engine.py` (no reimplementan cálculo de KPI); solo agregan
las queries de conteo que el motor no expone (planificado/visitado/acciones por ruta
para `/route-summary`, nombre de ruta y última visita por PDV para `/pdv-scoring`).
`/weekly-activity` es una vista de detalle individual (entrada/salida por PDV agrupada
en semana/día, DD.visits_semanal del prototipo) — `user_id` es obligatorio.

Todos pasan por `visible_user_ids()` (app/hierarchy.py), mismo patrón que audit.py:
- sin `user_id`: si el rol ve todo (admin, `visible=None`) se calcula para todos los
  usuarios con al menos una ruta foco activa asignada; si el rol tiene un sub-árbol
  (`visible=set(...)`) se calcula para ese set completo.
- con `user_id`: 403 si no está en el set visible.

El CRUD de configuración (`/definitions`, `/config`, `/scoring-rules`) tiene los verbos
de escritura (POST/DELETE) solo admin; la lectura (GET) además admite territory_manager
y superior (config/reglas globales, no hay scoping por equipo para estos endpoints).
Usa vigencias (ValidFrom/ValidTo) en vez de borrado físico, igual que el resto del
motor. `/config/resolved` es de solo lectura para cualquier rol, con la misma
validación de visibilidad.
"""
import logging
import time
from datetime import date, datetime, timedelta, timezone
from statistics import median

from fastapi import APIRouter, BackgroundTasks, Body, Depends, HTTPException, Query
from sqlalchemy import func, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from ..auth import get_current_user, require_role
from .. import database
from ..config import settings
from ..database import SessionLocal, get_db
from ..hierarchy import visible_user_ids
from ..models import (
    User as UserModel,
    UserRole as UserRoleModel,
    Role as RoleModel,
    PDV as PDVModel,
    Product as ProductModel,
    Route as RouteModel,
    RoutePdv as RoutePdvModel,
    RouteDay as RouteDayModel,
    RouteDayPdv as RouteDayPdvModel,
    Visit as VisitModel,
    VisitAction as VisitActionModel,
    VisitCoverage as VisitCoverageModel,
    KpiDefinition as KpiDefinitionModel,
    KpiConfig as KpiConfigModel,
    KpiMonthlySnapshot as KpiMonthlySnapshotModel,
    ScoringCoverageRule as ScoringCoverageRuleModel,
    ScoringCommunicationRule as ScoringCommunicationRuleModel,
    AppSetting as AppSettingModel,
)
from ..models.route import route_is_live
from ..services import tmr_dashboard as tmr
from ..services.kpi_engine import __file__ as kpi_engine_file
from ..utils.shared_cache import SharedTTLCache
from ..services.kpi_engine import (
    BUSINESS_TZ,
    GOOD_OR_BETTER,
    _business_today,
    _month_datetime_range,
    _month_range,
    _to_business_date,
    compute_kpis,
    effective_visit_ids,
    executed_action_condition,
    filter_price_outliers,
    focus_universe,
    pdv_coverage_scores,
    pdv_communication_scores,
    resolve_config,
)
from ..schemas.kpi import (
    KpiDefinitionOut,
    KpiConfigCreate,
    KpiConfigBulkCreate,
    KpiConfigOut,
    ScoringCoverageRuleCreate,
    ScoringCoverageRuleOut,
    ScoringCommunicationRuleCreate,
    ScoringCommunicationRuleOut,
)

logger = logging.getLogger("app.kpi")

router = APIRouter(prefix="/kpi", tags=["Tablero TMR"])


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_MONTH_ABBR_ES = [
    "", "Ene", "Feb", "Mar", "Abr", "May", "Jun",
    "Jul", "Ago", "Sep", "Oct", "Nov", "Dic",
]
_WEEKDAY_ABBR_ES = ["Lun", "Mar", "Mié", "Jue", "Vie", "Sáb", "Dom"]


def _day_short(d: date) -> str:
    """`'4 Ago'` — sin depender del locale del SO (T3, DD.visits_semanal)."""
    return f"{d.day} {_MONTH_ABBR_ES[d.month]}"


def _week_start(d: date) -> date:
    """Lunes de la semana ISO que contiene `d`."""
    return d - timedelta(days=d.weekday())


def _to_ar(dt: datetime) -> datetime:
    """Convierte un datetime naive UTC (`Visit.OpenedAt`/`ClosedAt`) a datetime aware en
    hora de Argentina, preservando la hora (a diferencia de `_to_business_date` de
    kpi_engine, que trunca a la fecha). Defensivo ante datetimes ya aware, igual que
    `_to_business_date`."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(BUSINESS_TZ)


def _lent_holders(db: Session, year: int, month: int) -> set[int]:
    """Trades con días PRESTADOS a su nombre en el mes (rutas foco de otro dueño): tienen
    KPIs aunque no tengan ninguna ruta foco propia."""
    from ..services.kpi_engine import _month_range
    from ..services.route_lending import lent_days_in_month

    return {row[3] for row in lent_days_in_month(db, *_month_range(year, month))}


def _resolve_target_user_ids(
    db: Session, current_user: UserModel, user_id: int | None, year: int | None = None, month: int | None = None,
) -> list[int]:
    """Usuarios a computar: con `user_id`, valida pertenencia a visibles (403 si no).
    Sin `user_id`: usuarios con al menos una ruta foco activa asignada, dentro del
    set visible (si el rol ve todo -> admin, `None` -> todos los que tengan ruta; si
    el rol tiene un sub-árbol -> ese set intersectado con los que tengan ruta, para
    que un manager sin ruta propia no aparezca como fila de vendedor con 0% — ver M1
    de la auditoría del tablero TMR)."""
    visible = visible_user_ids(db, current_user)
    if user_id is not None:
        if visible is not None and user_id not in visible:
            raise HTTPException(403, "No tenés acceso a los datos de este usuario")
        return [user_id]

    rows = (
        db.query(RouteModel.AssignedUserId)
        .filter(RouteModel.IsFocus == True, route_is_live(), RouteModel.AssignedUserId.isnot(None))  # noqa: E712
        .distinct()
        .all()
    )
    users_with_route = {r[0] for r in rows}
    if year is not None and month is not None:
        extra = _lent_holders(db, year, month) - users_with_route
        if visible is None:
            return [r[0] for r in rows] + sorted(extra)
        users_with_route |= extra
    if visible is not None:
        return sorted(visible & users_with_route)
    return [r[0] for r in rows]


# ---------------------------------------------------------------------------
# Cache TTL corto de `GET /kpi/variable` — el motor de KPIs recalcula contra
# Azure SQL en cada request; en producción la primera carga del admin (todos
# los vendedores del mes en curso) tarda ~10s. Solo se cachea la fila completa
# del response por usuario cuando `compute_kpis` la calculó EN VIVO (mes en
# curso, o mes pasado que todavía no tiene `KpiMonthlySnapshot`): un mes
# cerrado con snapshot ya es una lectura barata y NUNCA se cachea acá, así un
# close-month se refleja al instante sin depender del TTL.
#
# Cache in-process, no distribuido: en producción corren 4 workers de
# gunicorn, cada uno con su propio dict — un cache-hit en un worker no implica
# hit en los demás (peor caso: hasta 4 recálculos en vez de 1 dentro del mismo
# TTL). Aceptable para un TTL tan corto (90s).
# ---------------------------------------------------------------------------

_KPI_VARIABLE_CACHE: dict[tuple[int, int, int], tuple[float, dict]] = {}
_KPI_CACHE_TTL_SECONDS = 90.0
_KPI_CACHE_MAX_ENTRIES = 5000
"""Límite defensivo: si se supera, se vacía todo el cache en vez de armar un
esquema de eviction — un tablero de este tamaño no debería acercarse a este
número de combinaciones (usuario, año, mes) vivas dentro de un mismo TTL."""


def _kpi_cache_clock() -> float:
    """Reloj del cache, en función aparte (en vez de `time.monotonic()` inline)
    para poder mockearlo en tests y probar el vencimiento del TTL sin sleeps
    reales."""
    return time.monotonic()


def _invalidate_kpi_cache() -> None:
    """Vacía el cache completo de filas de `/kpi/variable` y de respuestas del
    Tablero TMR. Se llama al escribir configuración de KPIs (pesos/metas de
    `/kpi/config` y `/kpi/config/bulk`, reglas de `/kpi/scoring-rules`) y al
    ejecutar un cierre de mes (`_close_month_core`, manual o automático): un
    cambio de metas o un cierre recién hecho se tienen que reflejar al toque,
    no esperar el TTL."""
    _KPI_VARIABLE_CACHE.clear()
    _TMR_CACHE.clear()
    _TMR_SHARED.clear()
    _TMR_TEAM_SHARED.clear()
    _KPI_ROWS_SHARED.clear()


# Cache TTL de las respuestas del Tablero TMR (`/kpi/tmr/*`). Mismo esquema
# in-process que _KPI_VARIABLE_CACHE (ver nota de los 4 workers arriba), pero
# cachea el response completo del endpoint. La key incluye al solicitante
# (current_user) porque el scope jerárquico depende de quién pregunta. TTL más
# largo que /kpi/variable: es un tablero de lectura gerencial, 10 min de
# staleness del mes en curso son aceptables y evitan recalcular ~12 agregados
# sobre Visit/VisitCoverage en cada carga de página.
_TMR_CACHE: dict[tuple, tuple[float, object]] = {}
_TMR_CACHE_TTL_SECONDS = 600.0
_TMR_CACHE_MAX_ENTRIES = 2000


def _tmr_cached(key: tuple, build):
    """Devuelve el valor cacheado para `key` o lo construye con `build()`."""
    entry = _TMR_CACHE.get(key)
    if entry is not None and _kpi_cache_clock() - entry[0] <= _TMR_CACHE_TTL_SECONDS:
        return entry[1]
    value = build()
    if len(_TMR_CACHE) >= _TMR_CACHE_MAX_ENTRIES:
        _TMR_CACHE.clear()
    _TMR_CACHE[key] = (_kpi_cache_clock(), value)
    return value


# `routes` + `pdvs` de un vendedor: se piden siempre juntos y en paralelo, y
# cada uno cargaba el mismo contexto con el escaneo de cobertura. Se arman los
# dos de una sola carga y se guardan compartidos entre los workers de gunicorn
# (los dos pedidos suelen caer en workers distintos: un cache por worker no
# los junta). Mismo TTL que `_TMR_CACHE` y sin servir vencidos: el vendedor ve
# su gestión con el mismo atraso máximo que antes.
def _file_version(path: str) -> str:
    import hashlib
    with open(path, "rb") as fh:
        return hashlib.sha1(fh.read()).hexdigest()[:12]


_TMR_SHARED = SharedTTLCache(
    "tablero-tmr",
    ttl_seconds=_TMR_CACHE_TTL_SECONDS,
    namespace=f"{settings.resolved_database_url}|{_file_version(tmr.__file__)}",
)


def _tmr_routes_and_pdvs(db: Session, scope: list[int], year: int, month: int, date_from, date_to) -> dict:
    # El lock del caché es uno solo (no por vendedor): si hay otro cálculo en
    # curso se espera como mucho 10 s (2-3 cálculos) y después se calcula igual,
    # así una tanda de vendedores entrando juntos no hace cola larga.
    return _TMR_SHARED.get_or_build(
        ("routes+pdvs", tuple(scope), year, month, date_from, date_to),
        lambda: tmr.build_routes_and_pdvs(db, scope, year, month, date_from, date_to),
        lock_timeout=10.0,
    )


# `team`: Inteligencia lo pide dos veces a la vez (dos secciones de la misma
# pantalla) y contra la S0 dos cálculos juntos tardaban ~10 s cada uno. Caché
# compartido entre workers: el segundo pedido espera al primero y usa su
# resultado. Vencido (10 min) se sirve hasta 1 h más mientras se recalcula
# atrás, y `prewarm_tmr_team` lo deja armado en horario laboral. El cálculo usa
# sesión propia porque puede correr en un thread sin request.
_TMR_TEAM_SHARED = SharedTTLCache(
    "tablero-tmr-team",
    ttl_seconds=_TMR_CACHE_TTL_SECONDS,
    stale_seconds=3600.0,
    namespace=f"{settings.resolved_database_url}|{_file_version(tmr.__file__)}",
)


def _tmr_team(scope: list[int], year: int, month: int, date_from, date_to) -> dict:
    scope = sorted(scope)

    def build():
        db = database.SessionLocal()
        try:
            return tmr.build_team(db, scope, year, month, date_from, date_to)
        finally:
            db.close()

    return _TMR_TEAM_SHARED.get_or_build(
        ("team", tuple(scope), year, month, date_from, date_to), build, lock_timeout=12.0,
    )


def prewarm_tmr_team() -> None:
    """Deja armado el equipo del mes actual para el scope admin (lo que abre
    Inteligencia por defecto). Lo vigente no se recalcula."""
    db = database.SessionLocal()
    try:
        admin = (
            db.query(UserModel)
            .join(UserRoleModel, UserRoleModel.UserId == UserModel.UserId)
            .join(RoleModel, RoleModel.RoleId == UserRoleModel.RoleId)
            .filter(RoleModel.Name == "admin", UserModel.IsActive == True)
            .order_by(UserModel.UserId)
            .first()
        )
        if admin is None:
            return
        scope = _tmr_scope(db, admin, None)
    finally:
        db.close()
    now = datetime.now(BUSINESS_TZ)
    _tmr_team(scope, now.year, now.month, None, None)


def _get_cached_kpi_row(user_id: int, year: int, month: int) -> dict | None:
    entry = _KPI_VARIABLE_CACHE.get((user_id, year, month))
    if entry is None:
        return None
    cached_at, row = entry
    if _kpi_cache_clock() - cached_at > _KPI_CACHE_TTL_SECONDS:
        return None
    return row


def _store_kpi_row(user_id: int, year: int, month: int, row: dict) -> None:
    if len(_KPI_VARIABLE_CACHE) >= _KPI_CACHE_MAX_ENTRIES:
        _KPI_VARIABLE_CACHE.clear()
    _KPI_VARIABLE_CACHE[(user_id, year, month)] = (_kpi_cache_clock(), row)


def _kpi_has_snapshot(db: Session, user_id: int, year: int, month: int) -> bool:
    """True si ya existe `KpiMonthlySnapshot` para ese (user, year, month): en ese
    caso `compute_kpis` ya devuelve el snapshot tal cual (una lectura barata) y no
    hace falta cachear la fila — cachearla igual arriesgaría servir un valor viejo
    si más tarde se regenera el cierre (`force`) en OTRO worker de gunicorn, que
    no comparte este cache in-process, hasta que venza el TTL."""
    return db.query(KpiMonthlySnapshotModel.SnapshotId).filter(
        KpiMonthlySnapshotModel.UserId == user_id,
        KpiMonthlySnapshotModel.Year == year,
        KpiMonthlySnapshotModel.Month == month,
    ).first() is not None


# ---------------------------------------------------------------------------
# GET /kpi/variable
# ---------------------------------------------------------------------------

@router.get("/variable")
def get_kpi_variable(
    background_tasks: BackgroundTasks,
    year: int = Query(...),
    month: int = Query(..., ge=1, le=12),
    user_id: int | None = Query(default=None),
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    ensure_previous_month_closed(db, background_tasks)

    target_ids = _resolve_target_user_ids(db, current_user, user_id, year, month)
    if not target_ids:
        return []

    users = {u.UserId: u for u in db.query(UserModel).filter(UserModel.UserId.in_(target_ids)).all()}

    manager_ids = {u.ManagerUserId for u in users.values() if u.ManagerUserId is not None}
    managers = {
        m.UserId: m
        for m in (db.query(UserModel).filter(UserModel.UserId.in_(manager_ids)).all() if manager_ids else [])
    }

    # El caché compartido es solo para el mes en curso (siempre en vivo). Un mes
    # pasado puede pasar a tener snapshot, y esas filas no se guardan nunca: un
    # cierre o re-cierre se tiene que ver al instante.
    now = datetime.now(BUSINESS_TZ)
    shared = (year, month) == (now.year, now.month)
    # El vendedor mirando SU fila ("Mis objetivos") no lee del compartido: es un
    # solo cálculo (~21 consultas) y tiene que ver la visita que acaba de cerrar
    # con el atraso de siempre (90 s), no 10 min. Lo que calcula sí se guarda,
    # así el tablero del admin lo encuentra más fresco.
    own_row_only = target_ids == [current_user.UserId]

    result = []
    for uid in target_ids:
        row = _get_cached_kpi_row(uid, year, month)
        if row is None and shared and not own_row_only:
            # Guardado por otro worker o por el precalentado; si venció se
            # devuelve igual y se recalcula atrás.
            row = _KPI_ROWS_SHARED.get_or_refresh(
                (uid, year, month), _own_session_kpi_row(uid, year, month), lock_timeout=60.0,
            )
        if row is None:
            u = users.get(uid)
            manager = managers.get(u.ManagerUserId) if u and u.ManagerUserId is not None else None
            row, live = _compute_kpi_row(db, uid, year, month, u, manager)
            if live:
                _store_kpi_row(uid, year, month, row)
                if shared:
                    _KPI_ROWS_SHARED.set((uid, year, month), row)
        result.append(row)
    return result


def _compute_kpi_row(db: Session, uid: int, year: int, month: int, u, manager) -> tuple[dict, bool]:
    """La fila de `/kpi/variable` de un usuario y si se calculó EN VIVO (solo
    esas se guardan en caché: un mes cerrado con snapshot es lectura barata)."""
    r = compute_kpis(db, uid, year, month)
    row = {
        "userId": uid,
        "name": u.DisplayName if u else None,
        "managerUserId": u.ManagerUserId if u else None,
        "managerName": manager.DisplayName if manager else None,
        "partial": r.partial,
        "day": r.day,
        "kpis": [
            {
                "key": k.key,
                "name": k.name,
                "actual": k.actual,
                "target": k.target,
                "weight": k.weight,
                "achieved": k.achieved,
                "numerator": k.numerator,
                "denominator": k.denominator,
                "scopeApplied": k.scope_applied,
            }
            for k in r.kpis
        ],
        "variableTotal": r.variable_total,
        "configWarning": r.config_warning,
    }
    # `r.partial` es True solo en el mes en curso (siempre en vivo). En un mes
    # pasado sin snapshot todavía (recién terminó, cierre automático no corrió
    # aún) también se calculó en vivo y conviene cachearlo igual.
    return row, bool(r.partial or not _kpi_has_snapshot(db, uid, year, month))


# Filas de `/kpi/variable` compartidas entre los 4 workers. El motor hace ~21
# consultas por vendedor y el caché por worker de 90 s casi nunca acertaba: el
# admin pagaba los ~24 vendedores (p50 2,9 s, p90 11 s) y cada vendedor su fila
# en "Mis objetivos". Acá la fila vale 10 min; vencida se sirve hasta 1 h más
# mientras se recalcula atrás, y `prewarm_kpi_variable` deja armado el mes en
# curso en horario laboral. `_invalidate_kpi_cache` lo vacía (metas, cierre).
_KPI_ROWS_SHARED = SharedTTLCache(
    "kpi-variable",
    ttl_seconds=600.0,
    stale_seconds=3600.0,
    max_entries=2000,
    namespace=f"{settings.resolved_database_url}|{_file_version(kpi_engine_file)}",
)


def _own_session_kpi_row(uid: int, year: int, month: int):
    """Cálculo con sesión propia: corre en un thread de recálculo o en el
    precalentado, sin request."""
    def build() -> dict:
        db = database.SessionLocal()
        try:
            u = db.get(UserModel, uid)
            manager = db.get(UserModel, u.ManagerUserId) if u and u.ManagerUserId is not None else None
            return _compute_kpi_row(db, uid, year, month, u, manager)[0]
        finally:
            db.close()
    return build


def prewarm_kpi_variable() -> None:
    """Deja armadas las filas del mes en curso de todos los vendedores con
    ruta. Lo vigente no se recalcula; si otro worker está calculando, se saltea."""
    now = datetime.now(BUSINESS_TZ)
    db = database.SessionLocal()
    try:
        rows = (
            db.query(RouteModel.AssignedUserId)
            .filter(RouteModel.IsFocus == True, route_is_live(), RouteModel.AssignedUserId.isnot(None))  # noqa: E712
            .distinct()
            .all()
        )
        ids = sorted({r[0] for r in rows} | _lent_holders(db, now.year, now.month))
    finally:
        db.close()
    for uid in ids:
        key = (uid, now.year, now.month)
        if _KPI_ROWS_SHARED.get(key) is None:
            try:
                _KPI_ROWS_SHARED.build_if_idle(key, _own_session_kpi_row(uid, now.year, now.month), lock_timeout=30.0)
            except Exception:  # un vendedor que falla no frena al resto
                logger.exception("prewarm /kpi/variable: falló el usuario %s", uid)


# ---------------------------------------------------------------------------
# GET /kpi/tmr/*  — Tablero TMR
# ---------------------------------------------------------------------------
#
# Cuatro recursos en vez de un payload único: la vista general solo necesita
# `team` (barato), y el escaneo de cobertura —el grueso del costo— queda
# acotado al vendedor que se está mirando vía `user_id`. Detalle del reparto
# en `app/services/tmr_dashboard.py`.
#
# Acceso: cualquier usuario logueado. El scope lo da la jerarquía
# (`_tmr_scope`): un vendedor recibe solo su propia fila (y 403 si pide otro
# `user_id`), un TM su sub-árbol, el admin todo. Así cada trade puede abrir
# el tablero y ver su propia gestión sin endpoint aparte.
#
# Cache: `routes`/`pdvs`/`team` se cachean por scope RESUELTO (tuple de
# UserIds), no por quién pregunta — el resultado depende solo del scope, y así
# el admin mirando a X y X mirándose comparten la entrada (una sola pasada de
# cobertura en S0).


def _tmr_scope(db: Session, current_user: UserModel, user_id: int | None) -> list[int]:
    """Vendedores a computar, respetando la jerarquía. Con `user_id` valida que
    esté dentro de lo visible (403 si no), igual que `/kpi/variable`."""
    return _resolve_target_user_ids(db, current_user, user_id)


@router.get("/tmr/team")
def get_tmr_team(
    year: int = Query(...),
    month: int = Query(..., ge=1, le=12),
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    """Equipo con KPIs de actividad (visitas, GPS, foto, acciones, entregas).

    `date_from`/`date_to` (opcionales) cambian la ventana del mes por un rango
    arbitrario — el filtro de período de Inteligencia. Aplica a los cuatro
    recursos `/tmr/*`."""
    scope = _tmr_scope(db, current_user, None)
    return _tmr_team(scope, year, month, date_from, date_to)


@router.get("/tmr/routes")
def get_tmr_routes(
    year: int = Query(...),
    month: int = Query(..., ge=1, le=12),
    user_id: int | None = Query(default=None),
    with_products: bool = Query(default=True),
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    """Rutas foco con cobertura, precios y distribución de niveles.

    Sin `user_id` computa todo el scope visible — caro; la página siempre pasa
    el vendedor seleccionado."""
    scope = _tmr_scope(db, current_user, user_id)
    routes = _tmr_routes_and_pdvs(db, scope, year, month, date_from, date_to)["routes"]
    return routes if with_products else tmr.routes_without_products(routes)


@router.get("/tmr/pdvs")
def get_tmr_pdvs(
    year: int = Query(...),
    month: int = Query(..., ge=1, le=12),
    user_id: int | None = Query(default=None),
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    """PDVs del vendedor con la matriz producto x PDV y sus quick wins."""
    scope = _tmr_scope(db, current_user, user_id)
    return _tmr_routes_and_pdvs(db, scope, year, month, date_from, date_to)["pdvs"]


@router.get("/tmr/catalog")
def get_tmr_catalog(
    year: int = Query(...),
    month: int = Query(..., ge=1, le=12),
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    """Catálogo de productos y precio de referencia por producto (no depende
    del vendedor: mismo resultado para todo el equipo)."""
    return _tmr_cached(
        ("catalog", year, month, date_from, date_to),
        lambda: tmr.build_catalog(db, year, month, date_from, date_to),
    )


# ---------------------------------------------------------------------------
# GET /kpi/pdv-scoring
# ---------------------------------------------------------------------------

@router.get("/pdv-scoring")
def get_pdv_scoring(
    year: int = Query(...),
    month: int = Query(..., ge=1, le=12),
    user_id: int = Query(...),
    route_id: int | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    visible = visible_user_ids(db, current_user)
    if visible is not None and user_id not in visible:
        raise HTTPException(403, "No tenés acceso a los datos de este usuario")

    universe = focus_universe(db, user_id, year, month)

    route_by_pdv: dict[int, tuple[int, str]] = {}
    if universe:
        route_rows = (
            db.query(RoutePdvModel.PdvId, RouteModel.RouteId, RouteModel.Name)
            .join(RouteModel, RouteModel.RouteId == RoutePdvModel.RouteId)
            .filter(
                RouteModel.IsFocus == True, route_is_live(),  # noqa: E712
                RouteModel.AssignedUserId == user_id, RoutePdvModel.PdvId.in_(universe),
            )
            .all()
        )
        for pdv_id, r_id, r_name in route_rows:
            if route_id is not None and r_id != route_id:
                continue
            route_by_pdv.setdefault(pdv_id, (r_id, r_name))

    if route_id is not None:
        universe = {pdv_id for pdv_id in universe if pdv_id in route_by_pdv}

    coverage_scores = pdv_coverage_scores(db, user_id, year, month)
    communication_scores = pdv_communication_scores(db, user_id, year, month)

    start, end = _month_datetime_range(year, month)
    last_visit_by_pdv: dict[int, datetime] = {}
    if universe:
        for pdv_id, last_ts in (
            db.query(VisitModel.PdvId, func.max(VisitModel.OpenedAt))
            .filter(
                VisitModel.UserId == user_id, VisitModel.PdvId.in_(universe),
                VisitModel.OpenedAt >= start, VisitModel.OpenedAt < end,
            )
            .group_by(VisitModel.PdvId)
            .all()
        ):
            last_visit_by_pdv[pdv_id] = _to_ar(last_ts)

    pdv_names = {}
    if universe:
        pdv_names = {p.PdvId: p.Name for p in db.query(PDVModel).filter(PDVModel.PdvId.in_(universe)).all()}

    # scoreDist agregado sobre TODO el universo filtrado (no solo la página), para el
    # donut del prototipo — paginar la distribución la haría inconsistente entre páginas.
    score_dist: dict[str, dict[str, int]] = {"coverage": {}, "communication": {}}
    for pdv_id in universe:
        cov = coverage_scores.get(pdv_id, "sin_relevar")
        com = communication_scores.get(pdv_id, "sin_relevar")
        score_dist["coverage"][cov] = score_dist["coverage"].get(cov, 0) + 1
        score_dist["communication"][com] = score_dist["communication"].get(com, 0) + 1

    ordered_ids = sorted(universe, key=lambda pid: pdv_names.get(pid, ""))
    total = len(ordered_ids)
    offset = (page - 1) * page_size
    page_ids = ordered_ids[offset: offset + page_size]

    items = []
    for pdv_id in page_ids:
        r_id, r_name = route_by_pdv.get(pdv_id, (None, None))
        last_visit = last_visit_by_pdv.get(pdv_id)
        items.append({
            "pdvId": pdv_id,
            "name": pdv_names.get(pdv_id, f"PDV #{pdv_id}"),
            "route": r_name,
            "coverageScore": coverage_scores.get(pdv_id, "sin_relevar"),
            "communicationScore": communication_scores.get(pdv_id, "sin_relevar"),
            "lastVisit": last_visit.isoformat() if last_visit else None,
        })

    return {
        "items": items,
        "total": total,
        "page": page,
        "pageSize": page_size,
        "scoreDist": score_dist,
    }


# ---------------------------------------------------------------------------
# GET /kpi/weekly-activity
# ---------------------------------------------------------------------------

@router.get("/weekly-activity")
def get_weekly_activity(
    year: int = Query(...),
    month: int = Query(..., ge=1, le=12),
    user_id: int = Query(...),
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    """Actividad de visitas del mes agrupada por semana y día, con detalle por PDV
    (referencia funcional: DD.visits_semanal, docs/tablero-tmr-diseno.md). Todas las
    visitas del usuario en el mes, planificadas o no, en orden cronológico. Solo se
    devuelven semanas/días con al menos una visita. `effective` usa
    `kpi_engine.effective_visit_ids(require_planned_day=False)` — mismas 3
    condiciones de contenido (cobertura + POP + acción ejecutada) y `Status='CLOSED'`
    que KPI 2, pero sin exigir que sea el día planificado (A3 de la auditoría del
    tablero TMR: antes esta vista ni siquiera exigía `Status='CLOSED'`, una visita
    abierta podía figurar efectiva)."""
    visible = visible_user_ids(db, current_user)
    if visible is not None and user_id not in visible:
        raise HTTPException(403, "No tenés acceso a los datos de este usuario")

    user = db.query(UserModel).filter(UserModel.UserId == user_id).first()

    start, end = _month_datetime_range(year, month)
    visits = (
        db.query(VisitModel)
        .filter(VisitModel.UserId == user_id, VisitModel.OpenedAt >= start, VisitModel.OpenedAt < end)
        .order_by(VisitModel.OpenedAt)
        .all()
    )
    effective_ids = effective_visit_ids(db, user_id, year, month, require_planned_day=False)

    pdv_ids = {v.PdvId for v in visits}
    pdv_names = {p.PdvId: p.Name for p in db.query(PDVModel).filter(PDVModel.PdvId.in_(pdv_ids)).all()} if pdv_ids else {}

    # weekStart (lunes) -> dayDate -> lista de visitas de ese día, en orden cronológico
    weeks: dict[date, dict[date, list[VisitModel]]] = {}
    for v in visits:
        day = _to_business_date(v.OpenedAt)
        week_start = _week_start(day)
        weeks.setdefault(week_start, {}).setdefault(day, []).append(v)

    result_weeks = []
    for week_start in sorted(weeks.keys()):
        days_map = weeks[week_start]
        # Lunes a domingo: los TMRs también visitan fines de semana; una etiqueta
        # Lun-Vie confunde cuando las visitas de la semana caen en sábado/domingo.
        week_end = week_start + timedelta(days=6)

        result_days = []
        total_visits = 0
        for day in sorted(days_map.keys()):
            day_visits = days_map[day]
            total_visits += len(day_visits)

            closed_at_list = [v.ClosedAt for v in day_visits if v.ClosedAt is not None]
            durations = [
                (v.ClosedAt - v.OpenedAt).total_seconds() / 60.0
                for v in day_visits if v.ClosedAt is not None
            ]

            result_days.append({
                "date": day.isoformat(),
                "dayLabel": f"{_WEEKDAY_ABBR_ES[day.weekday()]} {_day_short(day)}",
                "count": len(day_visits),
                "firstOpen": _to_ar(day_visits[0].OpenedAt).strftime("%H:%M"),
                "lastClose": _to_ar(max(closed_at_list)).strftime("%H:%M") if closed_at_list else None,
                "avgDurationMin": round(sum(durations) / len(durations), 1) if durations else None,
                "visits": [
                    {
                        "pdvId": v.PdvId,
                        "pdvName": pdv_names.get(v.PdvId, f"PDV #{v.PdvId}"),
                        "openedAt": _to_ar(v.OpenedAt).strftime("%H:%M"),
                        "closedAt": _to_ar(v.ClosedAt).strftime("%H:%M") if v.ClosedAt else None,
                        "status": v.Status,
                        "effective": v.VisitId in effective_ids,
                    }
                    for v in day_visits
                ],
            })

        result_weeks.append({
            "weekStart": week_start.isoformat(),
            "label": f"{_day_short(week_start)} – {_day_short(week_end)}",
            "totalVisits": total_visits,
            "days": result_days,
        })

    return {
        "userId": user_id,
        "name": user.DisplayName if user else None,
        "weeks": result_weeks,
    }


# ---------------------------------------------------------------------------
# GET /kpi/route-summary
# ---------------------------------------------------------------------------

@router.get("/route-summary")
def get_route_summary(
    year: int = Query(...),
    month: int = Query(..., ge=1, le=12),
    user_id: int | None = Query(default=None),
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    """Resumen por ruta foco del mes. `effectiveness` usa
    `kpi_engine.effective_visit_ids(require_planned_day=True)` — el MISMO criterio
    que paga (KPI 2): además de cobertura+POP+acción ejecutada y `Status='CLOSED'`, exige
    que la visita corresponda al día planificado de esa ruta (A3 de la auditoría del
    tablero TMR: antes no lo exigía y el número que veía el supervisor daba
    sistemáticamente más alto que el que paga). `sellsLoose`/`withExchange` se
    restringen a PDVs activos (`PDV.IsActive`), igual que el universo foco del motor
    (`focus_universe`) que usa KPI 3 (A3b de la misma auditoría)."""
    target_ids = _resolve_target_user_ids(db, current_user, user_id, year, month)
    if not target_ids:
        return []

    routes = (
        db.query(RouteModel)
        .filter(
            RouteModel.IsFocus == True, route_is_live(),  # noqa: E712
            RouteModel.AssignedUserId.in_(target_ids),
        )
        .all()
    )
    start, end = _month_datetime_range(year, month)
    # RouteDay.WorkDate es date puro (sin huso horario): el corte de mes para el
    # plan usa el calendario, no la ventana UTC de _month_datetime_range (ver B2
    # de la auditoría del motor de KPIs).
    work_date_start, work_date_end = _month_range(year, month)
    # Días prestados del mes (misma fuente que el motor que paga): salen de la fila del dueño
    # y arman una fila propia "prestada" para el trade que los tiene.
    from ..services.route_lending import lent_days_in_month
    lent_rows = lent_days_in_month(db, work_date_start, work_date_end)
    lent_day_ids = {row[0] for row in lent_rows}
    lent_in: dict[tuple[int, int], list[int]] = {}
    for rd_id, _wd, r_id, day_user, _owner in lent_rows:
        if day_user in target_ids:
            lent_in.setdefault((r_id, day_user), []).append(rd_id)
    entries: list[tuple] = [(route, route.AssignedUserId, None) for route in routes]
    if lent_in:
        lent_routes = {r.RouteId: r for r in db.query(RouteModel).filter(RouteModel.RouteId.in_({k[0] for k in lent_in})).all()}
        entries += [(lent_routes[r_id], uid, day_ids) for (r_id, uid), day_ids in sorted(lent_in.items()) if r_id in lent_routes]
    if not entries:
        return []
    route_user_ids = {uid for _r, uid, _d in entries} | {route.AssignedUserId for route, _u, _d in entries}
    route_users = {u.UserId: u for u in db.query(UserModel).filter(UserModel.UserId.in_(route_user_ids)).all()}
    communication_cache: dict[int, dict] = {}
    effective_cache: dict[int, set] = {}
    result = []

    for route, row_user, lent_days in entries:
        if lent_days is None:
            pdv_ids = {
                rp.PdvId for rp in db.query(RoutePdvModel).filter(RoutePdvModel.RouteId == route.RouteId).all()
            }
            route_day_ids = [
                rd.RouteDayId for rd in
                db.query(RouteDayModel).filter(
                    RouteDayModel.RouteId == route.RouteId,
                    RouteDayModel.WorkDate >= work_date_start, RouteDayModel.WorkDate < work_date_end,
                )
                if rd.RouteDayId not in lent_day_ids  # prestados: cuentan en la fila de quien los tiene
            ]
        else:
            # Fila "prestada": solo los días (y los PDVs planificados en ellos) que le prestaron.
            route_day_ids = list(lent_days)
            pdv_ids = {
                rdp.PdvId for rdp in
                db.query(RouteDayPdvModel).filter(RouteDayPdvModel.RouteDayId.in_(route_day_ids)).all()
            }

        planned_pdv_ids: set = set()
        if route_day_ids:
            planned_pdv_ids = {
                rdp.PdvId for rdp in
                db.query(RouteDayPdvModel).filter(RouteDayPdvModel.RouteDayId.in_(route_day_ids)).all()
            }

        visited_pdv_ids: set = set()
        effective_pdv_ids: set = set()
        actions_count = 0
        if route_day_ids:
            visits = (
                db.query(VisitModel)
                .filter(
                    VisitModel.Status == "CLOSED",
                    VisitModel.UserId == row_user,
                    VisitModel.RouteDayId.in_(route_day_ids),
                )
                .all()
            )
            visit_ids = [v.VisitId for v in visits]
            for v in visits:
                if v.PdvId in planned_pdv_ids:
                    visited_pdv_ids.add(v.PdvId)
            if visit_ids:
                actions_count = (
                    db.query(VisitActionModel)
                    .filter(VisitActionModel.VisitId.in_(visit_ids), executed_action_condition())
                    .count()
                )

            effective_ids = effective_cache.get(row_user)
            if effective_ids is None:
                effective_ids = effective_visit_ids(db, row_user, year, month, require_planned_day=True)
                effective_cache[row_user] = effective_ids
            for v in visits:
                if v.VisitId in effective_ids:
                    effective_pdv_ids.add(v.PdvId)

        planned = len(planned_pdv_ids)
        effectiveness = round(100.0 * len(effective_pdv_ids) / planned, 2) if planned else 0.0

        comm_scores = communication_cache.get(row_user)
        if comm_scores is None:
            comm_scores = pdv_communication_scores(db, row_user, year, month)
            communication_cache[row_user] = comm_scores
        with_material = sum(1 for pid in pdv_ids if comm_scores.get(pid) in GOOD_OR_BETTER)

        loose_pdv_ids: set = set()
        if pdv_ids:
            # PDV.IsActive, igual que focus_universe (motor de KPIs): un PDV dado de baja
            # sigue en RoutePdv pero no debe contarse acá ni en KPI 3 (A3b de la auditoría
            # del tablero TMR — antes esta cuenta incluía PDVs inactivos y no cuadraba con
            # sellsLoose/withExchange de KPI 3).
            loose_pdv_ids = {
                p.PdvId for p in
                db.query(PDVModel.PdvId).filter(
                    PDVModel.PdvId.in_(pdv_ids), PDVModel.SellsLooseCigarettes == True,  # noqa: E712
                    PDVModel.IsActive == True,  # noqa: E712
                )
            }

        with_exchange = 0
        for pdv_id in loose_pdv_ids:
            has_canje = (
                db.query(VisitActionModel)
                .join(VisitModel, VisitModel.VisitId == VisitActionModel.VisitId)
                .filter(
                    VisitModel.PdvId == pdv_id, VisitModel.UserId == row_user,
                    VisitModel.OpenedAt >= start, VisitModel.OpenedAt < end,
                    VisitActionModel.ActionType == "canje_sueltos", executed_action_condition(),
                )
                .first() is not None
            )
            if has_canje:
                with_exchange += 1

        route_user = route_users.get(row_user)
        result.append({
            "routeId": route.RouteId,
            "name": route.Name,
            "userId": row_user,
            "userName": route_user.DisplayName if route_user else None,
            # Fila de días prestados: la ruta es de otro trade; cuenta para `userId`.
            "lent": lent_days is not None,
            "ownerName": (route_users[route.AssignedUserId].DisplayName if lent_days is not None and route.AssignedUserId in route_users else None),
            "pdvs": len(pdv_ids),
            "planned": planned,
            "visited": len(visited_pdv_ids),
            "effectiveness": effectiveness,
            "actions": actions_count,
            "withMaterial": with_material,
            "sellsLoose": len(loose_pdv_ids),
            "withExchange": with_exchange,
        })

    return result


# ---------------------------------------------------------------------------
# Higiene de precios — /kpi/price-matrix, /kpi/suspicious-prices
# ---------------------------------------------------------------------------

def _visible_baseline_user_ids(db: Session, current_user: UserModel) -> list[int] | None:
    """Universo para la mediana de outliers de precio (A2 de la auditoría del tablero
    TMR): TODOS los usuarios que la jerarquía ya autoriza a `current_user`
    (`visible_user_ids`), no el subconjunto pedido por `user_id`. `None` = sin
    filtro (admin, ve toda la empresa)."""
    visible = visible_user_ids(db, current_user)
    return sorted(visible) if visible is not None else None


def _price_rows_for_users(db: Session, user_ids: list[int] | None, year: int, month: int) -> list[dict]:
    """Precios relevados (`VisitCoverage.Price`) del mes para los usuarios dados, en
    el formato que espera `filter_price_outliers` (`price`/`product`), enriquecido
    con lo necesario para las dos respuestas de este router (`pdvId`/`pdvName`/
    `userId`/`userName`/`productId`/`date`). `user_ids=None` = sin filtro por usuario
    (todos)."""
    if user_ids is not None and not user_ids:
        return []
    start, end = _month_datetime_range(year, month)

    query = (
        db.query(VisitCoverageModel, VisitModel, ProductModel)
        .join(VisitModel, VisitModel.VisitId == VisitCoverageModel.VisitId)
        .join(ProductModel, ProductModel.ProductId == VisitCoverageModel.ProductId)
        .filter(
            VisitModel.OpenedAt >= start, VisitModel.OpenedAt < end,
            VisitCoverageModel.Price.isnot(None),
        )
    )
    if user_ids is not None:
        query = query.filter(VisitModel.UserId.in_(user_ids))
    rows = query.all()
    if not rows:
        return []

    pdv_ids = {v.PdvId for _cov, v, _p in rows}
    pdv_names = {p.PdvId: p.Name for p in db.query(PDVModel).filter(PDVModel.PdvId.in_(pdv_ids)).all()}
    row_user_ids = {v.UserId for _cov, v, _p in rows}
    user_names = {u.UserId: u.DisplayName for u in db.query(UserModel).filter(UserModel.UserId.in_(row_user_ids)).all()}

    return [
        {
            "price": float(cov.Price),
            "product": product.Name,
            "productId": product.ProductId,
            "pdvId": visit.PdvId,
            "pdvName": pdv_names.get(visit.PdvId),
            "userId": visit.UserId,
            "userName": user_names.get(visit.UserId),
            "date": visit.OpenedAt,
        }
        for cov, visit, product in rows
    ]


def _focus_route_by_user_pdv(db: Session, user_ids: list[int]) -> dict[tuple[int, int], tuple[int, str]]:
    """(userId, pdvId) -> (routeId, routeName) de la ruta foco activa de ese usuario
    que incluye ese PDV (misma convención que `route_by_pdv` de `/pdv-scoring`: si un
    PDV está en más de una ruta foco del mismo usuario, gana la primera)."""
    if not user_ids:
        return {}
    rows = (
        db.query(RoutePdvModel.PdvId, RouteModel.RouteId, RouteModel.Name, RouteModel.AssignedUserId)
        .join(RouteModel, RouteModel.RouteId == RoutePdvModel.RouteId)
        .filter(
            RouteModel.IsFocus == True, route_is_live(),  # noqa: E712
            RouteModel.AssignedUserId.in_(user_ids),
        )
        .all()
    )
    result: dict[tuple[int, int], tuple[int, str]] = {}
    for pdv_id, route_id, route_name, assigned_user_id in rows:
        result.setdefault((assigned_user_id, pdv_id), (route_id, route_name))
    return result


@router.get("/price-matrix")
def get_price_matrix(
    year: int = Query(...),
    month: int = Query(..., ge=1, le=12),
    group_by: str = Query(default="user"),
    user_id: int | None = Query(default=None),
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    """Matriz de precios relevados por producto x grupo (`route` = ruta foco del
    vendedor que incluye el PDV relevado, `user` = vendedor), con outliers y
    productos `TEST_` descartados por `filter_price_outliers` (motor de KPIs).

    El baseline de `filter_price_outliers` (A2 de la auditoría del tablero TMR) es
    SIEMPRE el universo visible completo para quien consulta, nunca el subconjunto
    de `user_id`: si no, un vendedor que infla sistemáticamente sus precios nunca se
    marcaría (su propio subconjunto sería su propio baseline) y con <3 muestras en
    el subconjunto la regla de mediana ni se aplicaría. `user_id` filtra el
    resultado DESPUÉS de calcular outliers sobre el universo visible."""
    if group_by not in ("route", "user"):
        raise HTTPException(422, "group_by debe ser route o user")

    target_ids = _resolve_target_user_ids(db, current_user, user_id)
    if not target_ids:
        return []

    baseline_ids = _visible_baseline_user_ids(db, current_user)
    price_rows = _price_rows_for_users(db, baseline_ids, year, month)
    valid, _discarded = filter_price_outliers(price_rows)

    target_id_set = set(target_ids)
    valid = [row for row in valid if row["userId"] in target_id_set]

    route_by_user_pdv = _focus_route_by_user_pdv(db, target_ids) if group_by == "route" else {}

    agg: dict[tuple[int, str, int | None, str | None, int], list[float]] = {}
    for row in valid:
        if group_by == "route":
            group = route_by_user_pdv.get((row["userId"], row["pdvId"]))
            if group is None:
                continue
            group_id, group_name = group
        else:
            group_id, group_name = row["userId"], row["userName"]
        key = (row["productId"], row["product"], group_id, group_name, row["userId"])
        agg.setdefault(key, []).append(row["price"])

    items = [
        {
            "productId": product_id,
            "productName": product_name,
            "groupId": group_id,
            "groupName": group_name,
            "userId": row_user_id,
            "avg": round(sum(prices) / len(prices), 2),
            "min": min(prices),
            "max": max(prices),
            "n": len(prices),
        }
        for (product_id, product_name, group_id, group_name, row_user_id), prices in agg.items()
    ]
    items.sort(key=lambda it: (it["productName"], it["groupName"] or ""))
    return items


@router.get("/suspicious-prices")
def get_suspicious_prices(
    year: int = Query(...),
    month: int = Query(..., ge=1, le=12),
    user_id: int | None = Query(default=None),
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    """Precios descartados por `filter_price_outliers` (fuera de `[0.25x, 4x]` la
    mediana de su producto, o producto `TEST_`), enriquecidos con PDV/vendedor/fecha
    y la mediana contra la que se descartaron.

    El baseline de `filter_price_outliers` (A2 de la auditoría del tablero TMR) es
    SIEMPRE el universo visible completo para quien consulta, nunca el subconjunto
    de `user_id` (mismo motivo que `/kpi/price-matrix`): así un vendedor que infla
    sistemáticamente sus precios se compara contra la mediana de sus pares, no
    contra sí mismo. `user_id` filtra el resultado DESPUÉS."""
    target_ids = _resolve_target_user_ids(db, current_user, user_id)
    if not target_ids:
        return []

    baseline_ids = _visible_baseline_user_ids(db, current_user)
    price_rows = _price_rows_for_users(db, baseline_ids, year, month)
    _valid, discarded = filter_price_outliers(price_rows)

    by_product: dict[str, list[float]] = {}
    for row in price_rows:
        by_product.setdefault(row["product"], []).append(row["price"])
    medians = {product: median(prices) for product, prices in by_product.items()}

    target_id_set = set(target_ids)
    items = [
        {
            "productName": row["product"],
            "price": row["price"],
            "medianPrice": round(medians[row["product"]], 2),
            "pdvId": row["pdvId"],
            "pdvName": row["pdvName"],
            "userId": row["userId"],
            "userName": row["userName"],
            "date": row["date"].isoformat(),
        }
        for row in sorted(discarded, key=lambda r: r["date"], reverse=True)
        if row["userId"] in target_id_set
    ]
    return items


# ---------------------------------------------------------------------------
# POST /kpi/close-month — snapshot de cierre mensual (solo admin, T5) y cierre
# automático lazy trigger del mes anterior (T4, fase 4)
# ---------------------------------------------------------------------------

KPI_AUTO_CLOSE_SETTING_KEY = "kpi_last_auto_close"
"""`AppSetting.Key` con la marca de control de `ensure_previous_month_closed`
(valor "YYYY-MM" del último mes procesado, cerrado o no)."""


def _close_month_core(db: Session, year: int, month: int, force: bool = False, only_missing: bool = False) -> dict:
    """Lógica de cierre de mes compartida por `POST /kpi/close-month` (manual, admin)
    y `ensure_previous_month_closed` (automático, T4). Congela `KpiMonthlySnapshot`
    para todos los usuarios con ≥1 ruta foco activa asignada. Solo meses ya
    terminados (mes en curso o futuro -> 422). Idempotente: si ya hay snapshots de
    ese (year, month) -> 409, salvo `force=true` que los borra y recalcula en vivo
    (al no quedar snapshot previo, `compute_kpis` calcula en vivo aunque el mes esté
    cerrado — ver kpi_engine.compute_kpis).

    `only_missing=True` (A1 de la auditoría del tablero TMR): en vez del 409,
    calcula y persiste snapshots SOLO para los usuarios con config vigente que
    todavía no tengan NINGÚN snapshot de ese (year, month) — típicamente usuarios
    dados de alta después del cierre, o que en su momento quedaron en
    `usersSkipped` por falta de config y ya la tienen. Los snapshots existentes NO
    se tocan (a diferencia de `force`, que los borra y recalcula todos —
    inaceptable si ya hay compensación liquidada sobre esos valores). Si `force`
    también viene en `true`, gana `force` (borra y recalcula todo; `only_missing`
    no tiene nada que completar después). Se reportan en `usersCompleted` los
    usuarios efectivamente agregados en esta pasada (subconjunto de `usersClosed`).

    Antes de tocar cualquier snapshot existente (incluso con `force=true`) se valida
    que al menos un usuario tenga config vigente (`resolve_config` no vacío) para ese
    mes: si NINGUNO tiene, 422 sin borrar nada (ver B3 de la auditoría del motor de
    KPIs). Si solo ALGUNOS tienen, se cierran esos y el resto se reporta en
    `usersSkipped`."""
    today = _business_today()
    if (year, month) >= (today.year, today.month):
        raise HTTPException(422, "Solo se pueden cerrar meses ya terminados")

    user_ids = [
        r[0] for r in
        db.query(RouteModel.AssignedUserId)
        .filter(RouteModel.IsFocus == True, route_is_live(), RouteModel.AssignedUserId.isnot(None))  # noqa: E712
        .distinct()
        .all()
    ]
    # También los que solo trabajaron días prestados ese mes (sin ruta foco propia).
    user_ids += sorted(_lent_holders(db, year, month) - set(user_ids))

    users_with_config = []
    users_skipped = []
    for user_id in user_ids:
        configs, _warning = resolve_config(db, user_id, year, month)
        (users_with_config if configs else users_skipped).append(user_id)

    if not users_with_config:
        raise HTTPException(422, f"Sin configuración vigente para {year}-{month:02d}")

    existing_q = db.query(KpiMonthlySnapshotModel).filter(
        KpiMonthlySnapshotModel.Year == year, KpiMonthlySnapshotModel.Month == month,
    )
    users_to_compute = users_with_config
    if existing_q.first() is not None:
        if force:
            existing_q.delete(synchronize_session=False)
            db.flush()
        elif only_missing:
            users_with_snapshot = {
                r[0] for r in
                db.query(KpiMonthlySnapshotModel.UserId)
                .filter(KpiMonthlySnapshotModel.Year == year, KpiMonthlySnapshotModel.Month == month)
                .distinct()
                .all()
            }
            users_to_compute = [uid for uid in users_with_config if uid not in users_with_snapshot]
        else:
            raise HTTPException(409, f"Ya existe un cierre para {year}-{month:02d}. Usá ?force=true para regenerarlo.")

    def_ids_by_key = {d.KpiKey: d.KpiDefinitionId for d in db.query(KpiDefinitionModel).all()}

    snapshots_created = 0
    users_completed = []
    for user_id in users_to_compute:
        result = compute_kpis(db, user_id, year, month)
        for k in result.kpis:
            definition_id = def_ids_by_key.get(k.key)
            if definition_id is None:
                continue
            db.add(KpiMonthlySnapshotModel(
                UserId=user_id, Year=year, Month=month, KpiDefinitionId=definition_id,
                Actual=k.actual, Target=k.target, Weight=k.weight, ScopeApplied=k.scope_applied,
                Achieved=k.achieved, Numerator=k.numerator, Denominator=k.denominator,
                FrozenAt=datetime.now(timezone.utc),
            ))
            snapshots_created += 1
        users_completed.append(user_id)

    db.commit()
    _invalidate_kpi_cache()

    return {
        "year": year,
        "month": month,
        "usersClosed": len(users_with_config),
        "snapshotsCreated": snapshots_created,
        "forced": force,
        "usersSkipped": users_skipped,
        "usersCompleted": users_completed,
    }


@router.post("/close-month", dependencies=[Depends(require_role("admin"))])
def close_month(
    year: int = Query(...),
    month: int = Query(..., ge=1, le=12),
    force: bool = Query(default=False),
    only_missing: bool = Query(default=False),
    db: Session = Depends(get_db),
):
    """Ver docstring de `_close_month_core` — este endpoint es un wrapper admin de
    esa lógica, sin comportamiento propio."""
    return _close_month_core(db, year, month, force, only_missing)


def _previous_month(today: date) -> tuple[int, int]:
    return (today.year - 1, 12) if today.month == 1 else (today.year, today.month - 1)


def _claim_auto_close(db: Session, target_key: str) -> bool:
    """Reclama atómicamente el cierre automático de `target_key` (`"YYYY-MM"`) con
    un UPDATE condicional sobre `AppSetting` (`UPDATE ... WHERE Value != target`):
    solo el worker cuyo UPDATE afecta una fila (`rowcount > 0`) gana el claim; los
    demás ven `rowcount == 0` porque la marca ya quedó en `target_key` (otro
    worker ganó, o el mes ya estaba procesado) y cortan sin tocar nada más. Si la
    fila todavía no existe (primera vez que corre el mecanismo) se intenta un
    INSERT, protegido con `except IntegrityError` por si otro worker gana esa
    misma carrera de creación.

    El commit del claim es una transacción propia, separada del cómputo del
    cierre: la marca queda escrita aunque el cierre posterior falle o el proceso
    muera antes de terminarlo (trade-off documentado en
    `ensure_previous_month_closed`)."""
    result = db.execute(
        update(AppSettingModel)
        .where(AppSettingModel.Key == KPI_AUTO_CLOSE_SETTING_KEY, AppSettingModel.Value != target_key)
        .values(Value=target_key)
    )
    if result.rowcount > 0:
        db.commit()
        return True

    if db.query(AppSettingModel.Key).filter(AppSettingModel.Key == KPI_AUTO_CLOSE_SETTING_KEY).first() is not None:
        return False  # ya estaba al día — otro worker ya lo reclamó (o ya se procesó)

    try:
        db.add(AppSettingModel(Key=KPI_AUTO_CLOSE_SETTING_KEY, Value=target_key))
        db.commit()
        return True
    except IntegrityError:
        db.rollback()
        return False  # otro worker insertó primero


def _run_auto_close(year: int, month: int, target_key: str) -> None:
    """Ejecuta el cierre real (`_close_month_core`, con `only_missing=True`) como
    `BackgroundTasks` de FastAPI: corre DESPUÉS de responder `GET /kpi/variable`,
    en su PROPIA sesión de DB (la del request ya se cerró al responder).
    `only_missing=True` hace que, si otro camino ya dejó snapshots de ese mes (p.ej.
    un cierre manual parcial), esta corrida complete a los usuarios que falten en
    vez de abortar por 409 (A1 de la auditoría del tablero TMR) — nunca borra ni
    recalcula lo ya congelado. Nunca propaga: cualquier excepción — incluida la del
    propio `_close_month_core` — se loguea y se descarta, para no tumbar el worker
    de background de Starlette."""
    db = SessionLocal()
    try:
        try:
            _close_month_core(db, year, month, only_missing=True)
        except HTTPException as exc:
            if exc.status_code == 422:
                logger.warning(
                    "Cierre automático de KPIs %s: no se cerró (%s)", target_key, exc.detail,
                )
            elif exc.status_code != 409:
                raise
    except (IntegrityError, SQLAlchemyError) as exc:
        db.rollback()
        logger.error("Cierre automático de KPIs %s falló (error de DB): %s", target_key, exc)
    except Exception as exc:  # noqa: BLE001 — nunca debe escapar del background task
        db.rollback()
        logger.error("Cierre automático de KPIs %s falló: %s", target_key, exc)
    finally:
        db.close()


def ensure_previous_month_closed(db: Session, background_tasks: BackgroundTasks) -> None:
    """Cierre automático lazy del mes calendario anterior — disparado desde
    `GET /kpi/variable` en cada request (T4, fase 4; B3 de la auditoría del motor
    de KPIs). En prod corren 4 workers gunicorn sin scheduler en proceso, por eso
    el mecanismo es "quien primero abre el tablero en el mes nuevo dispara el
    cierre del mes anterior", resuelto en dos pasos para no bloquear el tablero:

    1. Claim atómico (`_claim_auto_close`): UPDATE condicional sobre `AppSetting`
       en su PROPIA transacción, ANTES de calcular nada. Un solo worker gana; los
       demás cortan de inmediato en una sola query — barato para el caso común
       (marca ya al día). Esto elimina el stampede del día 1 (varios workers
       recalculando en paralelo) y el retry infinito (la marca queda escrita
       aunque el cómputo posterior nunca corra o exceda el timeout del worker).
    2. El ganador del claim programa el cierre real (`_run_auto_close` /
       `_close_month_core`, misma lógica que el cierre manual admin T5) como
       `BackgroundTasks` de FastAPI: corre después de responder este request, así
       que nunca suma latencia ni riesgo de timeout a `GET /kpi/variable`.

    Trade-off aceptado: si el proceso muere entre el claim y que termine
    `_close_month_core`, el mes queda marcado como procesado pero SIN snapshots.
    Se detecta con `GET /kpi/closed-months` (el mes no aparece) y se recupera con
    `POST /kpi/close-month` manual (admin).

    Casos dentro de `_run_auto_close` (llama a `_close_month_core` con
    `only_missing=True`, ver docstring de esa función — A1 de la auditoría del
    tablero TMR):
    - Ya había snapshots de ese mes (otro camino los creó, p.ej. un cierre manual
      parcial) -> completa SOLO los usuarios con config vigente que todavía no
      tengan snapshot, sin tocar los existentes.
    - Sin config vigente para nadie ese mes (422) -> NO cierra (la marca ya
      quedó escrita por el claim) y loguea warning.
    - Éxito -> snapshots creados (todos si era la primera vez, o solo los
      faltantes si ya había algunos).

    Nunca propaga: ni el claim ni el background task deben poder romper
    `GET /kpi/variable` ni el worker de background de Starlette."""
    today = _business_today()
    prev_year, prev_month = _previous_month(today)
    target_key = f"{prev_year:04d}-{prev_month:02d}"

    try:
        claimed = _claim_auto_close(db, target_key)
    except (IntegrityError, SQLAlchemyError) as exc:
        db.rollback()
        logger.error("Cierre automático de KPIs %s: claim falló (error de DB): %s", target_key, exc)
        return
    except Exception as exc:  # noqa: BLE001 — nunca debe romper /kpi/variable
        db.rollback()
        logger.error("Cierre automático de KPIs %s: claim falló: %s", target_key, exc)
        return

    if not claimed:
        return

    logger.info(
        "Cierre automático de KPIs: claimed auto-close de %s (si el proceso muere antes de "
        "terminar el cierre, el mes queda marcado sin snapshots — se detecta con "
        "GET /kpi/closed-months y se recupera con POST /kpi/close-month manual)",
        target_key,
    )
    background_tasks.add_task(_run_auto_close, prev_year, prev_month, target_key)


@router.get("/closed-months")
def get_closed_months(
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    """Meses con `KpiMonthlySnapshot`, orden desc. Metadata global (no hay scoping
    por usuario/equipo): requiere auth como el resto del router, pero cualquier rol
    autenticado puede consultarla. `usersWithRoutes` es el universo de HOY (usuarios
    con ≥1 ruta foco activa ahora mismo, mismo criterio que `_close_month_core`),
    no el del mes que se lista -- por eso `complete` puede pasar de `true` a
    `false` sin que cambie el snapshot, si después del cierre se dio de alta o
    reasignó una ruta foco a alguien nuevo (A1 de la auditoría del tablero TMR)."""
    users_with_routes_today = (
        db.query(RouteModel.AssignedUserId)
        .filter(RouteModel.IsFocus == True, route_is_live(), RouteModel.AssignedUserId.isnot(None))  # noqa: E712
        .distinct()
        .count()
    )

    rows = (
        db.query(
            KpiMonthlySnapshotModel.Year,
            KpiMonthlySnapshotModel.Month,
            func.count(KpiMonthlySnapshotModel.SnapshotId).label("snapshots"),
            func.count(func.distinct(KpiMonthlySnapshotModel.UserId)).label("users"),
            func.max(KpiMonthlySnapshotModel.FrozenAt).label("frozenAt"),
        )
        .group_by(KpiMonthlySnapshotModel.Year, KpiMonthlySnapshotModel.Month)
        .order_by(KpiMonthlySnapshotModel.Year.desc(), KpiMonthlySnapshotModel.Month.desc())
        .all()
    )
    return [
        {
            "year": r.Year,
            "month": r.Month,
            "snapshots": r.snapshots,
            "users": r.users,
            "frozenAt": r.frozenAt.isoformat() if r.frozenAt else None,
            "usersWithRoutes": users_with_routes_today,
            "complete": r.users == users_with_routes_today,
        }
        for r in rows
    ]


# ---------------------------------------------------------------------------
# CRUD de configuración — solo admin
# ---------------------------------------------------------------------------

@router.get("/definitions", response_model=list[KpiDefinitionOut], dependencies=[Depends(require_role("territory_manager"))])
def list_kpi_definitions(db: Session = Depends(get_db)):
    return db.query(KpiDefinitionModel).order_by(KpiDefinitionModel.KpiDefinitionId).all()


@router.get("/config", response_model=list[KpiConfigOut], dependencies=[Depends(require_role("territory_manager"))])
def list_kpi_config(
    scope_type: str | None = Query(default=None),
    scope_id: int | None = Query(default=None),
    db: Session = Depends(get_db),
):
    # "Vigente" para este listado admin = sin fecha de cierre (ValidTo IS NULL). Un
    # DELETE (cierre de vigencia) setea ValidTo=hoy y la saca de este listado de
    # inmediato, aunque el día de hoy caiga dentro de [ValidFrom, ValidTo] — distinto
    # del filtro de `resolve_config` (kpi_engine.py), que evalúa vigencia en un
    # instante puntual del mes para calcular KPIs, no para administrar config.
    q = db.query(KpiConfigModel).filter(KpiConfigModel.ValidTo.is_(None))
    if scope_type is not None:
        q = q.filter(KpiConfigModel.ScopeType == scope_type)
    if scope_id is not None:
        q = q.filter(KpiConfigModel.ScopeId == scope_id)
    return q.order_by(KpiConfigModel.KpiConfigId).all()


def _affected_user_ids(db: Session, scope_type: str, scope_id: int | None) -> list[int]:
    if scope_type == "user":
        return [scope_id] if scope_id is not None else []
    if scope_type == "zone":
        return [u.UserId for u in db.query(UserModel.UserId).filter(UserModel.ZoneId == scope_id).all()]
    return [u.UserId for u in db.query(UserModel.UserId).all()]


def _validate_scope_type(scope_type: str, scope_id: int | None) -> None:
    if scope_type not in ("global", "zone", "user"):
        raise HTTPException(422, "ScopeType debe ser global, zone o user")
    if scope_type in ("zone", "user") and scope_id is None:
        raise HTTPException(422, f"ScopeId es requerido para ScopeType={scope_type}")


def _close_and_create_kpi_config(
    db: Session,
    definition_id: int,
    weight: int,
    target: float,
    scope_type: str,
    scope_id: int | None,
    created_by_user_id: int,
) -> KpiConfigModel:
    """Cierra la vigencia previa de (definition_id, scope) y crea la fila nueva —
    NO valida suma=100 (eso lo hace el caller, una sola vez, al final: así el POST
    individual valida tras un solo cambio y el bulk (`/config/bulk`) puede aplicar
    varios cambios del mismo alcance como una unidad sin que el estado intermedio
    entre items rompa la validación)."""
    definition = db.query(KpiDefinitionModel).filter(KpiDefinitionModel.KpiDefinitionId == definition_id).first()
    if not definition:
        raise HTTPException(404, "KPI no encontrado")

    today = _business_today()
    scope_filter = KpiConfigModel.ScopeId.is_(None) if scope_id is None else KpiConfigModel.ScopeId == scope_id
    existing = db.query(KpiConfigModel).filter(
        KpiConfigModel.KpiDefinitionId == definition_id,
        KpiConfigModel.ScopeType == scope_type,
        scope_filter,
        KpiConfigModel.ValidTo.is_(None),
    ).all()
    for row in existing:
        row.ValidTo = today

    new_row = KpiConfigModel(
        KpiDefinitionId=definition_id, Weight=weight, Target=target,
        ScopeType=scope_type, ScopeId=scope_id, ValidFrom=today, ValidTo=None,
        CreatedByUserId=created_by_user_id,
    )
    db.add(new_row)
    db.flush()
    return new_row


def _bad_sum_100_users(db: Session, scope_type: str, scope_id: int | None) -> list[dict]:
    today = _business_today()
    affected = _affected_user_ids(db, scope_type, scope_id)
    bad = []
    for uid in affected:
        configs, _warning = resolve_config(db, uid, today.year, today.month)
        total = sum(c.weight for c in configs)
        if total != 100:
            bad.append({"userId": uid, "total": total})
    return bad


@router.post("/config", response_model=KpiConfigOut, status_code=201, dependencies=[Depends(require_role("admin"))])
def create_kpi_config(
    data: KpiConfigCreate,
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    _validate_scope_type(data.ScopeType, data.ScopeId)

    new_row = _close_and_create_kpi_config(
        db, data.KpiDefinitionId, data.Weight, data.Target, data.ScopeType, data.ScopeId, current_user.UserId,
    )

    bad = _bad_sum_100_users(db, data.ScopeType, data.ScopeId)
    if bad:
        db.rollback()
        raise HTTPException(422, detail={
            "message": "La suma de pesos resuelta no da 100% para algunos usuarios afectados",
            "users": bad,
        })

    db.commit()
    db.refresh(new_row)
    _invalidate_kpi_cache()
    return new_row


@router.post("/config/bulk", response_model=list[KpiConfigOut], status_code=201, dependencies=[Depends(require_role("admin"))])
def create_kpi_config_bulk(
    data: KpiConfigBulkCreate,
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    """Aplica varios cambios de peso/meta del MISMO alcance en una sola transacción:
    por cada item cierra la vigencia previa y crea la fila nueva (mismo helper que el
    POST individual), y valida suma=100 una única vez al final, contra el set
    resuelto de todos los usuarios afectados por el alcance. Pensado para permitir
    intercambiar peso entre 2+ KPIs sin que el primer cambio, evaluado aislado, deje
    la suma intermedia != 100 (ver docs/tablero-tmr-plan-fase1.md). Si algo falla
    (item con KPI inexistente o suma final != 100), rollback completo: nada queda
    aplicado."""
    _validate_scope_type(data.ScopeType, data.ScopeId)
    if not data.items:
        raise HTTPException(422, "items no puede estar vacío")

    try:
        new_rows = [
            _close_and_create_kpi_config(
                db, item.KpiDefinitionId, item.Weight, item.Target, data.ScopeType, data.ScopeId, current_user.UserId,
            )
            for item in data.items
        ]
    except HTTPException:
        db.rollback()
        raise

    bad = _bad_sum_100_users(db, data.ScopeType, data.ScopeId)
    if bad:
        db.rollback()
        raise HTTPException(422, detail={
            "message": "La suma de pesos resuelta no da 100% para algunos usuarios afectados",
            "users": bad,
        })

    db.commit()
    for row in new_rows:
        db.refresh(row)
    _invalidate_kpi_cache()
    return new_rows


@router.delete("/config/{config_id}", status_code=204, dependencies=[Depends(require_role("admin"))])
def delete_kpi_config(config_id: int, db: Session = Depends(get_db)):
    """Cierra la vigencia (ValidTo=hoy) y revalida que el set resuelto post-cierre siga
    sumando 100% para los usuarios afectados — misma semántica bloqueante que el POST
    (ver B2 de la auditoría del motor de KPIs): si no suma 100, se rechaza con 422 y el
    cierre NO se aplica."""
    row = db.query(KpiConfigModel).filter(KpiConfigModel.KpiConfigId == config_id).first()
    if not row:
        raise HTTPException(404, "Config no encontrada")

    today = _business_today()
    row.ValidTo = today
    db.flush()

    affected = _affected_user_ids(db, row.ScopeType, row.ScopeId)
    bad = []
    for uid in affected:
        configs, _warning = resolve_config(db, uid, today.year, today.month)
        total = sum(c.weight for c in configs)
        if total != 100:
            bad.append({"userId": uid, "total": total})

    if bad:
        db.rollback()
        raise HTTPException(422, detail={
            "message": "La suma de pesos resuelta no da 100% para algunos usuarios afectados",
            "users": bad,
        })

    db.commit()
    _invalidate_kpi_cache()


_SCORING_MODELS = {
    "coverage": (ScoringCoverageRuleModel, ScoringCoverageRuleCreate, ScoringCoverageRuleOut),
    "communication": (ScoringCommunicationRuleModel, ScoringCommunicationRuleCreate, ScoringCommunicationRuleOut),
}


def _scoring_model(rule_type: str):
    entry = _SCORING_MODELS.get(rule_type)
    if entry is None:
        raise HTTPException(422, "type debe ser coverage o communication")
    return entry


@router.get("/scoring-rules", dependencies=[Depends(require_role("territory_manager"))])
def list_scoring_rules(
    type: str = Query(...),
    db: Session = Depends(get_db),
):
    model, _create_schema, out_schema = _scoring_model(type)
    rows = db.query(model).filter(model.ValidTo.is_(None)).order_by(model.RuleId).all()
    return [out_schema.model_validate(r) for r in rows]


@router.post("/scoring-rules", status_code=201, dependencies=[Depends(require_role("admin"))])
def create_scoring_rule(
    type: str = Query(...),
    data: dict = Body(...),
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    model, create_schema, out_schema = _scoring_model(type)
    parsed = create_schema.model_validate(data)

    if parsed.ScopeType not in ("global", "zone", "user"):
        raise HTTPException(422, "ScopeType debe ser global, zone o user")
    if parsed.ScopeType in ("zone", "user") and parsed.ScopeId is None:
        raise HTTPException(422, f"ScopeId es requerido para ScopeType={parsed.ScopeType}")

    today = _business_today()
    key_field = "Brand" if type == "coverage" else "MaterialType"
    scope_filter = model.ScopeId.is_(None) if parsed.ScopeId is None else model.ScopeId == parsed.ScopeId
    existing = db.query(model).filter(
        getattr(model, key_field) == getattr(parsed, key_field),
        model.Level == parsed.Level,
        model.ScopeType == parsed.ScopeType,
        scope_filter,
        model.ValidTo.is_(None),
    ).all()
    for row in existing:
        row.ValidTo = today

    kwargs = parsed.model_dump()
    kwargs["ValidFrom"] = today
    kwargs["ValidTo"] = None
    kwargs["CreatedByUserId"] = current_user.UserId
    new_row = model(**kwargs)
    db.add(new_row)
    db.commit()
    db.refresh(new_row)
    _invalidate_kpi_cache()
    return out_schema.model_validate(new_row)


@router.delete("/scoring-rules/{rule_id}", status_code=204, dependencies=[Depends(require_role("admin"))])
def delete_scoring_rule(
    rule_id: int,
    type: str = Query(...),
    db: Session = Depends(get_db),
):
    model, _create_schema, _out_schema = _scoring_model(type)
    row = db.query(model).filter(model.RuleId == rule_id).first()
    if not row:
        raise HTTPException(404, "Regla no encontrada")
    row.ValidTo = _business_today()
    db.commit()
    _invalidate_kpi_cache()


@router.get("/config/resolved")
def get_resolved_config(
    user_id: int | None = Query(default=None),
    year: int | None = Query(default=None),
    month: int | None = Query(default=None),
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    """Solo lectura: config resuelta (peso/meta ya aplicados) para un usuario, con la
    misma validación de visibilidad que el resto del router (TM ve su equipo,
    vendedor solo a sí mismo)."""
    target_user_id = user_id if user_id is not None else current_user.UserId
    visible = visible_user_ids(db, current_user)
    if visible is not None and target_user_id not in visible:
        raise HTTPException(403, "No tenés acceso a los datos de este usuario")

    today = _business_today()
    y = year or today.year
    m = month or today.month

    configs, warning = resolve_config(db, target_user_id, y, m)
    return {
        "userId": target_user_id,
        "year": y,
        "month": m,
        "configs": [
            {
                "kpiDefinitionId": c.kpi_definition_id,
                "kpiKey": c.kpi_key,
                "name": c.name,
                "weight": c.weight,
                "target": c.target,
                "scopeApplied": c.scope_applied,
            }
            for c in configs
        ],
        "configWarning": warning,
    }
