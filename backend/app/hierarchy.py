"""
Jerarquía organizacional.

El modelo es un árbol flexible via `User.ManagerUserId` (FK a otro User).
Un usuario puede tener N descendientes directos, pero sólo 1 manager directo.
La cadena puede saltarse niveles (un TM Rep puede reportar directo a un Territory
Manager si no hay Ejecutivo intermedio).

Uso típico:

    # "¿Qué usuarios están debajo de X?" (para filtrar reportes por sub-árbol)
    subordinate_ids = get_all_subordinate_ids(db, manager_user_id)

    # "¿X puede ver los datos de Y?" (chequeo de permisos por jerarquía)
    if user_id in get_all_subordinate_ids(db, current_user.UserId) or user_id == current_user.UserId:
        # OK
"""
from sqlalchemy.orm import Session

from .models import User as UserModel


def get_direct_subordinates(db: Session, manager_id: int) -> list[UserModel]:
    """Usuarios cuyo ManagerUserId apunta directamente a `manager_id`."""
    return db.query(UserModel).filter(UserModel.ManagerUserId == manager_id).all()


def get_all_subordinate_ids(db: Session, manager_id: int) -> set[int]:
    """Todos los UserId del sub-árbol (recursivo) debajo de `manager_id`, sin incluirlo.

    Implementación: BFS iterativo en Python. Para piloto con 6-20 usuarios es más
    que suficiente. Si en el futuro la jerarquía crece a miles, migrar a una CTE
    recursiva (`WITH RECURSIVE`) nativa de la DB.
    """
    result: set[int] = set()
    # Pre-cargamos TODOS los usuarios activos en un dict {manager_id: [user_id, ...]}
    # para no hacer N queries. Para piloto es despreciable.
    all_users = db.query(UserModel.UserId, UserModel.ManagerUserId).all()
    children_by_manager: dict[int, list[int]] = {}
    for uid, mid in all_users:
        if mid is not None:
            children_by_manager.setdefault(mid, []).append(uid)

    # BFS
    frontier = [manager_id]
    while frontier:
        next_frontier: list[int] = []
        for current_id in frontier:
            children = children_by_manager.get(current_id, [])
            for child_id in children:
                if child_id not in result:
                    result.add(child_id)
                    next_frontier.append(child_id)
        frontier = next_frontier

    return result


def get_visible_user_ids(db: Session, current_user: UserModel, role_name: str) -> set[int] | None:
    """Conjunto de UserIds cuyos datos puede ver `current_user` según su rol.

    - admin → None (sin restricciones: ve todo)
    - territory_manager / ejecutivo / supervisor → su sub-árbol + él mismo
    - vendedor (tm rep) → sólo él mismo
    - cualquier otro → sólo él mismo (fail-safe)

    Devolver None significa "sin filtro" (visibilidad total).
    """
    role = (role_name or "").lower()
    if role == "admin":
        return None
    if role in {"regional_manager", "territory_manager", "ejecutivo", "supervisor"}:
        subs = get_all_subordinate_ids(db, current_user.UserId)
        subs.add(current_user.UserId)
        return subs
    # vendedor / default
    return {current_user.UserId}


def is_in_subtree_of(db: Session, manager_id: int, target_user_id: int) -> bool:
    """True si target_user_id es manager_id o está en su sub-árbol."""
    if manager_id == target_user_id:
        return True
    return target_user_id in get_all_subordinate_ids(db, manager_id)


def visible_user_ids(db: Session, current_user: UserModel) -> set[int] | None:
    """Igual que get_visible_user_ids pero resolviendo el rol automáticamente.

    Devuelve None si el usuario ve todo (admin), o el set de UserIds visibles
    (sub-árbol + uno mismo) para managers, o {self} para vendedores. Este es el
    wrapper que deberían usar los endpoints (ahorra resolver el rol a mano).
    """
    from .auth import get_user_role
    role = get_user_role(db, current_user.UserId)
    return get_visible_user_ids(db, current_user, role)


LENT_HISTORY_DAYS = 90
"""Ventana hacia atrás en la que el trade que trabajó un día prestado sigue viendo los PDVs
que visitó ese día (alcanza para el mes en curso y el cierre del anterior)."""


def visible_pdv_ids(db: Session, current_user: UserModel) -> set[int] | None:
    """PdvIds que current_user puede ver según la jerarquía.

    - admin → None (sin filtro: ve todos los PDVs).
    - resto → PDVs cuyo AssignedUserId está en el sub-árbol visible, MÁS los
      PDVs que están en alguna ruta asignada a un usuario del sub-árbol, MÁS los de
      días de ruta que un usuario visible tiene a su nombre sin ser el dueño de la
      ruta (día PRESTADO desde el tablero): de hoy en adelante, para poder trabajarlo;
      y los ya pasados solo donde ese usuario cargó visitas (su propio historial).

    Los PDVs huérfanos (sin trade asignado y sin ruta de un usuario visible)
    NO los ve un manager: quedan solo para admins. Esta es la lógica unificada
    que reemplaza al viejo _visible_pdv_ids (que dejaba ver todo a regional_manager
    y solo expandía a reportes directos, sin contemplar ejecutivos).
    """
    visible_users = visible_user_ids(db, current_user)
    if visible_users is None:
        return None

    from .models import PDV as PDVModel
    from .models.route import Route as RouteModel, RoutePdv as RoutePdvModel, route_is_live

    ids: set[int] = set()
    # PDVs asignados directamente a usuarios visibles
    for row in db.query(PDVModel.PdvId).filter(PDVModel.AssignedUserId.in_(visible_users)).all():
        ids.add(row[0])
    # PDVs en rutas vigentes asignadas a usuarios visibles (incluye rutas de campaña:
    # el trade de la campaña ve PDVs de otro dueño mientras dure; vencida, deja de verlos).
    route_rows = (
        db.query(RoutePdvModel.PdvId)
        .join(RouteModel, RoutePdvModel.RouteId == RouteModel.RouteId)
        .filter(RouteModel.AssignedUserId.in_(visible_users), route_is_live())
        .all()
    )
    for row in route_rows:
        ids.add(row[0])

    # Días de HOY EN ADELANTE a nombre de un usuario visible en rutas vigentes de OTRO dueño
    # (prestados desde el tablero; también el día que abre un activador con start-today).
    # Los días propios ya entran por la ruta, así que esto suele devolver 0 filas.
    from datetime import timedelta
    from .models.route import RouteDay as RouteDayModel, RouteDayPdv as RouteDayPdvModel, today_ar
    from sqlalchemy import or_

    today = today_ar()
    other_owner = or_(RouteModel.AssignedUserId.is_(None), RouteModel.AssignedUserId != RouteDayModel.AssignedUserId)
    for row in (
        db.query(RouteDayPdvModel.PdvId)
        .join(RouteDayModel, RouteDayModel.RouteDayId == RouteDayPdvModel.RouteDayId)
        .join(RouteModel, RouteModel.RouteId == RouteDayModel.RouteId)
        .filter(RouteDayModel.WorkDate >= today, RouteDayModel.AssignedUserId.in_(visible_users), other_owner, route_is_live())
        .all()
    ):
        ids.add(row[0])

    # Días PRESTADOS que ya pasaron (últimos LENT_HISTORY_DAYS): quien los trabajó sigue
    # viendo los PDVs donde cargó visitas. Sin marcas de préstamo no se consulta nada; con
    # marcas, se buscan por (fecha, trade) —índice— y la marca se cruza en memoria, así el
    # IN de visitas queda acotado a los días prestados de estos usuarios.
    from .services.route_lending import lent_day_owners

    marks = lent_day_owners(db)
    if marks:
        past_lent = [
            rd_id for (rd_id,) in
            db.query(RouteDayModel.RouteDayId)
            .join(RouteModel, RouteModel.RouteId == RouteDayModel.RouteId)
            .filter(
                RouteDayModel.WorkDate < today, RouteDayModel.WorkDate >= today - timedelta(days=LENT_HISTORY_DAYS),
                RouteDayModel.AssignedUserId.in_(visible_users), other_owner,
            )
            .all()
            if rd_id in marks
        ]
        if past_lent:
            from .models.visit import Visit as VisitModel

            for i in range(0, len(past_lent), 900):
                for row in (
                    db.query(VisitModel.PdvId)
                    .join(RouteDayModel, RouteDayModel.RouteDayId == VisitModel.RouteDayId)
                    .filter(VisitModel.RouteDayId.in_(past_lent[i:i + 900]), VisitModel.UserId == RouteDayModel.AssignedUserId)
                    .distinct()
                    .all()
                ):
                    ids.add(row[0])
    return ids
