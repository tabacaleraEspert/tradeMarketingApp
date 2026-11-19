"""Índices de performance: cobertura cubierta y cruce plan↔visita por PDV.

- ix_VisitCoverage_VisitId_cover: VisitCoverage(VisitId) con las columnas que piden
  las consultas de cobertura (censo de Inteligencia, vista gerencial, tablero TMR),
  para que no lean la tabla entera.
- ix_RouteDayPdv_PdvId: RouteDayPdv(PdvId) + ExecutionStatus, para el cruce
  plan↔visita del tablero TMR (la PK empieza por RouteDayId).

`ix_visit_userid_openedat` ya viene de 0017. Prod no está trackeado por Alembic:
ahí se aplica con scripts/ddl_perf_indexes_20261119.py (que además crea ese).
`INCLUDE` es de SQL Server; en SQLite se crea el índice sin columnas incluidas.

Revision ID: 0032_perf_indexes
Revises: 0031_routeday_unique
"""
import sqlalchemy as sa
from alembic import op

revision = "0032_perf_indexes"
down_revision = "0031_routeday_unique"
branch_labels = None
depends_on = None

INDEXES = (
    ("VisitCoverage", "ix_VisitCoverage_VisitId_cover", ["VisitId"],
     ["ProductId", "Works", "Price", "Availability", "CreatedAt"]),
    ("RouteDayPdv", "ix_RouteDayPdv_PdvId", ["PdvId"], ["ExecutionStatus"]),
)


def _has_index(bind, table: str, name: str) -> bool:
    insp = sa.inspect(bind)
    return insp.has_table(table) and any(i["name"] == name for i in insp.get_indexes(table))


def upgrade():
    bind = op.get_bind()
    for table, name, columns, include in INDEXES:
        if not sa.inspect(bind).has_table(table) or _has_index(bind, table, name):
            continue
        op.create_index(name, table, columns, mssql_include=include)


def downgrade():
    bind = op.get_bind()
    for table, name, _columns, _include in INDEXES:
        if _has_index(bind, table, name):
            op.drop_index(name, table_name=table)
