"""Activación La Plata 01/12/2026 (pedido Nahuel): "¿Hay rotación?" y "¿Es cliente potencial?"
aparecen SIEMPRE, al final del formulario, sin depender de "¿Le pudieron vender?" (compro).

Motivo: un PDV que compró en una visita anterior y hoy no compra igual tiene que registrar
rotación; atarlo a "compro" obligaba a marcar una venta que no hubo (distorsiona la medición).

Cambios en form 22 (PATCH /forms/questions/{id}):
  - hay_rotacion, rotacion_observacion, cliente_potencial → RulesJson = null (sin showIf)
  - orden: … bloque encendedores … → hay_rotacion → rotacion_observacion → cliente_potencial (al final)
  - hay_rotacion y cliente_potencial siguen obligatorias; observación opcional.
Dry-run por default; --commit escribe.
    cd backend && python scripts/patch_form_laplata_siempre_20261201.py --api https://<backend> --token <espert.access_token> [--commit]
"""
import argparse
import sys

from import_laplata_api import FORM_NAME, Api, norm

ORDER = [
    "tiene_espert", "cigarrillos_espert", "tiene_van_kiff", "tiene_lebonn",
    "compro", "promo", "precio_acordado",
    "foto_comunicacion", "encargado_nombre", "encargado_horario", "observacion",
    "activacion_encendedor", "activacion_marca", "activacion_atados", "activacion_encendedores",
    "hay_rotacion", "rotacion_observacion", "cliente_potencial",
]
ALWAYS_VISIBLE = {"hay_rotacion", "rotacion_observacion", "cliente_potencial"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", required=True)
    ap.add_argument("--token", required=True)
    ap.add_argument("--commit", action="store_true")
    args = ap.parse_args()
    api = Api(args.api, args.token)

    f = next((x for x in api.get("/forms", {"limit": 500}) if norm(x["Name"]) == norm(FORM_NAME)), None)
    if not f:
        print(f"No existe el formulario '{FORM_NAME}'")
        return 1
    by_key = {q["KeyName"]: q for q in api.get(f"/forms/{f['FormId']}/questions")}
    unknown, missing = sorted(set(by_key) - set(ORDER)), [k for k in ORDER if k not in by_key]
    if unknown or missing:
        print(f"El form no coincide con lo esperado. Sin ubicar: {unknown} · faltan: {missing}")
        return 2

    changes = []
    for i, key in enumerate(ORDER, 1):
        q, body = by_key[key], {}
        if q["SortOrder"] != i:
            body["SortOrder"] = i
        if key in ALWAYS_VISIBLE and q.get("RulesJson"):
            body["RulesJson"] = None
        if body:
            changes.append((q, body))
            print(f"  {key:24} " + " · ".join(
                f"SortOrder {q['SortOrder']}→{i}" if k == "SortOrder" else f"showIf quitado ({q['RulesJson']})" for k in body))
    if not changes:
        print("nada que hacer")
        return 0
    if not args.commit:
        print(f"[dry-run] {len(changes)} preguntas a cambiar. Correr con --commit.")
        return 0
    for q, body in changes:
        api.patch(f"/forms/questions/{q['QuestionId']}", body)
    print(f"OK: {len(changes)} preguntas actualizadas")
    return 0


if __name__ == "__main__":
    sys.exit(main())
