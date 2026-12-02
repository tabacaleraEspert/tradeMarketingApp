"""Datos del Tablero TMR, partidos por recurso.

La página consume cuatro recursos independientes:

    GET /kpi/tmr/team                  equipo, KPIs de actividad y conteos
    GET /kpi/tmr/routes?user_id=       rutas foco con cobertura y precios
    GET /kpi/tmr/pdvs?user_id=         PDVs con la matriz producto x PDV + quick wins
    GET /kpi/tmr/catalog               productos, agrupación por fabricante y precios de referencia

**Por qué partido y no un solo payload**: el costo real no está repartido
parejo. `team` sale de visitas/acciones/fotos (barato, y es lo único que
necesita la vista general). `routes` y `pdvs` necesitan el escaneo de
`VisitCoverage`, que es el 80% del tiempo del request — y ese escaneo solo hace
falta para el vendedor que estás mirando, no para los 20 a la vez. Con el corte
por `user_id`, abrir el tablero deja de pagar 20 veces algo que se usa una.

**Por qué no se reusa `kpi_engine.compute_kpis` por vendedor**: el motor está
escrito por usuario y hace ~25 queries por cada uno (~500 para el equipo). Acá
el eje es el conjunto: las queries salen una sola vez con `IN (user_ids)` y el
agrupado por usuario/ruta/PDV se hace en Python.

Las definiciones de negocio no se reinventan: el criterio de "acción ejecutada"
(`executed_action_condition`), la rúbrica (`_coverage_level`), el universo foco
y la ventana del mes salen de `kpi_engine`, única fuente de verdad de la
variable mensual.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from statistics import mean
from typing import Any, Optional

from sqlalchemy import case, func, or_, text, true
from sqlalchemy.orm import Session

from ..models import (
    PDV,
    Channel,
    Product,
    Route,
    RouteDay,
    RouteDayPdv,
    RoutePdv,
    ScoringCoverageRule,
    User,
    Visit,
    VisitAction,
    VisitCheck,
    VisitCoverage,
    VisitPhoto,
    VisitPOPItem,
    Zone,
)
from ..models.route import route_is_live
from . import kpi_engine as E
from .coverage_semantics import get_coverage_cutoff, row_is_known
from .pop_materials import espert_only_applies, is_espert_pop

# Etiquetas de nivel que espera la página (el motor usa snake_case internamente).
LEVEL_LABEL = {
    "excelente": "Excelente",
    "muy_bueno": "Muy Bueno",
    "bueno": "Bueno",
    "regular": "Regular",
    "no_cuenta": "No cuenta",
}
SCORE_KEYS = ("Excelente", "Muy Bueno", "Bueno", "Regular", "No cuenta")
GOOD_LABELS = ("Excelente", "Muy Bueno", "Bueno")

MONTH_NAMES = [
    "", "Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio",
    "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre",
]

# Tipos de acción que la página muestra como "entregas".
DELIVERY_TYPES = ("canje_sueltos", "promo", "juego")

# Un PDV es "quick win" si le faltan a lo sumo estos SKUs para llegar a 'bueno'
# (el umbral que efectivamente cuenta para el KPI 1).
QUICK_WIN_MAX_GAP = 2


def _pct(num: int, den: int) -> int:
    return round(num / den * 100) if den else 0


def periodo_label(year: int, month: int) -> str:
    d_start, d_end = E._month_range(year, month)
    days = (d_end - d_start).days
    day = E._business_today().day if E._is_current_month(year, month) else days
    return f"{MONTH_NAMES[month]} {year} · Día {day} de {days}"


# ---------------------------------------------------------------------------
# Período: el mes calendario (default) o un rango desde/hasta arbitrario
# ---------------------------------------------------------------------------

# `date_from` ausente con `date_to` presente = "todo el histórico hasta".
RANGE_START_MIN = date(2000, 1, 1)


@dataclass(frozen=True)
class Periodo:
    """La ventana de datos que comparten los cuatro recursos TMR.

    `d_start`/`d_end` son fechas de calendario puras (para `RouteDay.WorkDate`);
    `dt_start`/`dt_end` la misma ventana en hora argentina convertida a UTC naive
    (para `Visit.OpenedAt`) — mismo criterio B2 que `E._month_datetime_range`.
    Límites exclusivos en ambos casos."""

    d_start: date
    d_end: date
    dt_start: datetime
    dt_end: datetime
    ref_date: date  # vigencia de reglas de scoring
    label: str


def resolve_periodo(
    year: int,
    month: int,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
) -> Periodo:
    """Sin `date_from`/`date_to` la ventana es el mes (comportamiento histórico,
    con su label "Mes · Día X de Y"). Con al menos uno, es el rango [date_from,
    date_to] inclusive — el filtro de período de Inteligencia."""
    if date_from is None and date_to is None:
        d_start, d_end = E._month_range(year, month)
        ref_date = E._reference_date(year, month)
        label = periodo_label(year, month)
    else:
        today = E._business_today()
        d_start = date_from or RANGE_START_MIN
        d_end = (date_to or today) + timedelta(days=1)
        last = d_end - timedelta(days=1)
        ref_date = min(last, today)
        label = (
            f"Histórico completo · hasta {last:%d/%m/%Y}"
            if d_start <= RANGE_START_MIN
            else f"{d_start:%d/%m/%Y} – {last:%d/%m/%Y}"
        )
    start_ar = datetime.combine(d_start, datetime.min.time(), tzinfo=E.BUSINESS_TZ)
    end_ar = datetime.combine(d_end, datetime.min.time(), tzinfo=E.BUSINESS_TZ)
    return Periodo(
        d_start=d_start,
        d_end=d_end,
        dt_start=start_ar.astimezone(timezone.utc).replace(tzinfo=None),
        dt_end=end_ar.astimezone(timezone.utc).replace(tzinfo=None),
        ref_date=ref_date,
        label=label,
    )


# ---------------------------------------------------------------------------
# Contexto compartido
# ---------------------------------------------------------------------------

@dataclass
class TmrContext:
    """Todo lo que los cuatro recursos comparten, cargado una sola vez.

    `with_coverage=False` saltea el escaneo de `VisitCoverage` — la parte cara,
    que solo necesitan `routes` y `pdvs`."""

    year: int
    month: int
    user_ids: list[int]
    name_of: dict[int, str] = field(default_factory=dict)
    zone_of: dict[int, str] = field(default_factory=dict)
    user_by_id: dict[int, Any] = field(default_factory=dict)
    zone_names: dict[int, str] = field(default_factory=dict)
    routes: list = field(default_factory=list)
    pdvs_by_route: dict = field(default_factory=dict)
    universe_by_user: dict = field(default_factory=dict)
    route_of_pdv: dict = field(default_factory=dict)
    # (uid, pdv_id) -> RouteId de la primera ruta foco que lo contiene (drill
    # KPI → Ruta → PDVs de "Mi gestión" mobile).
    route_id_of_pdv: dict = field(default_factory=dict)
    pdv_by_id: dict = field(default_factory=dict)
    channel_names: dict = field(default_factory=dict)
    planned_by_route: dict = field(default_factory=dict)
    # Días prestados A usuarios del contexto: [(Route, user_id, [pdv_ids])] — fila "prestada".
    lent_rows: list = field(default_factory=list)
    visits: list = field(default_factory=list)
    visits_by_user: dict = field(default_factory=dict)
    visits_count_by_pdv: dict = field(default_factory=dict)
    actions_by_pdv: dict = field(default_factory=dict)
    visits_with_action: set = field(default_factory=set)
    pdvs_with_material: set = field(default_factory=set)
    photo_visits: set = field(default_factory=set)
    gps_visits: set = field(default_factory=set)
    # Solo con with_coverage=True:
    latest: dict = field(default_factory=dict)
    works_by_pdv: dict = field(default_factory=dict)
    seen_by_pdv: dict = field(default_factory=dict)
    relevado: set = field(default_factory=set)
    score_by_pdv: dict = field(default_factory=dict)
    cov_rules_by_user: dict = field(default_factory=dict)
    # Catálogo activo (nombres) y su subconjunto Espert: denominadores de la
    # completitud del censo.
    catalog_active: set = field(default_factory=set)
    catalog_own: set = field(default_factory=set)

    def pdv_channel(self, p) -> str:
        return self.channel_names.get(p.ChannelId) or p.Channel or "—"

    def pdv_loc(self, p) -> str:
        return p.City or p.Address or "—"

    def routes_of(self, uid: int) -> list:
        return [r for r in self.routes if r.AssignedUserId == uid]

    def completitud(self, uid: int, pdv_id: int) -> tuple[float, float]:
        """Completitud del censo del PDV: % del catálogo activo con dato (Sí o
        No explícito) y lo mismo sobre el catálogo Espert. Sin relevar = 0.
        Devuelve floats sin redondear para que los promedios (ruta, trade) no
        acumulen el redondeo por PDV."""
        seen = self.seen_by_pdv.get((uid, pdv_id), set())
        n_cat, n_own = len(self.catalog_active), len(self.catalog_own)
        return (
            len(seen & self.catalog_active) / n_cat * 100 if n_cat else 0.0,
            len(seen & self.catalog_own) / n_own * 100 if n_own else 0.0,
        )


def load_context(
    db: Session,
    user_ids: list[int],
    year: int,
    month: int,
    *,
    with_coverage: bool,
    periodo: Optional[Periodo] = None,
) -> TmrContext:
    ctx = TmrContext(year=year, month=month, user_ids=list(user_ids))
    if not user_ids:
        return ctx

    periodo = periodo or resolve_periodo(year, month)
    dt_start, dt_end = periodo.dt_start, periodo.dt_end
    d_start, d_end = periodo.d_start, periodo.d_end
    ref_date = periodo.ref_date

    # ── Usuarios + zonas ───────────────────────────────────────────────────
    users = db.query(User).filter(User.UserId.in_(user_ids)).all()
    zone_names = {z.ZoneId: z.Name for z in db.query(Zone).all()}
    ctx.user_by_id = {u.UserId: u for u in users}
    ctx.name_of = {u.UserId: u.DisplayName for u in users}
    ctx.zone_of = {u.UserId: zone_names.get(u.ZoneId, "") for u in users}
    ctx.zone_names = zone_names

    # ── Rutas foco + PDVs ──────────────────────────────────────────────────
    ctx.routes = (
        db.query(Route)
        .filter(
            Route.IsFocus == True,  # noqa: E712
            route_is_live(),  # noqa: E712
            Route.AssignedUserId.in_(user_ids),
        )
        .all()
    )
    route_ids = [r.RouteId for r in ctx.routes]
    route_by_id = {r.RouteId: r for r in ctx.routes}

    ctx.pdvs_by_route = defaultdict(list)
    ctx.universe_by_user = defaultdict(set)
    ctx.route_of_pdv = {}
    ctx.route_id_of_pdv = {}
    rows = (
        db.query(RoutePdv.RouteId, RoutePdv.PdvId)
        .join(PDV, PDV.PdvId == RoutePdv.PdvId)
        .filter(RoutePdv.RouteId.in_(route_ids), PDV.IsActive == True)  # noqa: E712
        .all()
        if route_ids
        else []
    )
    for route_id, pdv_id in rows:
        r = route_by_id[route_id]
        ctx.pdvs_by_route[route_id].append(pdv_id)
        ctx.universe_by_user[r.AssignedUserId].add(pdv_id)
        ctx.route_of_pdv.setdefault((r.AssignedUserId, pdv_id), r.Name)
        ctx.route_id_of_pdv.setdefault((r.AssignedUserId, pdv_id), route_id)

    # Días PRESTADOS del período (tablero de rutas) — misma fuente que el motor que paga
    # (`route_lending.lent_days_in_month`): salen del plan del dueño y arman una fila
    # "prestada" para el trade que los tiene (con los PDVs planificados esos días).
    from .route_lending import lent_days_in_month

    lent_month = lent_days_in_month(db, d_start, d_end)
    lent_out = {row[0] for row in lent_month}
    lent_in: dict = defaultdict(list)
    for rd_id, _wd, r_id, day_user, _owner in lent_month:
        if day_user in user_ids:
            lent_in[(r_id, day_user)].append(rd_id)
    if lent_in:
        lent_routes = {r.RouteId: r for r in db.query(Route).filter(Route.RouteId.in_({k[0] for k in lent_in})).all()}
        for (r_id, uid), day_ids in sorted(lent_in.items()):
            route = lent_routes.get(r_id)
            if route is None:
                continue
            pdv_ids = sorted({
                pid for (pid,) in
                db.query(RouteDayPdv.PdvId)
                .join(PDV, PDV.PdvId == RouteDayPdv.PdvId)
                .filter(RouteDayPdv.RouteDayId.in_(day_ids), PDV.IsActive == True)  # noqa: E712
                .all()
            })
            ctx.lent_rows.append((route, uid, pdv_ids))
            for pid in pdv_ids:
                ctx.universe_by_user[uid].add(pid)
                ctx.route_of_pdv.setdefault((uid, pid), f"{route.Name} (prestada)")
                ctx.route_id_of_pdv.setdefault((uid, pid), r_id)

    # La ficha completa de cada PDV (~5k filas) solo la necesitan `routes` y
    # `pdvs`; `team` trabaja con los conteos del universo, así que se saltea.
    if with_coverage:
        all_pdv_ids = {p for pdvs in ctx.pdvs_by_route.values() for p in pdvs}
        all_pdv_ids |= {p for _r, _u, pdvs in ctx.lent_rows for p in pdvs}
        ctx.channel_names = {c.ChannelId: c.Name for c in db.query(Channel).all()}
        ctx.pdv_by_id = {
            p.PdvId: p
            for p in (db.query(PDV).filter(PDV.PdvId.in_(all_pdv_ids)).all() if all_pdv_ids else [])
        }

    # ── Planificación del mes ──────────────────────────────────────────────
    route_days = (
        db.query(RouteDay.RouteDayId, RouteDay.RouteId)
        .filter(
            RouteDay.RouteId.in_(route_ids),
            RouteDay.WorkDate >= d_start,
            RouteDay.WorkDate < d_end,
        )
        .all()
        if route_ids
        else []
    )
    # Los días prestados no son plan del dueño de la ruta.
    route_of_day = {rd_id: r_id for rd_id, r_id in route_days if rd_id not in lent_out}
    ctx.planned_by_route = defaultdict(set)
    planned_rows = (
        db.query(RouteDayPdv.RouteDayId, RouteDayPdv.PdvId)
        .filter(RouteDayPdv.RouteDayId.in_(list(route_of_day.keys())))
        .all()
        if route_of_day
        else []
    )
    for rd_id, pdv_id in planned_rows:
        r_id = route_of_day.get(rd_id)
        if r_id is not None:
            ctx.planned_by_route[r_id].add(pdv_id)

    # ── Visitas del mes ────────────────────────────────────────────────────
    ctx.visits = (
        db.query(Visit.VisitId, Visit.PdvId, Visit.UserId, Visit.OpenedAt, Visit.ClosedAt)
        .filter(
            Visit.UserId.in_(user_ids),
            Visit.OpenedAt >= dt_start,
            Visit.OpenedAt < dt_end,
        )
        .all()
    )
    visit_ids = [v.VisitId for v in ctx.visits]
    user_of_visit = {v.VisitId: v.UserId for v in ctx.visits}
    pdv_of_visit = {v.VisitId: v.PdvId for v in ctx.visits}

    ctx.visits_by_user = defaultdict(list)
    ctx.visits_count_by_pdv = defaultdict(int)
    for v in ctx.visits:
        ctx.visits_by_user[v.UserId].append(v)
        ctx.visits_count_by_pdv[(v.UserId, v.PdvId)] += 1

    # ── Acciones, POP, fotos, GPS ──────────────────────────────────────────
    ctx.actions_by_pdv = defaultdict(set)
    for vid, action_type in (
        db.query(VisitAction.VisitId, VisitAction.ActionType)
        .filter(VisitAction.VisitId.in_(visit_ids), E.executed_action_condition())
        .all()
        if visit_ids
        else []
    ):
        ctx.visits_with_action.add(vid)
        uid = user_of_visit.get(vid)
        if uid is not None:
            ctx.actions_by_pdv[(uid, pdv_of_visit[vid])].add(action_type)

    # Desde oct-2026 "con material" = material Espert presente (catálogo o
    # Company "Espert"); antes, cualquier material presente.
    espert_only = espert_only_applies(year, month)
    for vid, company, material_code in (
        db.query(VisitPOPItem.VisitId, VisitPOPItem.Company, VisitPOPItem.MaterialCode)
        .filter(VisitPOPItem.VisitId.in_(visit_ids), VisitPOPItem.Present == True)  # noqa: E712
        .distinct()
        .all()
        if visit_ids
        else []
    ):
        if espert_only and not is_espert_pop(company, material_code):
            continue
        uid = user_of_visit.get(vid)
        if uid is not None:
            ctx.pdvs_with_material.add((uid, pdv_of_visit[vid]))

    ctx.photo_visits = {
        vid for (vid,) in (
            db.query(VisitPhoto.VisitId).filter(VisitPhoto.VisitId.in_(visit_ids)).distinct().all()
            if visit_ids else []
        )
    }
    ctx.gps_visits = {
        vid for (vid,) in (
            db.query(VisitCheck.VisitId)
            .filter(VisitCheck.VisitId.in_(visit_ids), VisitCheck.Lat.isnot(None))
            .distinct().all()
            if visit_ids else []
        )
    }

    if with_coverage:
        _load_coverage(db, ctx, visit_ids, ref_date)
    return ctx


def _load_coverage(db: Session, ctx: TmrContext, visit_ids: list[int], ref_date) -> None:
    """El escaneo caro: `VisitCoverage` de todas las visitas del scope.

    Consolidación mensual idéntica a `kpi_engine.pdv_coverage_scores`: por cada
    (PDV, producto) manda la visita MÁS RECIENTE del mes que lo relevó.

    Censo de 3 estados (`coverage_semantics`): las filas que no aportan dato (un
    `Works=False` anterior al corte) se descartan ANTES de quedarse con la más
    reciente, así un "Sí" viejo sobrevive a un "No" ambiguo posterior. Con eso
    `relevado`, `seen_by_pdv` y `works_by_pdv` significan "con dato"."""
    products = db.query(Product.Name, Product.IsOwn).filter(Product.IsActive == True).all()  # noqa: E712
    ctx.catalog_active = {name for name, _own in products}
    ctx.catalog_own = {name for name, own in products if own}

    cutoff = get_coverage_cutoff(db)
    cov_rows = (
        db.query(
            Visit.UserId, Visit.PdvId, Visit.OpenedAt,
            VisitCoverage.Works, VisitCoverage.Price, VisitCoverage.CreatedAt, Product.Name,
        )
        .join(Visit, Visit.VisitId == VisitCoverage.VisitId)
        .join(Product, Product.ProductId == VisitCoverage.ProductId)
        .filter(VisitCoverage.VisitId.in_(visit_ids))
        .all()
        if visit_ids
        else []
    )
    latest: dict[tuple[int, int, str], tuple[datetime, bool, Optional[float]]] = {}
    for user_id, pdv_id, opened_at, works, price, created_at, prod_name in cov_rows:
        if not row_is_known(bool(works), created_at, cutoff):
            continue
        ctx.relevado.add((user_id, pdv_id))
        key = (user_id, pdv_id, prod_name)
        prev = latest.get(key)
        if prev is None or opened_at > prev[0]:
            latest[key] = (opened_at, bool(works), float(price) if price else None)
    ctx.latest = latest

    ctx.works_by_pdv = defaultdict(set)
    ctx.seen_by_pdv = defaultdict(set)
    for (user_id, pdv_id, prod_name), (_at, works, _price) in latest.items():
        ctx.seen_by_pdv[(user_id, pdv_id)].add(prod_name)
        if works:
            ctx.works_by_pdv[(user_id, pdv_id)].add(prod_name)

    # Las reglas se traen UNA vez para todo el scope y se resuelven por usuario en
    # Python: `_resolve_coverage_rules` haría la misma query por cada vendedor
    # (el filtro de vigencia no depende del usuario).
    rule_rows = (
        db.query(ScoringCoverageRule)
        .filter(E._vigente_filter(ScoringCoverageRule, ref_date))
        .all()
    )
    ctx.cov_rules_by_user = {
        uid: {
            key: r.MinSkus
            for key, r in E._resolve_rows(
                rule_rows,
                uid,
                ctx.user_by_id[uid].ZoneId if uid in ctx.user_by_id else None,
                lambda r: (r.Brand, r.Level),
            ).items()
        }
        for uid in ctx.user_ids
    }

    for uid in ctx.user_ids:
        rules = ctx.cov_rules_by_user[uid]
        for pdv_id in ctx.universe_by_user[uid]:
            if (uid, pdv_id) not in ctx.relevado:
                ctx.score_by_pdv[(uid, pdv_id)] = None  # sin relevar
            else:
                level = E._coverage_level(
                    ctx.works_by_pdv[(uid, pdv_id)], rules, ctx.seen_by_pdv[(uid, pdv_id)]
                )
                ctx.score_by_pdv[(uid, pdv_id)] = LEVEL_LABEL.get(level, "No cuenta")


def _missing_to_good(works: set, rules: dict, surveyed: set) -> list[str]:
    """Qué le falta a un PDV para llegar a 'bueno', marca por marca (`"+1 Van Kiff"`).

    Se saltean las marcas que el censo no relevó: sugerir "+1 Lebonn" en un PDV
    donde nunca se preguntó por Lebonn es ruido, no una oportunidad."""
    missing = []
    for brand in E.CIGS_BRANDS + E.TABACOS_BRANDS:
        min_skus = rules.get((brand, "bueno"))
        if not min_skus or not E._matched_sku_names(brand, surveyed):
            continue
        have = len(E._matched_sku_names(brand, works))
        if have < min_skus:
            missing.append(f"+{min_skus - have} {brand}")
    return missing


# ---------------------------------------------------------------------------
# GET /kpi/tmr/team
# ---------------------------------------------------------------------------

def _duration_minutes_expr(db: Session):
    """Duración de la visita en minutos, en el dialecto que toque.

    Azure SQL y la SQLite de los tests no comparten función de diferencia de
    fechas; se resuelve acá para poder promediar en SQL en vez de traer las
    marcas de tiempo de cada visita."""
    if db.bind.dialect.name == "mssql":
        # En segundos, no en minutos: `DATEDIFF(minute, ...)` cuenta cruces de
        # frontera de minuto, o sea trunca cada visita antes de promediar y el
        # promedio sale hasta un minuto por debajo del real.
        return func.datediff(text("second"), Visit.OpenedAt, Visit.ClosedAt) / 60.0
    return (func.julianday(Visit.ClosedAt) - func.julianday(Visit.OpenedAt)) * 1440


def _focus_route_join(q):
    """Acota una query a los PDVs de rutas foco activas del propio vendedor.

    El join contra `Route.AssignedUserId == Visit.UserId` es lo que evita tener
    que traer el universo a Python para intersectarlo: el "PDV con ruta
    asignada" se resuelve en la base."""
    return (
        q.join(RoutePdv, RoutePdv.PdvId == Visit.PdvId)
        .join(Route, Route.RouteId == RoutePdv.RouteId)
        .filter(
            Route.AssignedUserId == Visit.UserId,
            Route.IsFocus == True,  # noqa: E712
            route_is_live(),  # noqa: E712
        )
    )


def _known_coverage_sql(cutoff: Optional[datetime]):
    """`coverage_semantics.row_is_known` como filtro SQL, para agregar en la base
    sin traer las filas: Works=True siempre; Works=False solo desde el corte."""
    if cutoff is None:
        return true()
    # Naive UTC: pyodbc no banca datetimes aware y la columna en Azure compara
    # contra +00:00; en SQLite el string ISO compara igual.
    return or_(
        VisitCoverage.Works == True,  # noqa: E712
        VisitCoverage.CreatedAt >= cutoff.replace(tzinfo=None),
    )


def build_team(
    db: Session,
    user_ids: list[int],
    year: int,
    month: int,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
) -> dict[str, Any]:
    """Equipo con sus KPIs de actividad.

    Todo sale de agregados `GROUP BY` — ~8 queries que devuelven una fila por
    vendedor. Antes esto traía las visitas del mes fila por fila (~1.500) más
    los PDVs de todas las rutas (~5.000) para contarlos en Python; el resultado
    es idéntico pero viaja tres órdenes de magnitud menos de datos, que es lo
    que domina el tiempo contra Azure SQL."""
    periodo = resolve_periodo(year, month, date_from, date_to)
    if not user_ids:
        return {
            "periodo_label": periodo.label,
            "fecha_datos": periodo.ref_date.strftime("%d/%m/%Y"),
            "res": {"vis": 0, "ent": 0, "foto": 0, "ef": 0, "acc": 0},
            "trades": [], "tmrs": [], "tmr_zona": {}, "zonas": {},
        }

    dt_start, dt_end = periodo.dt_start, periodo.dt_end
    d_start, d_end = periodo.d_start, periodo.d_end

    users = db.query(User).filter(User.UserId.in_(user_ids)).all()
    zone_names = {z.ZoneId: z.Name for z in db.query(Zone).all()}
    name_of = {u.UserId: u.DisplayName for u in users}
    zone_of = {u.UserId: zone_names.get(u.ZoneId, "") for u in users}

    in_month = [
        Visit.UserId.in_(user_ids),
        Visit.OpenedAt >= dt_start,
        Visit.OpenedAt < dt_end,
    ]

    # Visitas del mes y duración promedio.
    tot_by_user, dur_by_user = {}, {}
    for uid, n, avg_min in (
        db.query(Visit.UserId, func.count(Visit.VisitId), func.avg(_duration_minutes_expr(db)))
        .filter(*in_month)
        .group_by(Visit.UserId)
        .all()
    ):
        tot_by_user[uid] = n or 0
        dur_by_user[uid] = round(float(avg_min)) if avg_min is not None else 0

    # PDVs del universo foco con al menos una visita.
    vis_by_user = dict(
        _focus_route_join(db.query(Visit.UserId, func.count(func.distinct(Visit.PdvId))))
        .filter(*in_month)
        .group_by(Visit.UserId)
        .all()
    )

    # PDVs planificados que efectivamente se visitaron. Es el numerador de la
    # efectividad: tiene que ser subconjunto de los planificados, si no el
    # porcentaje pasa de 100 (un vendedor que cumple el plan y ademas visita
    # PDVs de su ruta no agendados ese mes daba 115%).
    # Los días prestados a otro trade no son plan del dueño (igual que en el motor). Lo que
    # hizo el que los recibió se ve en la pestaña Rutas (fila "prestada"), no en estos totales.
    from .route_lending import lent_days_in_month

    _lent_ids = sorted({row[0] for row in lent_days_in_month(db, d_start, d_end)})[:900]
    not_lent = (RouteDay.RouteDayId.notin_(_lent_ids),) if _lent_ids else ()
    vis_plan_by_user = dict(
        db.query(Visit.UserId, func.count(func.distinct(Visit.PdvId)))
        .join(RouteDayPdv, RouteDayPdv.PdvId == Visit.PdvId)
        .join(RouteDay, RouteDay.RouteDayId == RouteDayPdv.RouteDayId)
        .join(Route, Route.RouteId == RouteDay.RouteId)
        .filter(
            *in_month,
            Route.AssignedUserId == Visit.UserId,
            Route.IsFocus == True,  # noqa: E712
            route_is_live(),  # noqa: E712
            RouteDay.WorkDate >= d_start,
            RouteDay.WorkDate < d_end,
            *not_lent,
        )
        .group_by(Visit.UserId)
        .all()
    )

    # Tamaño del universo y de la planificación del mes.
    universe_by_user = dict(
        db.query(Route.AssignedUserId, func.count(func.distinct(RoutePdv.PdvId)))
        .join(RoutePdv, RoutePdv.RouteId == Route.RouteId)
        .join(PDV, PDV.PdvId == RoutePdv.PdvId)
        .filter(
            Route.AssignedUserId.in_(user_ids),
            Route.IsFocus == True,  # noqa: E712
            route_is_live(),  # noqa: E712
            PDV.IsActive == True,  # noqa: E712
        )
        .group_by(Route.AssignedUserId)
        .all()
    )
    planned_by_user = dict(
        db.query(Route.AssignedUserId, func.count(func.distinct(RouteDayPdv.PdvId)))
        .join(RouteDay, RouteDay.RouteId == Route.RouteId)
        .join(RouteDayPdv, RouteDayPdv.RouteDayId == RouteDay.RouteDayId)
        .filter(
            Route.AssignedUserId.in_(user_ids),
            Route.IsFocus == True,  # noqa: E712
            route_is_live(),  # noqa: E712
            RouteDay.WorkDate >= d_start,
            RouteDay.WorkDate < d_end,
            *not_lent,
        )
        .group_by(Route.AssignedUserId)
        .all()
    )

    # Visitas con GPS registrado / con foto / con acción ejecutada.
    def _visits_matching(join_model, on_clause, *extra):
        return dict(
            db.query(Visit.UserId, func.count(func.distinct(Visit.VisitId)))
            .join(join_model, on_clause)
            .filter(*in_month, *extra)
            .group_by(Visit.UserId)
            .all()
        )

    gps_by_user = _visits_matching(
        VisitCheck, VisitCheck.VisitId == Visit.VisitId, VisitCheck.Lat.isnot(None)
    )
    foto_by_user = _visits_matching(VisitPhoto, VisitPhoto.VisitId == Visit.VisitId)
    accion_by_user = _visits_matching(
        VisitAction, VisitAction.VisitId == Visit.VisitId, E.executed_action_condition()
    )

    # Entregas: PDVs distintos del universo con cada tipo de acción ejecutada.
    ent_by_user: dict[int, dict[str, int]] = {
        uid: {t: 0 for t in DELIVERY_TYPES} for uid in user_ids
    }
    for uid, action_type, n in (
        _focus_route_join(
            db.query(
                Visit.UserId, VisitAction.ActionType, func.count(func.distinct(Visit.PdvId))
            ).join(VisitAction, VisitAction.VisitId == Visit.VisitId)
        )
        .filter(
            *in_month,
            VisitAction.ActionType.in_(DELIVERY_TYPES),
            E.executed_action_condition(),
        )
        .group_by(Visit.UserId, VisitAction.ActionType)
        .all()
    ):
        if uid in ent_by_user and action_type in ent_by_user[uid]:
            ent_by_user[uid][action_type] = n

    # Completitud del censo: pares (PDV, producto) distintos CON DATO (Sí, o No
    # explícito desde el corte) por vendedor sobre su universo foco. Sale como
    # una fila por vendedor; la única query de `team` que toca `VisitCoverage`.
    # Costo: un scan de la cobertura del mes por índice de VisitId agregado en
    # SQL — en S0 es órdenes de magnitud más barato que traer las ~80k filas a
    # Python como hace `routes`/`pdvs`, y no escala con la cantidad de PDVs.
    # Promedio por PDV con no relevados = 0 ≡ pares / (universo × catálogo).
    # El catálogo se cuenta por NOMBRE (distinct), igual que `routes`/`pdvs`,
    # que indexan la cobertura por `Product.Name`.
    n_cat, n_own = db.query(
        func.count(func.distinct(Product.Name)),
        func.count(func.distinct(case((Product.IsOwn == True, Product.Name)))),  # noqa: E712
    ).filter(Product.IsActive == True).first()  # noqa: E712
    known_pairs = (
        _focus_route_join(
            db.query(Visit.UserId, Visit.PdvId, Product.Name, Product.IsOwn)
            .join(VisitCoverage, VisitCoverage.VisitId == Visit.VisitId)
            .join(Product, Product.ProductId == VisitCoverage.ProductId)
            .join(PDV, PDV.PdvId == Visit.PdvId)
        )
        .filter(
            *in_month,
            Product.IsActive == True,  # noqa: E712
            PDV.IsActive == True,  # noqa: E712
            _known_coverage_sql(get_coverage_cutoff(db)),
        )
        .distinct()
        .subquery()
    )
    comp_by_user: dict[int, tuple[int, int]] = {
        uid: (n or 0, int(n_own_pairs or 0))
        for uid, n, n_own_pairs in db.query(
            known_pairs.c.UserId,
            func.count(),
            func.sum(case((known_pairs.c.IsOwn == True, 1), else_=0)),  # noqa: E712
        )
        .group_by(known_pairs.c.UserId)
        .all()
    }

    trades = []
    for uid in user_ids:
        tot = tot_by_user.get(uid, 0)
        vis = vis_by_user.get(uid, 0)
        plan = planned_by_user.get(uid, 0)
        vis_plan = vis_plan_by_user.get(uid, 0)
        ent = ent_by_user.get(uid, {t: 0 for t in DELIVERY_TYPES})
        pdvs = universe_by_user.get(uid, 0)
        pairs, own_pairs = comp_by_user.get(uid, (0, 0))
        trades.append({
            "id": uid,
            "n": name_of.get(uid, f"Usuario {uid}"),
            "zona": zone_of.get(uid, ""),
            "tot": tot,
            "vis": vis,
            "pdvs": pdvs,
            "plan": plan,
            "vis_plan": vis_plan,
            "ef_pct": _pct(vis_plan, plan),
            "gps": _pct(gps_by_user.get(uid, 0), tot),
            "foto": _pct(foto_by_user.get(uid, 0), tot),
            "dur": dur_by_user.get(uid, 0),
            "accion_pct": _pct(accion_by_user.get(uid, 0), tot),
            "tot_ent": sum(ent.values()),
            "ent": ent,
            "completitud": _pct(pairs, pdvs * (n_cat or 0)),
            "completitud_esp": _pct(own_pairs, pdvs * (n_own or 0)),
        })

    trades.sort(key=lambda t: -t["tot"])
    total_vis = sum(t["tot"] for t in trades)
    return {
        "periodo_label": periodo.label,
        "fecha_datos": periodo.ref_date.strftime("%d/%m/%Y"),
        "res": {
            "vis": total_vis,
            "ent": sum(t["tot_ent"] for t in trades),
            "foto": _pct(sum(foto_by_user.values()), total_vis),
            "ef": round(mean([t["ef_pct"] for t in trades])) if trades else 0,
            "acc": round(mean([t["accion_pct"] for t in trades])) if trades else 0,
        },
        "trades": trades,
        "tmrs": [t["n"] for t in trades],
        "tmr_zona": {t["n"]: t["zona"] for t in trades},
        "zonas": {z: 1 for z in sorted({t["zona"] for t in trades if t["zona"]})},
    }


# ---------------------------------------------------------------------------
# GET /kpi/tmr/routes
# ---------------------------------------------------------------------------

def build_routes(
    db: Session,
    user_ids: list[int],
    year: int,
    month: int,
    *,
    with_products: bool = True,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    ctx: Optional[TmrContext] = None,
) -> dict[str, Any]:
    """Rutas foco con cobertura, precios y distribución de niveles.

    `with_products=False` omite `prod_cob`/`precios_ruta` (las matrices por
    producto, que son el grueso del payload) para quien solo quiere los
    agregados de la ruta. `ctx`: contexto ya cargado (`build_routes_and_pdvs`)."""
    if ctx is None:
        periodo = resolve_periodo(year, month, date_from, date_to)
        ctx = load_context(db, user_ids, year, month, with_coverage=True, periodo=periodo)
    all_prod_names = sorted({name for (_u, _p, name) in ctx.latest})

    rutas = []
    entries = [(r, r.AssignedUserId, ctx.pdvs_by_route[r.RouteId], ctx.planned_by_route.get(r.RouteId, set()), False) for r in ctx.routes]
    # Fila "prestada": días de una ruta de otro trade que hizo este; todos sus PDVs estaban planificados.
    entries += [(r, uid, pdvs, set(pdvs), True) for r, uid, pdvs in ctx.lent_rows]
    for r, uid, pdv_list, planned, is_lent in entries:
        visited = [p for p in pdv_list if ctx.visits_count_by_pdv.get((uid, p), 0) > 0]
        # Solo los planificados que se visitaron cuentan para la efectividad.
        vis_plan = len(planned & set(visited))
        relev = [p for p in pdv_list if (uid, p) in ctx.relevado]
        buenos = [p for p in pdv_list if ctx.score_by_pdv.get((uid, p)) in GOOD_LABELS]

        dist = {k: 0 for k in SCORE_KEYS}
        for p in pdv_list:
            s = ctx.score_by_pdv.get((uid, p))
            if s in dist:
                dist[s] += 1

        vende_sueltos = [
            p for p in pdv_list
            if ctx.pdv_by_id.get(p) and ctx.pdv_by_id[p].SellsLooseCigarettes
        ]
        comps = [ctx.completitud(uid, p) for p in pdv_list]
        row = {
            "route_id": r.RouteId,
            "nombre": f"{r.Name} (prestada)" if is_lent else r.Name,
            "prestada": is_lent,
            "trade": ctx.name_of.get(uid, ""),
            "user_id": uid,
            "zona": ctx.zone_names.get(r.ZoneId, "") or ctx.zone_of.get(uid, ""),
            "pdvs": len(pdv_list),
            "relevados": len(relev),
            "buenos": len(buenos),
            "vis_pdvs_jul": len(visited),
            "vis_plan": vis_plan,
            "planned_mes": len(planned),
            "vende_sueltos": len(vende_sueltos),
            "con_canje": sum(
                1 for p in vende_sueltos if "canje_sueltos" in ctx.actions_by_pdv.get((uid, p), ())
            ),
            "con_promo": sum(
                1 for p in pdv_list if "promo" in ctx.actions_by_pdv.get((uid, p), ())
            ),
            "con_material": sum(1 for p in pdv_list if (uid, p) in ctx.pdvs_with_material),
            "ef_jul": _pct(vis_plan, len(planned)),
            "cob_score_pct": _pct(len(buenos), len(relev)),
            # Completitud del censo promedio de la ruta (no relevados = 0).
            "completitud": round(mean(c[0] for c in comps)) if comps else 0,
            "completitud_esp": round(mean(c[1] for c in comps)) if comps else 0,
            "freq": "biweekly" if (r.FrequencyType or "").lower() == "biweekly" else "monthly",
            "score_dist": dist,
        }

        if with_products:
            prod_cob, precios_ruta = {}, {}
            for prod_name in all_prod_names:
                con = sum(1 for p in pdv_list if prod_name in ctx.works_by_pdv.get((uid, p), ()))
                # Denominador: PDVs con dato para ese producto (Sí o No), no
                # toda la ruta — "sin dato" no es "no lo trabaja". Sin dato en
                # ningún PDV la clave no se emite (la página lo lee como "—").
                if con:
                    known = sum(1 for p in pdv_list if prod_name in ctx.seen_by_pdv.get((uid, p), ()))
                    prod_cob[prod_name] = _pct(con, known)
                vals = [
                    ctx.latest[(uid, p, prod_name)][2]
                    for p in pdv_list
                    if (uid, p, prod_name) in ctx.latest and ctx.latest[(uid, p, prod_name)][2]
                ]
                if vals:
                    precios_ruta[prod_name] = {
                        "avg": round(mean(vals)), "min": round(min(vals)),
                        "max": round(max(vals)), "n": len(vals),
                    }
            row["prod_cob"] = prod_cob
            row["precios_ruta"] = precios_ruta

        rutas.append(row)

    rutas.sort(key=lambda r: -r["vis_pdvs_jul"])
    return {"rutas": rutas}


ROUTE_PRODUCT_KEYS = ("prod_cob", "precios_ruta")


def routes_without_products(routes: dict[str, Any]) -> dict[str, Any]:
    """El response de `build_routes(with_products=False)` a partir del completo:
    la única diferencia son las dos matrices por producto de cada ruta."""
    return {"rutas": [{k: v for k, v in r.items() if k not in ROUTE_PRODUCT_KEYS} for r in routes["rutas"]]}


def build_routes_and_pdvs(
    db: Session,
    user_ids: list[int],
    year: int,
    month: int,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
) -> dict[str, Any]:
    """`routes` (con productos) y `pdvs` del mismo scope con UNA sola carga de
    contexto. Las pantallas piden los dos recursos a la vez (Tablero TMR, Mi
    gestión) y cada uno cargaba por su cuenta el mismo contexto con el escaneo
    de cobertura — el doble de trabajo contra la base, y en paralelo."""
    periodo = resolve_periodo(year, month, date_from, date_to)
    ctx = load_context(db, user_ids, year, month, with_coverage=True, periodo=periodo)
    return {
        "routes": build_routes(db, user_ids, year, month, ctx=ctx),
        "pdvs": build_pdvs(db, user_ids, year, month, ctx=ctx),
    }


# ---------------------------------------------------------------------------
# GET /kpi/tmr/pdvs
# ---------------------------------------------------------------------------

def build_pdvs(
    db: Session,
    user_ids: list[int],
    year: int,
    month: int,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    ctx: Optional[TmrContext] = None,
) -> dict[str, Any]:
    """PDVs por vendedor con la matriz producto x PDV, más los quick wins."""
    if ctx is None:
        periodo = resolve_periodo(year, month, date_from, date_to)
        ctx = load_context(db, user_ids, year, month, with_coverage=True, periodo=periodo)
    espert_prods = sorted(ctx.catalog_own)

    tmr_pdvs: dict[str, list] = {}
    quick_wins = []
    for uid in ctx.user_ids:
        tname = ctx.name_of.get(uid, f"Usuario {uid}")
        rules = ctx.cov_rules_by_user.get(uid, {})
        rows = []
        for pdv_id in sorted(ctx.universe_by_user[uid]):
            p = ctx.pdv_by_id.get(pdv_id)
            if p is None:
                continue
            works = ctx.works_by_pdv.get((uid, pdv_id), set())
            seen = ctx.seen_by_pdv.get((uid, pdv_id), set())
            score = ctx.score_by_pdv.get((uid, pdv_id))
            nvis = ctx.visits_count_by_pdv.get((uid, pdv_id), 0)
            acts = sorted(ctx.actions_by_pdv.get((uid, pdv_id), ()))
            ruta = ctx.route_of_pdv.get((uid, pdv_id), "Sin ruta asignada")
            route_id = ctx.route_id_of_pdv.get((uid, pdv_id))
            comp, comp_esp = ctx.completitud(uid, pdv_id)
            rows.append({
                # `id`: para el drill al PDV desde Inteligencia (la página
                # estática lo ignora).
                "id": pdv_id,
                "n": p.Name,
                "loc": ctx.pdv_loc(p),
                "canal": ctx.pdv_channel(p),
                "vis": nvis,
                "ha": bool(acts),
                "at": acts,
                "vs": "Sí" if p.SellsLooseCigarettes
                      else ("No" if p.SellsLooseCigarettes is False else "Sin dato"),
                "score": score,
                # `pr`: 1 trabaja / 0 no trabaja / None no relevado, en el mismo
                # orden que `espert_prods` (la página lo indexa posicionalmente).
                "pr": [
                    1 if name in works else (0 if name in seen else None)
                    for name in espert_prods
                ],
                # Completitud del censo (% del catálogo con dato) y cuántos
                # productos Espert quedaron sin relevar.
                "comp": round(comp),
                "comp_esp": round(comp_esp),
                "sin_dato": len(ctx.catalog_own - seen),
                "ruta": ruta,
                # Banderas por PDV para el drill KPI → Ruta → PDVs ("Mi gestión"
                # mobile). Mismas fuentes que los agregados por ruta de
                # `build_routes` (planned_by_route / actions_by_pdv /
                # pdvs_with_material / SellsLooseCigarettes): cero queries extra.
                "route_id": route_id,
                "planned": bool(route_id is not None and pdv_id in ctx.planned_by_route.get(route_id, ())),
                "canje": "canje_sueltos" in acts,
                "promo": "promo" in acts,
                "material": (uid, pdv_id) in ctx.pdvs_with_material,
                "sells_loose": bool(p.SellsLooseCigarettes),
            })

            if score is not None and score not in GOOD_LABELS:
                missing = _missing_to_good(works, rules, seen)
                gaps = sum(int(m.split()[0].lstrip("+")) for m in missing) if missing else 0
                if missing and gaps <= QUICK_WIN_MAX_GAP:
                    quick_wins.append({
                        "n": p.Name, "loc": ctx.pdv_loc(p), "canal": ctx.pdv_channel(p),
                        "vis": nvis, "gaps": gaps, "missing": missing, "ruta": ruta,
                        "trade": tname, "zona": ctx.zone_of.get(uid, ""),
                    })
        tmr_pdvs[tname] = rows

    quick_wins.sort(key=lambda q: (q["gaps"], -q["vis"]))
    return {"tmr_pdvs": tmr_pdvs, "quick_wins": quick_wins, "espert_prods": espert_prods}


# ---------------------------------------------------------------------------
# GET /kpi/tmr/catalog
# ---------------------------------------------------------------------------

def build_catalog(
    db: Session,
    year: int,
    month: int,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
) -> dict[str, Any]:
    """Catálogo de productos + precio de referencia por producto.

    Los precios salen agregados en SQL (una query, una fila por producto) en vez
    de traer los relevamientos y promediar en Python. Ojo con la diferencia
    respecto de `precios_ruta`: acá entran TODOS los relevamientos del mes, no
    el último por (PDV, producto) — alcanza para lo que se usa, que es una línea
    de base contra la cual comparar el precio de una ruta."""
    products = db.query(Product).filter(Product.IsActive == True).all()  # noqa: E712
    fab_groups: dict[str, list[str]] = defaultdict(list)
    for p in products:
        fab_groups[p.Manufacturer or "Sin fabricante"].append(p.Name)
    for f in fab_groups:
        fab_groups[f].sort()

    periodo = resolve_periodo(year, month, date_from, date_to)
    dt_start, dt_end = periodo.dt_start, periodo.dt_end
    price_rows = (
        db.query(
            Product.Name,
            func.avg(VisitCoverage.Price),
            func.min(VisitCoverage.Price),
            func.max(VisitCoverage.Price),
            func.count(VisitCoverage.Price),
        )
        .join(VisitCoverage, VisitCoverage.ProductId == Product.ProductId)
        .join(Visit, Visit.VisitId == VisitCoverage.VisitId)
        .filter(
            VisitCoverage.Price.isnot(None),
            VisitCoverage.Price > 0,
            Visit.OpenedAt >= dt_start,
            Visit.OpenedAt < dt_end,
        )
        .group_by(Product.Name)
        .all()
    )
    return {
        "espert_prods": sorted(p.Name for p in products if p.IsOwn),
        "all_prods": sorted(p.Name for p in products),
        "prod_fab_groups": dict(fab_groups),
        "precios": {
            "prod": {
                name: {"avg": round(float(avg)), "min": round(float(mn)),
                       "max": round(float(mx)), "n": n}
                for name, avg, mn, mx, n in price_rows
            },
            "zona": {},
            "trade": {},
        },
    }
