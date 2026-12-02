import { beforeEach, describe, expect, it, vi } from "vitest";

const calls: string[] = [];
const fail = new Set<string>();
const hit = (name: string, value: unknown) => {
  calls.push(name);
  return fail.has(name) ? Promise.reject(new Error(name)) : Promise.resolve(value);
};
const precachePdvs = vi.fn(async (_ids: number[]) => true);

vi.mock("@/lib/api", () => ({
  pdvsApi: { list: () => hit("pdvs", []) },
  productsApi: { list: () => hit("products", []) },
  formsApi: { list: () => hit("forms", [{ FormId: 7 }]), listQuestions: (id: number) => hit(`questions_${id}`, []) },
  visitsApi: { list: (p: any) => hit(p.pdv_id ? `visits_pdv_${p.pdv_id}` : "visits_user", p.pdv_id ? [] : [{ PdvId: 50, Status: "OPEN" }, { PdvId: 1, Status: "CLOSED" }]) },
  channelsApi: { list: () => hit("channels", [{ ChannelId: 3 }]) },
  subchannelsApi: { list: (id: number) => hit(`subchannels_${id}`, []) },
  chainsApi: { list: () => hit("chains", []) },
  supplierTypesApi: { list: () => hit("supplier_types", []) },
  supplierProductTypesApi: { list: () => hit("supplier_product_types", []) },
  zonesApi: { list: () => hit("zones", []) },
  usersApi: { list: () => hit("users", []) },
  mandatoryActivitiesApi: { list: () => hit("mandatory", []) },
  pdvSuppliersApi: { searchZone: (id: number) => hit(`search_zone_${id}`, []) },
  suppliersApi: { list: () => hit("suppliers", []) },
}));
vi.mock("@/lib/api/hooks", () => ({
  fetchRouteDayPdvsForDate: (_d: Date, userId: number) => hit(`route_day_${userId}`, [{ PdvId: 1 }, { PdvId: 2 }, { PdvId: 1 }]),
}));
const written = new Set<string>();
vi.mock("@/lib/offline", () => ({
  writeCache: (k: string) => { written.add(k); },
}));
vi.mock("@/lib/suppliers", () => ({ ZONE_SUPPLIERS_CACHE_KEY: "zs" }));
vi.mock("@/lib/chains", () => ({ CHAINS_CACHE_KEY: "ch" }));
vi.mock("@/lib/popMaterials", () => ({ loadPopMaterials: () => hit("pop", []) }));
vi.mock("@/lib/pdvOfflineBundle", () => ({ precachePdvs: (ids: number[]) => precachePdvs(ids) }));

import { downloadOfflineData, offlineReadyToday, readOfflineDownload, todayYMD } from "./offlineDownload";

beforeEach(() => {
  calls.length = 0;
  fail.clear();
  precachePdvs.mockClear();
  precachePdvs.mockResolvedValue(true);
  localStorage.clear();
  written.clear();
});

describe("downloadOfflineData", () => {
  it("baja la ruta de hoy del usuario en un pedido, los catálogos y lo anidado; queda lista", async () => {
    expect(offlineReadyToday(9)).toBe(false);
    const progress: Array<[number, number]> = [];
    const status = await downloadOfflineData({ userId: 9, zoneId: 4, onProgress: (d, t) => progress.push([d, t]) });

    expect(status).toMatchObject({ userId: 9, date: todayYMD(), pdvs: 2, complete: true });
    expect(readOfflineDownload()).toEqual(status);
    expect(offlineReadyToday(9)).toBe(true);
    expect(offlineReadyToday(10)).toBe(false); // otro usuario en el mismo teléfono
    for (const k of ["products_all", "forms_active", "form_questions_7", "subchannels_3", "visits_user_9", "zone_suppliers_all"]) expect(written.has(k)).toBe(true);
    expect(calls).toContain("route_day_9");
    // PDVs de la ruta en un pedido; el PDV de la visita abierta (50), aparte.
    expect(precachePdvs.mock.calls.map((c) => c[0])).toEqual([[1, 2], [50]]);
    // Lo que se dispara a partir de otros resultados también se espera.
    for (const nested of ["subchannels_3", "questions_7", "visits_pdv_50"]) expect(calls).toContain(nested);
    const [done, total] = progress[progress.length - 1];
    expect(done).toBe(total);
  });

  it("si algo falla queda incompleta y no cuenta como lista", async () => {
    // La red falla en un catálogo: aunque haya copia vieja guardada, no es "listo".
    fail.add("products");
    const status = await downloadOfflineData({ userId: 9 });
    expect(status.complete).toBe(false);
    expect(written.has("products_all")).toBe(false);
    expect(offlineReadyToday(9)).toBe(false);
  });

  it("si los PDVs no se pudieron traer queda incompleta", async () => {
    precachePdvs.mockResolvedValue(false);
    expect((await downloadOfflineData({ userId: 9 })).complete).toBe(false);
  });

  it("una descarga de ayer no cuenta para hoy", () => {
    localStorage.setItem("espert.offline_download", JSON.stringify({ userId: 9, date: "2020-01-01", at: "2020-01-01T10:00:00Z", pdvs: 3, complete: true }));
    expect(offlineReadyToday(9)).toBe(false);
  });

  it("dos pedidos a la vez comparten una sola descarga", async () => {
    const [a, b] = await Promise.all([downloadOfflineData({ userId: 9 }), downloadOfflineData({ userId: 9 })]);
    expect(a).toBe(b);
    expect(calls.filter((c) => c === "route_day_9")).toHaveLength(1);
  });
});
