"""Activación La Plata 26/11/2026: reordena el form 22 para que las preguntas que dependen de
"¿Le pudieron vender?" (compro) aparezcan justo debajo de ella, no al final del formulario.

Síntoma (activadores): "no me sale si es potencial" / "aparecen y desaparecen" — se agregaban
al final, debajo del bloque de encendedores, y no se veían al contestar "compro".

Solo cambia SortOrder (PATCH /forms/questions/{id}). Dry-run por default; --commit escribe.
    cd backend && python scripts/reorder_form_laplata_20261126.py --api https://<backend> --token <espert.access_token> [--commit]
"""
import argparse
import sys

from import_laplata_api import FORM_NAME, Api, norm

ORDER = [
    "tiene_espert", "cigarrillos_espert", "tiene_van_kiff", "tiene_lebonn",
    "compro",
    "promo", "precio_acordado", "hay_rotacion", "rotacion_observacion",  # compro = sí
    "cliente_potencial",                                                 # compro = no
    "foto_comunicacion", "encargado_nombre", "encargado_horario", "observacion",
    "activacion_encendedor", "activacion_marca", "activacion_atados", "activacion_encendedores",
]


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
    questions = api.get(f"/forms/{f['FormId']}/questions")
    by_key = {q["KeyName"]: q for q in questions}
    unknown = sorted(set(by_key) - set(ORDER))
    missing = [k for k in ORDER if k not in by_key]
    if unknown or missing:
        print(f"El form no coincide con lo esperado. Sin ubicar: {unknown} · faltan: {missing}")
        return 2

    changes = [(by_key[k], i) for i, k in enumerate(ORDER, 1) if by_key[k]["SortOrder"] != i]
    for q, new in changes:
        print(f"  {q['KeyName']:24} {q['SortOrder']:>3} → {new}")
    if not changes:
        print("ya está ordenado")
        return 0
    if not args.commit:
        print(f"[dry-run] {len(changes)} cambios. Correr con --commit.")
        return 0
    for q, new in changes:
        api.patch(f"/forms/questions/{q['QuestionId']}", {"SortOrder": new})
    print(f"OK: {len(changes)} preguntas reordenadas")
    return 0


if __name__ == "__main__":
    sys.exit(main())
