"""Activación La Plata 25/11/2026: agrega al formulario "Activación La Plata" (form 22 en prod)
la pregunta "¿Hay rotación de producto?" pedida por Davor (para los PDVs que sí compran).

  ¿Hay rotación de producto?     radio sí/no · obligatoria · showIf compro = sí
  Observación sobre la rotación  textarea · opcional       · showIf compro = sí

Se filtra desde Admin › Censos y Respuestas → Excel (columna propia).

La obligatoriedad solo aplica cuando la pregunta está visible (SurveyForm usa visibleQuestions).
Va por la API: no toca la DB directo. Idempotente por KeyName. Dry-run por default; --commit escribe.

    cd backend && python scripts/patch_form_laplata_rotacion_20261125.py --api https://<backend> --token <espert.access_token> [--commit]
"""
import argparse
import json
import sys

from import_laplata_api import FORM_NAME, Api, login, norm

NEW = [  # (KeyName, Label, QType, required, options)
    ("hay_rotacion", "¿Hay rotación de producto?", "radio", True, [("si", "Sí"), ("no", "No")]),
    ("rotacion_observacion", "Observación sobre la rotación", "textarea", False, []),
]
TRIGGER_KEY = "compro"
TRIGGER_VALUE = "si"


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

    pending = [n for n in NEW if n[0] not in by_key]
    for n in NEW:
        if n[0] in by_key:
            print(f"ya existe: {n[0]} (QuestionId={by_key[n[0]]['QuestionId']}) → skip")
    if not pending:
        print("nada que hacer")
        return 0
    trigger = by_key.get(TRIGGER_KEY)
    if not trigger:
        print(f"falta la pregunta disparadora '{TRIGGER_KEY}'")
        return 2
    order = max((q["SortOrder"] for q in questions), default=0)
    for key, label, qtype, req, _ in pending:
        print(f"a crear: {key} {qtype} {'obligatoria' if req else 'opcional'} · showIf {TRIGGER_KEY} "
              f"(QuestionId={trigger['QuestionId']}) = {TRIGGER_VALUE}")
    if not args.commit:
        print("[dry-run] nada escrito. Correr con --commit.")
        return 0

    rules = json.dumps({"showIf": {"questionId": trigger["QuestionId"], "operator": "equals", "value": TRIGGER_VALUE}})
    for key, label, qtype, req, opts in pending:
        order += 1
        created = api.post(f"/forms/{fid}/questions", {
            "SortOrder": order, "KeyName": key, "Label": label, "QType": qtype, "IsRequired": req, "RulesJson": rules,
        })
        qid = created["QuestionId"]
        for i, (val, lab) in enumerate(opts, 1):
            api.post(f"/forms/questions/{qid}/options", {"QuestionId": qid, "Value": val, "Label": lab, "SortOrder": i})
        print(f"creada {key} → QuestionId={qid} (SortOrder {order})")
    print("OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
