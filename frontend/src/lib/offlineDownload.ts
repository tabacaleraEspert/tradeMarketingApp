// Descarga de datos para trabajar sin señal. La dispara el usuario desde su
// Perfil ("Descargar para modo offline"): antes corría sola cada vez que se
// abría la app y, con muchas personas a la vez, frenaba el backend.
import {
  pdvsApi, productsApi, formsApi, visitsApi, channelsApi, subchannelsApi, chainsApi,
  supplierTypesApi, supplierProductTypesApi, zonesApi, usersApi, mandatoryActivitiesApi,
  pdvSuppliersApi, suppliersApi,
} from "@/lib/api";
import { fetchRouteDayPdvsForDate } from "@/lib/api/hooks";
import { writeCache } from "@/lib/offline";
import { ZONE_SUPPLIERS_CACHE_KEY } from "@/lib/suppliers";
import { CHAINS_CACHE_KEY } from "@/lib/chains";
import { loadPopMaterials } from "@/lib/popMaterials";
import { precachePdvs } from "@/lib/pdvOfflineBundle";

export const OFFLINE_DOWNLOAD_KEY = "espert.offline_download";

export interface OfflineDownloadStatus {
  /** De quién es la descarga: en un teléfono compartido (o impersonando) la
   *  de otro usuario no cuenta. */
  userId: number;
  /** Día (YYYY-MM-DD, hora local) para el que se descargó la ruta. */
  date: string;
  /** Cuándo terminó (ISO). */
  at: string;
  /** PDVs de la ruta del día incluidos. */
  pdvs: number;
  /** false si algo no se pudo traer (sin señal a mitad de la descarga). */
  complete: boolean;
}

export function todayYMD(d: Date = new Date()): string {
  const p = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}

export function readOfflineDownload(): OfflineDownloadStatus | null {
  try {
    const raw = localStorage.getItem(OFFLINE_DOWNLOAD_KEY);
    return raw ? (JSON.parse(raw) as OfflineDownloadStatus) : null;
  } catch {
    return null;
  }
}

/** El estado guardado, solo si es de este usuario. */
export function offlineDownloadOf(userId: number): OfflineDownloadStatus | null {
  const s = readOfflineDownload();
  return s && s.userId === userId ? s : null;
}

/** ¿Este usuario tiene una descarga completa hecha para hoy? */
export function offlineReadyToday(userId: number): boolean {
  const s = offlineDownloadOf(userId);
  return !!s && s.complete && s.date === todayYMD();
}

/** Trae de la red y guarda. A diferencia de `fetchWithCache`, si la red falla
 *  TIRA (no devuelve la copia vieja): la descarga tiene que saber qué quedó sin
 *  actualizar para no avisar "listo" con datos de otro día. La copia vieja
 *  sigue guardada. */
async function fetchFresh<T>(key: string, fetcher: () => Promise<T>): Promise<T> {
  const data = await fetcher();
  writeCache(key, data);
  return data;
}

type DownloadOpts = {
  userId: number;
  zoneId?: number | null;
  onProgress?: (done: number, total: number) => void;
};

let inFlight: Promise<OfflineDownloadStatus> | null = null;

/** ¿Hay una descarga corriendo (aunque se haya salido de la pantalla)? */
export function offlineDownloadRunning(): boolean {
  return inFlight !== null;
}

/** Descarga los datos para trabajar sin señal. Si ya hay una corriendo, se
 *  suma a esa en vez de disparar todos los pedidos otra vez. */
export function downloadOfflineData(opts: DownloadOpts): Promise<OfflineDownloadStatus> {
  if (!inFlight) inFlight = runDownload(opts).finally(() => { inFlight = null; });
  return inFlight;
}

/** Descarga la ruta de HOY del usuario (ficha, proveedores y categorías de cada
 *  PDV) y los catálogos que usan los formularios. No tira: devuelve el estado,
 *  con `complete: false` si algo no se pudo traer. */
async function runDownload(opts: DownloadOpts): Promise<OfflineDownloadStatus> {
  const { userId, zoneId, onProgress } = opts;
  let done = 0;
  let total = 0;
  let failed = 0;
  const pending: Promise<unknown>[] = [];
  const track = (p: Promise<unknown>): void => {
    total++;
    onProgress?.(done, total);
    pending.push(
      p.catch(() => { failed++; }).finally(() => { done++; onProgress?.(done, total); }),
    );
  };

  // Ruta de hoy del propio usuario (no la de todo el equipo, aunque sea admin).
  let pdvIds: number[] = [];
  try {
    const rdps = await fetchRouteDayPdvsForDate(new Date(), userId);
    pdvIds = [...new Set(rdps.map((r) => r.PdvId))];
  } catch {
    failed++;
  }

  if (pdvIds.length > 0) {
    // Ficha + proveedores + categorías de todos los PDVs en un solo pedido.
    track(precachePdvs(pdvIds).then((ok) => { if (!ok) throw new Error("incompleto"); }));
    // Proveedores de la zona: una vez, con el primer PDV (todos los de la zona devuelven lo mismo).
    track(fetchFresh(`zone_suppliers_pdv_${pdvIds[0]}`, () => pdvSuppliersApi.searchZone(pdvIds[0]))
      .then((data) => writeCache("zone_suppliers_all", data)));
  }
  // Catálogos
  track(fetchFresh(`pdvs_${zoneId ?? "all"}_all`, () => pdvsApi.list(zoneId ? { zone_id: zoneId } : {})));
  track(fetchFresh("products_all", () => productsApi.list()));
  track(fetchFresh("products_active", () => productsApi.list({ active_only: true })));
  track(fetchFresh("supplier_types", () => supplierTypesApi.list()));
  track(fetchFresh("supplier_product_types", () => supplierProductTypesApi.list()));
  track(loadPopMaterials());
  track(fetchFresh(ZONE_SUPPLIERS_CACHE_KEY, () => suppliersApi.list()));
  track(fetchFresh("zones", () => zonesApi.list()));
  track(fetchFresh("users", () => usersApi.list()));
  track(fetchFresh("mandatory_activities", () => mandatoryActivitiesApi.list({ active_only: true })));
  track(fetchFresh("channels", () => channelsApi.list()).then((chs: any[]) => {
    for (const ch of chs) track(fetchFresh(`subchannels_${ch.ChannelId}`, () => subchannelsApi.list(ch.ChannelId)));
  }));
  track(fetchFresh(CHAINS_CACHE_KEY, () => chainsApi.list()));
  track(fetchFresh("forms_active", () => formsApi.list({ limit: 200 })).then((forms: any[]) => {
    for (const f of forms) track(fetchFresh(`form_questions_${f.FormId}`, () => formsApi.listQuestions(f.FormId)));
  }));
  // Visitas del usuario + datos del PDV de las que están abiertas
  track(fetchFresh(`visits_user_${userId}`, () => visitsApi.list({ user_id: userId })).then((visits: any[]) => {
    const open = [...new Set(visits.filter((v) => v.Status === "OPEN" || v.Status === "IN_PROGRESS").map((v) => v.PdvId as number))];
    for (const pdvId of open) track(fetchFresh(`visits_pdv_${pdvId}`, () => visitsApi.list({ pdv_id: pdvId })));
    const extra = open.filter((id) => !pdvIds.includes(id));
    if (extra.length > 0) track(precachePdvs(extra).then((ok) => { if (!ok) throw new Error("incompleto"); }));
  }));

  // Lo trackeado puede trackear más (subcanales, preguntas): se espera hasta vaciar.
  while (pending.length > 0) await Promise.all(pending.splice(0));

  const status: OfflineDownloadStatus = {
    userId, date: todayYMD(), at: new Date().toISOString(), pdvs: pdvIds.length, complete: failed === 0,
  };
  try { localStorage.setItem(OFFLINE_DOWNLOAD_KEY, JSON.stringify(status)); } catch { /* sin espacio: queda sin estado */ }
  return status;
}
