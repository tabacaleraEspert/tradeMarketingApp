"""Vista gerencial: lo que sale del ÚLTIMO CENSO de cada PDV.

    GET /intelligence/gerencial/censo
        marcas          cobertura Espert y por familia, por área
        producto        cobertura, quiebre y precio por marca y por SKU
        coberturaReps   cobertura por familia sobre la cartera de cada TM Rep
        categorizacion  PDVs por categoría (No cuenta … Excelente) por TM Rep

Estas solapas NO usan los meses del filtro (definición del negocio, "Notas para
desarrollo" §1): por cada PDV y producto manda el dato más reciente de todo el
histórico. Sí respetan área y TM Rep.

Definiciones:

- **Universo**: los PDVs activos EN RUTA FOCO vigente — el mismo "En ruta
  foco" del embudo de Universo. Es el denominador de toda cobertura (decisión
  de Davor, 02/12/2026; antes eran los censados). OJO: por eso ya no coincide
  con Inteligencia (`services/intelligence.py`), que sigue sobre censados.
- **Censado**: PDV activo con al menos un producto relevado (de cualquier
  fabricante). Un PDV en ruta foco sin censar cuenta en el denominador y no
  suma cobertura; en Categorización cae en "No cuenta".
- **Cobertura de una familia**: PDVs en ruta foco que trabajan al menos un SKU
  de la familia. "Espert" = al menos un SKU propio.
- **Quiebre**: PDVs con el SKU en quiebre sobre los PDVs que lo trabajan.
- **Precio**: mediana de los precios válidos (`kpi_engine.filter_price_outliers`).
- **Categorización**: nivel de la rúbrica de cobertura configurable
  (`ScoringCoverageRule`, la del Tablero TMR) con el último censo. Un PDV al que
  no se le relevó ninguna marca de la rúbrica queda en "No cuenta" (misma
  decisión que el embudo: ver `gerencial.py`).

Filtros: con TM Rep manda el rep (su cartera = los PDVs de sus rutas foco). Con
área, las tablas por área y las tarjetas cortan por la zona del PDV; las tablas
por TM Rep, por la zona del rep. Igual que Universo y Equipo.

Costo: una consulta trae el último dato por (PDV, SKU propio) — decenas de miles
de filas, no el medio millón del histórico — y otra los PDVs censados. El
resultado (`CensusSnapshot`, sets y dicts planos) se cachea compartido entre
workers; área y rep se filtran en memoria.
"""
from __future__ import annotations

import hashlib
from collections import defaultdict
from dataclasses import dataclass, field
from statistics import median
from typing import Any, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from ..models import Product, ScoringCoverageRule, Visit, VisitCoverage
from . import kpi_engine as E
from .coverage_semantics import get_coverage_cutoff, product_brand
from .gerencial import Base, _pct
from .tmr_dashboard import _known_coverage_sql

# Familias de Performance de marcas, en el orden del tablero.
FAMILIES = ("Milenio", "Mill", "Melbourne", "Bold", "Van Kiff", "Lebonn")
# Producto suma Vlank (papelillos): no es familia de cobertura de marcas.
PRODUCT_BRANDS = FAMILIES + ("Vlank",)
CATEGORIES = ("no_cuenta",) + E.LEVELS
GOOD_OR_BETTER = E.GOOD_OR_BETTER


def cache_version() -> str:
    """Huella de este módulo: `CensusSnapshot` se cachea en disco (ver
    `gerencial.cache_version`)."""
    with open(__file__, "rb") as fh:
        return hashlib.sha1(fh.read()).hexdigest()[:12]


@dataclass
class CensusSnapshot:
    """Último censo consolidado, sin filtrar por zona ni rep."""

    # product_id -> {"name", "brand", "capsule"} (solo SKUs propios)
    products: dict[int, dict[str, Any]] = field(default_factory=dict)
    censados: set[int] = field(default_factory=set)
    works: dict[int, set[int]] = field(default_factory=dict)      # pdv -> SKUs propios que trabaja
    quiebre: dict[int, set[int]] = field(default_factory=dict)    # pdv -> SKUs propios en quiebre
    prices: dict[int, list[tuple[int, float]]] = field(default_factory=dict)  # sku -> [(pdv, precio válido)]
    level: dict[int, str] = field(default_factory=dict)           # pdv censado -> categoría


def load_census(db: Session, base: Base) -> CensusSnapshot:
    snap = CensusSnapshot()
    for p in db.query(Product).filter(Product.IsOwn == True).all():  # noqa: E712
        if p.Name.startswith("TEST_"):
            continue
        snap.products[p.ProductId] = {
            "name": p.Name,
            "brand": product_brand(p),
            "capsule": bool(getattr(p, "IsCapsule", False)),
        }
    cutoff = get_coverage_cutoff(db)
    known = _known_coverage_sql(cutoff)  # filas sin dato fuera ANTES de elegir la última

    # ── Censados: PDVs activos con algún producto relevado ─────────────────
    for (pdv_id,) in (
        db.query(Visit.PdvId)
        .join(VisitCoverage, VisitCoverage.VisitId == Visit.VisitId)
        .join(Product, Product.ProductId == VisitCoverage.ProductId)  # solo catálogo, como Inteligencia
        .filter(~Product.Name.startswith("TEST_", autoescape=True), known)
        .distinct()
        .all()
    ):
        if pdv_id in base.pdv_zone:
            snap.censados.add(pdv_id)

    # ── Último dato por (PDV, SKU propio) ──────────────────────────────────
    surveyed: dict[int, set[int]] = defaultdict(set)
    works: dict[int, set[int]] = defaultdict(set)
    quiebre: dict[int, set[int]] = defaultdict(set)
    price_rows: list[dict] = []
    if snap.products:
        ranked = (
            db.query(
                Visit.PdvId.label("pdv_id"),
                VisitCoverage.ProductId.label("product_id"),
                VisitCoverage.Works.label("works"),
                VisitCoverage.Price.label("price"),
                VisitCoverage.Availability.label("availability"),
                func.row_number().over(
                    partition_by=(Visit.PdvId, VisitCoverage.ProductId),
                    # Desempate completo: una visita puede traer el SKU repetido.
                    order_by=(
                        Visit.OpenedAt.desc(), VisitCoverage.VisitId.desc(),
                        VisitCoverage.VisitCoverageId.desc(),
                    ),
                ).label("rn"),
            )
            .join(Visit, Visit.VisitId == VisitCoverage.VisitId)
            .filter(VisitCoverage.ProductId.in_(list(snap.products)), known)
            .subquery()
        )
        for pdv_id, product_id, is_working, price, availability in (
            db.query(ranked.c.pdv_id, ranked.c.product_id, ranked.c.works, ranked.c.price, ranked.c.availability)
            .filter(ranked.c.rn == 1)
            .all()
        ):
            if pdv_id not in snap.censados:
                continue
            surveyed[pdv_id].add(product_id)
            if not is_working:
                continue
            works[pdv_id].add(product_id)
            if (availability or "").strip().lower() == "quiebre":
                quiebre[pdv_id].add(product_id)
            if price and price > 0:
                price_rows.append({
                    "price": float(price), "product": snap.products[product_id]["name"],
                    "pdv": pdv_id, "user": None, "date": None, "product_id": product_id,
                })
    snap.works, snap.quiebre = dict(works), dict(quiebre)

    valid, _discarded = E.filter_price_outliers(price_rows)
    prices: dict[int, list[tuple[int, float]]] = defaultdict(list)
    for row in valid:
        prices[row["product_id"]].append((row["pdv"], row["price"]))
    snap.prices = dict(prices)

    # ── Categorización: rúbrica vigente hoy, con las reglas del dueño del PDV ──
    rule_rows = (
        db.query(ScoringCoverageRule)
        .filter(E._vigente_filter(ScoringCoverageRule, E._business_today()))
        .all()
    )
    rules_cache: dict[Optional[int], dict] = {}
    names = {pid: info["name"] for pid, info in snap.products.items()}
    for pdv_id in snap.censados:
        uid = base.rule_user(pdv_id)
        rules = rules_cache.get(uid)
        if rules is None:
            rules = {
                key: r.MinSkus
                for key, r in E._resolve_rows(
                    rule_rows, uid, base.user_zone.get(uid), lambda r: (r.Brand, r.Level),
                ).items()
            }
            rules_cache[uid] = rules
        seen = {names[pid] for pid in surveyed.get(pdv_id, ())}
        # Sin ninguna marca de la rúbrica relevada el motor diría "excelente".
        if not any(E._matched_sku_names(b, seen) for b in E.CIGS_BRANDS + E.TABACOS_BRANDS):
            snap.level[pdv_id] = "no_cuenta"
            continue
        working = {names[pid] for pid in works.get(pdv_id, ())}
        snap.level[pdv_id] = E._coverage_level(working, rules, seen)
    return snap


# ---------------------------------------------------------------------------
# Builders (en memoria)
# ---------------------------------------------------------------------------

def _family_ids(snap: CensusSnapshot) -> dict[str, set[int]]:
    """Familia -> SKUs. "Espert" = todos los propios; "Cápsulas" = los capsulados."""
    out: dict[str, set[int]] = {b: set() for b in PRODUCT_BRANDS}
    for pid, info in snap.products.items():
        if info["brand"] in out:
            out[info["brand"]].add(pid)
    out["Espert"] = set(snap.products)
    out["Cápsulas"] = {pid for pid, info in snap.products.items() if info["capsule"]}
    return out


def _coverage(snap: CensusSnapshot, pdvs: set[int], ids: set[int]) -> int:
    """Cuántos de `pdvs` trabajan al menos un SKU de `ids`."""
    return sum(1 for p in pdvs if not ids.isdisjoint(snap.works.get(p, ())))


def _coverage_cells(snap: CensusSnapshot, pdvs: set[int], families: dict[str, set[int]], keys) -> dict[str, Any]:
    n = len(pdvs)
    return {k: _pct(_coverage(snap, pdvs, families[k]), n) for k in keys}


def build_censo(
    base: Base,
    snap: CensusSnapshot,
    zone_id: Optional[int] = None,
    user_id: Optional[int] = None,
) -> dict[str, Any]:
    if user_id is not None:
        zone_id = None  # el rep manda (mismo criterio que Universo)
    families = _family_ids(snap)

    # Alcance: PDVs activos en ruta foco (mismo corte que "En ruta foco" de
    # Universo); zona del PDV y, con rep, los de sus rutas foco.
    scope = {
        p for p in base.focus_owner
        if (zone_id is None or base.pdv_zone.get(p) == zone_id)
        and (user_id is None or user_id in base.focus_owners(p))
    }
    n = len(scope)

    # ── Performance de marcas ──────────────────────────────────────────────
    card_keys = ("Espert",) + FAMILIES + ("Cápsulas",)
    cards = [
        {"key": k, "pdvs": _coverage(snap, scope, families[k]), "pct": None}
        for k in card_keys
    ]
    for c in cards:
        c["pct"] = _pct(c["pdvs"], n)
    by_zone: dict[Optional[int], set[int]] = defaultdict(set)
    for p in scope:
        by_zone[base.pdv_zone.get(p)].add(p)
    table_keys = ("Espert",) + FAMILIES
    areas = [
        {"zoneId": zid, "area": base.zone_label(zid), "enRutaFoco": len(pdvs),
         **_coverage_cells(snap, pdvs, families, table_keys)}
        for zid, pdvs in by_zone.items()
    ]
    areas.sort(key=lambda a: (a["zoneId"] is None, -a["enRutaFoco"], a["area"]))

    # ── Producto: por marca y por SKU ──────────────────────────────────────
    def product_cell(ids: set[int]) -> dict[str, Any]:
        working = {p for p in scope if not ids.isdisjoint(snap.works.get(p, ()))}
        broken = sum(1 for p in working if not ids.isdisjoint(snap.quiebre.get(p, ())))
        prices = [price for pid in ids for pdv, price in snap.prices.get(pid, ()) if pdv in scope]
        return {
            "pdvs": len(working),
            "coberturaPct": _pct(len(working), n),
            "quiebrePdvs": broken,
            "quiebrePct": _pct(broken, len(working)),
            "precio": round(median(prices)) if prices else None,
            "precios": len(prices),
        }

    marcas_producto = []
    for brand in PRODUCT_BRANDS:
        skus = sorted(families[brand], key=lambda pid: snap.products[pid]["name"])
        marcas_producto.append({
            "marca": brand,
            "todos": product_cell(families[brand]),
            "skus": [{"id": pid, "nombre": snap.products[pid]["name"], **product_cell({pid})} for pid in skus],
        })

    # ── Por TM Rep: cobertura por familia y categorización de su cartera ───
    rep_ids = [
        uid for uid in base.rep_ids()
        if (user_id is None or uid == user_id)
        and (zone_id is None or base.user_zone.get(uid) == zone_id)
    ]
    rep_set = set(rep_ids)
    cartera: dict[int, set[int]] = defaultdict(set)
    for p in base.focus_owner:
        for uid in base.focus_owners(p):
            if uid in rep_set:
                cartera[uid].add(p)

    def categories(pdvs: set[int]) -> dict[str, Any]:
        counts = {c: 0 for c in CATEGORIES}
        for p in pdvs:
            counts[snap.level.get(p, "no_cuenta")] += 1
        good = sum(counts[c] for c in GOOD_OR_BETTER)
        return {
            "enRutaFoco": len(pdvs),
            "conteo": counts,
            "pct": {c: _pct(counts[c], len(pdvs)) for c in CATEGORIES},
            "buenoOMas": good,
            "buenoOMasPct": _pct(good, len(pdvs)),
        }

    cobertura_reps, categorizacion_reps = [], []
    for uid in rep_ids:
        pdvs = cartera.get(uid, set())
        if not pdvs:
            continue  # sin PDVs en ruta foco no hay nada que mostrar
        ident = {
            "id": uid,
            "nombre": base.user_name.get(uid, f"Usuario {uid}"),
            "zoneId": base.user_zone.get(uid),
            "area": base.zone_label(base.user_zone.get(uid)),
        }
        cobertura_reps.append({**ident, "enRutaFoco": len(pdvs), **_coverage_cells(snap, pdvs, families, table_keys)})
        categorizacion_reps.append({**ident, **categories(pdvs)})
    cobertura_reps.sort(key=lambda r: (-r["enRutaFoco"], r["nombre"]))
    categorizacion_reps.sort(key=lambda r: (-r["enRutaFoco"], r["nombre"]))
    all_cartera = set().union(*cartera.values()) if cartera else set()

    return {
        "enRutaFoco": n,
        "censados": len(scope & snap.censados),  # informativo: cuántos del universo tienen censo
        "familias": list(FAMILIES),
        "marcas": {"cards": cards, "areas": areas},
        "producto": {"marcas": marcas_producto},
        "coberturaReps": cobertura_reps,
        "categorizacion": {"reps": categorizacion_reps, "total": categories(all_cartera)},
    }
