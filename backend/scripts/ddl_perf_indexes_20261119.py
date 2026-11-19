"""DDL prod 2026-11-19: índices de performance (migración 0032_perf_indexes).

Medido en prod (S0) el 19/11/2026 — ver tasks/todo.md, "Puchi v1.1":
  1. ix_VisitCoverage_VisitId_cover: VisitCoverage(VisitId) INCLUDE (ProductId, Works,
     Price, Availability, CreatedAt). Las consultas de cobertura (censo de
     Inteligencia, vista gerencial, tablero TMR) leían la tabla entera (540 mil
     filas, con nombre de producto y categoría) porque el índice por VisitId no
     cubre las columnas que piden.
  2. ix_visit_userid_openedat: Visit(UserId, OpenedAt) INCLUDE (PdvId, Status). Es
     el más pedido por el DMV de índices faltantes (miles de seeks: app de campo,
     comportamiento, tablero). Existe en el modelo y en Alembic 0017, no en prod.
  3. ix_RouteDayPdv_PdvId: RouteDayPdv(PdvId) INCLUDE (ExecutionStatus). El cruce
     plan↔visita del tablero TMR entra por PdvId y la PK empieza por RouteDayId.

El 2 lleva INCLUDE que el modelo/Alembic 0017 no declaran (mismo nombre, más
columnas): es compatible, solo evita lecturas extra a la tabla.
Correr ESTE script antes de estampar/correr Alembic en prod: la migración 0032
saltea por nombre lo que ya exista (si no, crearía el índice sin ONLINE).

No toca datos ni borra nada: el índice viejo IX_VisitCoverage_VisitId queda (se
puede sacar más adelante, cuando se vea que nadie lo usa).

CUÁNDO: fuera del horario de campo. Cada CREATE lee la tabla entera y la base S0
queda al tope de CPU mientras dura (minutos). ONLINE = ON: no bloquea escrituras.
Credenciales: DATABASE_* del entorno o backend/.env. Idempotente (chequea sys.indexes).
Uso (desde backend/): python scripts/ddl_perf_indexes_20261119.py [--dry-run]
Rollback: DROP INDEX <nombre> ON <tabla>.
"""
import sys
import time
from pathlib import Path

import pymssql

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.config import settings

# (tabla, nombre índice, DDL)
INDEXES = [
    ("VisitCoverage", "ix_VisitCoverage_VisitId_cover",
     "CREATE INDEX ix_VisitCoverage_VisitId_cover ON VisitCoverage(VisitId) "
     "INCLUDE (ProductId, Works, Price, Availability, CreatedAt) WITH (ONLINE = ON)"),
    ("Visit", "ix_visit_userid_openedat",
     "CREATE INDEX ix_visit_userid_openedat ON Visit(UserId, OpenedAt) "
     "INCLUDE (PdvId, Status) WITH (ONLINE = ON)"),
    ("RouteDayPdv", "ix_RouteDayPdv_PdvId",
     "CREATE INDEX ix_RouteDayPdv_PdvId ON RouteDayPdv(PdvId) "
     "INCLUDE (ExecutionStatus) WITH (ONLINE = ON)"),
]


def main(dry_run: bool):
    if not (settings.database_user and settings.database_password):
        sys.exit("Faltan DATABASE_USER / DATABASE_PASSWORD (env o backend/.env)")
    conn = pymssql.connect(
        server=settings.database_server, user=settings.database_user,
        password=settings.database_password, database=settings.database_name,
        login_timeout=90, timeout=900, autocommit=True,  # ONLINE no corre dentro de una transacción
    )
    cur = conn.cursor()
    for table, ix, ddl in INDEXES:
        cur.execute(
            "SELECT COUNT(*) FROM sys.indexes WHERE object_id = OBJECT_ID(%s) AND name = %s", (table, ix),
        )
        if cur.fetchone()[0]:
            print(f"Índice {ix} ya existe — salto")
            continue
        if dry_run:
            print(f"[dry-run] {ddl}")
            continue
        t0 = time.time()
        cur.execute(ddl)
        print(f"Índice {ix} creado OK ({time.time() - t0:.0f} s)")
    conn.close()


if __name__ == "__main__":
    main(dry_run="--dry-run" in sys.argv)
