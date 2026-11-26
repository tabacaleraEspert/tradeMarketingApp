"""validate-close respeta showIf (2026-11-26, Activación La Plata).

Una pregunta obligatoria oculta por showIf no se exige al cerrar: el trade no la ve.
Caso real: form 22 — "¿Es cliente potencial?" (showIf compro=no) y "¿Hay rotación?"
(showIf compro=sí), ambas obligatorias; siempre una está oculta.
"""
import json
import uuid
from types import SimpleNamespace

from app.models.route import today_ar
from app.utils.form_rules import answer_values, is_question_visible


def _uid():
    return uuid.uuid4().hex[:8]


def _q(client, fid, order, key, required, rules=None):
    body = {"SortOrder": order, "KeyName": key, "Label": key, "QType": "radio", "IsRequired": required}
    if rules:
        body["RulesJson"] = json.dumps(rules)
    r = client.post(f"/forms/{fid}/questions", json=body)
    assert r.status_code == 201, r.text
    return r.json()["QuestionId"]


def _setup(client):
    form = client.post("/forms", json={"Name": f"F_{_uid()}", "IsActive": True, "Version": 1}).json()
    fid = form["FormId"]
    compro = _q(client, fid, 1, "compro", True)
    show = lambda v: {"showIf": {"questionId": compro, "operator": "equals", "value": v}}  # noqa: E731
    potencial = _q(client, fid, 2, "cliente_potencial", True, show("no"))
    rotacion = _q(client, fid, 3, "hay_rotacion", True, show("si"))
    user = client.post("/users", json={"Email": f"u_{_uid()}@test.com", "DisplayName": "u", "Password": "Pass123!"}).json()
    route = client.post("/routes", json={"Name": f"R_{_uid()}", "IsActive": True}).json()
    assert client.post(f"/routes/{route['RouteId']}/forms", json={"FormId": fid, "SortOrder": 0}).status_code == 201
    r = client.post(f"/routes/{route['RouteId']}/days", json={"WorkDate": today_ar().isoformat(), "AssignedUserId": user["UserId"]})
    assert r.status_code == 201, r.text
    day = r.json()
    ch = client.post("/channels", json={"Name": f"Ch_{_uid()}"}).json()
    pdv = client.post("/pdvs", json={"Name": f"PDV_{_uid()}", "ChannelId": ch["ChannelId"]}).json()
    visit = client.post("/visits", json={
        "PdvId": pdv["PdvId"], "UserId": user["UserId"], "Status": "OPEN", "RouteDayId": day["RouteDayId"],
    }).json()
    return visit["VisitId"], compro, potencial, rotacion


def _missing_qids(client, vid):
    r = client.post(f"/visits/{vid}/validate-close")
    assert r.status_code == 200, r.text
    return {m["questionId"] for m in r.json()["missing"] if m.get("questionId")}


def _answer(client, vid, answers):
    r = client.post(f"/visits/{vid}/answers", json={"answers": answers})
    assert r.status_code == 201, r.text


def test_hidden_required_not_demanded(client):
    vid, compro, potencial, rotacion = _setup(client)
    # Sin responder "compro": solo se exige compro (las condicionales están ocultas).
    assert _missing_qids(client, vid) == {compro}

    _answer(client, vid, [{"QuestionId": compro, "ValueText": "no"}])
    assert _missing_qids(client, vid) == {potencial}  # rotación oculta → no se exige

    # POST /answers reemplaza el set completo (como lo manda SurveyForm).
    _answer(client, vid, [{"QuestionId": compro, "ValueText": "no"}, {"QuestionId": potencial, "ValueText": "si"}])
    assert _missing_qids(client, vid) == set()


def test_compro_si_demands_rotacion_only(client):
    vid, compro, potencial, rotacion = _setup(client)
    _answer(client, vid, [{"QuestionId": compro, "ValueText": "si"}])
    assert _missing_qids(client, vid) == {rotacion}


def test_answer_values_mirror_frontend():
    a = lambda **kw: SimpleNamespace(**{"ValueJson": None, "ValueBool": None, "ValueNumber": None, "ValueText": None, **kw})  # noqa: E731
    assert answer_values(None) == []
    assert answer_values(a(ValueText="si")) == ["si"]
    assert answer_values(a(ValueText="")) == []
    assert answer_values(a(ValueJson='["bold","milenio"]')) == ["bold", "milenio"]
    assert answer_values(a(ValueJson='{"bold": 500}')) == ["bold"]
    assert answer_values(a(ValueBool=True)) == ["true"]
    assert answer_values(a(ValueNumber=3.0)) == ["3"]
    q = SimpleNamespace(RulesJson='{"showIf": {"questionId": 1, "operator": "notEmpty"}}')
    assert is_question_visible(q, {}) is False
    assert is_question_visible(q, {1: a(ValueText="x")}) is True
    assert is_question_visible(SimpleNamespace(RulesJson="no-json"), {}) is True
