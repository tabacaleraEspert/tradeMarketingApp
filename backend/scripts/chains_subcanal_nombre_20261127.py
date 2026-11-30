"""Datos 2026-11-27: el subcanal de un PDV de cadena vuelve a ser el NOMBRE de la cadena.

Contexto: migrate_chains_20261119 (corrida en prod el 26/11) puso a los PDVs de cadena en
subcanales de tamaño (Chica / Mediana / Grande) y desactivó los 41 subcanales con nombre
de cadena. Pedido de Rodrigo (27/11): el subcanal es el nombre de la cadena, y el
comentario del subcanal (Description) es la geografía que usan los trades para no
equivocarse. Chain queda como entidad interna (key account, reportes).

Requiere el backend nuevo (services/chains.py con chain_subchannels /
ensure_chain_subchannel / sync_chain_subchannel) DEPLOYADO antes: el backend viejo
re-deriva el tamaño al editar un PDV de cadena.

Qué hace (UNA transacción; sin --commit no escribe nada):
  1. Reactiva los subcanales que desactivó la migración del 26/11 (del backup).
  2. PDVs de cadenas Kind='cadena': si su subcanal ORIGINAL (antes del 26/11, del backup)
     es uno de los subcanales de su cadena (nombre o alias), vuelve a ese — así se
     conserva la distinción "Tomyshop" / "Tommy's shop" (geografía).
  3. Cada cadena activa: asegura su subcanal (crea uno con el nombre de la cadena si no
     tenía: K24, Cartu7-24, Deli moon, DIGUO, La Piñata) y alinea el resto de sus PDVs.
  4. Desactiva Chica / Mediana / Grande (creados el 26/11) si ningún PDV los usa.
Backup JSON del estado previo + AuditEvent. Rollback: --rollback <backup> [--commit].

Uso (desde backend/): python scripts/chains_subcanal_nombre_20261127.py [--commit] [--yes]
       python scripts/chains_subcanal_nombre_20261127.py --rollback <backup.json> [--commit] [--yes]
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import chains_ops_20261119 as ops  # noqa: E402

SOURCE = "chains_subcanal_nombre_20261127"
MIGRATION_BACKUP = HERE / "backup_migrate_chains_20261126_144050.json"


def apply(db, mig: dict) -> dict:
    from app.models import PDV, SubChannel
    from app.models.audit import AuditEvent
    from app.models.chain import Chain
    from app.services import chains as svc

    ch22 = mig["ids"]["chain_channel"]
    orig_sub = {p["PdvId"]: p["SubChannelId"] for p in mig["pdvs"]}
    size_subs = list(mig["subchannels_created"])

    subs_before = {s.SubChannelId: s.IsActive for s in db.query(SubChannel).filter(SubChannel.ChannelId == ch22).all()}
    chains = (db.query(Chain).filter(Chain.Kind == svc.KIND_CADENA, Chain.IsActive == True)  # noqa: E712
              .order_by(Chain.Name).all())
    chain_ids = [c.ChainId for c in chains]
    pdvs = db.query(PDV).filter(PDV.ChainId.in_(chain_ids)).all() if chain_ids else []
    pdv_before = {p.PdvId: p.SubChannelId for p in pdvs}

    # 1. reactivar subcanales con nombre de cadena
    reactivated = []
    for sid in mig["subchannels_deactivated"]:
        sc = db.query(SubChannel).filter(SubChannel.SubChannelId == sid).first()
        if sc is not None and not sc.IsActive:
            sc.IsActive = True
            reactivated.append(sid)
    db.flush()

    # 2. volver al subcanal original cuando es de la cadena
    by_chain = {c.ChainId: c for c in chains}
    restored = 0
    for p in pdvs:
        o = orig_sub.get(p.PdvId)
        if o is None:
            continue
        own = {s.SubChannelId for s in svc.chain_subchannels(db, by_chain[p.ChainId])}
        if o in own and p.SubChannelId != o:
            p.SubChannelId = o
            restored += 1
    db.flush()

    # 3. asegurar subcanal por cadena y alinear el resto
    created_subs, aligned, per_chain = [], 0, []
    for c in chains:
        had = {s.SubChannelId for s in svc.chain_subchannels(db, c)}
        canon = svc.ensure_chain_subchannel(db, c)
        db.flush()
        if canon.SubChannelId not in had and canon.SubChannelId not in subs_before:
            created_subs.append(canon.SubChannelId)
        aligned += svc.sync_chain_subchannel(db, c, None) or 0
        db.flush()
        subs = svc.chain_subchannels(db, c)
        n = db.query(PDV).filter(PDV.ChainId == c.ChainId, PDV.IsActive == True).count()  # noqa: E712
        per_chain.append((c.Name, c.IsKeyAccount, n, [(s.Name, (s.Description or "").strip()) for s in subs if s.IsActive]))

    # 4. apagar los de tamaño
    size_off, size_kept = [], []
    for sid in size_subs:
        left = db.query(PDV.PdvId).filter(PDV.SubChannelId == sid).count()
        if left:
            size_kept.append((sid, left))
        else:
            db.query(SubChannel).filter(SubChannel.SubChannelId == sid).update({SubChannel.IsActive: False})
            size_off.append(sid)
    db.flush()
    # sync usa UPDATE masivo (synchronize_session=False): sin esto los PDV ya cargados
    # en la sesión muestran el SubChannelId viejo y la verificación da falsos negativos
    db.expire_all()

    # verificación
    bad = []
    for c in chains:
        own = {s.SubChannelId for s in svc.chain_subchannels(db, c)}
        bad += [p.PdvId for p in db.query(PDV).filter(PDV.ChainId == c.ChainId).all() if p.SubChannelId not in own]
    changed = {pid: (pdv_before[pid], sub) for pid, sub in
               ((p.PdvId, p.SubChannelId) for p in db.query(PDV).filter(PDV.PdvId.in_(list(pdv_before))).all())
               if pdv_before[pid] != sub} if pdv_before else {}

    db.add(AuditEvent(UserId=None, Entity="Chain", EntityId="0", Action="CHAIN_SUBCH_NAME", PayloadJson=json.dumps({
        "source": SOURCE, "pdvsChanged": len(changed), "reactivated": reactivated,
        "createdSubchannels": created_subs, "sizeOff": size_off,
    }, ensure_ascii=False)))
    db.flush()
    return {
        "backup": {"script": SOURCE, "created": datetime.now(timezone.utc).isoformat(), "channel": ch22,
                   "pdvs": {str(k): v[0] for k, v in changed.items()},
                   "subchannels_isactive_before": {str(k): v for k, v in subs_before.items()},
                   "subchannels_created": created_subs},
        "reactivated": reactivated, "restored": restored, "aligned": aligned, "created_subs": created_subs,
        "changed": len(changed), "size_off": size_off, "size_kept": size_kept, "bad": bad, "per_chain": per_chain,
    }


def rollback(db, bk: dict) -> dict:
    from app.models import PDV, SubChannel
    from app.models.audit import AuditEvent
    n = 0
    for pid, sub in bk["pdvs"].items():
        n += db.query(PDV).filter(PDV.PdvId == int(pid)).update({PDV.SubChannelId: sub}, synchronize_session=False)
    for sid, active in bk["subchannels_isactive_before"].items():
        db.query(SubChannel).filter(SubChannel.SubChannelId == int(sid)).update({SubChannel.IsActive: active})
    for sid in bk["subchannels_created"]:
        db.query(SubChannel).filter(SubChannel.SubChannelId == sid).update({SubChannel.IsActive: False})
    db.add(AuditEvent(UserId=None, Entity="Chain", EntityId="0", Action="CHAIN_SUBCH_ROLLBK",
                      PayloadJson=json.dumps({"source": SOURCE, "pdvs": n}, ensure_ascii=False)))
    db.flush()
    return {"pdvs": n}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--commit", action="store_true")
    ap.add_argument("--yes", action="store_true")
    ap.add_argument("--rollback", metavar="BACKUP")
    args = ap.parse_args(argv)

    target = ops.resolve_target_or_exit("COMMIT (escribe)" if args.commit else "DRY-RUN (no escribe nada)")
    if args.commit:
        ops.confirm_or_exit(target, args.yes, "revertir" if args.rollback else "poner subcanal = nombre de cadena")

    from app.database import SessionLocal
    db = SessionLocal()
    try:
        ops.set_lock_timeout(db)
        if args.rollback:
            r = rollback(db, json.loads(Path(args.rollback).read_text()))
            print(f"Rollback: {r['pdvs']} PDVs restaurados")
        else:
            r = apply(db, json.loads(MIGRATION_BACKUP.read_text()))
            print(f"\nSubcanales reactivados: {len(r['reactivated'])} · creados (cadenas sin subcanal): {len(r['created_subs'])}")
            print(f"PDVs vueltos a su subcanal original: {r['restored']} · alineados al de su cadena: {r['aligned']} · "
                  f"total PDVs cambiados: {r['changed']}")
            print(f"Chica/Mediana/Grande desactivados: {len(r['size_off'])} · conservados (con PDVs): {r['size_kept'] or 'ninguno'}")
            print(f"\n{'Cadena':30} {'KA':3} {'PDVs':>5}  subcanal(es) · comentario")
            for name, ka, n, subs in r["per_chain"]:
                desc = " | ".join(f"{s}{' · ' + d if d else ''}" for s, d in subs) or "—"
                print(f"{name[:30]:30} {'sí' if ka else '':3} {n:>5}  {desc}")
            print(f"\nVerificación: PDVs de cadena con subcanal ajeno a su cadena: {len(r['bad'])} {r['bad'][:20] or ''}")
            if args.commit:
                out = HERE / f"backup_{SOURCE}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
                out.write_text(json.dumps(r["backup"], ensure_ascii=False, indent=1))
                print(f"Backup: {out}\nRollback: python scripts/{SOURCE}.py --rollback {out} --commit --yes")
        if args.commit:
            db.commit()
            print("\nCOMMIT OK")
        else:
            db.rollback()
            print("\nDRY-RUN: no se escribió nada.")
        return 0
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
