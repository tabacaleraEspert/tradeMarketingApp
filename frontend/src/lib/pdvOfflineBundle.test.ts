import { beforeEach, describe, expect, it, vi } from "vitest";

const offlineBundle = vi.fn();
const get = vi.fn();
const listSuppliers = vi.fn();
const listCategories = vi.fn();
const store = new Map<string, unknown>();

vi.mock("@/lib/api", () => {
  class ApiError extends Error {
    constructor(message: string, public status: number) { super(message); }
  }
  return {
    ApiError,
    pdvsApi: { offlineBundle: (ids: number[]) => offlineBundle(ids), get: (id: number) => get(id) },
    pdvSuppliersApi: { list: (id: number) => listSuppliers(id) },
    pdvProductCategoriesApi: { list: (id: number) => listCategories(id) },
  };
});
vi.mock("@/lib/offline", () => ({
  writeCache: (k: string, v: unknown) => { store.set(k, v); },
  fetchWithCache: async (k: string, f: () => Promise<unknown>) => { const v = await f(); store.set(k, v); return v; },
}));

import { ApiError } from "@/lib/api";
import { precachePdvs } from "./pdvOfflineBundle";

beforeEach(() => {
  store.clear();
  [offlineBundle, get, listSuppliers, listCategories].forEach((m) => m.mockReset());
});

describe("precachePdvs", () => {
  it("guarda las mismas keys que el precacheo por PDV, con un solo pedido", async () => {
    offlineBundle.mockResolvedValue({
      pdvs: { 1: { PdvId: 1 } },              // el 2 no es visible: no viene
      suppliers: { 1: [{ PdvSupplierId: 9 }], 2: [] },
      categories: { 1: [], 2: [{ Category: "Vapers" }] },
    });
    expect(await precachePdvs([1, 2, 1])).toBe(true);
    expect(offlineBundle).toHaveBeenCalledTimes(1);
    expect(offlineBundle).toHaveBeenCalledWith([1, 2]);
    expect(get).not.toHaveBeenCalled();
    expect(Object.fromEntries(store)).toEqual({
      pdv_1: { PdvId: 1 },
      pdv_suppliers_1: [{ PdvSupplierId: 9 }], pdv_categories_1: [],
      pdv_suppliers_2: [], pdv_categories_2: [{ Category: "Vapers" }],
    });
  });

  it("parte en tandas de 100", async () => {
    offlineBundle.mockResolvedValue({ pdvs: {}, suppliers: {}, categories: {} });
    await precachePdvs(Array.from({ length: 230 }, (_, i) => i + 1));
    expect(offlineBundle.mock.calls.map((c) => c[0].length)).toEqual([100, 100, 30]);
  });

  it("backend sin el endpoint: vuelve al precacheo por PDV", async () => {
    offlineBundle.mockRejectedValue(new ApiError("no", 422));
    get.mockImplementation(async (id: number) => ({ PdvId: id }));
    listSuppliers.mockResolvedValue([]);
    listCategories.mockResolvedValue([]);
    await precachePdvs([5]);
    expect(store.get("pdv_5")).toEqual({ PdvId: 5 });
    expect(store.has("pdv_suppliers_5") && store.has("pdv_categories_5")).toBe(true);
  });

  it("sin señal: reintenta una vez, no insiste por PDV, no pisa lo guardado y avisa", async () => {
    store.set("pdv_5", { PdvId: 5, viejo: true });
    offlineBundle.mockRejectedValue(new ApiError("sin red", 0));
    await expect(precachePdvs([5], 0)).resolves.toBe(false);
    expect(offlineBundle).toHaveBeenCalledTimes(2);
    expect(get).not.toHaveBeenCalled();
    expect(store.get("pdv_5")).toEqual({ PdvId: 5, viejo: true });
  });

  it("un corte y después anda: queda guardado y completo", async () => {
    offlineBundle
      .mockRejectedValueOnce(new ApiError("500", 500))
      .mockResolvedValue({ pdvs: { 5: { PdvId: 5 } }, suppliers: { 5: [] }, categories: { 5: [] } });
    await expect(precachePdvs([5], 0)).resolves.toBe(true);
    expect(store.get("pdv_5")).toEqual({ PdvId: 5 });
  });
});
