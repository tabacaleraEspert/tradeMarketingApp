/**
 * Tipos que coinciden con los schemas del backend (PascalCase)
 */

/** Envelope estándar para endpoints paginados. Ver docs/pagination-and-search-plan.md */
export interface Page<T> {
  items: T[];
  total: number;
  page: number;
  page_size: number;
  has_more: boolean;
}

export interface Zone {
  ZoneId: number;
  Name: string;
}

export interface User {
  UserId: number;
  Email: string;
  DisplayName: string;
  DNI?: string | null;
  ZoneId: number | null;
  ManagerUserId: number | null;
  IsActive: boolean;
  MustChangePassword?: boolean;
  /** "full" = visita de 7 pasos · "short" = check-in → formulario → resumen */
  VisitFlow?: "full" | "short";
  RoleName?: string | null;
  AvatarUrl?: string | null;
  CreatedAt: string;
  UpdatedAt: string;
}

export interface Role {
  RoleId: number;
  Name: string;
  CreatedAt: string;
}

export interface Distributor {
  DistributorId: number;
  Name: string;
  Phone: string | null;
  DistributorType: string | null;   // Distribuidor / Mayorista / Intermediario
  SupplierSource: string | null;
  IsActive: boolean;
}

export interface PdvContact {
  PdvContactId: number;
  PdvId: number;
  ContactName: string;
  ContactPhone: string | null;
  ContactRole: string | null;       // dueño, empleado, encargado
  DecisionPower: string | null;     // alto, medio, bajo
  Birthday: string | null;
  Notes: string | null;             // Observaciones operativas
  ProfileNotes: string | null;      // Perfil del contacto (preferencias)
  CreatedAt: string;
}

export interface PdvDistributorInfo {
  DistributorId: number;
  Name: string;
}

export interface Pdv {
  PdvId: number;
  Code: string | null;
  Name: string;
  BusinessName: string | null;       // Razón social
  Channel: string | null;
  ChannelId: number | null;
  SubChannelId: number | null;
  ChannelName: string | null;
  SubChannelName: string | null;
  // Cadena / bandera (eje aparte del canal). Opcionales: los PDVs cacheados antes
  // de esta versión no los traen.
  ChainId?: number | null;
  ChainName?: string | null;
  ChainKind?: ChainKind | null;
  IsKeyAccount?: boolean;            // atributo de la cadena
  Address: string | null;
  City: string | null;
  ZoneId: number | null;
  DistributorId: number | null;
  Lat: number | null;
  Lon: number | null;
  ContactName: string | null;
  ContactPhone: string | null;
  OpeningTime: string | null;        // "HH:MM"
  ClosingTime: string | null;        // "HH:MM"
  VisitDay: number | null;           // 0=Dom .. 6=Sáb
  Contacts: PdvContact[];
  Distributors: PdvDistributorInfo[];
  MonthlyVolume: number | null;      // Atados de cigarrillos / mes
  Category: string | null;            // Chico / Mediano / Grande
  WorksEspertProducts: boolean | null;  // ¿Trabaja productos Espert? (null = sin dato)
  SellsLooseCigarettes: boolean | null; // ¿Vende cigarrillos sueltos? (null = sin dato)
  DefaultMaterialExternalId: string | null;
  AssignedUserId: number | null;
  IsActive: boolean;
  InactiveReason: string | null;
  ReactivateOn: string | null;       // ISO date
  CreatedAt: string;
  UpdatedAt: string;
}

/** Item de /pdvs/admin-list: Pdv + enriquecido por página (Gestión de PDV). */
export interface AdminPdv extends Pdv {
  VisitCount: number;
  LastVisit: string | null;          // ISO datetime
  HasRoute: boolean;
  HasCoords: boolean;
  TradeMarketerName: string | null;  // DisplayName de AssignedUserId
  RouteId: number | null;            // ruta regular vigente; si no hay, campaña activa
  RouteName: string | null;
  RouteIsCampaign?: boolean;
}

// --- Product catalog ---
export interface Product {
  ProductId: number;
  Name: string;
  Category: string;
  Brand: string | null;  // marca (nivel intermedio Categoría → Marca → Variante); fallback UI: primera palabra del Name
  Manufacturer: string | null;
  IsOwn: boolean;
  IsActive: boolean;
  SortOrder: number;
  CreatedAt: string;
}

// --- PDV Product Categories (step 9) ---
export interface PdvProductCategory {
  PdvProductCategoryId: number;
  PdvId: number;
  Category: string;
  Status: string; // trabaja, no_trabaja, trabajaba, dejo_de_trabajar
  UpdatedAt: string;
}

// --- Visit Coverage (step 10) ---
export interface VisitCoverageItem {
  VisitCoverageId: number;
  VisitId: number;
  ProductId: number;
  Works: boolean;
  Price: number | null;
  Availability: string | null; // disponible / quiebre
  Puffs: number | null;
  CreatedAt: string;
}

export interface CoverageDiff {
  ProductId: number;
  ProductName: string;
  Category: string;
  Brand: string | null;
  Manufacturer: string | null;
  Works: boolean;
  Price: number | null;
  Availability: string | null;
  Puffs: number | null;
  HasCurrentData: boolean;
  PrevWorks: boolean | null;
  PrevPrice: number | null;
  PrevAvailability: string | null;
  PrevPuffs: number | null;
}

// --- Visit POP (step 11) ---
export interface VisitPOPItem {
  VisitPOPItemId: number;
  VisitId: number;
  MaterialType: string; // primario / secundario
  MaterialName: string;
  Company: string | null;
  Present: boolean;
  HasPrice: boolean | null;
  /** Código del artículo MKT del catálogo (null = genérico / censo viejo / competencia) */
  MaterialCode?: string | null;
  CreatedAt: string;
}

// --- Catálogo de material POP (artículos MKT de Bejerman, sync vía mobiliza) ---
export interface PopMaterial {
  Code: string;
  Description: string;
  Line: string | null;
  Type: string | null;
  Year: string | number | null;
  PhotoUrl: string | null;
  Stock: number | null;
  IsActive: boolean;
}

export interface PopMaterialSyncResult {
  Created: number;
  Updated: number;
  Deactivated: number;
  Total: number;
}

// --- Colocación de material POP (acción "pop") ---
export interface VisitPOPPlacementInput {
  MaterialCode: string | null;
  MaterialName: string;
  Quantity: number;
  Location: string | null;
}

export interface VisitPOPPlacement extends VisitPOPPlacementInput {
  VisitPOPPlacementId: number;
  VisitId: number;
  CreatedAt: string;
}

export interface PopPlacementReportRow {
  VisitId: number;
  Date: string;
  UserId: number;
  UserName: string;
  PdvId: number;
  PdvName: string;
  ZoneName: string | null;
  MaterialCode: string | null;
  MaterialName: string;
  Line: string | null;
  Type: string | null;
  Quantity: number;
  Location: string | null;
  /** URLs de las fotos de la acción "pop" de la visita (no por renglón). */
  Photos?: string[];
}

// --- Visit Loose Survey (step 12) ---
export interface VisitLooseSurvey {
  VisitLooseSurveyId: number;
  VisitId: number;
  SellsLoose: boolean;
  ProductsJson: string | null;
  ExchangeJson: string | null;
  CreatedAt: string;
}

// --- Visit Indicators (step 16) ---
export interface StepStatus {
  name: string;
  label: string;
  done: boolean;
  mandatory: boolean;
}

export interface VisitIndicators {
  effective: boolean;
  completeness: number;
  steps: StepStatus[];
  missing_for_close: string[];
}

export interface Channel {
  ChannelId: number;
  Name: string;
  Description: string | null;
  IsActive: boolean;
  CreatedAt: string;
}

export interface SubChannel {
  SubChannelId: number;
  ChannelId: number;
  Name: string;
  Description: string | null;
  IsActive: boolean;
  CreatedAt: string;
}

export type ChainKind = "cadena" | "bandera";

/** Cadena (retail) o bandera (estación de servicio) a la que pertenece un PDV. */
export interface Chain {
  ChainId: number;
  Name: string;
  ChannelId: number;
  Kind: ChainKind;
  IsKeyAccount: boolean;
  Aliases: string | null;            // separados por coma
  IsActive: boolean;
  // Solo en /chains/all y /chains/{id} (territory_manager+); GET /chains no los expone
  AccountManagerUserId?: number | null;
  StoreCount?: number | null;        // locales reales de la cadena (carga admin)
  CreatedAt?: string;
  /** Comentario (zona) del subcanal de la cadena: ayuda a elegir la correcta. */
  SubChannelDescription?: string | null;
}

/** Fila de /chains/all (gestión): + conteos y nombres resueltos. */
export interface ChainAdmin extends Chain {
  ChannelName: string | null;
  AccountManagerName: string | null;
  PdvCount: number;
  EffectiveStoreCount: number;
  // Subcanal de la cadena (Kind "cadena": el subcanal del PDV es el nombre de la cadena)
  SubChannelId: number | null;
  SubChannelName: string | null;
}

export interface Route {
  RouteId: number;
  Name: string;
  ZoneId: number | null;
  FormId: number | null;
  IsActive: boolean;
  BejermanZone: string | null;
  FrequencyType: string | null;
  FrequencyConfig: string | null;
  EstimatedMinutes: number | null;
  AssignedUserId: number | null;
  AssignedUserName: string | null;
  IsOptimized: boolean;
  IsFocus: boolean;
  /** "campaign" = ruta de campaña (temporal, solo admin, fuera de KPI). */
  RouteType: RouteType;
  /** Fecha de fin inclusive "YYYY-MM-DD" (obligatoria en campaña). */
  EndDate: string | null;
  CreatedByUserId: number | null;
  PdvCount: number;
  CreatedAt: string;
}

export type RouteType = "regular" | "campaign";

export interface RouteStats {
  total_routes: number;
  active_routes: number;
  total_pdvs_in_routes: number;
  avg_pdvs_per_route: number;
}

export interface RoutePdv {
  RouteId: number;
  PdvId: number;
  SortOrder: number;
  Priority: number;
}

export interface RouteFormWithForm {
  RouteId: number;
  FormId: number;
  SortOrder: number;
  Form: Form;
}

export interface RouteFormRead {
  RouteId: number;
  FormId: number;
  SortOrder: number;
}

export interface RouteDay {
  RouteDayId: number;
  RouteId: number;
  WorkDate: string;
  AssignedUserId: number;
  Status: string;
  CreatedAt: string;
}

export interface RouteDayPdv {
  RouteDayId: number;
  PdvId: number;
  PlannedOrder: number;
  PlannedWindowFrom: string | null;
  PlannedWindowTo: string | null;
  Priority: number;
  ExecutionStatus: string;
}

export interface Form {
  FormId: number;
  Name: string;
  Channel: string | null;
  Version: number;
  IsActive: boolean;
  Frequency: string | null;
  FrequencyConfig: string | null;
  CreatedByUserId: number | null;
  CreatedAt: string;
}

export interface FormQuestion {
  QuestionId: number;
  FormId: number;
  FormVersion: number;
  SortOrder: number;
  KeyName: string;
  Label: string;
  QType: string;
  IsRequired: boolean;
  RulesJson: string | null;
}

export interface FormOption {
  OptionId: number;
  QuestionId: number;
  Value: string;
  Label: string;
  SortOrder: number;
  ImageUrl: string | null;
}

export interface Visit {
  VisitId: number;
  PdvId: number;
  UserId: number;
  RouteDayId: number | null;
  Status: string;
  FormId: number | null;
  FormVersion: number | null;
  FormStatus: string;
  MaterialExternalId: string | null;
  CloseReason: string | null;
  OpenedAt: string;
  ClosedAt: string | null;
  SubmittedAt: string | null;
}

export interface Incident {
  IncidentId: number;
  VisitId: number | null;
  PdvId: number | null;
  Type: string;
  Status: string;
  Priority: number;
  Notes: string | null;
  CreatedBy: number | null;
  CreatedAt: string;
}

export interface Notification {
  NotificationId: number;
  Title: string;
  Message: string;
  Type: string;
  Priority: number;
  IsActive: boolean;
  CreatedAt: string;
  CreatedBy: number | null;
  TargetUserId: number | null;
  ExpiresAt: string | null;
}

export interface VisitAnswer {
  AnswerId: number;
  VisitId: number;
  QuestionId: number;
  ValueText: string | null;
  ValueNumber: number | null;
  ValueBool: boolean | null;
  OptionId: number | null;
  ValueJson: string | null;
  CreatedAt: string;
}

export interface VisitAction {
  VisitActionId: number;
  VisitId: number;
  ActionType: string;        // cobertura, pop, canje_sueltos, promo, otra
  Description: string | null;
  DetailsJson: string | null;
  PhotoRequired: boolean;
  PhotoTaken: boolean;
  IsMandatory: boolean;
  MandatoryActivityId: number | null;
  Status: string;            // PENDING, DONE, BACKLOG
  CreatedAt: string;
}

export interface MandatoryActivity {
  MandatoryActivityId: number;
  Name: string;
  ActionType: string;
  Description: string | null;
  DetailsJson: string | null;
  PhotoRequired: boolean;
  ChannelId: number | null;
  RouteId: number | null;
  FormId: number | null;
  ValidFrom: string | null;
  ValidTo: string | null;
  CreatedByUserId: number | null;
  IsActive: boolean;
  CreatedAt: string | null;
}

export interface UserVacation {
  UserVacationId: number;
  UserId: number;
  FromDate: string;
  ToDate: string;
  Reason: string | null;
  CreatedAt: string;
}

export interface Holiday {
  HolidayId: number;
  Date: string;       // ISO yyyy-mm-dd
  Name: string;
  Kind: string | null;
  IsActive: boolean;
  CreatedAt: string;
}

export interface PdvNote {
  PdvNoteId: number;
  PdvId: number;
  Content: string;
  CreatedByUserId: number | null;
  CreatedByName: string | null;
  VisitId: number | null;
  IsResolved: boolean;
  ResolvedByUserId: number | null;
  ResolvedByName: string | null;
  ResolvedAt: string | null;
  CreatedAt: string;
}

export interface MarketNews {
  MarketNewsId: number;
  VisitId: number;
  PdvId: number;
  Tags: string | null;
  Notes: string;
  CreatedBy: number | null;
  CreatedAt: string;
}

export interface ValidateCloseResult {
  valid: boolean;
  missing: Array<{
    questionId?: number;
    actionId?: number;
    label: string;
    formId?: number;
  }>;
}

export interface DaySummary {
  date: string;
  planned: number;
  visited: number;
  completed: number;
  compliance: number;
  avgDuration: number;
  actionsByType: Record<string, number>;
  pendingItems: Array<{ pdvName: string; description: string }>;
}

// --- Supplier Census ---

export interface SupplierType {
  SupplierTypeId: number;
  Name: string;
  IsActive: boolean;
  CreatedAt: string;
}

export interface SupplierProductType {
  SupplierProductTypeId: number;
  Name: string;
  IsActive: boolean;
  CreatedAt: string;
}

export interface PdvSupplier {
  PdvSupplierId: number;
  PdvId: number | null; // null = catálogo de zona (no atado a un PDV)
  ZoneId: number | null;
  Name: string;
  Phone: string;
  SupplierTypeId: number | null;
  Products: string[] | null;
  IsActive: boolean;
  CreatedAt: string;
  UpdatedAt: string;
  /** Proveedor (catálogo por zona) al que está vinculada la fila; null en filas legacy. */
  SupplierId?: number | null;
  SupplierSellerId?: number | null;
  SellerName?: string | null;
  SellerPhone?: string | null;
}

/** Vendedor de un proveedor (nombre obligatorio, teléfono opcional). */
export interface SupplierSeller {
  SupplierSellerId: number;
  Name: string;
  Phone: string | null;
  IsActive: boolean;
}

/** Proveedor del catálogo por zona (GET /suppliers). */
export interface Supplier {
  SupplierId: number;
  ZoneId: number | null;
  ZoneName: string | null;
  Name: string;
  SupplierTypeId: number | null;
  SupplierTypeName: string | null;
  Products: string[] | null;
  IsActive: boolean;
  PdvCount: number;
  Sellers: SupplierSeller[];
}

/** Body de POST /pdvs/{pdvId}/suppliers/link. Exactamente uno de SupplierId / NewSupplier. */
export interface PdvSupplierLinkBody {
  SupplierId?: number;
  NewSupplier?: { Name: string; SupplierTypeId?: number; Products?: string[] };
  SupplierSellerId?: number;
  NewSeller?: { Name: string; Phone?: string };
}
