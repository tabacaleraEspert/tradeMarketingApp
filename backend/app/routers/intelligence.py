"""Inteligencia Comercial — censo consolidado, competencia y oportunidades.

Tres recursos de solo lectura sobre `services/intelligence.py`:

    GET /intelligence/overview       resumen, zonas, competencia, portfolio, trades, alertas
    GET /intelligence/opportunities  motor de 5 reglas, con filtros y paginado
    GET /intelligence/map            puntos para el mapa canvas
    GET /intelligence/behavior       comportamiento de un vendedor por rango (auditoría)
    GET /intelligence/gerencial/*    vista gerencial: filtros, universo (embudo) y equipo

Solo admin (decisión 2026-08-27: Inteligencia y Tablero TMR son de dirección).
El recorte jerárquico por `visible_pdv_ids`/`visible_user_ids` se mantiene por
si mañana se abre a managers — hoy es un no-op porque admin ve todo.

Cache TTL in-process de 30 min: el censo histórico completo de `VisitCoverage`
es el escaneo más caro del backend y estos datos cambian a ritmo de visitas de
campo, no de clicks. El censo se cachea aparte de los responses para que los
tres endpoints del primer render paguen UNA sola vez el escaneo. La key incluye
al solicitante (o "all" para admins, que comparten scope completo).
"""
import logging
import time
from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from ..auth import get_current_user, require_role
from .. import database
from ..config import settings
from ..database import get_db
from ..hierarchy import visible_pdv_ids, visible_user_ids
from ..models import User as UserModel
from ..services import behavior as B
from ..services import gerencial as G
from ..services import gerencial_censo as GC
from ..services import gerencial_variable as GV
from ..services import intelligence as I
from ..utils.shared_cache import SharedTTLCache
from ..utils.ttl_cache import TTLCache

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/intelligence",
    tags=["Inteligencia Comercial"],
    dependencies=[Depends(require_role("admin"))],
)

_INTEL_CACHE = TTLCache(ttl_seconds=1800.0, max_entries=500)
# Comportamiento: TTL más corto (10 min) porque se mira "hoy" mientras el
# vendedor sigue en la calle.
_BEHAVIOR_CACHE = TTLCache(ttl_seconds=600.0, max_entries=500)


def _scope_key(scope: Optional[set[int]], current_user: UserModel):
    """Los admins comparten cache (scope completo); los managers cachean por usuario."""
    return "all" if scope is None else current_user.UserId


# El scope completo (admins) se guarda compartido entre los workers y se sirve
# vencido mientras se recalcula en segundo plano: armar el censo contra la base
# S0 tarda de 10 s a más de un minuto, y nadie tiene que esperarlo salvo el
# primer pedido después de un deploy (y a ese lo cubre `prewarm`). Vigente
# 30 min; vencido se conserva 90 min más: lo que se ve tiene como mucho 2 h.
# El namespace lleva la huella del código: lo que guardó otra versión no se lee.
_INTEL_SHARED = SharedTTLCache(
    "inteligencia",
    ttl_seconds=1800.0,
    stale_seconds=5400.0,
    namespace=f"{settings.resolved_database_url}|{I.cache_version()}",
)


def _own_session(fn):
    """`fn(db)` con una sesión propia: lo que se calcula para el caché
    compartido puede correr en un thread de recálculo, sin request."""
    def run():
        db = database.SessionLocal()
        try:
            return fn(db)
        finally:
            db.close()
    return run


def _census_all(allow_stale: bool = True) -> I.Census:
    return _INTEL_SHARED.get_or_build(
        ("census",), _own_session(lambda db: I.load_census(db, None)), allow_stale=allow_stale)


def _census_fresh() -> I.Census:
    """El censo para ARMAR un derivado: vigente, nunca el vencido. Si no, el
    derivado nuevo saldría con datos del ciclo anterior y fecha de recién hecho
    (los derivados sí se sirven vencidos mientras tanto: quien pide no espera)."""
    return _census_all(allow_stale=False)


def _census_cached(db: Session, current_user: UserModel) -> tuple[I.Census, Optional[set[int]]]:
    pdv_scope = visible_pdv_ids(db, current_user)
    if pdv_scope is None:
        return _census_all(), None
    key = ("census", current_user.UserId)
    census = _INTEL_CACHE.get_or_build(key, lambda: I.load_census(db, pdv_scope))
    return census, pdv_scope


def _derived(name: str, db: Session, current_user: UserModel, build):
    """Un derivado del censo (`build(db, census)`), cacheado por scope. Mira su
    propia entrada ANTES de pedir el censo: si el derivado está vigente no hace
    falta rearmar un censo vencido para devolverlo."""
    pdv_scope = visible_pdv_ids(db, current_user)
    if pdv_scope is None:
        return _INTEL_SHARED.get_or_build((name,), _own_session(lambda own_db: build(own_db, _census_fresh())))
    return _INTEL_CACHE.get_or_build(
        (name, current_user.UserId),
        lambda: build(db, _census_cached(db, current_user)[0]),
    )


def _overview(db: Session, current_user: UserModel) -> dict:
    user_scope = visible_user_ids(db, current_user)
    return _derived("overview", db, current_user, lambda d, census: I.build_overview(d, census, user_scope))


def _opportunities_full(db: Session, current_user: UserModel) -> dict:
    return _derived("opportunities", db, current_user, lambda _d, census: I.build_opportunities(census))


def prewarm() -> None:
    """Deja armado el scope completo (censo, overview, oportunidades). Lo llama
    el arranque del contenedor; el lock compartido hace que lo calcule un solo
    worker y el resto lo lea."""
    _INTEL_SHARED.build_if_idle(
        ("overview",), _own_session(lambda db: I.build_overview(db, _census_fresh(), None)))
    _INTEL_SHARED.build_if_idle(("opportunities",), lambda: I.build_opportunities(_census_fresh()))


@router.get("/overview")
def get_overview(
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    return _overview(db, current_user)


@router.get("/opportunities")
def get_opportunities(
    zona: Optional[str] = Query(default=None),
    trade_id: Optional[int] = Query(default=None),
    prioridad: Optional[str] = Query(default=None),
    tipo: Optional[str] = Query(default=None),
    page: int = Query(default=1, ge=1),
    # page_size alto para el export CSV client-side (una sola página con todo).
    page_size: int = Query(default=50, ge=1, le=5000),
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    """El motor completo se cachea por scope; los filtros y el paginado se
    aplican en memoria por request (los agregados son siempre del total)."""
    full = _opportunities_full(db, current_user)

    items = full["items"]
    if zona:
        items = [r for r in items if r["zona"] == zona]
    if trade_id is not None:
        items = [r for r in items if r["tradeId"] == trade_id]
    if prioridad:
        items = [r for r in items if r["prioridad"] == prioridad]
    if tipo:
        items = [r for r in items if r["tipo"] == tipo]

    start = (page - 1) * page_size
    return {
        "items": items[start:start + page_size],
        "filteredTotal": len(items),
        "page": page,
        "pageSize": page_size,
        "total": full["total"],
        "porTipo": full["porTipo"],
        "porZona": full["porZona"],
        "porTrade": full["porTrade"],
        "porPrioridad": full["porPrioridad"],
        "aCompletar": full["aCompletar"],
    }


@router.get("/pdv/{pdv_id}")
def get_pdv_detail(
    pdv_id: int,
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    """Ficha completa de un PDV (último nivel de drill). Sin cache propio:
    el costo es un puñado de queries por PDV; el censo compartido ya está."""
    census, _pdv_scope = _census_cached(db, current_user)
    detail = I.build_pdv_detail(db, census, pdv_id)
    if detail is None:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="PDV no encontrado o fuera de tu alcance")
    return detail


@router.get("/suppliers")
def get_suppliers(
    user_id: Optional[int] = Query(default=None, description="Trade dueño de las rutas foco"),
    ruta: Optional[str] = Query(default=None, description="Nombre de UNA ruta foco (opcional, con user_id)"),
    zone_id: Optional[int] = Query(default=None, description="Zona completa (todos sus PDVs activos)"),
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    """Proveedores cargados en los PDVs de un recorte del drill: rutas foco de
    un trade (user_id [+ruta]) o una zona entera (zone_id). Sin cache: es un
    join chico e indexado, y el censo de proveedores se edita en campo —
    mejor verlo fresco."""
    if user_id is None and zone_id is None:
        from fastapi import HTTPException
        raise HTTPException(status_code=422, detail="Pasá user_id o zone_id")
    return I.build_suppliers(db, trade_user_id=user_id, ruta_nombre=ruta, zone_id=zone_id)


@router.get("/map")
def get_map(
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    return _derived("map", db, current_user, lambda d, census: I.build_map(d, census))


@router.get("/behavior")
def get_behavior(
    user_id: int = Query(..., description="Vendedor a auditar"),
    date_from: date = Query(..., description="Desde (fecha AR, inclusive)"),
    date_to: date = Query(..., description="Hasta (fecha AR, inclusive)"),
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    """Comportamiento en campo de UN vendedor por día (ON/OFF, GPS, plan,
    alertas) — ver `services/behavior.py`. Rango inclusivo, tope
    `MAX_RANGE_DAYS`. Cache 10 min por (user_id, from, to)."""
    if date_to < date_from:
        raise HTTPException(status_code=400, detail="date_to debe ser mayor o igual a date_from")
    if (date_to - date_from).days + 1 > B.MAX_RANGE_DAYS:
        raise HTTPException(status_code=400, detail=f"El rango no puede superar {B.MAX_RANGE_DAYS} días")
    user_scope = visible_user_ids(db, current_user)
    if user_scope is not None and user_id not in user_scope:
        raise HTTPException(status_code=403, detail="No tenés acceso a los datos de este usuario")
    if db.query(UserModel.UserId).filter(UserModel.UserId == user_id).first() is None:
        raise HTTPException(status_code=404, detail="Usuario no encontrado")
    key = ("behavior", user_id, date_from, date_to)
    return _BEHAVIOR_CACHE.get_or_build(key, lambda: B.build_behavior(db, user_id, date_from, date_to))


# ---------------------------------------------------------------------------
# Vista gerencial — ver `services/gerencial.py`
# ---------------------------------------------------------------------------

def _gerencial_months(months: Optional[str]) -> list:
    try:
        return G.parse_months(months)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


# Lo caro de la vista gerencial se guarda por mes y se comparte entre los
# workers (ver `utils/shared_cache.py`): la base S0 no aguanta que cada worker
# repita el mismo cálculo. La fecha va en la key para que el mes en curso no
# arrastre el día anterior.
# El namespace lleva la versión del código: un cache escrito por otra versión
# (otra forma de los datos) queda en otra carpeta y no se lee.
# Vencido se conserva 90 min más y se sirve mientras se recalcula en segundo
# plano (igual que Inteligencia): solo espera quien entra sin nada guardado, y
# a ese caso lo cubre `prewarm_gerencial`.
_GERENCIAL_CACHE = SharedTTLCache(
    "gerencial",
    ttl_seconds=1800.0,
    stale_seconds=5400.0,
    namespace=f"{settings.resolved_database_url}|{G.cache_version()}",
)


def _gerencial_base(db: Session, today: date, allow_stale: bool = True) -> G.Base:
    """`allow_stale=False` para ARMAR algo que se va a guardar como recién
    hecho: no puede salir de una base vencida."""
    key = ("base", today)
    if allow_stale:
        base = _GERENCIAL_CACHE.get_or_refresh(key, _own_session(G.Base))  # camino rápido, sin lock
    else:
        base = _GERENCIAL_CACHE.get(key)
    if base is None:
        with _GERENCIAL_CACHE.lock():
            base = _GERENCIAL_CACHE.get(key)
            if base is None:
                base = G.Base(db)
                _GERENCIAL_CACHE.set(key, base)
    return base


def _gerencial_shared(db: Session, parsed: list) -> G.Shared:
    """Arma el período con las piezas cacheadas y calcula, en una sola pasada,
    solo los meses que falten. Zona y rep se filtran después, en memoria.

    Con todo cacheado no se toma ningún lock: un pedido ya resuelto no espera
    detrás del cálculo en frío de otro."""
    today = G.E._business_today()
    base = _gerencial_base(db, today)

    def rebuild(m):
        return _own_session(lambda own: G.load_month_data(own, _gerencial_base(own, today, allow_stale=False), [m])[m])

    def cached() -> dict:
        return {m: _GERENCIAL_CACHE.get_or_refresh(("month", m, today), rebuild(m)) for m in parsed}

    data = cached()
    if any(d is None for d in data.values()):
        with _GERENCIAL_CACHE.lock():
            data = cached()  # otro worker pudo calcular mientras esperábamos
            missing = [m for m, d in data.items() if d is None]
            if missing:
                for m, d in G.load_month_data(db, base, missing).items():
                    _GERENCIAL_CACHE.set(("month", m, today), d)
                    data[m] = d
    return G.Shared(base, data)


@router.get("/gerencial/filters")
def get_gerencial_filters(db: Session = Depends(get_db)):
    """Zonas, TM Reps y meses disponibles para la barra de filtros."""
    return G.build_filters(db, _gerencial_base(db, G.E._business_today()))


@router.get("/gerencial/resumen")
def get_gerencial_resumen(
    months: Optional[str] = Query(default=None, description="Meses AAAA-MM separados por coma"),
    zone_id: Optional[int] = Query(default=None),
    user_id: Optional[int] = Query(default=None),
    db: Session = Depends(get_db),
):
    """Universo + equipo en un solo pedido: es lo que usa la pantalla, para que
    el cálculo del período se haga una vez y no una por solapa."""
    parsed = _gerencial_months(months)
    shared = _gerencial_shared(db, parsed)
    return {
        "universo": G.build_universo(db, parsed, zone_id, user_id, shared),
        "equipo": G.build_equipo(db, parsed, zone_id, user_id, shared),
    }


# Censo y variable tienen su propio cache y, sobre todo, su propio lock: son
# cálculos largos y no deben frenar al resumen (ni entre sí).
_GERENCIAL_CENSO_CACHE = SharedTTLCache(
    "gerencial-censo", ttl_seconds=1800.0, stale_seconds=5400.0,
    namespace=f"{settings.resolved_database_url}|{G.cache_version()}|{GC.cache_version()}",
)
_GERENCIAL_VARIABLE_CACHE = SharedTTLCache(
    "gerencial-variable", ttl_seconds=1800.0, namespace=settings.resolved_database_url,
)


def _gerencial_census(db: Session, base: G.Base, today: date):
    key = ("censo", today)
    snap = _GERENCIAL_CENSO_CACHE.get_or_refresh(
        key, _own_session(lambda own: GC.load_census(own, _gerencial_base(own, today, allow_stale=False))))
    if snap is None:
        with _GERENCIAL_CENSO_CACHE.lock():
            snap = _GERENCIAL_CENSO_CACHE.get(key)
            if snap is None:
                snap = GC.load_census(db, base)
                _GERENCIAL_CENSO_CACHE.set(key, snap)
    return snap


_GERENCIAL_PREWARM_LOCK_SECONDS = 300.0


def prewarm_gerencial() -> None:
    """Deja armado lo que abre la pantalla por defecto (base, últimos meses y
    último censo) si no hay nada guardado, ni siquiera vencido. Lo llama el
    arranque y después un ciclo en horario laboral: sin esto, el primero que
    entra cada día espera el cálculo completo. La variable mensual queda
    afuera: el motor es por rep y la pantalla ya la arma de a tandas."""
    today = G.E._business_today()
    months = G.parse_months(None)

    keys = [("base", today)] + [("month", m, today) for m in months]

    def missing() -> bool:
        return any(_GERENCIAL_CACHE.peek(k) is None for k in keys)

    def censo_missing() -> bool:
        return _GERENCIAL_CENSO_CACHE.peek(("censo", today)) is None

    # Los workers arrancan juntos y precalientan a la vez: calcula el que toma
    # el lock; el resto espera y, si no lo consigue, NO calcula en paralelo
    # (los pedidos de adentro reentran en el mismo lock).
    def run(db: Session) -> None:
        if missing():
            with _GERENCIAL_CACHE.lock(timeout=_GERENCIAL_PREWARM_LOCK_SECONDS) as acquired:
                if acquired and missing():
                    _gerencial_shared(db, months)
        if censo_missing():
            with _GERENCIAL_CENSO_CACHE.lock(timeout=_GERENCIAL_PREWARM_LOCK_SECONDS) as acquired:
                if acquired and censo_missing():
                    _gerencial_census(db, _gerencial_base(db, today), today)

    _own_session(run)()


@router.get("/gerencial/censo")
def get_gerencial_censo(
    zone_id: Optional[int] = Query(default=None),
    user_id: Optional[int] = Query(default=None),
    db: Session = Depends(get_db),
):
    """Marcas, Producto, Cobertura y Categorización: último censo de cada PDV.
    No depende de los meses del filtro (ver `services/gerencial_censo.py`)."""
    today = G.E._business_today()
    base = _gerencial_base(db, today)
    return GC.build_censo(base, _gerencial_census(db, base, today), zone_id, user_id)


# Tope de cálculo por pedido de la variable: el motor es por usuario y lento
# (ver `services/gerencial_variable.py`). Lo que no entra queda en `pendientes`.
_VARIABLE_BUDGET_SECONDS = 8.0


@router.get("/gerencial/variable")
def get_gerencial_variable(
    zone_id: Optional[int] = Query(default=None),
    user_id: Optional[int] = Query(default=None),
    db: Session = Depends(get_db),
):
    """Variable mensual del mes en curso por TM Rep. Calcula de a tandas: si
    `pendientes > 0`, volver a pedir."""
    today = G.E._business_today()
    base = _gerencial_base(db, today)
    year, month = GV.current_month()
    ids = GV.rep_ids_in_scope(base, zone_id, user_id)

    def key(uid: int) -> tuple:
        return ("variable", uid, year, month, today)

    cache = _GERENCIAL_VARIABLE_CACHE
    rows = {uid: cache.get(key(uid)) for uid in ids}
    if any(r is None for r in rows.values()):
        with cache.lock():
            deadline = time.monotonic() + _VARIABLE_BUDGET_SECONDS
            computed = 0
            for uid in ids:
                if rows[uid] is not None:
                    continue
                rows[uid] = cache.get(key(uid))  # otro worker pudo calcularla
                if rows[uid] is None:
                    # Siempre al menos una por pedido: si no, el front no avanza nunca.
                    if computed and time.monotonic() >= deadline:
                        break
                    try:
                        rows[uid] = GV.compute_row(db, uid, year, month)
                    except Exception:
                        # Un rep que falla no frena al resto: queda marcado y se avisa.
                        logger.exception("gerencial/variable: falló el cálculo del usuario %s", uid)
                        db.rollback()
                        rows[uid] = {"error": True, "kpis": []}
                    cache.set(key(uid), rows[uid])
                    computed += 1
    done = {uid: r for uid, r in rows.items() if r is not None}
    return GV.build_variable(base, year, month, done, len(ids) - len(done))


@router.get("/gerencial/universo")
def get_gerencial_universo(
    months: Optional[str] = Query(default=None, description="Meses AAAA-MM separados por coma"),
    zone_id: Optional[int] = Query(default=None),
    user_id: Optional[int] = Query(default=None),
    db: Session = Depends(get_db),
):
    """Embudo Rastrillado → En ruta foco → Visitados → Efectivos, por área."""
    parsed = _gerencial_months(months)
    return G.build_universo(db, parsed, zone_id, user_id, _gerencial_shared(db, parsed))


@router.get("/gerencial/equipo")
def get_gerencial_equipo(
    months: Optional[str] = Query(default=None, description="Meses AAAA-MM separados por coma"),
    zone_id: Optional[int] = Query(default=None),
    user_id: Optional[int] = Query(default=None),
    db: Session = Depends(get_db),
):
    """Actividad y ejecución en PDV por TM Rep."""
    parsed = _gerencial_months(months)
    return G.build_equipo(db, parsed, zone_id, user_id, _gerencial_shared(db, parsed))
