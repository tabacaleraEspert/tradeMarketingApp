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

/** Deja en el cache offline `pdv_{id}`, `pdv_suppliers_{id}` y
 *  `pdv_categories_{id}` de cada PDV. No tira: sin red no guarda nada y lo que
 *  ya estaba guardado queda como estaba. */
export async function precachePdvs(pdvIds: number[]): Promise<void> {
  const ids = [...new Set(pdvIds)];
  for (let i = 0; i < ids.length; i += CHUNK) {
    const chunk = ids.slice(i, i + CHUNK);
    try {
      const bundle = await pdvsApi.offlineBundle(chunk);
      for (const id of chunk) {
        const pdv = bundle.pdvs[id];
        if (pdv) writeCache(`pdv_${id}`, pdv);
        writeCache(`pdv_suppliers_${id}`, bundle.suppliers[id] ?? []);
        writeCache(`pdv_categories_${id}`, bundle.categories[id] ?? []);
      }
    } catch (err) {
      if (bundleUnsupported(err)) await precacheOneByOne(chunk);
      // Cualquier otro error (sin señal, servidor caído): no se insiste con
      // 3 pedidos por PDV contra un backend que ya no responde.
    }
  }
}
