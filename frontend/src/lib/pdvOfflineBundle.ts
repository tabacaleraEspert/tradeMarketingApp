// Precacheo offline de los PDVs de la ruta: ficha, proveedores y categorías.
//
// Antes eran 3 pedidos POR PDV en paralelo (una ruta de 40 PDVs = 120 pedidos
// de golpe), y esas ráfagas frenaban el backend para todos. Ahora es un pedido
// por tanda de PDVs; lo que queda guardado es idéntico (mismas keys, mismo
// contenido que devuelven los endpoints individuales).
import { ApiError, pdvsApi, pdvSuppliersApi, pdvProductCategoriesApi } from "@/lib/api";
import { fetchWithCache, writeCache } from "@/lib/offline";

const CHUNK = 100;

/** El backend todavía no tiene el endpoint (deploy viejo): "offline-bundle" cae
 *  en `/pdvs/{id}` y responde 422, o 404/405 según la versión. */
function bundleUnsupported(err: unknown): boolean {
  return err instanceof ApiError && [404, 405, 422].includes(err.status);
}

async function precacheOneByOne(pdvIds: number[]): Promise<void> {
  await Promise.all(pdvIds.flatMap((id) => [
    fetchWithCache(`pdv_${id}`, () => pdvsApi.get(id)).catch(() => {}),
    fetchWithCache(`pdv_suppliers_${id}`, () => pdvSuppliersApi.list(id)).catch(() => {}),
    fetchWithCache(`pdv_categories_${id}`, () => pdvProductCategoriesApi.list(id)).catch(() => {}),
  ]));
}

const RETRY_DELAY_MS = 4000;
const WRITE_BATCH = 20;
const pause = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

async function fetchBundle(chunk: number[], retryDelayMs: number) {
  try {
    return await pdvsApi.offlineBundle(chunk);
  } catch (err) {
    if (bundleUnsupported(err)) throw err;
    // Un pedido reemplaza a muchos: si se corta, se pierde la tanda entera.
    // Un reintento (no 3 pedidos por PDV contra un backend que no responde).
    await pause(retryDelayMs);
    return await pdvsApi.offlineBundle(chunk);
  }
}

/** Deja en el cache offline `pdv_{id}`, `pdv_suppliers_{id}` y
 *  `pdv_categories_{id}` de cada PDV. No tira. Devuelve `false` si alguna
 *  tanda no se pudo traer (sin señal, servidor caído): lo que ya estaba
 *  guardado queda como estaba y quien llama puede reintentar más tarde. */
export async function precachePdvs(pdvIds: number[], retryDelayMs: number = RETRY_DELAY_MS): Promise<boolean> {
  const ids = [...new Set(pdvIds)];
  let complete = true;
  for (let i = 0; i < ids.length; i += CHUNK) {
    const chunk = ids.slice(i, i + CHUNK);
    try {
      const bundle = await fetchBundle(chunk, retryDelayMs);
      for (let j = 0; j < chunk.length; j++) {
        const id = chunk[j];
        const pdv = bundle.pdvs[id];
        if (pdv) writeCache(`pdv_${id}`, pdv);
        writeCache(`pdv_suppliers_${id}`, bundle.suppliers[id] ?? []);
        writeCache(`pdv_categories_${id}`, bundle.categories[id] ?? []);
        // Las escrituras son sincrónicas: se cede el hilo cada tanto para no
        // congelar la pantalla en un teléfono lento.
        if ((j + 1) % WRITE_BATCH === 0) await pause(0);
      }
    } catch (err) {
      if (bundleUnsupported(err)) await precacheOneByOne(chunk);
      else complete = false;
    }
  }
  return complete;
}
