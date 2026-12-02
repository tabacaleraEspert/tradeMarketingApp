from fastapi import FastAPI, Depends, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy.orm import Session

from .database import engine, Base, get_db
from .models import User as UserModel, UserRole, Role, Zone
from .routers import zones, users, roles, distributors, channels, subchannels, pdvs, routes, forms, visits, incidents, notifications, visit_actions, market_news, reports, mandatory_activities, pdv_notes, files, holidays, user_vacations, route_generator, products, pdv_product_categories, visit_coverage, visit_pop, visit_loose, visit_indicators, app_settings, audit, supplier_types, supplier_product_types, pdv_suppliers, suppliers, dashboard, kpi, intelligence, behavior_reports, pop_materials, visit_pop_placements, assistant, chains
from .auth import create_access_token, create_refresh_token, decode_token, get_current_user, get_user_role, require_role
from .storage import is_local_backend, get_local_base_dir
from .middleware import RequestIdMiddleware, configure_logging
from .observability import init_sentry, init_app_insights, instrument_sql
from .config import settings

configure_logging()
init_sentry()
init_app_insights()

# Fail-fast: block startup if JWT secret is the default and we're on Azure SQL (production)
_DEFAULT_JWT_SECRET = "dev-secret-CHANGEME-in-prod-please"
if settings.jwt_secret_key == _DEFAULT_JWT_SECRET:
    _using_azure_sql = not settings.use_sqlite and settings.database_user
    if _using_azure_sql:
        raise RuntimeError(
            "FATAL: JWT_SECRET_KEY tiene el valor default de desarrollo y estás conectado a Azure SQL. "
            "Seteá JWT_SECRET_KEY con un valor seguro (ej: python -c \"import secrets; print(secrets.token_hex(32))\") "
            "en las Application Settings del App Service antes de arrancar."
        )
    import logging
    logging.getLogger("app").warning("JWT_SECRET_KEY usando valor default de desarrollo. Setear en produccion.")

app = FastAPI(
    title="Trade Marketing API",
    description="API REST para la aplicación de Trade Marketing (MVP)",
    version="1.0.0",
)

_allowed_origins = [o.strip() for o in settings.frontend_origin.split(",") if o.strip()] if settings.frontend_origin else ["*"]
# Respuestas comprimidas: el JSON de esta API comprime ~8x (el Inicio de un admin
# son 227 KB → 27 KB) y los vendedores están en redes móviles. Las respuestas
# chicas y el SSE del asistente (text/event-stream) no se comprimen.
app.add_middleware(GZipMiddleware, minimum_size=1024)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Request-ID"],
    max_age=86400,  # cachear preflights OPTIONS 24h (default 600s duplicaba cada GET en Network)
)
app.add_middleware(RequestIdMiddleware)

# Instrumentación de queries SQL para App Insights (dependencias SQL). La latencia por
# endpoint la registra RequestIdMiddleware (→ AppTraces). NO instrumentamos FastAPI con
# OTel: rompe el preflight CORS con estas versiones (incidente 2026-06-25).
instrument_sql(engine)

# DB bootstrap.
#
# En producción (Azure) las tablas se crean/migran con Alembic (`alembic upgrade head`)
# durante el deploy. En local / SQLite, si la DB no existe, hacemos create_all como
# fallback para no trabar a un dev que arranca por primera vez.
#
# Si querés forzar que main.py NO toque el schema (ej. en CI), seteá AUTO_CREATE_TABLES=0.
import os as _os

_auto_create = _os.getenv("AUTO_CREATE_TABLES", "1") != "0"
_db_url = str(engine.url)
_is_sqlite = "sqlite" in _db_url

if _auto_create and _is_sqlite:
    # SQLite local: create_all es idempotente y rápido. Sigue siendo útil para devs nuevos.
    Base.metadata.create_all(bind=engine)

if _is_sqlite:
    print("[DB] SQLite local (trade_marketing.db)", flush=True)
else:
    print("[DB] Azure SQL — asegurate de correr `alembic upgrade head` durante el deploy", flush=True)

# Routers — todos requieren autenticación (Bearer token). /auth/* y /health quedan públicos.
_auth_dep = [Depends(get_current_user)]
app.include_router(zones.router, dependencies=_auth_dep)
app.include_router(users.router, dependencies=_auth_dep)
app.include_router(roles.router, dependencies=_auth_dep)
app.include_router(distributors.router, dependencies=_auth_dep)
app.include_router(channels.router, dependencies=_auth_dep)
app.include_router(subchannels.router, dependencies=_auth_dep)
app.include_router(chains.router, dependencies=_auth_dep)
app.include_router(pdvs.router, dependencies=_auth_dep)
app.include_router(routes.router, dependencies=_auth_dep)
app.include_router(forms.router, dependencies=_auth_dep)
app.include_router(visits.router, dependencies=_auth_dep)
app.include_router(incidents.router, dependencies=_auth_dep)
app.include_router(notifications.router, dependencies=_auth_dep)
app.include_router(visit_actions.router, dependencies=_auth_dep)
app.include_router(market_news.router, dependencies=_auth_dep)
app.include_router(reports.router, dependencies=_auth_dep)
app.include_router(mandatory_activities.router, dependencies=_auth_dep)
app.include_router(pdv_notes.router, dependencies=_auth_dep)
app.include_router(files.router, dependencies=_auth_dep)
app.include_router(holidays.router, dependencies=_auth_dep)
app.include_router(user_vacations.router, dependencies=_auth_dep)
app.include_router(route_generator.router, dependencies=_auth_dep)
app.include_router(products.router, dependencies=_auth_dep)
app.include_router(pdv_product_categories.router, dependencies=_auth_dep)
app.include_router(visit_coverage.router, dependencies=_auth_dep)
app.include_router(visit_pop.router, dependencies=_auth_dep)
app.include_router(visit_pop_placements.router, dependencies=_auth_dep)
app.include_router(pop_materials.router, dependencies=_auth_dep)
app.include_router(visit_loose.router, dependencies=_auth_dep)
app.include_router(visit_indicators.router, dependencies=_auth_dep)
app.include_router(app_settings.router, dependencies=_auth_dep)
app.include_router(audit.router, dependencies=_auth_dep)
app.include_router(supplier_types.router, dependencies=_auth_dep)
app.include_router(supplier_product_types.router, dependencies=_auth_dep)
app.include_router(pdv_suppliers.router, dependencies=_auth_dep)
app.include_router(suppliers.router, dependencies=_auth_dep)
app.include_router(dashboard.router, dependencies=_auth_dep)
app.include_router(kpi.router, dependencies=_auth_dep)
app.include_router(intelligence.router, dependencies=_auth_dep)
app.include_router(behavior_reports.router, dependencies=_auth_dep)
app.include_router(assistant.router, dependencies=_auth_dep)
# EXCEPCIONES sin JWT (ver routers/behavior_reports.py):
#  - /internal/behavior-reports/run → autentica con header X-Cron-Key (CRON_SECRET).
#  - /public/reports/{token}        → el token del mail (256 bits, vence a 30 días) es la credencial.
app.include_router(behavior_reports.internal_router)
app.include_router(behavior_reports.public_router)
#  - /internal/pop-materials/sync   → X-Cron-Key (CRON_SECRET), cron diario del catálogo POP.
app.include_router(pop_materials.internal_router)

# Servir archivos locales cuando estamos en modo fallback (dev sin Azure).
# En producción con Azure Blob, este mount es inocuo (directory puede no existir).
if is_local_backend():
    _local_dir = get_local_base_dir()
    if _local_dir is not None:
        _local_dir.mkdir(parents=True, exist_ok=True)
        app.mount("/uploads", StaticFiles(directory=str(_local_dir)), name="uploads")


# ============ AUTH ============
class LoginRequest(BaseModel):
    email: str
    password: str


class LoginResponse(BaseModel):
    UserId: int
    Email: str
    DisplayName: str
    ZoneId: int | None
    ZoneName: str | None
    ManagerUserId: int | None = None
    Role: str
    IsActive: bool
    MustChangePassword: bool = False
    VisitFlow: str = "full"
    # JWT
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int  # segundos


class RefreshRequest(BaseModel):
    refresh_token: str


class RefreshResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int


def _build_login_response(
    user: UserModel,
    db: Session,
    *,
    must_change_password: bool | None = None,
    token_extra: dict | None = None,
) -> LoginResponse:
    """Arma la sesión. `must_change_password=False` la exime del cambio forzado
    (sesión SSO: la password local no se usó para entrar)."""
    role_name = get_user_role(db, user.UserId)

    zone_name = None
    if user.ZoneId:
        z = db.query(Zone).filter(Zone.ZoneId == user.ZoneId).first()
        if z:
            zone_name = z.Name

    from .config import settings
    access = create_access_token(subject=user.UserId, role=role_name, extra=token_extra)
    refresh = create_refresh_token(subject=user.UserId, extra=token_extra)

    return LoginResponse(
        UserId=user.UserId,
        Email=user.Email,
        DisplayName=user.DisplayName,
        ZoneId=user.ZoneId,
        ZoneName=zone_name,
        ManagerUserId=getattr(user, "ManagerUserId", None),
        Role=role_name,
        IsActive=user.IsActive,
        MustChangePassword=(
            bool(getattr(user, "MustChangePassword", False))
            if must_change_password is None
            else must_change_password
        ),
        VisitFlow=getattr(user, "VisitFlow", None) or "full",
        access_token=access,
        refresh_token=refresh,
        expires_in=settings.jwt_expire_minutes * 60,
    )


@app.post("/auth/login", response_model=LoginResponse, tags=["Auth"])
def login(data: LoginRequest, db: Session = Depends(get_db)):
    import bcrypt

    user = db.query(UserModel).filter(
        (UserModel.Email == data.email) | (UserModel.DNI == data.email)
    ).first()
    if not user:
        raise HTTPException(status_code=401, detail="Credenciales inválidas")
    if not user.PasswordHash:
        raise HTTPException(status_code=401, detail="Usuario sin contraseña configurada.")
    if not bcrypt.checkpw(data.password.encode(), user.PasswordHash.encode()):
        raise HTTPException(status_code=401, detail="Credenciales inválidas")
    if not user.IsActive:
        raise HTTPException(status_code=401, detail="Usuario inactivo")

    return _build_login_response(user, db)


@app.post("/auth/refresh", response_model=RefreshResponse, tags=["Auth"])
def refresh_token(data: RefreshRequest, db: Session = Depends(get_db)):
    """Toma un refresh token válido y emite un nuevo access token."""
    payload = decode_token(data.refresh_token)
    if payload.get("type") != "refresh":
        raise HTTPException(status_code=401, detail="No es un refresh token")
    sub = payload.get("sub")
    if sub is None:
        raise HTTPException(status_code=401, detail="Token sin subject")
    try:
        user_id = int(sub)
    except ValueError:
        raise HTTPException(status_code=401, detail="Subject inválido")
    user = db.query(UserModel).filter(UserModel.UserId == user_id).first()
    if not user or not user.IsActive:
        raise HTTPException(status_code=401, detail="Usuario inválido")

    role_name = get_user_role(db, user.UserId)
    from .config import settings
    # Conservar la marca de sesión SSO: si se pierde acá, el próximo /auth/me
    # volvería a pedir cambio de contraseña.
    extra = {"sso": True} if payload.get("sso") else None
    access = create_access_token(subject=user.UserId, role=role_name, extra=extra)
    return RefreshResponse(
        access_token=access,
        expires_in=settings.jwt_expire_minutes * 60,
    )


@app.post("/auth/impersonate/{target_user_id}", response_model=LoginResponse, tags=["Auth"])
def impersonate(
    target_user_id: int,
    current_user: UserModel = Depends(require_role("admin")),
    db: Session = Depends(get_db),
):
    """Emite una sesión como otro usuario (impersonation), SOLO para admins.

    Diferencia clave con una "contraseña maestra": no hay secreto compartido que
    se pueda filtrar. Se usa el permiso admin real del solicitante, queda
    auditado quién impersonó a quién, y el access token lleva el claim `imp_by`
    con el id del admin. El frontend guarda la sesión admin original para volver.
    """
    if target_user_id == current_user.UserId:
        raise HTTPException(status_code=400, detail="No podés ingresar como vos mismo")

    target = db.query(UserModel).filter(UserModel.UserId == target_user_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="Usuario no encontrado")
    if not target.IsActive:
        raise HTTPException(status_code=400, detail="El usuario está inactivo")

    role_name = get_user_role(db, target.UserId)
    zone_name = None
    if target.ZoneId:
        z = db.query(Zone).filter(Zone.ZoneId == target.ZoneId).first()
        if z:
            zone_name = z.Name

    # Token de la sesión impersonada. Lleva `imp_by` para trazabilidad server-side.
    access = create_access_token(
        subject=target.UserId,
        role=role_name,
        extra={"imp_by": current_user.UserId},
    )
    refresh = create_refresh_token(subject=target.UserId)

    # Auditoría — best-effort: nunca debe bloquear la operación.
    try:
        import json
        from .models.audit import AuditEvent
        db.add(AuditEvent(
            UserId=current_user.UserId,
            Entity="User",
            EntityId=str(target.UserId),
            Action="IMPERSONATE",
            PayloadJson=json.dumps({
                "admin_id": current_user.UserId,
                "admin_email": current_user.Email,
                "target_id": target.UserId,
                "target_email": target.Email,
            }, ensure_ascii=False),
        ))
        db.commit()
    except Exception:
        db.rollback()

    return LoginResponse(
        UserId=target.UserId,
        Email=target.Email,
        DisplayName=target.DisplayName,
        ZoneId=target.ZoneId,
        ZoneName=zone_name,
        ManagerUserId=getattr(target, "ManagerUserId", None),
        Role=role_name,
        IsActive=target.IsActive,
        MustChangePassword=False,  # no forzar cambio de pass durante impersonation
        VisitFlow=getattr(target, "VisitFlow", None) or "full",
        access_token=access,
        refresh_token=refresh,
        expires_in=settings.jwt_expire_minutes * 60,
    )


class SsoRequest(BaseModel):
    ticket: str


@app.post("/auth/sso", response_model=LoginResponse, tags=["Auth"])
def sso_login(data: SsoRequest, db: Session = Depends(get_db)):
    """Autologin desde el Command Center Espert.

    Recibe un ticket JWT firmado HS256 con SSO_SHARED_SECRET (secret compartido,
    DISTINTO del JWT_SECRET_KEY propio). Claims esperados: dni, aud="trade",
    exp (~60s), iat, jti (un solo uso). Si todo valida, emite la misma sesión
    que /auth/login. Todos los rechazos son 401 genérico para no filtrar si un
    DNI existe.
    """
    from datetime import datetime, timedelta, timezone
    from jose import jwt as jose_jwt, JWTError
    from sqlalchemy.exc import IntegrityError
    from .models.sso import SsoUsedJti

    if not settings.sso_shared_secret:
        raise HTTPException(status_code=503, detail="SSO no configurado")

    _invalid = HTTPException(status_code=401, detail="Ticket inválido")

    try:
        payload = jose_jwt.decode(
            data.ticket,
            settings.sso_shared_secret,
            algorithms=["HS256"],
            audience="trade",
            options={"require_exp": True, "require_iat": True, "leeway": 10},
        )
    except JWTError:
        raise _invalid

    dni = str(payload.get("dni") or "").strip()
    jti = str(payload.get("jti") or "").strip()
    if not dni or not jti or len(jti) > 64:
        raise _invalid
    # El contrato es exp ≈ iat + 60s; un ticket más longevo está mal emitido.
    if int(payload["exp"]) - int(payload["iat"]) > 300:
        raise _invalid

    # jti de un solo uso: el insert (PK) falla ante replay, incluso concurrente.
    # Se consume ANTES del lookup: un ticket usado queda quemado aunque falle.
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    exp_dt = datetime.fromtimestamp(int(payload["exp"]), tz=timezone.utc).replace(tzinfo=None)
    try:
        db.query(SsoUsedJti).filter(
            SsoUsedJti.ExpiresAt < now - timedelta(minutes=10)
        ).delete(synchronize_session=False)
        db.add(SsoUsedJti(Jti=jti, ExpiresAt=exp_dt))
        db.commit()
    except IntegrityError:
        db.rollback()
        raise _invalid

    user = db.query(UserModel).filter(UserModel.DNI == dni).first()
    if not user or not user.IsActive:
        raise _invalid

    # Auditoría — best-effort, mismo patrón que impersonate.
    try:
        import json
        from .models.audit import AuditEvent
        db.add(AuditEvent(
            UserId=user.UserId,
            Entity="User",
            EntityId=str(user.UserId),
            Action="SSO_LOGIN",
            PayloadJson=json.dumps({
                "dni": dni,
                "jti": jti,
                "source": "command-center",
            }, ensure_ascii=False),
        ))
        db.commit()
    except Exception:
        db.rollback()

    # La sesión viene autenticada por el Command Center: la password local no
    # participó, así que no tiene sentido forzar su cambio acá.
    return _build_login_response(
        user, db, must_change_password=False, token_extra={"sso": True}
    )


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str


@app.post("/auth/change-password", tags=["Auth"])
def change_password(
    data: ChangePasswordRequest,
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Cambia la contraseña del usuario autenticado y limpia el flag MustChangePassword."""
    import bcrypt

    if not current_user.PasswordHash:
        raise HTTPException(status_code=400, detail="Usuario sin contraseña configurada")
    if not bcrypt.checkpw(data.current_password.encode(), current_user.PasswordHash.encode()):
        raise HTTPException(status_code=400, detail="Contraseña actual incorrecta")

    if len(data.new_password) < 8:
        raise HTTPException(status_code=400, detail="La nueva contraseña debe tener al menos 8 caracteres")

    if bcrypt.checkpw(data.new_password.encode(), current_user.PasswordHash.encode()):
        raise HTTPException(status_code=400, detail="La nueva contraseña debe ser diferente a la actual")

    current_user.PasswordHash = bcrypt.hashpw(data.new_password.encode(), bcrypt.gensalt(rounds=10)).decode()
    current_user.MustChangePassword = False
    db.commit()
    return {"ok": True}


class MeResponse(BaseModel):
    UserId: int
    Email: str
    DisplayName: str
    ZoneId: int | None
    ZoneName: str | None
    Role: str
    IsActive: bool
    MustChangePassword: bool = False
    VisitFlow: str = "full"


def _must_change_password(user: UserModel) -> bool:
    """False en sesiones que no usaron la password local (SSO, impersonation)."""
    claims = getattr(user, "_token_claims", None) or {}
    if claims.get("sso") or claims.get("imp_by"):
        return False
    return bool(getattr(user, "MustChangePassword", False))


@app.get("/auth/me", response_model=MeResponse, tags=["Auth"])
def me(
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Devuelve el usuario autenticado (validando el JWT)."""
    role_name = get_user_role(db, current_user.UserId)
    zone_name = None
    if current_user.ZoneId:
        z = db.query(Zone).filter(Zone.ZoneId == current_user.ZoneId).first()
        if z:
            zone_name = z.Name
    return MeResponse(
        UserId=current_user.UserId,
        Email=current_user.Email,
        DisplayName=current_user.DisplayName,
        ZoneId=current_user.ZoneId,
        ZoneName=zone_name,
        Role=role_name,
        IsActive=current_user.IsActive,
        MustChangePassword=_must_change_password(current_user),
        VisitFlow=getattr(current_user, "VisitFlow", None) or "full",
    )


# ============ ROOT ============
@app.get("/")
def root():
    return {"message": "Trade Marketing API", "docs": "/docs"}


# ── Guarda de orden de deploy (cadenas, 2026-11-19) ──
# Los modelos nuevos hacen SELECT de PDV.ChainId: sin el DDL, TODOS los endpoints de PDV
# dan 500 (mismo modo de falla que el incidente del 2026-08-04). No tiramos el proceso
# (crash-loop silencioso): log bien visible al arrancar + /health en 503 hasta que se corra.
_CHAIN_SCHEMA_HINT = "correr backend/scripts/ddl_chains_20261119.py --commit ANTES de deployar este backend"
_chain_schema_ok = False


def _chain_schema_problems(db: Session) -> list[str]:
    """[] si la tabla Chain y PDV.ChainId existen. El OK se recuerda (el esquema no
    desaparece); mientras falte algo se re-chequea en cada /health (2 SELECT vacíos)."""
    global _chain_schema_ok
    if _chain_schema_ok:
        return []
    from .services.chains import schema_problems
    problems = schema_problems(db)
    _chain_schema_ok = not problems
    return problems


_GERENCIAL_PREWARM_EVERY_SECONDS = 1200.0


@app.on_event("startup")
def _prewarm_intelligence_on_startup() -> None:
    """Arma en segundo plano el censo de Inteligencia (lo usan la sección y el
    asistente): en frío tarda de 10 s a más de un minuto contra la base, y sin
    esto lo pagaba el primer usuario después de cada deploy. Solo contra Azure
    SQL; el lock del caché compartido hace que lo calcule un solo worker."""
    if settings.resolved_database_url.startswith("sqlite"):
        return
    import logging
    import threading
    import time
    from datetime import datetime

    log = logging.getLogger("app")

    def run() -> None:
        from .routers import intelligence
        from .services.kpi_engine import BUSINESS_TZ
        try:
            intelligence.prewarm()
        except Exception:
            log.exception("No se pudo precalentar Inteligencia al arrancar")
        # La vista gerencial se guarda por día: se rearma al arrancar y, en
        # horario laboral, cada vez que no queda nada guardado (día nuevo o más
        # de 2 h sin uso). Con algo guardado no toca la base.
        while True:
            try:
                if 7 <= datetime.now(BUSINESS_TZ).hour < 21:
                    intelligence.prewarm_gerencial()
            except Exception:
                log.exception("No se pudo precalentar la vista gerencial")
            # Reportes del Dashboard admin: mismo criterio (lo vigente no se
            # recalcula; vencen a los 30 min, así que se rearman cada ~40).
            try:
                if 7 <= datetime.now(BUSINESS_TZ).hour < 21:
                    from .routers import reports
                    reports.prewarm_admin_reports()
            except Exception:
                log.exception("No se pudieron precalentar los reportes del dashboard")
            # Equipo de Inteligencia (mes actual, scope admin).
            try:
                if 7 <= datetime.now(BUSINESS_TZ).hour < 21:
                    from .routers import kpi
                    kpi.prewarm_tmr_team()
            except Exception:
                log.exception("No se pudo precalentar el equipo de Inteligencia")
            # Filas de /kpi/variable del mes en curso (Tablero TMR, Mis objetivos).
            try:
                if 7 <= datetime.now(BUSINESS_TZ).hour < 21:
                    from .routers import kpi
                    kpi.prewarm_kpi_variable()
            except Exception:
                log.exception("No se pudieron precalentar los KPIs del mes")
            time.sleep(_GERENCIAL_PREWARM_EVERY_SECONDS)

    threading.Thread(target=run, daemon=True, name="intel-prewarm").start()


@app.on_event("startup")
def _check_chain_schema_on_startup() -> None:
    import logging
    log = logging.getLogger("app")
    try:
        from .database import SessionLocal
        db = SessionLocal()
        try:
            problems = _chain_schema_problems(db)
        finally:
            db.close()
    except Exception as e:  # la DB no responde: no es este chequeo el que tiene que avisar
        log.warning("No se pudo verificar el esquema de cadenas al arrancar: %s", e)
        return
    if problems:
        banner = "!" * 78
        log.error(
            "\n%s\nESQUEMA INCOMPLETO: falta %s.\nLos endpoints de PDV van a responder 500 "
            "hasta que se aplique el DDL.\nSolución: %s.\n/health responde 503 mientras tanto.\n%s",
            banner, " y ".join(problems), _CHAIN_SCHEMA_HINT, banner,
        )


@app.get("/health")
def health(db: Session = Depends(get_db)):
    """Health check para Azure App Service probe. Verifica DB y storage."""
    checks: dict = {}

    # DB check
    try:
        db.execute(__import__("sqlalchemy").text("SELECT 1"))
        checks["db"] = "ok"
    except Exception as e:
        checks["db"] = f"error: {e}"

    # Esquema de cadenas (orden de deploy: DDL antes que el backend)
    problems = _chain_schema_problems(db)
    checks["schema_chains"] = "ok" if not problems else f"error: falta {', '.join(problems)} — {_CHAIN_SCHEMA_HINT}"

    # Storage check
    try:
        from .storage import storage
        checks["storage"] = storage.__class__.__name__
    except Exception as e:
        checks["storage"] = f"error: {e}"

    all_ok = all(v == "ok" or "error" not in str(v) for v in checks.values())
    status_code = 200 if all_ok else 503
    from fastapi.responses import JSONResponse
    return JSONResponse(
        status_code=status_code,
        content={"status": "ok" if all_ok else "degraded", "checks": checks},
    )
