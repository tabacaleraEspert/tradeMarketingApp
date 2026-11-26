"""Reglas de formulario (FormQuestion.RulesJson) del lado servidor.

Espejo de frontend/src/lib/formRules.ts: la única regla es `showIf` (la pregunta
se muestra solo si la respuesta a otra cumple una condición). Una pregunta oculta
nunca es requerida — si el servidor la exigiera, el cierre de visita reclamaría
preguntas que el trade no puede ver.
"""
from __future__ import annotations

import json
from typing import Any


def parse_show_if(rules_json: str | None) -> dict | None:
    if not rules_json:
        return None
    try:
        rule = (json.loads(rules_json) or {}).get("showIf")
    except (ValueError, AttributeError):
        return None
    if not isinstance(rule, dict) or not isinstance(rule.get("questionId"), int) or not rule.get("operator"):
        return None
    return rule


def answer_values(answer: Any) -> list[str]:
    """Valores "seleccionados" de una VisitAnswer (ValueJson > Bool > Number > Text, como SurveyForm)."""
    if answer is None:
        return []
    value: Any = None
    if answer.ValueJson:
        try:
            value = json.loads(answer.ValueJson)
        except ValueError:
            value = None
    elif answer.ValueBool is not None:
        value = answer.ValueBool
    elif answer.ValueNumber is not None:
        value = answer.ValueNumber
    elif answer.ValueText is not None:
        value = answer.ValueText
    if value is None or value == "":
        return []
    if isinstance(value, list):
        return [str(v) for v in value]
    if isinstance(value, dict):
        return [str(k) for k in value]
    if isinstance(value, bool):  # JS String(true) → "true"
        return ["true" if value else "false"]
    if isinstance(value, float) and value.is_integer():
        return [str(int(value))]
    return [str(value)]


def evaluate_show_if(rule: dict, answer: Any) -> bool:
    vals = answer_values(answer)
    expected = rule.get("value") or ""
    op = rule.get("operator")
    if op == "equals":
        return expected in vals
    if op == "notEquals":
        return expected not in vals
    if op == "contains":
        return any(v == expected or expected in v for v in vals)
    if op == "notEmpty":
        return len(vals) > 0
    if op == "empty":
        return len(vals) == 0
    return True


def is_question_visible(question: Any, answers_by_qid: dict[int, Any]) -> bool:
    """Visible = sin regla, regla inválida, o regla que se cumple con las respuestas de la visita."""
    rule = parse_show_if(question.RulesJson)
    if not rule:
        return True
    return evaluate_show_if(rule, answers_by_qid.get(rule["questionId"]))
