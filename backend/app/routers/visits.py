from datetime import datetime, timedelta, timezone
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import or_
from sqlalchemy.orm import Session
from ..auth import get_current_user, get_user_role, require_role
from ..utils.pagination import PageParams, paginate, make_page
from ..database import get_db
from ..models import Visit as VisitModel, User as UserModel
from ..models.visit import VisitAnswer as VisitAnswerModel, VisitCheck as VisitCheckModel
from ..models.visit_action import VisitAction as VisitActionModel
from ..models.mandatory_activity import MandatoryActivity as MAModel
from ..models.pdv import PDV as PDVModel
from ..models.visit_coverage import VisitCoverage as CoverageModel
from ..models.visit_pop import VisitPOPItem as POPModel
from ..models.product import Product as ProductModel
from ..models.visit_form_time import VisitFormTime as VisitFormTimeModel
from ..models.form import FormQuestion as FormQuestionModel
from ..models.route import RouteForm as RouteFormModel, RouteDay as RouteDayModel
from ..schemas.visit import Visit, VisitCreate, VisitUpdate
from ..schemas.visit_answer import VisitAnswer, VisitAnswerCreate, VisitAnswerBulk

router = APIRouter(prefix="/visits", tags=["Visitas"])


# Estados válidos y transiciones permitidas.
# Una visita puede ir OPEN ↔ IN_PROGRESS y desde cualquiera de los dos a CLOSED/COMPLETED.
# Una vez CLOSED/COMPLETED no se puede modificar el estado (terminal).
_VALID_STATUSES = {"OPEN", "IN_PROGRESS", "CLOSED", "COMPLETED"}
_TERMINAL_STATUSES = {"CLOSED", "COMPLETED"}
_TRANSITIONS = {
    "OPEN": {"IN_PROGRESS", "CLOSED", "COMPLETED"},
    "IN_PROGRESS": {"OPEN", "CLOSED", "COMPLETED"},
    "CLOSED": set(),       # terminal
    "COMPLETED": set(),    # terminal
}


def _check_visit_ownership(visit: VisitModel, current_user: UserModel, db: Session) -> None:
    """El dueño de la visita o un admin pueden modificarla. Caso contrario, 403."""
    if visit.UserId == current_user.UserId:
        return
    role = get_user_role(db, current_user.UserId)
    if role == "admin":
        return
    raise HTTPException(
        status_code=403,
        detail="Sólo el TM Rep dueño de la visita o un admin pueden modificarla",
    )


@router.get("")
def list_visits(
    skip: int = 0,
    limit: int = 100,
    user_id: int | None = None,
    pdv_id: int | None = None,
    route_day_id: int | None = None,
    status: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    enrich: bool = False,
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    from ..hierarchy import visible_user_ids
    # Visibilidad por jerarquía: admin ve todo (None); managers su sub-árbol.
    visible = visible_user_ids(db, current_user)
    # Guard IDOR: si piden un user_id fuera del sub-árbol visible, no devolver nada.
    if user_id is not None and visible is not None and user_id not in visible:
        return [] if not enrich else []

    q = db.query(VisitModel)
    if visible is not None:
        q = q.filter(VisitModel.UserId.in_(visible))
    if user_id is not None:
        q = q.filter(VisitModel.UserId == user_id)
    if pdv_id is not None:
        q = q.filter(VisitModel.PdvId == pdv_id)
    if route_day_id is not None:
        q = q.filter(VisitModel.RouteDayId == route_day_id)
    if status is not None:
        q = q.filter(VisitModel.Status == status)
    if date_from:
        from datetime import datetime as _dt
        try:
            q = q.filter(VisitModel.OpenedAt >= _dt.fromisoformat(date_from))
        except ValueError:
            raise HTTPException(status_code=400, detail=f"date_from inválido: {date_from}")
    if date_to:
        from datetime import datetime as _dt2, timedelta as _td
        try:
            end = _dt2.fromisoformat(date_to) + _td(days=1)
        except ValueError:
            raise HTTPException(status_code=400, detail=f"date_to inválido: {date_to}")
        q = q.filter(VisitModel.OpenedAt < end)
    visits = q.order_by(VisitModel.OpenedAt.desc()).offset(skip).limit(limit).all()

    if not enrich:
        return visits

    # Enrich with PDV name and user name using JOIN
    from sqlalchemy.orm import aliased
    UserAlias = aliased(UserModel)

    enriched_q = (
        db.query(
            VisitModel,
            PDVModel.Name.label("PdvName"),
            PDVModel.Address.label("PdvAddress"),
            UserAlias.DisplayName.label("UserName"),
        )
        .outerjoin(PDVModel, VisitModel.PdvId == PDVModel.PdvId)
        .outerjoin(UserAlias, VisitModel.UserId == UserAlias.UserId)
    )
    if visible is not None:
        enriched_q = enriched_q.filter(VisitModel.UserId.in_(visible))
    if user_id is not None:
        enriched_q = enriched_q.filter(VisitModel.UserId == user_id)
    if pdv_id is not None:
        enriched_q = enriched_q.filter(VisitModel.PdvId == pdv_id)
    if route_day_id is not None:
        enriched_q = enriched_q.filter(VisitModel.RouteDayId == route_day_id)
    if status is not None:
        enriched_q = enriched_q.filter(VisitModel.Status == status)
    if date_from:
        from datetime import datetime as _dt
        try:
            enriched_q = enriched_q.filter(VisitModel.OpenedAt >= _dt.fromisoformat(date_from))
        except ValueError:
            raise HTTPException(status_code=400, detail=f"date_from inválido: {date_from}")
    if date_to:
        from datetime import datetime as _dt2, timedelta as _td
        try:
            end = _dt2.fromisoformat(date_to) + _td(days=1)
        except ValueError:
            raise HTTPException(status_code=400, detail=f"date_to inválido: {date_to}")
        enriched_q = enriched_q.filter(VisitModel.OpenedAt < end)
    rows = enriched_q.order_by(VisitModel.OpenedAt.desc()).offset(skip).limit(limit).all()

    result = []
    for v, pdv_name, pdv_address, user_name in rows:
        d = {
            "VisitId": v.VisitId, "PdvId": v.PdvId, "UserId": v.UserId,
            "RouteDayId": v.RouteDayId, "Status": v.Status,
            "OpenedAt": v.OpenedAt.isoformat() if v.OpenedAt else None,
            "ClosedAt": v.ClosedAt.isoformat() if v.ClosedAt else None,
            "CloseReason": v.CloseReason,
            "PdvName": pdv_name or f"PDV #{v.PdvId}",
            "PdvAddress": pdv_address,
            "UserName": user_name or f"Usuario #{v.UserId}",
        }
        result.append(d)
    return result


@router.get("/admin-list", dependencies=[Depends(require_role("admin"))])
def admin_list_visits(
    p: PageParams = Depends(),
    status: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    user_id: int | None = None,
    pdv_id: int | None = None,
    db: Session = Depends(get_db),
):
    """Paginated visits list for /admin/visit-data.

    Returns Page envelope. Search ``q`` matches PDV name, PDV address, and TM Rep
    display name (case-insensitive ILIKE).
    """
    from sqlalchemy.orm import aliased
    UserAlias = aliased(UserModel)

    q = (
        db.query(
            VisitModel,
            PDVModel.Name.label("PdvName"),
            PDVModel.Address.label("PdvAddress"),
            UserAlias.DisplayName.label("UserName"),
        )
        .outerjoin(PDVModel, VisitModel.PdvId == PDVModel.PdvId)
        .outerjoin(UserAlias, VisitModel.UserId == UserAlias.UserId)
    )

    if user_id is not None:
        q = q.filter(VisitModel.UserId == user_id)
    if pdv_id is not None:
        q = q.filter(VisitModel.PdvId == pdv_id)
    if status:
        q = q.filter(VisitModel.Status == status)
    if date_from:
        try:
            q = q.filter(VisitModel.OpenedAt >= datetime.fromisoformat(date_from))
        except ValueError:
            raise HTTPException(status_code=400, detail=f"date_from inválido: {date_from}")
    if date_to:
        from datetime import timedelta as _td
        try:
            end = datetime.fromisoformat(date_to) + _td(days=1)
        except ValueError:
            raise HTTPException(status_code=400, detail=f"date_to inválido: {date_to}")
        q = q.filter(VisitModel.OpenedAt < end)

    if p.q:
        like = f"%{p.q}%"
        q = q.filter(or_(
            PDVModel.Name.ilike(like),
            PDVModel.Address.ilike(like),
            UserAlias.DisplayName.ilike(like),
        ))

    q = q.order_by(VisitModel.OpenedAt.desc())

    total = q.count()
    rows = q.offset(p.skip).limit(p.page_size).all()

    items = [
        {
            "VisitId": v.VisitId,
            "PdvId": v.PdvId,
            "UserId": v.UserId,
            "RouteDayId": v.RouteDayId,
            "Status": v.Status,
            "OpenedAt": v.OpenedAt.isoformat() if v.OpenedAt else None,
            "ClosedAt": v.ClosedAt.isoformat() if v.ClosedAt else None,
            "CloseReason": v.CloseReason,
            "PdvName": pdv_name or f"PDV #{v.PdvId}",
            "PdvAddress": pdv_address,
            "UserName": user_name or f"Usuario #{v.UserId}",
        }
        for v, pdv_name, pdv_address, user_name in rows
    ]
    return make_page(items, total, p)


EXPORT_MAX_VISITS = 5000


@router.get("/answers-export")
def export_visit_answers(
    status: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    """Consolidado de respuestas de formularios para Excel (Censos y Respuestas).

    Mismos filtros y visibilidad que GET /visits. Una columna por pregunta
    (FormId + KeyName, así las versiones de un mismo formulario comparten columna).
    """
    from ..hierarchy import visible_user_ids
    from ..models.form import Form as FormModel

    def _day(value: str | None, name: str):
        if not value:
            return None
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            raise HTTPException(status_code=400, detail=f"{name} inválido: {value}")

    start, end = _day(date_from, "date_from"), _day(date_to, "date_to")
    visible = visible_user_ids(db, current_user)
    q = (
        db.query(VisitModel, PDVModel.Name, PDVModel.Address, UserModel.DisplayName)
        .outerjoin(PDVModel, VisitModel.PdvId == PDVModel.PdvId)
        .outerjoin(UserModel, VisitModel.UserId == UserModel.UserId)
    )
    if visible is not None:
        q = q.filter(VisitModel.UserId.in_(visible))
    if status:
        q = q.filter(VisitModel.Status == status)
    if start:
        q = q.filter(VisitModel.OpenedAt >= start)
    if end:
        q = q.filter(VisitModel.OpenedAt < end + timedelta(days=1))
    rows = q.order_by(VisitModel.OpenedAt.desc()).limit(EXPORT_MAX_VISITS + 1).all()
    truncated = len(rows) > EXPORT_MAX_VISITS
    rows = rows[:EXPORT_MAX_VISITS]

    ids = [v.VisitId for v, *_ in rows]
    answers: dict[int, list] = {}
    for i in range(0, len(ids), 900):  # SQL Server: tope ~2100 parámetros
        for a in db.query(VisitAnswerModel).filter(VisitAnswerModel.VisitId.in_(ids[i:i + 900])).all():
            answers.setdefault(a.VisitId, []).append(a)

    q_ids = list({a.QuestionId for lst in answers.values() for a in lst})
    questions: dict[int, FormQuestionModel] = {}
    for i in range(0, len(q_ids), 900):
        for fq in db.query(FormQuestionModel).filter(FormQuestionModel.QuestionId.in_(q_ids[i:i + 900])).all():
            questions[fq.QuestionId] = fq
    form_ids = {fq.FormId for fq in questions.values()}
    forms = {f.FormId: f.Name for f in db.query(FormModel).filter(FormModel.FormId.in_(form_ids)).all()} if form_ids else {}

    from ..models.form import FormOption as FormOptionModel
    options: dict[int, dict[str, str]] = {}
    for i in range(0, len(q_ids), 900):
        for o in db.query(FormOptionModel).filter(FormOptionModel.QuestionId.in_(q_ids[i:i + 900])).order_by(FormOptionModel.SortOrder).all():
            options.setdefault(o.QuestionId, {})[o.Value] = o.Label

    # Columna por (FormId, KeyName); etiqueta, orden y opciones de la versión más nueva.
    columns: dict[str, dict] = {}
    col_of: dict[int, str] = {}
    for fq in sorted(questions.values(), key=lambda x: x.FormVersion):
        key = f"{fq.FormId}:{fq.KeyName}"
        col_of[fq.QuestionId] = key
        columns[key] = {
            "key": key, "FormId": fq.FormId, "FormName": forms.get(fq.FormId, f"Formulario #{fq.FormId}"),
            "Label": fq.Label, "QType": fq.QType, "SortOrder": fq.SortOrder,
            # valor → etiqueta; las versiones viejas aportan opciones que ya no existen
            "Options": {**columns.get(key, {}).get("Options", {}), **options.get(fq.QuestionId, {})},
        }

    out = []
    for v, pdv_name, pdv_address, user_name in rows:
        vals = {}
        for a in answers.get(v.VisitId, []):
            key = col_of.get(a.QuestionId)
            if key:
                vals[key] = {
                    "QType": columns[key]["QType"], "ValueText": a.ValueText,
                    "ValueNumber": float(a.ValueNumber) if a.ValueNumber is not None else None,
                    "ValueBool": a.ValueBool, "ValueJson": a.ValueJson,
                }
        out.append({
            "VisitId": v.VisitId, "UserId": v.UserId, "Status": v.Status,
            "OpenedAt": v.OpenedAt.isoformat() if v.OpenedAt else None,
            "ClosedAt": v.ClosedAt.isoformat() if v.ClosedAt else None,
            "PdvName": pdv_name or f"PDV #{v.PdvId}", "PdvAddress": pdv_address,
            "UserName": user_name or f"Usuario #{v.UserId}",
            "answers": vals,
        })
    return {
        "questions": sorted(columns.values(), key=lambda c: (c["FormName"], c["FormId"], c["SortOrder"])),
        "visits": out,
        "truncated": truncated,
    }


@router.get("/{visit_id}", response_model=Visit)
def get_visit(visit_id: int, db: Session = Depends(get_db)):
    v = db.query(VisitModel).filter(VisitModel.VisitId == visit_id).first()
    if not v:
        raise HTTPException(status_code=404, detail="Visita no encontrada")
    return v


@router.get("/{visit_id}/full")
def get_visit_full(visit_id: int, db: Session = Depends(get_db), current_user: UserModel = Depends(get_current_user)):
    """Full visit detail: visit + PDV + user + answers + coverage + POP + market news + photos + suppliers."""
    import json as _json
    from ..models.market_news import MarketNews as MNModel
    from ..models.visit import VisitPhoto as VPModel
    from ..models.file import File as FileModel
    from ..models.pdv_supplier import PdvSupplier as PdvSupplierModel
    from ..models.supplier_type import SupplierType as SupplierTypeModel
    from ..models.supplier import SupplierSeller as SupplierSellerModel
    from ..storage import storage
    from ..services.coverage_semantics import product_brand

    v = db.query(VisitModel).filter(VisitModel.VisitId == visit_id).first()
    if not v:
        raise HTTPException(status_code=404, detail="Visita no encontrada")

    # Guard IDOR: solo se ve el detalle de visitas de usuarios del sub-árbol visible.
    from ..hierarchy import visible_user_ids
    visible = visible_user_ids(db, current_user)
    if visible is not None and v.UserId not in visible:
        raise HTTPException(status_code=403, detail="No tenés acceso a esta visita")

    pdv = db.query(PDVModel).filter(PDVModel.PdvId == v.PdvId).first()
    user = db.query(UserModel).filter(UserModel.UserId == v.UserId).first()

    # Answers with question labels
    answers_raw = db.query(VisitAnswerModel).filter(VisitAnswerModel.VisitId == visit_id).all()
    q_ids = [a.QuestionId for a in answers_raw]
    questions = {q.QuestionId: q for q in db.query(FormQuestionModel).filter(FormQuestionModel.QuestionId.in_(q_ids)).all()} if q_ids else {}
    answers = []
    for a in answers_raw:
        q = questions.get(a.QuestionId)
        answers.append({
            "QuestionId": a.QuestionId,
            "Label": q.Label if q else f"Pregunta #{a.QuestionId}",
            "QType": q.QType if q else "text",
            "ValueText": a.ValueText,
            "ValueNumber": float(a.ValueNumber) if a.ValueNumber is not None else None,
            "ValueBool": a.ValueBool,
            "ValueJson": a.ValueJson,
        })

    # Coverage with product names
    cov_raw = db.query(CoverageModel).filter(CoverageModel.VisitId == visit_id).all()
    prod_ids = [c.ProductId for c in cov_raw]
    products = {p.ProductId: p for p in db.query(ProductModel).filter(ProductModel.ProductId.in_(prod_ids)).all()} if prod_ids else {}
    coverage = []
    for c in cov_raw:
        p = products.get(c.ProductId)
        coverage.append({
            "ProductId": c.ProductId,
            "ProductName": p.Name if p else f"Producto #{c.ProductId}",
            "Category": p.Category if p else "",
            "Manufacturer": p.Manufacturer if p else None,
            "Brand": product_brand(p) if p else None,
            "IsOwn": p.IsOwn if p else False,
            "Works": c.Works,
            "Price": float(c.Price) if c.Price is not None else None,
            "Availability": c.Availability,
        })

    # POP
    pop = [
        {"MaterialType": p.MaterialType, "MaterialName": p.MaterialName, "Company": p.Company, "Present": p.Present, "HasPrice": p.HasPrice, "MaterialCode": p.MaterialCode}
        for p in db.query(POPModel).filter(POPModel.VisitId == visit_id).all()
    ]

    # Colocación de material POP (con datos del catálogo si hay código)
    from ..models.pop_material import PopMaterial as PopMaterialModel, VisitPOPPlacement as PlacementModel
    pop_placements = [
        {"VisitPOPPlacementId": pl.VisitPOPPlacementId, "MaterialCode": pl.MaterialCode, "MaterialName": pl.MaterialName,
         "Line": pm.Line if pm else None, "Type": pm.Type if pm else None, "PhotoUrl": pm.PhotoUrl if pm else None,
         "Quantity": pl.Quantity, "Location": pl.Location}
        for pl, pm in (
            db.query(PlacementModel, PopMaterialModel)
            .outerjoin(PopMaterialModel, PopMaterialModel.Code == PlacementModel.MaterialCode)
            .filter(PlacementModel.VisitId == visit_id)
            .order_by(PlacementModel.VisitPOPPlacementId)
            .all()
        )
    ]

    # Market news
    news = [
        {"MarketNewsId": n.MarketNewsId, "Tags": n.Tags, "Notes": n.Notes, "CreatedAt": n.CreatedAt.isoformat() if n.CreatedAt else None}
        for n in db.query(MNModel).filter(MNModel.VisitId == visit_id).all()
    ]

    # Photos
    photo_rows = db.query(VPModel, FileModel).join(FileModel, FileModel.FileId == VPModel.FileId).filter(VPModel.VisitId == visit_id).all()
    photos = []
    for vp, f in photo_rows:
        url = storage.get_url(f.BlobKey) if f.BlobKey else (f.Url or "")
        photos.append({"FileId": f.FileId, "PhotoType": vp.PhotoType, "url": url, "Notes": vp.Notes})

    # Proveedores del PDV (dato del PDV: persiste entre visitas, no es de la visita)
    sup_rows = (
        db.query(PdvSupplierModel)
        .filter(PdvSupplierModel.PdvId == v.PdvId, PdvSupplierModel.IsActive == True)
        .order_by(PdvSupplierModel.Name)
        .all()
    )
    st_ids = {s.SupplierTypeId for s in sup_rows if s.SupplierTypeId}
    st_map = (
        {t.SupplierTypeId: t.Name for t in db.query(SupplierTypeModel).filter(SupplierTypeModel.SupplierTypeId.in_(st_ids)).all()}
        if st_ids else {}
    )
    sel_ids = {s.SupplierSellerId for s in sup_rows if s.SupplierSellerId}
    sel_map = (
        {se.SupplierSellerId: se for se in db.query(SupplierSellerModel).filter(SupplierSellerModel.SupplierSellerId.in_(sel_ids)).all()}
        if sel_ids else {}
    )
    suppliers = []
    for s in sup_rows:
        try:
            prods = _json.loads(s.Products) if s.Products else []
        except (ValueError, TypeError):
            prods = []
        seller = sel_map.get(s.SupplierSellerId) if s.SupplierSellerId else None
        suppliers.append({
            "PdvSupplierId": s.PdvSupplierId,
            "SupplierId": s.SupplierId,
            "Name": s.Name,
            "Phone": s.Phone,
            "SupplierType": st_map.get(s.SupplierTypeId),
            "Products": prods,
            "SellerName": seller.Name if seller else None,
            "SellerPhone": (seller.Phone or None) if seller else None,
        })

    return {
        "visit": {
            "VisitId": v.VisitId, "PdvId": v.PdvId, "UserId": v.UserId,
            "Status": v.Status, "OpenedAt": v.OpenedAt.isoformat() if v.OpenedAt else None,
            "ClosedAt": v.ClosedAt.isoformat() if v.ClosedAt else None,
            "CloseReason": v.CloseReason,
        },
        "pdv": {"PdvId": pdv.PdvId, "Name": pdv.Name, "Address": pdv.Address, "Channel": getattr(pdv, "ChannelName", None) or getattr(pdv, "Channel", None)} if pdv else None,
        "user": {"UserId": user.UserId, "DisplayName": user.DisplayName, "Email": user.Email} if user else None,
        "answers": answers,
        "coverage": coverage,
        "pop": pop,
        "popPlacements": pop_placements,
        "marketNews": news,
        "photos": photos,
        "suppliers": suppliers,
    }


@router.post("", response_model=Visit, status_code=201)
def create_visit(
    data: VisitCreate,
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    # 1. Validar PDV existe y está activo
    pdv = db.query(PDVModel).filter(PDVModel.PdvId == data.PdvId).first()
    if not pdv:
        raise HTTPException(status_code=400, detail="PDV no existe")
    if not pdv.IsActive:
        raise HTTPException(status_code=400, detail="No se puede crear visita en un PDV inactivo")

    # 2. Validar ownership: el TM Rep sólo crea visitas para sí mismo (admin puede crear para otros)
    role = get_user_role(db, current_user.UserId)
    if role != "admin" and data.UserId != current_user.UserId:
        raise HTTPException(
            status_code=403,
            detail="Sólo podés crear visitas a tu nombre",
        )

    # 3. No permitir crear una visita nueva si el usuario ya tiene CUALQUIER visita OPEN/IN_PROGRESS
    # with_for_update() locks the row to prevent race conditions from double-tap
    open_visit = (
        db.query(VisitModel)
        .filter(
            VisitModel.UserId == data.UserId,
            VisitModel.Status.in_(["OPEN", "IN_PROGRESS"]),
        )
        .with_for_update(skip_locked=True)
        .first()
    )
    if open_visit:
        # Idempotencia para el MISMO PDV: si el usuario ya tiene una visita abierta
        # en este mismo PDV, devolvemos esa en vez de crear una nueva (no 409). Esto
        # evita visitas duplicadas cuando el front re-dispara el check-in: pérdida del
        # estado optimista offline, un refetch que reexpone el botón, o un segundo
        # visit_create encolado offline. El sync worker mapea el tempId a esta visita,
        # de modo que las ops dependientes (respuestas, cobertura, fotos) caen sobre
        # la única visita real. La mandatory-actions/RouteDayPdv ya se setearon al
        # crearla, por eso retornamos temprano sin re-ejecutar ese setup.
        if open_visit.PdvId == data.PdvId:
            return open_visit
        open_pdv = db.query(PDVModel).filter(PDVModel.PdvId == open_visit.PdvId).first()
        open_pdv_name = open_pdv.Name if open_pdv else f"PDV #{open_visit.PdvId}"
        raise HTTPException(
            status_code=409,
            detail=f"Tenés una visita abierta en {open_pdv_name}. Cerrala antes de hacer check-in.",
        )

    # 4. Validar Status del request si vino
    if data.Status and data.Status not in _VALID_STATUSES:
        raise HTTPException(
            status_code=400,
            detail=f"Status inválido. Permitidos: {sorted(_VALID_STATUSES)}",
        )

    # 4b. No permitir crear visitas directamente como COMPLETED/CLOSED
    if data.Status and data.Status in _TERMINAL_STATUSES:
        raise HTTPException(
            status_code=400,
            detail=f"No se puede crear una visita con Status '{data.Status}'. Solo se permite OPEN o IN_PROGRESS.",
        )

    # RouteDayId que manda el front: se descarta (sin rechazar la visita) si ese día no es
    # del usuario de la visita o quedó en una fecha FUTURA — un celular con datos viejos u
    # offline puede mandar el id de un día que el tablero de rutas ya movió, y la visita
    # ataría y marcaría EN CURSO un día que todavía no llegó. Días pasados se respetan
    # (visitas offline que sincronizan después). Descartado, sigue el auto-resolve de abajo.
    route_day_id = data.RouteDayId
    day_reassigned = False
    if route_day_id:
        from ..models.route import today_ar
        sent_day = db.query(RouteDayModel).filter(RouteDayModel.RouteDayId == route_day_id).first()
        # Día que ahora es de otro trade (prestado / reasignado): la visita NO lo toca —ni lo
        # ata ni mueve el avance de sus PDVs, que son de quien lo tiene— y se le avisa a la app.
        day_reassigned = sent_day is not None and sent_day.AssignedUserId != data.UserId
        if sent_day is None or day_reassigned or sent_day.WorkDate > today_ar():
            route_day_id = None

    v = VisitModel(
        PdvId=data.PdvId,
        UserId=data.UserId,
        RouteDayId=route_day_id,
        Status=data.Status,
        FormId=data.FormId,
        FormVersion=data.FormVersion,
        FormStatus=data.FormStatus,
        MaterialExternalId=data.MaterialExternalId,
        CloseReason=data.CloseReason,
    )
    db.add(v)
    db.commit()
    db.refresh(v)

    # Auto-resolver RouteDayId si el front no lo mandó: atar la visita a la ruta
    # de HOY del usuario si este PDV está en ella. El front lo pasa por navigation
    # state y se pierde fácil (buscar PDV, kiosco cercano, reload, sync offline);
    # sin esto la visita queda huérfana y el progreso de la ruta no avanza.
    if not v.RouteDayId:
        resolved = _resolve_route_day_id(v.UserId, v.PdvId, db)
        if resolved:
            v.RouteDayId = resolved
            db.commit()
            db.refresh(v)

    # Mark RouteDayPdv as IN_PROGRESS when visit is opened
    if v.RouteDayId:
        from ..models.route import RouteDayPdv as RouteDayPdvModel
        rdp = (
            db.query(RouteDayPdvModel)
            .filter(
                RouteDayPdvModel.RouteDayId == v.RouteDayId,
                RouteDayPdvModel.PdvId == v.PdvId,
            )
            .first()
        )
        if rdp and rdp.ExecutionStatus == "PENDING":
            rdp.ExecutionStatus = "IN_PROGRESS"
            db.commit()

    # Auto-create mandatory actions for this visit
    _create_mandatory_actions(v, db)
    # Carry over BACKLOG actions from previous visits to this PDV
    _carry_over_backlog(v, db)

    v.RouteDayReassigned = day_reassigned  # atributo de respuesta, no es columna
    return v


def _create_mandatory_actions(visit: VisitModel, db: Session):
    """Create VisitAction entries for each applicable MandatoryActivity."""
    pdv = db.query(PDVModel).filter(PDVModel.PdvId == visit.PdvId).first()
    channel_id = pdv.ChannelId if pdv else None

    # Get route from RouteDayId if present
    route_id = None
    if visit.RouteDayId:
        rd = db.query(RouteDayModel).filter(RouteDayModel.RouteDayId == visit.RouteDayId).first()
        if rd:
            route_id = rd.RouteId

    # Find applicable mandatory activities (global + channel match + route match)
    q = db.query(MAModel).filter(MAModel.IsActive== True)
    templates = q.all()

    for t in templates:
        # Scope check: if template has ChannelId, PDV must match
        if t.ChannelId is not None and t.ChannelId != channel_id:
            continue
        # Scope check: if template has RouteId, visit must be on that route
        if t.RouteId is not None and t.RouteId != route_id:
            continue

        action = VisitActionModel(
            VisitId=visit.VisitId,
            ActionType=t.ActionType,
            Description=t.Description,
            DetailsJson=t.DetailsJson,
            PhotoRequired=False,
            IsMandatory=True,
            MandatoryActivityId=t.MandatoryActivityId,
            Status="PENDING",
        )
        db.add(action)
    db.commit()


def _carry_over_backlog(visit: VisitModel, db: Session):
    """Find BACKLOG actions from previous closed visits to same PDV and re-create them."""
    # Get the most recent closed visit to this PDV (excluding current)
    prev_visits = (
        db.query(VisitModel)
        .filter(
            VisitModel.PdvId == visit.PdvId,
            VisitModel.VisitId != visit.VisitId,
            VisitModel.Status.in_(("CLOSED", "COMPLETED")),
        )
        .order_by(VisitModel.ClosedAt.desc())
        .limit(1)
        .all()
    )
    if not prev_visits:
        return

    prev = prev_visits[0]
    backlog_actions = (
        db.query(VisitActionModel)
        .filter(
            VisitActionModel.VisitId == prev.VisitId,
            VisitActionModel.Status == "BACKLOG",
        )
        .all()
    )

    # Batch-load existing mandatory activity IDs for this visit to avoid N+1
    existing_ma_ids = set(
        row[0] for row in
        db.query(VisitActionModel.MandatoryActivityId)
        .filter(
            VisitActionModel.VisitId == visit.VisitId,
            VisitActionModel.MandatoryActivityId.isnot(None),
        ).all()
    )

    for ba in backlog_actions:
        if ba.MandatoryActivityId and ba.MandatoryActivityId in existing_ma_ids:
            continue

        action = VisitActionModel(
            VisitId=visit.VisitId,
            ActionType=ba.ActionType,
            Description=f"[BACKLOG] {ba.Description or ''}".strip(),
            DetailsJson=ba.DetailsJson,
            PhotoRequired=False,
            IsMandatory=True,
            MandatoryActivityId=ba.MandatoryActivityId,
            Status="PENDING",
        )
        db.add(action)
    db.commit()


@router.patch("/{visit_id}", response_model=Visit)
def update_visit(
    visit_id: int,
    data: VisitUpdate,
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    v = db.query(VisitModel).filter(VisitModel.VisitId == visit_id).first()
    if not v:
        raise HTTPException(status_code=404, detail="Visita no encontrada")

    # Ownership: sólo el dueño o admin
    _check_visit_ownership(v, current_user, db)

    dump = data.model_dump(exclude_unset=True)

    # Validar transición de Status si está cambiando
    new_status = dump.get("Status")
    if new_status is not None and new_status != v.Status:
        if new_status not in _VALID_STATUSES:
            raise HTTPException(
                status_code=400,
                detail=f"Status inválido. Permitidos: {sorted(_VALID_STATUSES)}",
            )
        current_status = v.Status or "OPEN"
        if current_status in _TERMINAL_STATUSES:
            raise HTTPException(
                status_code=409,
                detail=f"La visita ya está {current_status}, no se puede modificar",
            )
        allowed = _TRANSITIONS.get(current_status, set())
        if new_status not in allowed:
            raise HTTPException(
                status_code=400,
                detail=f"Transición inválida {current_status} → {new_status}",
            )

    is_closing = dump.get("Status") in ("CLOSED", "COMPLETED") and v.ClosedAt is None
    if is_closing:
        dump["ClosedAt"] = dump.get("ClosedAt") or datetime.now(timezone.utc)
    for k, val in dump.items():
        setattr(v, k, val)
    db.commit()
    db.refresh(v)

    # On close: mark incomplete mandatory actions as BACKLOG + update RouteDayPdv status
    if is_closing:
        _mark_backlog(v.VisitId, db)
        _update_route_day_pdv_status(v, db)

    return v


def _resolve_route_day_id(user_id: int, pdv_id: int, db: Session):
    """Busca la ruta de HOY del usuario que contenga este PDV, para atar visitas
    que llegaron sin RouteDayId (el front lo pasa por navigation state y se pierde
    fácil: buscar PDV, kiosco cercano, reload, sync offline). Devuelve el
    RouteDayId o None."""
    from ..models.route import RouteDayPdv as RouteDayPdvModel, today_ar
    row = (
        db.query(RouteDayModel.RouteDayId)
        .join(RouteDayPdvModel, RouteDayPdvModel.RouteDayId == RouteDayModel.RouteDayId)
        .filter(
            RouteDayModel.AssignedUserId == user_id,
            RouteDayModel.WorkDate == today_ar(),  # fecha AR (server en UTC: después de las 21 h era mañana)
            RouteDayPdvModel.PdvId == pdv_id,
        )
        .first()
    )
    return row[0] if row else None


def _update_route_day_pdv_status(visit: VisitModel, db: Session):
    """Al cerrar la visita, marca el RouteDayPdv correspondiente como DONE.
    Si la visita llegó sin RouteDayId, intenta resolverlo (visita huérfana) para
    que igual cuente en el progreso de la ruta."""
    route_day_id = visit.RouteDayId or _resolve_route_day_id(visit.UserId, visit.PdvId, db)
    if not route_day_id:
        return
    if not visit.RouteDayId:
        visit.RouteDayId = route_day_id  # persistir el vínculo resuelto
    from ..models.route import RouteDayPdv as RouteDayPdvModel
    rdp = (
        db.query(RouteDayPdvModel)
        .filter(
            RouteDayPdvModel.RouteDayId == route_day_id,
            RouteDayPdvModel.PdvId == visit.PdvId,
        )
        .first()
    )
    if rdp:
        rdp.ExecutionStatus = "DONE"
        db.commit()


def _mark_backlog(visit_id: int, db: Session):
    """Mark incomplete mandatory actions as BACKLOG so they carry over."""
    pending = (
        db.query(VisitActionModel)
        .filter(
            VisitActionModel.VisitId == visit_id,
            VisitActionModel.IsMandatory== True,
            VisitActionModel.Status == "PENDING",
        )
        .all()
    )
    for a in pending:
        a.Status = "BACKLOG"
    if pending:
        db.commit()


@router.post("/{visit_id}/reopen", response_model=Visit)
def reopen_visit(
    visit_id: int,
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    """Reabre una visita cerrada HOY (fecha AR) para corregirla: cargar una foto
    que faltó, o deshacer un "PDV cerrado" marcado en el kiosco equivocado.
    Solo el dueño (o admin), y solo si no tiene otra visita abierta. Al volver a
    cerrarla corre de nuevo el cierre normal (backlog + RouteDayPdv DONE)."""
    from ..models.audit import AuditEvent as AuditEventModel
    from ..models.route import RouteDayPdv as RouteDayPdvModel, today_ar
    import json as _json

    v = db.query(VisitModel).filter(VisitModel.VisitId == visit_id).first()
    if not v:
        raise HTTPException(status_code=404, detail="Visita no encontrada")
    _check_visit_ownership(v, current_user, db)
    if v.Status not in _TERMINAL_STATUSES:
        raise HTTPException(status_code=409, detail="La visita no está cerrada")
    opened = v.OpenedAt if v.OpenedAt.tzinfo else v.OpenedAt.replace(tzinfo=timezone.utc)
    if (opened - timedelta(hours=3)).date() != today_ar():
        raise HTTPException(status_code=409, detail="Solo se pueden reabrir visitas del día")
    other_open = (
        db.query(VisitModel)
        .filter(
            VisitModel.UserId == v.UserId,
            VisitModel.VisitId != v.VisitId,
            VisitModel.Status.in_(["OPEN", "IN_PROGRESS"]),
        )
        .first()
    )
    if other_open:
        raise HTTPException(status_code=409, detail="Tenés otra visita abierta. Cerrala antes de reabrir esta.")

    before = {"Status": v.Status, "ClosedAt": v.ClosedAt, "CloseReason": v.CloseReason}
    v.Status = "OPEN"
    v.ClosedAt = None
    if (v.CloseReason or "").startswith("PDV_CERRADO"):
        v.CloseReason = None  # el PDV no estaba cerrado: se carga la gestión
    if v.RouteDayId:
        rdp = (
            db.query(RouteDayPdvModel)
            .filter(RouteDayPdvModel.RouteDayId == v.RouteDayId, RouteDayPdvModel.PdvId == v.PdvId)
            .first()
        )
        if rdp and rdp.ExecutionStatus == "DONE":
            rdp.ExecutionStatus = "IN_PROGRESS"
    db.add(AuditEventModel(
        UserId=current_user.UserId, Entity="Visit", EntityId=str(v.VisitId), Action="VISIT_REOPEN",
        PayloadJson=_json.dumps({"antes": before, "despues": {"Status": "OPEN"}}, default=str, ensure_ascii=False),
    ))
    db.commit()
    db.refresh(v)
    return v


@router.delete("/{visit_id}", status_code=204)
def delete_visit(
    visit_id: int,
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    v = db.query(VisitModel).filter(VisitModel.VisitId == visit_id).first()
    if not v:
        raise HTTPException(status_code=404, detail="Visita no encontrada")
    # Sólo admin puede borrar visitas (los TM Reps no, así no pueden ocultar evidencia)
    role = get_user_role(db, current_user.UserId)
    if role != "admin":
        raise HTTPException(status_code=403, detail="Sólo un admin puede borrar visitas")
    # Borrar tablas hijas que pueden no tener CASCADE en la DB
    from ..models.visit import VisitPhoto as VisitPhotoModel
    from ..models.visit_loose import VisitLooseSurvey as LooseModel
    from ..models.market_news import MarketNews as MNModel
    from ..models.incident import Incident as IncidentModel
    from ..models.pop_material import VisitPOPPlacement as PlacementModel
    for child in (VisitAnswerModel, VisitCheckModel, VisitActionModel,
                  CoverageModel, POPModel, VisitFormTimeModel,
                  VisitPhotoModel, LooseModel, PlacementModel):
        db.query(child).filter(child.VisitId == visit_id).delete()
    # Nullificar FK opcionales
    db.query(MNModel).filter(MNModel.VisitId == visit_id).delete()
    db.query(IncidentModel).filter(IncidentModel.VisitId == visit_id).update({IncidentModel.VisitId: None})
    from ..models.pdv_note import PdvNote as NoteModel
    db.query(NoteModel).filter(NoteModel.VisitId == visit_id).update({NoteModel.VisitId: None})
    db.delete(v)
    db.commit()


# ── Visit Answers ──────────────────────────────────────────

@router.get("/{visit_id}/answers", response_model=list[VisitAnswer])
def list_visit_answers(
    visit_id: int,
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    v = db.query(VisitModel).filter(VisitModel.VisitId == visit_id).first()
    if not v:
        raise HTTPException(status_code=404, detail="Visita no encontrada")

    # Ownership check: only the visit owner or supervisor+ can see answers
    role = get_user_role(db, current_user.UserId)
    if v.UserId != current_user.UserId and role not in ("admin", "territory_manager", "regional_manager"):
        raise HTTPException(
            status_code=403,
            detail="Sólo el dueño de la visita o un supervisor pueden ver las respuestas",
        )

    return (
        db.query(VisitAnswerModel)
        .filter(VisitAnswerModel.VisitId == visit_id)
        .order_by(VisitAnswerModel.AnswerId)
        .all()
    )


@router.post("/{visit_id}/answers", response_model=list[VisitAnswer], status_code=201)
def save_visit_answers(
    visit_id: int,
    data: VisitAnswerBulk,
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    v = db.query(VisitModel).filter(VisitModel.VisitId == visit_id).first()
    if not v:
        raise HTTPException(status_code=404, detail="Visita no encontrada")

    # Ownership
    _check_visit_ownership(v, current_user, db)

    # No permitir modificar respuestas si la visita ya está cerrada
    current_status = (v.Status or "OPEN").upper()
    if current_status in _TERMINAL_STATUSES:
        raise HTTPException(
            status_code=409,
            detail="No se puede modificar respuestas de una visita cerrada",
        )

    # Delete existing answers for this visit to allow re-submission
    db.query(VisitAnswerModel).filter(VisitAnswerModel.VisitId == visit_id).delete()
    created = []
    for ans in data.answers:
        row = VisitAnswerModel(
            VisitId=visit_id,
            QuestionId=ans.QuestionId,
            ValueText=ans.ValueText,
            ValueNumber=ans.ValueNumber,
            ValueBool=ans.ValueBool,
            OptionId=ans.OptionId,
            ValueJson=ans.ValueJson,
        )
        db.add(row)
        created.append(row)
    db.commit()
    for r in created:
        db.refresh(r)
    return created


# ── Visit Close Validation ─────────────────────────────────

@router.post("/{visit_id}/validate-close")
def validate_visit_close(visit_id: int, db: Session = Depends(get_db)):
    """Check if mandatory fields are filled before allowing visit close."""
    v = db.query(VisitModel).filter(VisitModel.VisitId == visit_id).first()
    if not v:
        raise HTTPException(status_code=404, detail="Visita no encontrada")

    missing = []

    # Find forms assigned to this route day
    form_ids: list[int] = []
    if v.RouteDayId:
        rd = db.query(RouteDayModel).filter(RouteDayModel.RouteDayId == v.RouteDayId).first()
        if rd:
            rfs = db.query(RouteFormModel).filter(RouteFormModel.RouteId == rd.RouteId).all()
            form_ids = [rf.FormId for rf in rfs]

    if form_ids:
        # Get required questions from assigned forms
        required_qs = (
            db.query(FormQuestionModel)
            .filter(FormQuestionModel.FormId.in_(form_ids), FormQuestionModel.IsRequired == True)
            .all()
        )
        if required_qs:
            from ..utils.form_rules import is_question_visible

            answers_by_qid = {
                a.QuestionId: a
                for a in db.query(VisitAnswerModel)
                .filter(VisitAnswerModel.VisitId == visit_id)
                .all()
            }
            for q in required_qs:
                # Oculta por showIf → no se exige (igual que SurveyForm).
                if q.QuestionId not in answers_by_qid and is_question_visible(q, answers_by_qid):
                    missing.append({"questionId": q.QuestionId, "label": q.Label, "formId": q.FormId})

    # Check mandatory steps from paso-a-paso (pasos 6, 10, 11)
    # Paso 6: Proveedor de cigarrillos
    pdv = db.query(PDVModel).filter(PDVModel.PdvId == v.PdvId).first()
    if pdv and pdv.DistributorId is None:
        missing.append({"label": "Proveedor de cigarrillos no asignado (paso 6)"})

    # Paso 10: Cobertura y precios
    # - Productos propios (Espert): obligatorios CADA visita
    # - Productos competencia: obligatorios cada N visitas (configurable)
    from ..routers.app_settings import get_setting

    coverage_count = db.query(CoverageModel).filter(CoverageModel.VisitId == visit_id).count()
    if coverage_count == 0:
        missing.append({"label": "Cobertura y precios no completada (paso 10)"})
    else:
        # Own products: always required
        own_coverage = (
            db.query(CoverageModel)
            .join(ProductModel, CoverageModel.ProductId == ProductModel.ProductId)
            .filter(CoverageModel.VisitId == visit_id, ProductModel.IsOwn == True)
            .count()
        )
        if own_coverage == 0:
            missing.append({"label": "Faltan productos Espert en cobertura (obligatorios cada visita)"})

        # Competitor products: required every N visits
        n_str = get_setting(db, "competitor_coverage_every_n_visits")
        n = int(n_str) if n_str.isdigit() else 4

        # Count closed visits to this PDV (before this one)
        closed_visits_count = (
            db.query(VisitModel)
            .filter(
                VisitModel.PdvId == v.PdvId,
                VisitModel.VisitId != visit_id,
                VisitModel.Status.in_(["CLOSED", "COMPLETED"]),
            )
            .count()
        )
        # Visit number (1-based): this is visit #(closed+1)
        visit_number = closed_visits_count + 1
        competitor_due = (visit_number % n) == 0 or visit_number == 1  # first visit + every N

        if competitor_due:
            competitor_coverage = (
                db.query(CoverageModel)
                .join(ProductModel, CoverageModel.ProductId == ProductModel.ProductId)
                .filter(CoverageModel.VisitId == visit_id, ProductModel.IsOwn == False)
                .count()
            )
            if competitor_coverage == 0:
                missing.append({"label": f"Cobertura de competencia obligatoria (cada {n} visitas, visita #{visit_number})"})

    # Paso 11: Censo POP
    pop_count = db.query(POPModel).filter(POPModel.VisitId == visit_id).count()
    if pop_count == 0:
        missing.append({"label": "Censo de materiales POP no completado (paso 11)"})

    # Photos are optional — no longer block visit close

    return {
        "valid": len(missing) == 0,
        "missing": missing,
    }


# ── Visit Checks (GPS check-in / check-out) ────────────────

@router.get("/{visit_id}/checks")
def list_visit_checks(visit_id: int, db: Session = Depends(get_db)):
    rows = (
        db.query(VisitCheckModel)
        .filter(VisitCheckModel.VisitId == visit_id)
        .order_by(VisitCheckModel.Ts)
        .all()
    )
    return [
        {
            "VisitCheckId": r.VisitCheckId,
            "CheckType": r.CheckType,
            "Ts": r.Ts.isoformat() if r.Ts else None,
            "Lat": float(r.Lat) if r.Lat is not None else None,
            "Lon": float(r.Lon) if r.Lon is not None else None,
            "AccuracyMeters": float(r.AccuracyMeters) if r.AccuracyMeters is not None else None,
            "DistanceToPdvM": float(r.DistanceToPdvM) if r.DistanceToPdvM is not None else None,
        }
        for r in rows
    ]


@router.post("/{visit_id}/checks", status_code=201)
def create_visit_check(
    visit_id: int,
    data: dict,
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    """Payload: { CheckType: 'IN'|'OUT', Lat, Lon, AccuracyMeters?, DistanceToPdvM?, BatteryPct? }"""
    v = db.query(VisitModel).filter(VisitModel.VisitId == visit_id).first()
    if not v:
        raise HTTPException(status_code=404, detail="Visita no encontrada")

    # Sólo el dueño o admin
    _check_visit_ownership(v, current_user, db)

    check_type = (data.get("CheckType") or "").upper()
    if check_type not in ("IN", "OUT"):
        raise HTTPException(status_code=400, detail="CheckType debe ser IN u OUT")

    # Validar que la visita esté en un estado donde tiene sentido el check
    current_status = (v.Status or "OPEN").upper()
    if check_type == "IN" and current_status in _TERMINAL_STATUSES:
        raise HTTPException(
            status_code=409,
            detail="No se puede hacer check-in en una visita ya cerrada",
        )

    # Validar coordenadas si vienen
    lat = data.get("Lat")
    lon = data.get("Lon")
    if lat is not None and (lat < -90 or lat > 90):
        raise HTTPException(status_code=400, detail="Latitud fuera de rango (-90 a 90)")
    if lon is not None and (lon < -180 or lon > 180):
        raise HTTPException(status_code=400, detail="Longitud fuera de rango (-180 a 180)")

    # % de batería (opcional). Lo clampeamos a 0-100 y descartamos basura.
    battery_pct = data.get("BatteryPct")
    if battery_pct is not None:
        try:
            battery_pct = max(0, min(100, int(round(float(battery_pct)))))
        except (TypeError, ValueError):
            battery_pct = None

    row = VisitCheckModel(
        VisitId=visit_id,
        CheckType=check_type,
        Ts=datetime.now(timezone.utc),
        Lat=lat,
        Lon=lon,
        AccuracyMeters=data.get("AccuracyMeters"),
        DistanceToPdvM=data.get("DistanceToPdvM"),
        BatteryPct=battery_pct,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return {
        "VisitCheckId": row.VisitCheckId,
        "CheckType": row.CheckType,
        "Ts": row.Ts.isoformat() if row.Ts else None,
        "Lat": float(row.Lat) if row.Lat is not None else None,
        "Lon": float(row.Lon) if row.Lon is not None else None,
    }


# ── Form Times (tracking) ──────────────────────────────────

@router.get("/{visit_id}/form-times")
def list_form_times(visit_id: int, db: Session = Depends(get_db)):
    rows = db.query(VisitFormTimeModel).filter(VisitFormTimeModel.VisitId == visit_id).all()
    return [
        {"FormId": r.FormId, "ElapsedSeconds": r.ElapsedSeconds}
        for r in rows
    ]


@router.post("/{visit_id}/form-times")
def upsert_form_times(visit_id: int, data: dict, db: Session = Depends(get_db)):
    """Payload: { form_times: [{ FormId, ElapsedSeconds }] }. Suma el tiempo al registro existente."""
    v = db.query(VisitModel).filter(VisitModel.VisitId == visit_id).first()
    if not v:
        raise HTTPException(status_code=404, detail="Visita no encontrada")
    items = data.get("form_times", [])
    for item in items:
        fid = item.get("FormId")
        try:
            seconds = int(item.get("ElapsedSeconds", 0))
        except (ValueError, TypeError):
            continue
        if not fid or seconds <= 0:
            continue
        row = (
            db.query(VisitFormTimeModel)
            .filter(VisitFormTimeModel.VisitId == visit_id, VisitFormTimeModel.FormId == fid)
            .first()
        )
        if row:
            row.ElapsedSeconds = (row.ElapsedSeconds or 0) + seconds
        else:
            row = VisitFormTimeModel(VisitId=visit_id, FormId=fid, ElapsedSeconds=seconds)
            db.add(row)
    db.commit()
    return {"ok": True}
