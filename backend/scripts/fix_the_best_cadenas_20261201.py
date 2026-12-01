"""01/12/2026 — PDVs 'The Best' para el Día 2 de cadenas de Martín (ruta 411, pedido de Santiago).

1. #10728 (Cnel. Niceto Vega 4798) → ruta 411 + cadena The Best (30).
2. #9758 (The Best - paraguay 2400, original) → de la ruta 416 a la 411.
3. #10745 (Paraguay 2400 dado de alta el 25/11) → duplicado exacto de #9758: se desactiva.

Usa move_pdv_to_route (misma lógica + auditoría que Gestión PDV). Backup JSON antes.
Uso: DATABASE_* de prod en el entorno; `python scripts/fix_the_best_cadenas_20261201.py [--apply]`.
"""
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.database import SessionLocal  # noqa: E402
from app.models import PDV, RouteDay, RouteDayPdv, RoutePdv, User  # noqa: E402
from app.models import AuditEvent  # noqa: E402
from app.routers.routes import PdvRouteMove, move_pdv_to_route, _today_ar  # noqa: E402

ADMIN_EMAIL = "davor@tabacaleraespert.com"
ROUTES = (411, 416)
NICETO, PARAGUAY, DUP, CHAIN_THE_BEST, DIA2, DIA7 = 10728, 9758, 10745, 30, 411, 416


def snapshot(db):
    today = _today_ar()
    day_ids = [d.RouteDayId for d in db.query(RouteDay).filter(RouteDay.RouteId.in_(ROUTES), RouteDay.WorkDate >= today)]
    return {
        "RoutePdv": [{c: getattr(r, c) for c in ("RouteId", "PdvId", "SortOrder", "Priority")}
                     for r in db.query(RoutePdv).filter(RoutePdv.RouteId.in_(ROUTES))],
        "RouteDayPdv": [{c: getattr(r, c) for c in ("RouteDayId", "PdvId", "PlannedOrder", "Priority", "ExecutionStatus")}
                        for r in db.query(RouteDayPdv).filter(RouteDayPdv.RouteDayId.in_(day_ids))] if day_ids else [],
        "PDV": [{c: getattr(p, c) for c in ("PdvId", "Name", "IsActive", "AssignedUserId", "ChainId")}
                for p in db.query(PDV).filter(PDV.PdvId.in_((NICETO, PARAGUAY, DUP)))],
    }


def main(apply: bool):
    db = SessionLocal()
    try:
        admin = db.query(User).filter(User.Email == ADMIN_EMAIL).one()
        before = snapshot(db)
        print(json.dumps(before["PDV"], default=str, indent=1))
        if db.query(RoutePdv).filter(RoutePdv.PdvId == DUP).count():
            raise SystemExit(f"#{DUP} está en alguna ruta — revisar antes de desactivar")
        if not apply:
            print("dry-run: nada escrito (usar --apply)")
            return
        out = Path(__file__).parent / f"backup_fix_the_best_{datetime.now():%Y%m%d_%H%M%S}.json"
        out.write_text(json.dumps(before, default=str, indent=1, ensure_ascii=False))
        print("backup:", out)

        print(move_pdv_to_route(PdvRouteMove(pdv_id=NICETO, to_route_id=DIA2), current_user=admin, db=db))
        print(move_pdv_to_route(PdvRouteMove(pdv_id=PARAGUAY, to_route_id=DIA2, from_route_id=DIA7), current_user=admin, db=db))

        niceto, dup = db.get(PDV, NICETO), db.get(PDV, DUP)
        for pdv, field, new, why in ((niceto, "ChainId", CHAIN_THE_BEST, "cadena The Best"),
                                     (dup, "IsActive", False, f"duplicado de #{PARAGUAY}")):
            old = getattr(pdv, field)
            setattr(pdv, field, new)
            db.add(AuditEvent(UserId=admin.UserId, Entity="PDV", EntityId=str(pdv.PdvId), Action="PDV_UPDATE",
                              PayloadJson=json.dumps({field: {"antes": old, "despues": new}, "motivo": why,
                                                      "script": "fix_the_best_cadenas_20261201"}, default=str)))
        db.commit()
        print(json.dumps(snapshot(db)["PDV"], default=str, indent=1))
    finally:
        db.close()


if __name__ == "__main__":
    main("--apply" in sys.argv)
