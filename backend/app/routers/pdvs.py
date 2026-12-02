import uuid
from datetime import date, datetime, timedelta, timezone
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import func as sqlfunc, or_
from sqlalchemy.orm import Session
from ..database import get_db
from ..models import PDV as PDVModel, Channel, SubChannel, PdvContact as PdvContactModel, Distributor
from ..models import User as UserModel
from ..models.pdv import PdvDistributor as PdvDistributorModel
from ..models.route import Route as RouteModel, RoutePdv as RoutePdvModel, RouteDayPdv as RouteDayPdvModel
from ..models.pdv import PdvPhoto as PdvPhotoModel, PdvAssignment as PdvAssignmentModel
from ..models.pdv_kpi import PdvKpiSnapshot as PdvKpiModel
from ..models.pdv_note import PdvNote as PdvNoteModel
from ..models.pdv_product_category import PdvProductCategory as PdvProductCategoryModel
from ..models.pdv_supplier import PdvSupplier as PdvSupplierModel
from ..models.visit import Visit as VisitModel, VisitCheck, VisitAnswer, VisitPhoto as VisitPhotoModel
from ..models.visit_action import VisitAction as VisitActionModel
from ..models.visit_coverage import VisitCoverage as VisitCoverageModel
from ..models.visit_loose import VisitLooseSurvey as VisitLooseModel
from ..models.visit_pop import VisitPOPItem as VisitPOPModel
from ..models.pop_material import VisitPOPPlacement as VisitPOPPlacementModel
from ..models.visit_form_time import VisitFormTime as VisitFormTimeModel
from ..models.market_news import MarketNews as MarketNewsModel
from ..models.incident import Incident as IncidentModel
from ..schemas.pdv import Pdv, PdvCreate, PdvUpdate, PdvContactCreate, DistributorInfo, volume_to_category
from ..schemas.pdv_contact import PdvContact
from ..auth import require_role, get_current_user, get_user_role, ROLE_HIERARCHY
from ..hierarchy import visible_pdv_ids
from ..utils.pagination import PageParams, paginate, make_page
from ..utils.geo_zones import zone_id_from_coords
from ..models.chain import Chain as ChainModel
from ..services import chains as chain_svc
from ..schemas.pdv_supplier import PdvSupplier as PdvSupplierSchema
from ..schemas.pdv_product_category import PdvProductCategory as PdvProductCategorySchema
from ..services.coverage_semantics import get_coverage_cutoff, row_is_known
from ..services.suppliers import serialize_pdv_suppliers

router = APIRouter(prefix="/pdvs", tags=["PDVs"])


def _visible_pdv_ids(db: Session, user: UserModel) -> set[int] | None:
    """Return the set of PdvIds visible to this user, or None if they can see all.

    Delega en el helper unificado de hierarchy (sub-árbol completo + uno mismo;
    admin = None). Reemplaza la lógica vieja que dejaba ver todo a regional_manager,
    solo expandía a reportes directos del territory_manager e ignoraba a ejecutivos.
    """
    return visible_pdv_ids(db, user)


def _sync_distributors(db: Session, pdv_id: int, distributor_ids: list[int]):
    """Replace all distributor associations for a PDV."""
    db.query(PdvDistributorModel).filter(PdvDistributorModel.PdvId == pdv_id).delete()
    for did in distributor_ids:
        db.add(PdvDistributorModel(PdvId=pdv_id, DistributorId=did))


def _get_distributors(db: Session, pdv_id: int) -> list[DistributorInfo]:
    """Get distributor list for a PDV."""
    rows = (
        db.query(Distributor)
        .join(PdvDistributorModel, PdvDistributorModel.DistributorId == Distributor.DistributorId)
        .filter(PdvDistributorModel.PdvId == pdv_id)
        .order_by(Distributor.Name)
        .all()
    )
    return [DistributorInfo(DistributorId=r.DistributorId, Name=r.Name) for r in rows]


def _pdvs_to_response_batch(pdvs: list[PDVModel], db: Session) -> list[dict]:
    """Batch version: preloads channels, subchannels, contacts, distributors in 4 queries instead of N*4."""
    if not pdvs:
        return []

    pdv_ids = [p.PdvId for p in pdvs]
    ch_ids = {p.ChannelId for p in pdvs if p.ChannelId}
    sc_ids = {p.SubChannelId for p in pdvs if p.SubChannelId}

    ch_map = {c.ChannelId: c.Name for c in db.query(Channel).filter(Channel.ChannelId.in_(ch_ids)).all()} if ch_ids else {}
    sc_map = {s.SubChannelId: s.Name for s in db.query(SubChannel).filter(SubChannel.SubChannelId.in_(sc_ids)).all()} if sc_ids else {}
    chain_map = chain_svc.chain_info_map(db, {p.ChainId for p in pdvs if p.ChainId})

    all_contacts = db.query(PdvContactModel).filter(PdvContactModel.PdvId.in_(pdv_ids)).order_by(PdvContactModel.PdvContactId).all()
    contacts_map: dict[int, list] = {}
    for c in all_contacts:
        contacts_map.setdefault(c.PdvId, []).append(c)

    all_pd = (
        db.query(PdvDistributorModel, Distributor)
        .join(Distributor, Distributor.DistributorId == PdvDistributorModel.DistributorId)
        .filter(PdvDistributorModel.PdvId.in_(pdv_ids))
        .order_by(Distributor.Name)
        .all()
    )
    dist_map: dict[int, list] = {}
    for pd, d in all_pd:
        dist_map.setdefault(pd.PdvId, []).append(DistributorInfo(DistributorId=d.DistributorId, Name=d.Name))

    result = []
    for pdv in pdvs:
        channel_name = ch_map.get(pdv.ChannelId) if pdv.ChannelId else None
        if channel_name is None and pdv.Channel:
            channel_name = pdv.Channel
        subchannel_name = sc_map.get(pdv.SubChannelId) if pdv.SubChannelId else None
        chain = chain_map.get(pdv.ChainId) if pdv.ChainId else None

        result.append(Pdv(
            PdvId=pdv.PdvId, Code=pdv.Code, Name=pdv.Name,
            BusinessName=getattr(pdv, "BusinessName", None),
            Channel=pdv.Channel, ChannelId=pdv.ChannelId, SubChannelId=pdv.SubChannelId,
            Address=pdv.Address, City=pdv.City, ZoneId=pdv.ZoneId,
            DistributorId=pdv.DistributorId, Lat=pdv.Lat, Lon=pdv.Lon,
            ContactName=pdv.ContactName, ContactPhone=pdv.ContactPhone,
            OpeningTime=getattr(pdv, "OpeningTime", None),
            ClosingTime=getattr(pdv, "ClosingTime", None),
            TimeSlotsJson=getattr(pdv, "TimeSlotsJson", None),
            VisitDay=getattr(pdv, "VisitDay", None),
            DefaultMaterialExternalId=pdv.DefaultMaterialExternalId,
            AssignedUserId=getattr(pdv, "AssignedUserId", None),
            WorksEspertProducts=getattr(pdv, "WorksEspertProducts", None),
            SellsLooseCigarettes=getattr(pdv, "SellsLooseCigarettes", None),
            MonthlyVolume=getattr(pdv, "MonthlyVolume", None),
            Category=getattr(pdv, "Category", None),
            IsActive=pdv.IsActive,
            InactiveReason=getattr(pdv, "InactiveReason", None),
            ReactivateOn=getattr(pdv, "ReactivateOn", None),
            SupplierTypes=getattr(pdv, "SupplierTypes", "").split(",") if getattr(pdv, "SupplierTypes", None) else None,
            CreatedAt=getattr(pdv, "CreatedAt", None),
            UpdatedAt=getattr(pdv, "UpdatedAt", None),
            ChannelName=channel_name, SubChannelName=subchannel_name,
            ChainId=pdv.ChainId,
            ChainName=chain.Name if chain else None,
            ChainKind=chain.Kind if chain else None,
            IsKeyAccount=bool(chain.IsKeyAccount) if chain else False,
            Contacts=[PdvContact.model_validate(c) for c in contacts_map.get(pdv.PdvId, [])],
            Distributors=dist_map.get(pdv.PdvId, []),
        ).model_dump())
    return result


def _pdv_to_response(pdv: PDVModel, db: Session) -> dict:
    """Construye la respuesta Pdv con ChannelName, SubChannelName, Contacts y Distributors."""
    channel_name = None
    subchannel_name = None
    if pdv.ChannelId:
        ch = db.query(Channel).filter(Channel.ChannelId == pdv.ChannelId).first()
        if ch:
            channel_name = ch.Name
    if pdv.SubChannelId:
        sc = db.query(SubChannel).filter(SubChannel.SubChannelId == pdv.SubChannelId).first()
        if sc:
            subchannel_name = sc.Name
    if channel_name is None and pdv.Channel:
        channel_name = pdv.Channel

    contacts = (
        db.query(PdvContactModel)
        .filter(PdvContactModel.PdvId == pdv.PdvId)
        .order_by(PdvContactModel.PdvContactId)
        .all()
    )

    distributors = _get_distributors(db, pdv.PdvId)
    chain = db.query(ChainModel).filter(ChainModel.ChainId == pdv.ChainId).first() if pdv.ChainId else None

    return Pdv(
        PdvId=pdv.PdvId,
        Code=pdv.Code,
        Name=pdv.Name,
        BusinessName=getattr(pdv, "BusinessName", None),
        Channel=pdv.Channel,
        ChannelId=pdv.ChannelId,
        SubChannelId=pdv.SubChannelId,
        Address=pdv.Address,
        City=pdv.City,
        ZoneId=pdv.ZoneId,
        DistributorId=pdv.DistributorId,
        Lat=pdv.Lat,
        Lon=pdv.Lon,
        ContactName=pdv.ContactName,
        ContactPhone=pdv.ContactPhone,
        OpeningTime=getattr(pdv, "OpeningTime", None),
        ClosingTime=getattr(pdv, "ClosingTime", None),
        TimeSlotsJson=getattr(pdv, "TimeSlotsJson", None),
        VisitDay=getattr(pdv, "VisitDay", None),
        DefaultMaterialExternalId=pdv.DefaultMaterialExternalId,
        AssignedUserId=getattr(pdv, "AssignedUserId", None),
        WorksEspertProducts=getattr(pdv, "WorksEspertProducts", None),
        SellsLooseCigarettes=getattr(pdv, "SellsLooseCigarettes", None),
        MonthlyVolume=getattr(pdv, "MonthlyVolume", None),
        Category=getattr(pdv, "Category", None),
        IsActive=pdv.IsActive,
        InactiveReason=getattr(pdv, "InactiveReason", None),
        ReactivateOn=getattr(pdv, "ReactivateOn", None),
        ChannelName=channel_name,
        SubChannelName=subchannel_name,
        ChainId=pdv.ChainId,
        ChainName=chain.Name if chain else None,
        ChainKind=chain.Kind if chain else None,
        IsKeyAccount=bool(chain.IsKeyAccount) if chain else False,
        Contacts=[PdvContact.model_validate(c) for c in contacts],
        Distributors=distributors,
        CreatedAt=pdv.CreatedAt,
        UpdatedAt=pdv.UpdatedAt,
    )


@router.get("")
def list_pdvs(
    skip: int = 0,
    limit: int = Query(default=50, le=1000),
    zone_id: int | None = None,
    distributor_id: int | None = None,
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    q = db.query(PDVModel)

    # Role-based visibility filter
    visible = _visible_pdv_ids(db, current_user)
    if visible is not None:
        q = q.filter(PDVModel.PdvId.in_(visible)) if visible else q.filter(False)

    if zone_id is not None:
        q = q.filter(PDVModel.ZoneId == zone_id)
    if distributor_id is not None:
        # Filter by junction table or legacy field
        pdv_ids_with_dist = (
            db.query(PdvDistributorModel.PdvId)
            .filter(PdvDistributorModel.DistributorId == distributor_id)
            .subquery()
        )
        q = q.filter(
            PDVModel.PdvId.in_(pdv_ids_with_dist) | (PDVModel.DistributorId == distributor_id)
        )
    total = q.count()
    pdvs = q.order_by(PDVModel.PdvId).offset(skip).limit(limit).all()
    items = _pdvs_to_response_batch(pdvs, db)
    return {"items": items, "total": total, "skip": skip, "limit": limit}


def _tri_state_filter(query, column, value: str | None):
    """Filtro tri-estado si/no/nd sobre una columna boolean nullable."""
    if value == "si":
        return query.filter(column == True)  # noqa: E712
    if value == "no":
        return query.filter(column == False)  # noqa: E712
    if value == "nd":
        return query.filter(column.is_(None))
    return query


class AdminPdvFilters:
    """Filtros de la vista Gestión de PDV (compartidos por /admin-list y /admin-ids)."""

    def __init__(
        self,
        zone_id: int | None = None,
        channel_id: int | None = None,
        chain_id: int | None = None,
        key_account: bool | None = None,
        missing_chain: bool = False,
        is_active: bool | None = None,
        assigned_user_id: int | None = None,
        unassigned: bool = False,
        distributor_id: int | None = None,
        no_distributor: bool = False,
        has_coords: bool | None = None,
        has_route: bool | None = None,
        days_since_visit: str | None = Query(None, pattern="^(7|14|30|60|60plus|never)$"),
        visit_freq: str | None = Query(None, pattern="^(0|1-5|6-20|20plus)$"),
        works_espert: str | None = Query(None, pattern="^(si|no|nd)$"),
        sells_loose: str | None = Query(None, pattern="^(si|no|nd)$"),
    ):
        self.zone_id = zone_id
        self.channel_id = channel_id
        self.chain_id = chain_id
        self.key_account = key_account
        self.missing_chain = missing_chain
        self.is_active = is_active
        self.assigned_user_id = assigned_user_id
        self.unassigned = unassigned
        self.distributor_id = distributor_id
        self.no_distributor = no_distributor
        self.has_coords = has_coords
        self.has_route = has_route
        self.days_since_visit = days_since_visit
        self.visit_freq = visit_freq
        self.works_espert = works_espert
        self.sells_loose = sells_loose


def _admin_pdv_query(db: Session, current_user: UserModel, f: AdminPdvFilters, text: str | None):
    """Query de PDVs con los filtros de Gestión aplicados (sin orden ni paginado)."""
    zone_id = f.zone_id
    channel_id = f.channel_id
    is_active = f.is_active
    assigned_user_id = f.assigned_user_id
    unassigned = f.unassigned
    distributor_id = f.distributor_id
    no_distributor = f.no_distributor
    has_coords = f.has_coords
    has_route = f.has_route
    days_since_visit = f.days_since_visit
    visit_freq = f.visit_freq
    works_espert = f.works_espert
    sells_loose = f.sells_loose

    q = db.query(PDVModel)

    visible = _visible_pdv_ids(db, current_user)
    if visible is not None:
        q = q.filter(PDVModel.PdvId.in_(visible)) if visible else q.filter(False)

    if zone_id is not None:
        q = q.filter(PDVModel.ZoneId == zone_id)
    if channel_id is not None:
        q = q.filter(PDVModel.ChannelId == channel_id)
    if f.chain_id is not None:
        q = q.filter(PDVModel.ChainId == f.chain_id)
    if f.key_account is not None:
        ka_ids = db.query(ChainModel.ChainId).filter(ChainModel.IsKeyAccount == True).scalar_subquery()  # noqa: E712
        if f.key_account:
            q = q.filter(PDVModel.ChainId.in_(ka_ids))
        else:
            q = q.filter(or_(PDVModel.ChainId.is_(None), ~PDVModel.ChainId.in_(ka_ids)))
    if f.missing_chain:
        # PDVs de un canal que exige cadena y todavía no la tienen (altas de clientes viejos)
        cadena_channels = (
            db.query(ChainModel.ChannelId)
            .filter(ChainModel.Kind == chain_svc.KIND_CADENA, ChainModel.IsActive == True)  # noqa: E712
            .scalar_subquery()
        )
        q = q.filter(PDVModel.ChainId.is_(None), PDVModel.ChannelId.in_(cadena_channels))
    if is_active is not None:
        q = q.filter(PDVModel.IsActive == is_active)

    if unassigned:
        q = q.filter(PDVModel.AssignedUserId.is_(None))
    elif assigned_user_id is not None:
        q = q.filter(PDVModel.AssignedUserId == assigned_user_id)

    if no_distributor:
        junction_ids = db.query(PdvDistributorModel.PdvId).scalar_subquery()
        q = q.filter(~PDVModel.PdvId.in_(junction_ids), PDVModel.DistributorId.is_(None))
    elif distributor_id is not None:
        pdv_ids_with_dist = (
            db.query(PdvDistributorModel.PdvId)
            .filter(PdvDistributorModel.DistributorId == distributor_id)
            .scalar_subquery()
        )
        q = q.filter(
            PDVModel.PdvId.in_(pdv_ids_with_dist) | (PDVModel.DistributorId == distributor_id)
        )

    if has_coords is True:
        q = q.filter(PDVModel.Lat.isnot(None), PDVModel.Lon.isnot(None))
    elif has_coords is False:
        q = q.filter(or_(PDVModel.Lat.is_(None), PDVModel.Lon.is_(None)))

    if has_route is not None:
        route_exists = (
            db.query(RoutePdvModel.PdvId)
            .filter(RoutePdvModel.PdvId == PDVModel.PdvId)
            .exists()
        )
        q = q.filter(route_exists) if has_route else q.filter(~route_exists)

    q = _tri_state_filter(q, PDVModel.WorksEspertProducts, works_espert)
    q = _tri_state_filter(q, PDVModel.SellsLooseCigarettes, sells_loose)

    # Buckets de última visita / frecuencia: outerjoin a subquery agrupada de
    # Visit, solo cuando algún filtro lo necesita.
    if days_since_visit or visit_freq:
        vs = (
            db.query(
                VisitModel.PdvId.label("PdvId"),
                sqlfunc.count(VisitModel.VisitId).label("cnt"),
                sqlfunc.max(VisitModel.OpenedAt).label("last"),
            )
            .group_by(VisitModel.PdvId)
            .subquery()
        )
        q = q.outerjoin(vs, vs.c.PdvId == PDVModel.PdvId)

        if days_since_visit:
            now = datetime.now(timezone.utc)
            d7, d14, d30, d60 = (now - timedelta(days=n) for n in (7, 14, 30, 60))
            if days_since_visit == "7":
                q = q.filter(vs.c.last >= d7)
            elif days_since_visit == "14":
                q = q.filter(vs.c.last < d7, vs.c.last >= d14)
            elif days_since_visit == "30":
                q = q.filter(vs.c.last < d14, vs.c.last >= d30)
            elif days_since_visit == "60":
                q = q.filter(vs.c.last < d30, vs.c.last >= d60)
            elif days_since_visit == "60plus":
                q = q.filter(vs.c.last < d60)
            elif days_since_visit == "never":
                q = q.filter(vs.c.last.is_(None))

        if visit_freq:
            cnt = sqlfunc.coalesce(vs.c.cnt, 0)
            if visit_freq == "0":
                q = q.filter(cnt == 0)
            elif visit_freq == "1-5":
                q = q.filter(cnt >= 1, cnt <= 5)
            elif visit_freq == "6-20":
                q = q.filter(cnt >= 6, cnt <= 20)
            elif visit_freq == "20plus":
                q = q.filter(cnt > 20)

    if text:
        like = f"%{text}%"
        q = q.filter(or_(
            PDVModel.Name.ilike(like),
            PDVModel.Address.ilike(like),
            PDVModel.Code.ilike(like),
        ))

    return q


@router.get("/admin-list")
def admin_list_pdvs(
    p: PageParams = Depends(),
    f: AdminPdvFilters = Depends(),
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Lista paginada de PDVs para /admin/pos-management (Gestión).

    Envelope {items, total, page, page_size, has_more}. Cada item es un Pdv
    completo + enriquecido con VisitCount, LastVisit, HasRoute, HasCoords y
    TradeMarketerName (PDV.AssignedUserId). ``q`` busca en Name/Address/Code
    (ILIKE). Todos los filtros de la vista se resuelven server-side; los buckets
    de última visita/frecuencia solo joinean la subquery agrupada de Visit si
    vienen en el request. Respeta jerarquía de visibilidad.
    """
    q = _admin_pdv_query(db, current_user, f, p.q)

    items, total = paginate(q.order_by(PDVModel.Name, PDVModel.PdvId), p)

    # Enriquecido por página (solo los ids de esta página, ~page_size filas)
    page_ids = [pdv.PdvId for pdv in items]
    visit_map: dict[int, tuple] = {}
    routed_ids: set[int] = set()
    regular_route: dict[int, tuple] = {}
    tm_names: dict[int, str] = {}
    if page_ids:
        visit_stats = (
            db.query(
                VisitModel.PdvId,
                sqlfunc.count(VisitModel.VisitId),
                sqlfunc.max(VisitModel.OpenedAt),
            )
            .filter(VisitModel.PdvId.in_(page_ids))
            .group_by(VisitModel.PdvId)
            .all()
        )
        visit_map = {pid: (cnt, last) for pid, cnt, last in visit_stats}
        routed_ids = {
            r[0]
            for r in db.query(RoutePdvModel.PdvId)
            .filter(RoutePdvModel.PdvId.in_(page_ids))
            .distinct()
            .all()
        }
        # Ruta vigente de cada PDV (para cambiarla desde Gestión): la regular manda; si no
        # tiene, la campaña activa (ej. cadenas de Martín) — RouteIsCampaign lo distingue.
        regular_route = {}
        for pid, rid, name, rtype, active in (
            db.query(RoutePdvModel.PdvId, RouteModel.RouteId, RouteModel.Name, RouteModel.RouteType, RouteModel.IsActive)
            .join(RouteModel, RouteModel.RouteId == RoutePdvModel.RouteId)
            .filter(
                RoutePdvModel.PdvId.in_(page_ids),
                or_(RouteModel.EndDate.is_(None), RouteModel.EndDate >= date.today()),
            )
            .order_by(RouteModel.RouteId)
            .all()
        ):
            camp = rtype == "campaign"
            if camp and not active:
                continue
            prev = regular_route.get(pid)
            if prev is None or (prev[2] and not camp):
                regular_route[pid] = (rid, name, camp)
        tm_ids = {pdv.AssignedUserId for pdv in items if pdv.AssignedUserId}
        if tm_ids:
            tm_names = dict(
                db.query(UserModel.UserId, UserModel.DisplayName)
                .filter(UserModel.UserId.in_(tm_ids))
                .all()
            )

    out = _pdvs_to_response_batch(items, db)
    for pdv, item in zip(items, out):
        cnt, last = visit_map.get(pdv.PdvId, (0, None))
        item["VisitCount"] = cnt
        item["LastVisit"] = last.isoformat() if last else None
        item["HasRoute"] = pdv.PdvId in routed_ids
        item["RouteId"], item["RouteName"], item["RouteIsCampaign"] = regular_route.get(pdv.PdvId, (None, None, False))
        item["HasCoords"] = pdv.Lat is not None and pdv.Lon is not None
        item["TradeMarketerName"] = tm_names.get(pdv.AssignedUserId) if pdv.AssignedUserId else None
    return make_page(out, total, p)


ADMIN_IDS_MAX = 5000


@router.get("/admin-ids", dependencies=[Depends(require_role("admin"))])
def admin_pdv_ids(
    f: AdminPdvFilters = Depends(),
    q: str | None = Query(None, max_length=200),
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Ids de TODOS los PDVs que matchean los filtros de Gestión ("seleccionar todos
    los filtrados" para el traspaso masivo). Tope ADMIN_IDS_MAX."""
    query = _admin_pdv_query(db, current_user, f, (q or "").strip() or None)
    ids = [r[0] for r in query.with_entities(PDVModel.PdvId).order_by(PDVModel.PdvId).limit(ADMIN_IDS_MAX + 1).all()]
    return {"ids": ids[:ADMIN_IDS_MAX], "truncated": len(ids) > ADMIN_IDS_MAX}


class PdvOfflineBundle(BaseModel):
    pdvs: dict[int, Pdv]
    suppliers: dict[int, list[PdvSupplierSchema]]
    categories: dict[int, list[PdvProductCategorySchema]]


_OFFLINE_BUNDLE_MAX_IDS = 200
_SUPPLIER_ADMIN_ROLES = {"admin", "territory_manager", "regional_manager"}


@router.get("/offline-bundle", response_model=PdvOfflineBundle)
def pdv_offline_bundle(
    ids: str = Query(..., description="PdvIds separados por coma"),
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Lo que la app guarda por PDV para trabajar sin señal, de varios PDVs en un
    solo pedido: la ficha (`GET /pdvs/{id}`), sus proveedores
    (`GET /pdvs/{id}/suppliers`) y sus categorías
    (`GET /pdvs/{id}/product-categories`).

    El precacheo de la ruta del día pedía esos tres recursos POR PDV (una ruta
    de 40 PDVs = 120 pedidos en paralelo, cada uno con su chequeo de permisos):
    esas ráfagas frenaban a todos los usuarios. Acá son ~10 consultas en total.

    Cada entrada tiene exactamente lo que devuelve el endpoint individual, con
    sus mismas reglas de acceso: un PDV inexistente o fuera de la jerarquía no
    aparece en `pdvs` (individualmente daría 404/403)."""
    try:
        pdv_ids = list(dict.fromkeys(int(x) for x in ids.split(",") if x.strip()))
    except ValueError:
        raise HTTPException(status_code=422, detail="ids debe ser una lista de enteros separados por coma")
    if len(pdv_ids) > _OFFLINE_BUNDLE_MAX_IDS:
        raise HTTPException(status_code=422, detail=f"Máximo {_OFFLINE_BUNDLE_MAX_IDS} PDVs por pedido")
    if not pdv_ids:
        return {"pdvs": {}, "suppliers": {}, "categories": {}}

    rows = db.query(PDVModel).filter(PDVModel.PdvId.in_(pdv_ids)).all()
    zone_of_pdv = {p.PdvId: p.ZoneId for p in rows}

    # Ficha: misma visibilidad que GET /pdvs/{id}.
    visible = _visible_pdv_ids(db, current_user)
    allowed = [p for p in rows if visible is None or p.PdvId in visible]
    pdvs = {}
    for item in _pdvs_to_response_batch(allowed, db):
        # GET /pdvs/{id} no informa SupplierTypes (solo el listado): la ficha
        # guardada offline tiene que ser la misma que devuelve ese endpoint.
        item["SupplierTypes"] = None
        pdvs[item["PdvId"]] = item

    # Proveedores: misma regla que GET /pdvs/{id}/suppliers (no-admin con zona:
    # filas de su zona o de la zona del PDV).
    sup_rows = (
        db.query(PdvSupplierModel)
        .filter(PdvSupplierModel.PdvId.in_(pdv_ids), PdvSupplierModel.IsActive == True)  # noqa: E712
        .order_by(PdvSupplierModel.Name)
        .all()
    )
    if get_user_role(db, current_user.UserId) not in _SUPPLIER_ADMIN_ROLES and current_user.ZoneId is not None:
        sup_rows = [
            r for r in sup_rows
            if r.ZoneId is not None and r.ZoneId in (current_user.ZoneId, zone_of_pdv.get(r.PdvId))
        ]
    suppliers: dict[int, list] = {pid: [] for pid in pdv_ids}
    for item in serialize_pdv_suppliers(db, sup_rows):
        suppliers[item["PdvId"]].append(item)

    # Categorías: misma semántica de 3 estados que GET /pdvs/{id}/product-categories.
    cutoff = get_coverage_cutoff(db)
    categories: dict[int, list] = {pid: [] for pid in pdv_ids}
    for r in (
        db.query(PdvProductCategoryModel)
        .filter(PdvProductCategoryModel.PdvId.in_(pdv_ids))
        .order_by(PdvProductCategoryModel.Category)
        .all()
    ):
        if row_is_known(r.Status == "trabaja", r.UpdatedAt, cutoff):
            categories[r.PdvId].append(r)

    return {"pdvs": pdvs, "suppliers": suppliers, "categories": categories}


@router.get("/{pdv_id}", response_model=Pdv)
def get_pdv(
    pdv_id: int,
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    pdv = db.query(PDVModel).filter(PDVModel.PdvId == pdv_id).first()
    if not pdv:
        raise HTTPException(status_code=404, detail="PDV no encontrado")

    # Role-based access check
    visible = _visible_pdv_ids(db, current_user)
    if visible is not None and pdv_id not in visible:
        raise HTTPException(status_code=403, detail="No tenés acceso a este PDV")

    return _pdv_to_response(pdv, db)


@router.post("", status_code=201)
def create_pdv(data: PdvCreate, current_user: UserModel = Depends(get_current_user), db: Session = Depends(get_db)):
    # Nota: sin response_model porque devolvemos un dict que puede incluir
    # `_warning` (campo extra que no está en Pdv). El response_model lo filtraría.
    code = data.Code or f"PDV-{uuid.uuid4().hex[:12].upper()}"
    channel = db.query(Channel).filter(Channel.ChannelId == data.ChannelId).first()
    if not channel:
        raise HTTPException(status_code=400, detail="Canal no encontrado")
    channel_name = channel.Name

    # El alta NUNCA se rechaza por clasificación (puede venir de la cola offline):
    # lo inválido se descarta y queda pendiente + auditado. Ver services/chains.py.
    sub_id, chain, chain_pending, chain_reasons = chain_svc.resolve_pdv_classification_lenient(
        db, channel_id=data.ChannelId, subchannel_id=data.SubChannelId, chain_id=data.ChainId,
        chain_sent="ChainId" in data.model_fields_set,
    )

    # Detectar duplicado por nombre + dirección (warn, don't block)
    duplicate_warning = None
    dup_q = db.query(PDVModel).filter(PDVModel.Name == data.Name.strip(), PDVModel.IsActive == True)
    if data.ZoneId is not None:
        dup_q = dup_q.filter(PDVModel.ZoneId == data.ZoneId)
    existing = dup_q.first()
    if existing:
        duplicate_warning = f"Ya existe un PDV con el nombre '{existing.Name}' (ID: {existing.PdvId}, Dir: {existing.Address or 'sin dirección'}). Si son locales distintos, cambiá el nombre para diferenciarlos."

    # Use first distributor as legacy DistributorId for backward compat
    legacy_dist_id = data.DistributorId
    if not legacy_dist_id and data.DistributorIds:
        legacy_dist_id = data.DistributorIds[0]

    category = volume_to_category(data.MonthlyVolume)

    # Zona: default heredado (del body o del creador), pero si las coordenadas
    # caen claramente en OTRA zona, ganan las coordenadas. Evita que un vendedor
    # censando fuera de su territorio (o con la zona de usuario mal asignada)
    # genere PDVs mal zonificados — causa del backfill 2026-09-01.
    zone_id = data.ZoneId if data.ZoneId is not None else current_user.ZoneId
    if data.Lat is not None and data.Lon is not None:
        geo_zone_id = zone_id_from_coords(db, float(data.Lat), float(data.Lon))
        if geo_zone_id is not None and geo_zone_id != zone_id:
            zone_id = geo_zone_id

    pdv = PDVModel(
        Code=code,
        Name=data.Name,
        BusinessName=data.BusinessName,
        Channel=channel_name,
        ChannelId=data.ChannelId,
        SubChannelId=sub_id,
        ChainId=chain.ChainId if chain else None,
        Address=data.Address,
        City=data.City,
        ZoneId=zone_id,
        DistributorId=legacy_dist_id,
        Lat=data.Lat,
        Lon=data.Lon,
        OpeningTime=data.OpeningTime,
        ClosingTime=data.ClosingTime,
        VisitDay=data.VisitDay,
        WorksEspertProducts=data.WorksEspertProducts,
        SellsLooseCigarettes=data.SellsLooseCigarettes,
        MonthlyVolume=data.MonthlyVolume,
        Category=category,
        DefaultMaterialExternalId=data.DefaultMaterialExternalId,
        SupplierTypes=",".join(data.SupplierTypes) if data.SupplierTypes else None,
        IsActive=data.IsActive,
        AssignedUserId=current_user.UserId,
    )
    db.add(pdv)
    db.flush()

    if chain is not None:
        # Kind='cadena' → el subcanal es el de la cadena (su nombre); bandera: no-op
        chain_svc.sync_chain_subchannel(db, chain, current_user)
        chain_svc.audit(db, current_user, "PDV", pdv.PdvId, "PDV_CHAIN_CHANGE", {
            "before": {"ChainId": None}, "after": {"ChainId": chain.ChainId, "ChainName": chain.Name},
            "source": ("alta" if data.ChainId == chain.ChainId
                       else "alta-cadena-fusionada" if data.ChainId is not None else "alta-subcanal-legacy"),
            **({"sentChainId": data.ChainId} if data.ChainId not in (None, chain.ChainId) else {}),
        })
    if chain_pending:
        # Canal que exige cadena y no vino, o clasificación inválida descartada: no se
        # rechaza (se perdería el alta de campo); queda marcado para completar desde Gestión.
        chain_svc.audit(db, current_user, "PDV", pdv.PdvId, "PDV_CHAIN_PENDING", {
            "ChannelId": data.ChannelId, "SubChannelId": data.SubChannelId, "Name": data.Name,
            "sentChainId": data.ChainId, "chainSent": "ChainId" in data.model_fields_set,
            "discarded": chain_reasons,
        })

    # Sync distributors junction table
    dist_ids = data.DistributorIds or ([data.DistributorId] if data.DistributorId else [])
    if dist_ids:
        _sync_distributors(db, pdv.PdvId, dist_ids)

    if data.Contacts:
        for c in data.Contacts:
            bd = c.Birthday
            if isinstance(bd, str) and bd:
                try:
                    bd = date.fromisoformat(bd)
                except ValueError:
                    bd = None
            pc = PdvContactModel(
                PdvId=pdv.PdvId,
                ContactName=c.ContactName,
                ContactPhone=c.ContactPhone,
                ContactRole=c.ContactRole,
                DecisionPower=c.DecisionPower,
                Birthday=bd,
                Notes=c.Notes,
                ProfileNotes=c.ProfileNotes,
            )
            db.add(pc)
    db.commit()
    db.refresh(pdv)
    resp = _pdv_to_response(pdv, db).model_dump(mode="json")
    if duplicate_warning:
        resp["_warning"] = duplicate_warning
    if chain_pending:
        resp["_chainPending"] = True
    return resp


@router.patch("/{pdv_id}", response_model=Pdv)
def update_pdv(
    pdv_id: int,
    data: PdvUpdate,
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    from datetime import datetime, timedelta, timezone

    pdv = db.query(PDVModel).filter(PDVModel.PdvId == pdv_id).first()
    if not pdv:
        raise HTTPException(status_code=404, detail="PDV no encontrado")

    dump = data.model_dump(exclude_unset=True)
    contacts_data = dump.pop("Contacts", None)
    distributor_ids = dump.pop("DistributorIds", None)

    # Detectar transición Activo → Inactivo
    new_is_active = dump.get("IsActive")
    transitioning_to_inactive = (
        new_is_active is False and pdv.IsActive is True
    )
    transitioning_to_active = (
        new_is_active is True and pdv.IsActive is False
    )

    # ── Canal / subcanal / cadena (reglas en services/chains.py) ──
    if "ChannelId" in dump and dump["ChannelId"] is None:
        dump.pop("ChannelId")  # el canal no se puede vaciar
    # Cliente viejo / form desactualizado sobre un PDV con cadena: no deshace la clasificación
    stale_ignored = chain_svc.stale_classification_guard(db, pdv, dump)
    if stale_ignored:
        chain_svc.audit(db, current_user, "PDV", pdv_id, "PDV_CLASS_IGNORED", {
            "ignored": stale_ignored, "ChainId": pdv.ChainId,
            "reason": "body sin clave ChainId sobre PDV con cadena (cliente viejo o formulario desactualizado)",
        })
    old_class = (pdv.ChannelId, pdv.SubChannelId, pdv.ChainId)
    new_channel = dump["ChannelId"] if dump.get("ChannelId") is not None else pdv.ChannelId
    channel_changed = new_channel != pdv.ChannelId
    chain_sent = "ChainId" in dump
    if "SubChannelId" in dump:
        new_sub = dump["SubChannelId"]
    else:
        # Si cambia el canal y no mandan subcanal, el viejo ya no aplica
        new_sub = None if channel_changed else pdv.SubChannelId
    new_chain_id = dump["ChainId"] if chain_sent else pdv.ChainId
    if not chain_sent and channel_changed:
        new_chain_id = None  # la cadena vivía en el canal anterior
    chain = None
    if (new_channel, new_sub, new_chain_id) != old_class:
        if (new_channel, new_sub) != old_class[:2]:
            chain_svc.validate_subchannel(db, new_channel, new_sub)
        if chain_sent and new_chain_id is None and pdv.ChainId is not None and not channel_changed \
                and chain_svc.channel_has_cadenas(db, new_channel):
            raise HTTPException(status_code=422, detail="Este canal exige cadena: cambiala por otra, no la quites")
        chain, _pending = chain_svc.resolve_pdv_chain(
            db, channel_id=new_channel, subchannel_id=new_sub, chain_id=new_chain_id,
            chain_sent=chain_sent, require_chain=channel_changed, current_chain_id=pdv.ChainId,
        )
        dump["SubChannelId"] = new_sub
        dump["ChainId"] = chain.ChainId if chain else None
        if _pending:
            chain_svc.audit(db, current_user, "PDV", pdv_id, "PDV_CHAIN_PENDING", {
                "ChannelId": new_channel, "SubChannelId": new_sub, "Name": pdv.Name, "source": "edicion",
            })

    for k, v in dump.items():
        if k == "ChannelId" and v is not None:
            ch = db.query(Channel).filter(Channel.ChannelId == v).first()
            if ch:
                pdv.Channel = ch.Name
        setattr(pdv, k, v)

    if pdv.ChainId != old_class[2]:
        names = {c.ChainId: c.Name for c in db.query(ChainModel).filter(
            ChainModel.ChainId.in_([i for i in (old_class[2], pdv.ChainId) if i])).all()}
        chain_svc.audit(db, current_user, "PDV", pdv_id, "PDV_CHAIN_CHANGE", {
            "before": {"ChainId": old_class[2], "ChainName": names.get(old_class[2])},
            "after": {"ChainId": pdv.ChainId, "ChainName": names.get(pdv.ChainId)},
            "ChannelId": {"before": old_class[0], "after": pdv.ChannelId},
        })
    if chain is not None:
        # Kind='cadena': un subcanal ajeno (o vacío) vuelve al de la cadena; uno de sus
        # subcanales (nombre o alias, p.ej. Tomyshop / Tommy's shop) se respeta.
        db.flush()
        chain_svc.sync_chain_subchannel(db, chain, current_user)

    # Auto-derive Category when MonthlyVolume changes
    if "MonthlyVolume" in dump:
        pdv.Category = volume_to_category(pdv.MonthlyVolume)

    # Si estamos desactivando: setear InactiveSince y, si no vino, ReactivateOn = +60d
    if transitioning_to_inactive:
        now = datetime.now(timezone.utc)
        pdv.InactiveSince = now
        if not pdv.ReactivateOn:
            pdv.ReactivateOn = (now + timedelta(days=60)).date()

    # Si estamos reactivando: limpiar todo lo de inactivo
    if transitioning_to_active:
        pdv.InactiveSince = None
        pdv.InactiveReason = None
        pdv.ReactivateOn = None

    # Sync distributors if provided
    if distributor_ids is not None:
        _sync_distributors(db, pdv_id, distributor_ids)
        # Keep legacy field in sync
        pdv.DistributorId = distributor_ids[0] if distributor_ids else None

    if contacts_data is not None:
        db.query(PdvContactModel).filter(PdvContactModel.PdvId == pdv_id).delete()
        for c in contacts_data:
            bd = c.get("Birthday")
            if isinstance(bd, str) and bd:
                try:
                    bd = date.fromisoformat(bd)
                except ValueError:
                    bd = None
            pc = PdvContactModel(
                PdvId=pdv_id,
                ContactName=c["ContactName"],
                ContactPhone=c.get("ContactPhone"),
                ContactRole=c.get("ContactRole"),
                DecisionPower=c.get("DecisionPower"),
                Birthday=bd,
                Notes=c.get("Notes"),
                ProfileNotes=c.get("ProfileNotes"),
            )
            db.add(pc)

    db.commit()
    db.refresh(pdv)
    return _pdv_to_response(pdv, db)


@router.delete("/{pdv_id}", status_code=204, dependencies=[Depends(require_role("territory_manager"))])
def delete_pdv(pdv_id: int, db: Session = Depends(get_db)):
    pdv = db.query(PDVModel).filter(PDVModel.PdvId == pdv_id).first()
    if not pdv:
        raise HTTPException(status_code=404, detail="PDV no encontrado")
    # Delete all visit-related data
    visit_ids = [v.VisitId for v in db.query(VisitModel.VisitId).filter(VisitModel.PdvId == pdv_id).all()]
    if visit_ids:
        db.query(VisitPhotoModel).filter(VisitPhotoModel.VisitId.in_(visit_ids)).delete(synchronize_session=False)
        db.query(VisitActionModel).filter(VisitActionModel.VisitId.in_(visit_ids)).delete(synchronize_session=False)
        db.query(VisitCheck).filter(VisitCheck.VisitId.in_(visit_ids)).delete(synchronize_session=False)
        db.query(VisitAnswer).filter(VisitAnswer.VisitId.in_(visit_ids)).delete(synchronize_session=False)
        db.query(VisitCoverageModel).filter(VisitCoverageModel.VisitId.in_(visit_ids)).delete(synchronize_session=False)
        db.query(VisitLooseModel).filter(VisitLooseModel.VisitId.in_(visit_ids)).delete(synchronize_session=False)
        db.query(VisitPOPModel).filter(VisitPOPModel.VisitId.in_(visit_ids)).delete(synchronize_session=False)
        db.query(VisitPOPPlacementModel).filter(VisitPOPPlacementModel.VisitId.in_(visit_ids)).delete(synchronize_session=False)
        db.query(VisitFormTimeModel).filter(VisitFormTimeModel.VisitId.in_(visit_ids)).delete(synchronize_session=False)
        # Break external references to these visits (prod FKs are strict, not SET NULL)
        db.query(PdvNoteModel).filter(PdvNoteModel.VisitId.in_(visit_ids)).update(
            {PdvNoteModel.VisitId: None}, synchronize_session=False
        )
        db.query(IncidentModel).filter(IncidentModel.VisitId.in_(visit_ids)).update(
            {IncidentModel.VisitId: None}, synchronize_session=False
        )
        db.query(MarketNewsModel).filter(MarketNewsModel.VisitId.in_(visit_ids)).delete(synchronize_session=False)
        db.query(VisitModel).filter(VisitModel.PdvId == pdv_id).delete(synchronize_session=False)
    # Delete PDV-related data
    db.query(PdvDistributorModel).filter(PdvDistributorModel.PdvId == pdv_id).delete()
    db.query(PdvContactModel).filter(PdvContactModel.PdvId == pdv_id).delete()
    db.query(PdvPhotoModel).filter(PdvPhotoModel.PdvId == pdv_id).delete()
    db.query(PdvAssignmentModel).filter(PdvAssignmentModel.PdvId == pdv_id).delete()
    db.query(PdvKpiModel).filter(PdvKpiModel.PdvId == pdv_id).delete()
    db.query(PdvNoteModel).filter(PdvNoteModel.PdvId == pdv_id).delete()
    db.query(PdvProductCategoryModel).filter(PdvProductCategoryModel.PdvId == pdv_id).delete()
    db.query(PdvSupplierModel).filter(PdvSupplierModel.PdvId == pdv_id).delete()
    db.query(MarketNewsModel).filter(MarketNewsModel.PdvId == pdv_id).delete()
    db.query(IncidentModel).filter(IncidentModel.PdvId == pdv_id).delete()
    db.query(RouteDayPdvModel).filter(RouteDayPdvModel.PdvId == pdv_id).delete()
    db.query(RoutePdvModel).filter(RoutePdvModel.PdvId == pdv_id).delete()
    db.delete(pdv)
    db.commit()


class PdvRelocate(BaseModel):
    Lat: float
    Lon: float
    AccuracyM: float | None = None


@router.post("/{pdv_id}/relocate", response_model=Pdv)
def relocate_pdv(pdv_id: int, data: PdvRelocate, current_user: UserModel = Depends(get_current_user), db: Session = Depends(get_db)):
    """Activadores (VisitFlow short): parado en el PDV, fija su ubicación con el GPS del
    celular (coords importadas del Excel/Maps quedan a 100-150 m). Auditado antes/después."""
    from ..models.audit import AuditEvent as AuditEventModel
    import json as _json

    if current_user.VisitFlow != "short" and get_user_role(db, current_user.UserId) != "admin":
        raise HTTPException(status_code=403, detail="Solo activadores")
    if not (-90 <= data.Lat <= 90 and -180 <= data.Lon <= 180):
        raise HTTPException(status_code=400, detail="Coordenadas inválidas")
    if data.AccuracyM is not None and data.AccuracyM > 50:
        raise HTTPException(status_code=400, detail=f"GPS impreciso ({round(data.AccuracyM)} m). Probá al aire libre y reintentá.")
    pdv = db.query(PDVModel).filter(PDVModel.PdvId == pdv_id).first()
    if not pdv:
        raise HTTPException(status_code=404, detail="PDV no encontrado")
    before = {"Lat": pdv.Lat, "Lon": pdv.Lon}
    pdv.Lat, pdv.Lon = data.Lat, data.Lon
    db.add(AuditEventModel(
        UserId=current_user.UserId, Entity="PDV", EntityId=str(pdv_id), Action="PDV_RELOCATE",
        PayloadJson=_json.dumps({"before": before, "after": {"Lat": data.Lat, "Lon": data.Lon}, "accuracyM": data.AccuracyM}, default=str),
    ))
    db.commit()
    db.refresh(pdv)
    return _pdv_to_response(pdv, db)
