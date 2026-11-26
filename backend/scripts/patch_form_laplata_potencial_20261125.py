"""Activación La Plata 25/11/2026: agrega al formulario "Activación La Plata" (form 22 en prod)
la pregunta "¿Es cliente potencial?" pedida por Nahuel.

  ¿Es cliente potencial?   radio sí/no · obligatoria · showIf compro = no

Uso: de los PDVs que no compran, separar potenciales (acción especial) de no potenciales
(descartar del recorrido y reemplazar por PDVs nuevos). Se filtra desde
Admin › Explorador de visitas → Excel (columna propia).

La obligatoriedad solo aplica cuando la pregunta está visible (SurveyForm usa visibleQuestions).
Va por la API: no toca la DB directo. Idempotente por KeyName. Dry-run por default; --commit escribe.

    cd backend && python scripts/patch_form_laplata_potencial_20261125.py --api https://<backend> --token <espert.access_token> [--commit]
"""
import argparse
import json
import sys

from import_laplata_api import FORM_NAME, Api, login, norm

KEY = "cliente_potencial"
LABEL = "¿Es cliente potencial? (aunque hoy no compró, podría comprar con una acción especial)"
TRIGGER_KEY = "compro"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", required=True)
    ap.add_argument("--token")
    ap.add_argument("--email")
    ap.add_argument("--password")
    ap.add_argument("--commit", action="store_true")
    args = ap.parse_args()
    token = args.token or (login(args.api, args.email, args.password) if args.email and args.password else None)
    if not token:
        print("Falta --token o --email/--password")
        return 1
    api = Api(args.api, token)

    forms = api.get("/forms", {"limit": 500})
    f = next((x for x in forms if norm(x["Name"]) == norm(FORM_NAME)), None)
    if not f:
        print(f"No existe el formulario '{FORM_NAME}'")
        return 1
    fid = f["FormId"]
    questions = api.get(f"/forms/{fid}/questions")
    by_key = {q["KeyName"]: q for q in questions}
    print(f"Formulario '{f['Name']}' (FormId={fid}): {len(questions)} preguntas")

    if KEY in by_key:
        print(f"ya existe: {KEY} (QuestionId={by_key[KEY]['QuestionId']}) → nada que hacer")
        return 0
    trigger = by_key.get(TRIGGER_KEY)
    if not trigger:
        print(f"falta la pregunta disparadora '{TRIGGER_KEY}'")
        return 2
    order = max((q["SortOrder"] for q in questions), default=0) + 1
    print(f"a crear: {KEY} radio obligatoria · showIf {TRIGGER_KEY} (QuestionId={trigger['QuestionId']}) = no · SortOrder {order}")
    if not args.commit:
        print("[dry-run] nada escrito. Correr con --commit.")
        return 0

    created = api.post(f"/forms/{fid}/questions", {
        "SortOrder": order, "KeyName": KEY, "Label": LABEL, "QType": "radio", "IsRequired": True,
        "RulesJson": json.dumps({"showIf": {"questionId": trigger["QuestionId"], "operator": "equals", "value": "no"}}),
    })
    qid = created["QuestionId"]
    for i, (val, lab) in enumerate([("si", "Sí"), ("no", "No")], 1):
        api.post(f"/forms/questions/{qid}/options", {"QuestionId": qid, "Value": val, "Label": lab, "SortOrder": i})
    print(f"creada {KEY} → QuestionId={qid}\nOK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
