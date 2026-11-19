"""Días de ruta PRESTADOS: un `RouteDay` asignado desde el tablero a un trade que no
es el dueño de la ruta (decisión de Davor, 19-11-2026: "la visita es del que la hizo").

Por qué hace falta una marca explícita y no alcanza con comparar
`RouteDay.AssignedUserId != Route.AssignedUserId`: esa diferencia también aparece en
datos que NO son préstamos —

- rutas reasignadas (PATCH /routes/{id}, traspasos masivos): solo se reescriben los
  días FUTUROS planificados, así que los días pasados conservan al trade anterior;
- días que crea un activador con `start-today` sobre una campaña de su zona.

Si el KPI 2 (variable mensual) se guiara solo por esa diferencia, cambiarían los
números del mes en curso y de meses ya cerrados sin snapshot de todas las rutas
traspasadas. La marca hace que la regla nueva aplique SOLO a los días que el
tablero prestó a propósito.

Dónde vive la marca: una fila de `AppSetting` por día prestado
(`Key = "routeday_lent:<RouteDayId>"`, `Value = <UserId dueño de la ruta al prestar>`),
para no requerir DDL en producción. Es deliberadamente provisorio: lo correcto es una
columna `RouteDay.LentFromUserId INT NULL` (ver informe del 19-11); cuando exista,
solo cambia este módulo.

Regla efectiva (la aplican `lent_days_in_month` y los consumidores): un día cuenta
como prestado si tiene la marca Y hoy su trade sigue siendo distinto del dueño de la
ruta. Una marca que quedó vieja (el día volvió al dueño, o la ruta pasó al trade que
lo tenía prestado) no tiene ningún efecto.
"""
import re
from datetime import date

from sqlalchemy.orm import Session

from ..models.app_setting import AppSetting

LENT_PREFIX = "routeday_lent:"
_MEMO = "route_lending.lent_days"
_MEMO_MONTH = "route_lending.month:"
# Cualquier clave que el LIKE 'routeday_lent:%' de SQL pudiera traer: `_` es comodín de un
# carácter y la collation de producción no distingue mayúsculas ("routeday-lent:7",
# "ROUTEDAY_LENT:7"...). Todas quedan reservadas aunque el lector solo acepte la exacta.
_RESERVED = re.compile(r"^routeday.lent:", re.DOTALL)
_EXACT = re.compile(r"^routeday_lent:([1-9][0-9]*)$")


def is_reserved_setting_key(key: str) -> bool:
    """Las marcas no se leen ni se escriben por la API genérica de /settings: mueven el KPI
    (variable mensual) de un trade a otro. Solo las escribe este módulo."""
    return bool(_RESERVED.match((key or "").casefold()))


def _forget(db: Session) -> None:
    for k in [k for k in db.info if k == _MEMO or (isinstance(k, str) and k.startswith(_MEMO_MONTH))]:
        db.info.pop(k, None)


# ── Almacenamiento (lo único que cambia el día que exista RouteDay.LentFromUserId) ──

def lent_day_owners(db: Session) -> dict[int, int | None]:
    """`{RouteDayId: UserId dueño de la ruta cuando se prestó}` de todos los días marcados.

    Solo cuentan las claves EXACTAS `routeday_lent:<entero>` (se filtra en Python: el LIKE
    es apenas un prefiltro). Memoizado por sesión de SQLAlchemy (una request); `mark_lent`
    / `clear_lent` invalidan el memo."""
    memo = db.info.get(_MEMO)
    if memo is not None:
        return memo
    out: dict[int, int | None] = {}
    rows = db.query(AppSetting.Key, AppSetting.Value).filter(AppSetting.Key.like("routeday\\_lent:%", escape="\\")).all()
    for key, value in rows:
        m = _EXACT.match(key or "")
        if not m:
            continue
        out[int(m.group(1))] = int(value) if (value or "").isdigit() else None
    db.info[_MEMO] = out
    return out


def mark_lent(db: Session, route_day_id: int, owner_user_id: int | None) -> None:
    key = f"{LENT_PREFIX}{int(route_day_id)}"
    value = str(owner_user_id) if owner_user_id is not None else "-"
    row = db.query(AppSetting).filter(AppSetting.Key == key).first()
    if row:
        row.Value = value
    else:
        db.add(AppSetting(Key=key, Value=value, Description="Día de ruta prestado (tablero de rutas)"))
    _forget(db)
    prune_orphans(db)


def clear_lent(db: Session, route_day_ids) -> None:
    keys = [f"{LENT_PREFIX}{int(i)}" for i in route_day_ids]
    for i in range(0, len(keys), 500):
        db.query(AppSetting).filter(AppSetting.Key.in_(keys[i:i + 500])).delete(synchronize_session=False)
    if keys:
        _forget(db)


def prune_orphans(db: Session) -> int:
    """Borra las marcas cuyo `RouteDay` ya no existe (rutas borradas por cascada, etc.).
    Barato y oportunista: corre cada vez que se presta un día."""
    from ..models.route import RouteDay

    db.flush()
    ids = list(lent_day_owners(db))
    alive: set[int] = set()
    for i in range(0, len(ids), 900):
        alive |= {r[0] for r in db.query(RouteDay.RouteDayId).filter(RouteDay.RouteDayId.in_(ids[i:i + 900])).all()}
    gone = [i for i in ids if i not in alive]
    if gone:
        clear_lent(db, gone)
    return len(gone)


# ── Reglas ──

def set_lent_on_assign(db: Session, route_day_id: int, day_user_id: int, route_owner_id: int | None) -> bool:
    """Llamar SOLO cuando un pedido asigna el día a un trade (alta, o cambio de trade): marca
    el día si el trade no es el dueño de la ruta y saca la marca si lo es. Un cambio de fecha
    solo no pasa por acá: no convierte en "prestado" un día que ya estaba a nombre de otro por
    un traspaso viejo. Devuelve True si el día queda prestado."""
    lent = route_owner_id is not None and day_user_id != route_owner_id
    if lent:
        mark_lent(db, route_day_id, route_owner_id)
    elif route_day_id in lent_day_owners(db):
        clear_lent(db, [route_day_id])
    return lent


def lent_days_in_month(db: Session, start: date, end: date) -> list:
    """Días PRESTADOS efectivos con `start <= WorkDate < end`: tienen marca, su trade sigue
    siendo distinto del dueño de la ruta, y la ruta es foco, vigente y no de campaña.
    Filas `(RouteDayId, WorkDate, RouteId, day_user_id, owner_user_id)`.

    Única fuente para el motor de KPIs, /kpi/route-summary y el tablero TMR. Busca los
    `RouteDay` por id de marca (no recorre el mes) y se memoiza por sesión y rango."""
    key = f"{_MEMO_MONTH}{start.isoformat()}:{end.isoformat()}"
    memo = db.info.get(key)
    if memo is not None:
        return memo
    from ..models.route import ROUTE_CAMPAIGN, Route, RouteDay, route_is_live
    from sqlalchemy import or_

    ids = list(lent_day_owners(db))
    rows: list = []
    for i in range(0, len(ids), 900):
        rows += [
            tuple(r) for r in
            db.query(RouteDay.RouteDayId, RouteDay.WorkDate, RouteDay.RouteId, RouteDay.AssignedUserId, Route.AssignedUserId)
            .join(Route, Route.RouteId == RouteDay.RouteId)
            .filter(
                RouteDay.RouteDayId.in_(ids[i:i + 900]),
                RouteDay.WorkDate >= start, RouteDay.WorkDate < end,
                Route.IsFocus == True, route_is_live(),  # noqa: E712
                or_(Route.RouteType.is_(None), Route.RouteType != ROUTE_CAMPAIGN),
                Route.AssignedUserId.isnot(None),
                Route.AssignedUserId != RouteDay.AssignedUserId,
            )
            .all()
        ]
    db.info[key] = rows
    return rows


def return_future_lent_days(db: Session, holder_user_id: int, today: date) -> int:
    """El trade `holder_user_id` deja de estar disponible (baja, desactivación, traspaso de
    su cartera): los días que tenía PRESTADOS de hoy en adelante vuelven al dueño de la ruta.
    Si el dueño ya tiene su propio día esa fecha en esa ruta, el prestado sobra y se borra
    (si ya tiene visitas no se toca). Los días pasados quedan como historia."""
    from ..models.route import Route, RouteDay, RouteDayPdv
    from ..models.visit import Visit

    marks = lent_day_owners(db)
    if not marks:
        return 0
    ids = list(marks)
    days: list = []
    for i in range(0, len(ids), 900):
        days += (
            db.query(RouteDay, Route.AssignedUserId)
            .join(Route, Route.RouteId == RouteDay.RouteId)
            .filter(RouteDay.RouteDayId.in_(ids[i:i + 900]), RouteDay.AssignedUserId == holder_user_id, RouteDay.WorkDate >= today)
            .all()
        )
    n = 0
    for rd, owner in days:
        if owner is None or owner == holder_user_id:
            clear_lent(db, [rd.RouteDayId])
            continue
        if db.query(Visit.VisitId).filter(Visit.RouteDayId == rd.RouteDayId).first():
            continue  # ya se trabajó: es historia de quien lo hizo
        twin = db.query(RouteDay.RouteDayId).filter(
            RouteDay.RouteId == rd.RouteId, RouteDay.WorkDate == rd.WorkDate,
            RouteDay.AssignedUserId == owner, RouteDay.RouteDayId != rd.RouteDayId,
        ).first()
        clear_lent(db, [rd.RouteDayId])
        if twin:
            db.query(RouteDayPdv).filter(RouteDayPdv.RouteDayId == rd.RouteDayId).delete(synchronize_session=False)
            db.delete(rd)
        else:
            rd.AssignedUserId = owner
        n += 1
    return n
