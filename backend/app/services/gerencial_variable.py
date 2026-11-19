"""Vista gerencial: variable mensual del equipo (mes en curso).

    GET /intelligence/gerencial/variable

No recalcula nada por su cuenta: cada fila es `kpi_engine.compute_kpis`, el
mismo número que ve el TM Rep en "Mis objetivos" y el Tablero TMR. Las reglas
del variable viven solo en el motor.

El motor está escrito por usuario (~25 consultas cada uno). Para todo el equipo
son varios cientos contra una base chica, así que el router calcula de a tandas
con tope de tiempo, guarda cada fila en el cache compartido y le avisa al front
cuántas faltan (`pendientes`); el front vuelve a pedir hasta completar.
"""
from __future__ import annotations

from typing import Any, Optional

from sqlalchemy.orm import Session

from . import kpi_engine as E
from .gerencial import Base


def current_month() -> tuple[int, int]:
    today = E._business_today()
    return today.year, today.month


def rep_ids_in_scope(base: Base, zone_id: Optional[int], user_id: Optional[int]) -> list[int]:
    """TM Reps del filtro (con rep, manda el rep), ordenados por nombre."""
    if user_id is not None:
        zone_id = None
    ids = [
        uid for uid in base.rep_ids()
        if (user_id is None or uid == user_id)
        and (zone_id is None or base.user_zone.get(uid) == zone_id)
    ]
    return sorted(ids, key=lambda uid: (base.user_name.get(uid, ""), uid))


def compute_row(db: Session, user_id: int, year: int, month: int) -> dict[str, Any]:
    """Los 5 KPIs de un rep, tal cual los da el motor. Sin datos de `Base`
    (nombre, área): eso se agrega al responder, para no cachearlo viejo."""
    r = E.compute_kpis(db, user_id, year, month)
    return {
        "partial": r.partial,
        "day": r.day,
        "daysInMonth": r.days_in_month,
        "variable": r.variable_total,
        "configWarning": r.config_warning,
        "kpis": [
            {
                "key": k.key, "name": k.name, "actual": k.actual, "target": k.target,
                "weight": k.weight, "achieved": k.achieved,
                "numerator": k.numerator, "denominator": k.denominator,
            }
            for k in r.kpis
        ],
    }


def build_variable(
    base: Base, year: int, month: int, rows: dict[int, dict[str, Any]], pending: int,
) -> dict[str, Any]:
    """`rows`: uid -> fila ya calculada. Un rep sin universo (todos los
    denominadores en 0) no tiene variable que mostrar y se deja afuera."""
    reps = []
    errores = [base.user_name.get(uid, f"Usuario {uid}") for uid, row in rows.items() if row.get("error")]
    for uid, row in rows.items():
        if row.get("error") or not any(k["denominator"] for k in row["kpis"]):
            continue
        reps.append({
            "id": uid,
            "nombre": base.user_name.get(uid, f"Usuario {uid}"),
            "zoneId": base.user_zone.get(uid),
            "area": base.zone_label(base.user_zone.get(uid)),
            **row,
        })
    reps.sort(key=lambda r: (-r["variable"], r["nombre"]))
    sample = next((r for r in rows.values() if not r.get("error")), None)
    return {
        "year": year,
        "month": month,
        "day": sample["day"] if sample else None,
        "daysInMonth": sample["daysInMonth"] if sample else None,
        "pendientes": pending,
        "errores": sorted(errores),  # TM Reps cuyo cálculo falló (no frenan al resto)
        "reps": reps,
    }
