import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ArrowLeft, RefreshCw } from "lucide-react";
import { Link, useSearchParams } from "react-router";
import { Card, CardContent } from "../../../components/ui/card";
import { Skeleton } from "../../../components/ui/skeleton";
import {
  intelligenceApi,
  type GerencialCenso,
  type GerencialEquipo,
  type GerencialFilters,
  type GerencialUniverso,
} from "@/lib/api";
import { FilterBar } from "./FilterBar";
import { UniversoTab } from "./UniversoTab";
import { EquipoTab, EQUIPO_SUBTABS, type EquipoSubtab, type RepRef } from "./EquipoTab";
import { MarcasTab } from "./MarcasTab";
import { ProductoTab } from "./ProductoTab";
import { nf, pct } from "./format";
import { SectionTitle } from "./parts";

const TABS = ["universo", "marcas", "equipo", "producto"] as const;
const TAB_TITLE: Record<(typeof TABS)[number], string> = {
  universo: "Universo",
  marcas: "Performance de marcas",
  equipo: "Performance de equipo",
  producto: "Producto",
};
// Solapas que salen del último censo de cada PDV: no usan el período.
const CENSO_TABS: readonly string[] = ["marcas", "producto"];
type GerencialTab = (typeof TABS)[number];

function oneOf<T extends string>(list: readonly T[], v: string | null, fallback: T): T {
  return v != null && (list as readonly string[]).includes(v) ? (v as T) : fallback;
}

// Ojo: Number(null) y Number("") dan 0 — por eso el guard explícito.
function positiveInt(raw: string | null): number | null {
  if (raw == null || raw === "") return null;
  const n = Number(raw);
  return Number.isInteger(n) && n > 0 ? n : null;
}

const DEFAULT_MONTHS = 3;

/**
 * Vista gerencial de Inteligencia Comercial: universo (embudo rastrillado →
 * en ruta foco → visitados → efectivos) y performance de equipo por TM Rep,
 * contra /intelligence/gerencial/*. Todo el estado vive en la URL.
 */
export function GerencialPage() {
  const [searchParams, setSearchParams] = useSearchParams();

  const [tab, setTab] = useState<GerencialTab>(() => oneOf(TABS, searchParams.get("tab"), "universo"));
  const [subtab, setSubtab] = useState<EquipoSubtab>(() => oneOf(EQUIPO_SUBTABS, searchParams.get("sub"), "actividad"));
  const [zoneId, setZoneId] = useState<number | null>(() => positiveInt(searchParams.get("zone")));
  const [repId, setRepId] = useState<number | null>(() => positiveInt(searchParams.get("rep")));
  // null hasta que llega el catálogo de meses: recién ahí se validan los de la
  // URL o se toma el default (los últimos 3).
  const [months, setMonths] = useState<string[] | null>(null);

  const [filters, setFilters] = useState<GerencialFilters | null>(null);
  const [filtersError, setFiltersError] = useState(false);

  const loadFilters = useCallback(() => {
    setFiltersError(false);
    intelligenceApi
      .gerencialFilters()
      .then((f) => {
        setFilters(f);
        const keys = f.meses.map((m) => m.key);
        const fromUrl = (searchParams.get("months") ?? "").split(",").filter(Boolean);
        const valid = keys.filter((k) => fromUrl.includes(k));
        setMonths(valid.length ? valid : keys.slice(-DEFAULT_MONTHS));
        // Un link viejo puede traer una zona o un rep que ya no existen.
        setZoneId((z) => (z != null && f.zonas.some((x) => x.id === z) ? z : null));
        setRepId((r) => (r != null && f.reps.some((x) => x.id === r) ? r : null));
      })
      .catch(() => setFiltersError(true));
    // Solo al montar / reintentar: los months de la URL se leen una vez.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  useEffect(() => { loadFilters(); }, [loadFilters]);

  // Cada cambio de solapa o filtro se refleja en la URL (sin apilar historial).
  useEffect(() => {
    if (months == null) return; // todavía no se resolvió el período: no pisar la URL
    const params = new URLSearchParams();
    params.set("tab", tab);
    if (tab === "equipo") params.set("sub", subtab);
    params.set("months", months.join(","));
    if (zoneId != null) params.set("zone", String(zoneId));
    if (repId != null) params.set("rep", String(repId));
    setSearchParams(params, { replace: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tab, subtab, months, zoneId, repId]);

  const [universo, setUniverso] = useState<GerencialUniverso | null>(null);
  const [equipo, setEquipo] = useState<GerencialEquipo | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(false);
  const [reloadKey, setReloadKey] = useState(0);
  // Si los filtros cambian rápido, solo vale la respuesta del último pedido.
  const requestSeq = useRef(0);
  const firstLoadDone = useRef(false);

  const monthsKey = months?.join(",") ?? "";
  useEffect(() => {
    if (!monthsKey) return;
    const seq = ++requestSeq.current;
    const query = {
      months: monthsKey.split(","),
      zone_id: zoneId ?? undefined,
      user_id: repId ?? undefined,
    };
    setLoading(true);
    setError(false);
    const load = () => {
      // Un solo pedido para las dos solapas (las tarjetas de arriba usan un
      // número de cada una): el servidor calcula el período una sola vez.
      intelligenceApi
        .gerencialResumen(query)
        .then(({ universo: u, equipo: e }) => {
          if (seq !== requestSeq.current) return;
          setUniverso(u);
          setEquipo(e);
        })
        .catch(() => {
          if (seq === requestSeq.current) setError(true);
        })
        .finally(() => {
          if (seq === requestSeq.current) setLoading(false);
        });
    };
    // La primera carga sale ya; después, una pequeña espera para que tocar
    // varios meses seguidos sea un solo pedido.
    if (!firstLoadDone.current) {
      firstLoadDone.current = true;
      load();
      return;
    }
    const timer = setTimeout(load, 300);
    return () => clearTimeout(timer);
  }, [monthsKey, zoneId, repId, reloadKey]);

  // Último censo (Marcas, Producto, Cobertura, Categorización): no depende de
  // los meses, así que solo se vuelve a pedir si cambia el área o el TM Rep.
  const [censo, setCenso] = useState<GerencialCenso | null>(null);
  const [censoError, setCensoError] = useState(false);
  const [censoLoading, setCensoLoading] = useState(true);
  const censoSeq = useRef(0);
  useEffect(() => {
    if (!monthsKey) return; // recién cuando los filtros validaron zona y rep de la URL
    const seq = ++censoSeq.current;
    setCensoLoading(true);
    setCensoError(false);
    // El censo del filtro anterior queda a la vista, atenuado (`censoLoading`),
    // hasta que llega el nuevo: sin skeleton en cada cambio de área o rep.
    intelligenceApi
      .gerencialCenso({ zone_id: zoneId ?? undefined, user_id: repId ?? undefined })
      .then((c) => {
        if (seq === censoSeq.current) setCenso(c);
      })
      .catch(() => {
        if (seq !== censoSeq.current) return;
        setCenso(null); // con error no puede quedar el censo de otro filtro
        setCensoError(true);
      })
      .finally(() => {
        if (seq === censoSeq.current) setCensoLoading(false);
      });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [monthsKey === "", zoneId, repId, reloadKey]);

  const handleZoneChange = (id: number | null) => {
    setZoneId(id);
    // Un TM Rep de otra área no puede quedar seleccionado.
    if (id != null && repId != null) {
      const rep = filters?.reps.find((r) => r.id === repId);
      if (!rep || rep.zoneId !== id) setRepId(null);
    }
  };

  const handleRepChange = (id: number | null) => {
    setRepId(id);
    if (id != null) {
      const rep = filters?.reps.find((r) => r.id === id);
      if (rep?.zoneId != null) setZoneId(rep.zoneId);
    }
  };

  const handleSelectRepRow = (rep: RepRef) => {
    setRepId(rep.id);
    setZoneId(rep.zoneId);
  };

  const handleClear = () => {
    setZoneId(null);
    setRepId(null);
    if (filters) setMonths(filters.meses.map((m) => m.key).slice(-DEFAULT_MONTHS));
  };

  const context = useMemo(() => {
    const zona = zoneId == null ? null : filters?.zonas.find((z) => z.id === zoneId)?.name;
    const rep = repId == null ? null : filters?.reps.find((r) => r.id === repId)?.name;
    const periodo = CENSO_TABS.includes(tab)
      ? "último censo de cada PDV"
      : (tab === "universo" ? universo?.periodoLabel : equipo?.periodoLabel) ?? "";
    return ["Argentina", zona, rep ?? "todos los TM Reps", periodo].filter(Boolean).join(" · ");
  }, [filters, zoneId, repId, tab, universo, equipo]);

  const espert = censo?.marcas.cards.find((c) => c.key === "Espert");
  const milenio = censo?.producto.marcas.find((m) => m.marca === "Milenio");
  const tabCards: Array<{ key: GerencialTab; value: string; label: string }> = [
    { key: "universo", value: universo ? nf(universo.embudo.enRutaFoco) : "—", label: "PDVs en ruta foco" },
    { key: "marcas", value: espert ? pct(espert.pct) : "—", label: "cobertura Espert" },
    { key: "equipo", value: equipo ? nf(equipo.cards.realizadas) : "—", label: "visitas realizadas" },
    { key: "producto", value: milenio ? pct(milenio.todos.coberturaPct) : "—", label: "presencia Milenio" },
  ];
  const isCensoTab = CENSO_TABS.includes(tab);

  const hasData = universo != null && equipo != null;

  return (
    <div className="p-4 lg:p-6 space-y-5 max-w-[1240px] mx-auto">
      <header>
        <Link
          to="/inteligencia"
          className="inline-flex items-center gap-1 text-xs font-medium text-muted-foreground hover:text-foreground"
        >
          <ArrowLeft size={14} /> Volver a Inteligencia
        </Link>
        <p className="mt-3 text-xs font-semibold uppercase tracking-widest text-espert-gold">
          Trade Marketing · Vista gerencial
        </p>
        <h1 className="text-2xl font-bold text-foreground mt-1">Inteligencia Comercial</h1>
        <p className="text-sm text-muted-foreground mt-1 max-w-3xl">
          Vista gerencial del país. Elegí una solapa y filtrá por área o TM Rep.
          {filters && <span> Datos al {filters.fechaDatos}.</span>}
        </p>
      </header>

      {filtersError && (
        <ErrorCard text="No se pudieron cargar los filtros de la vista gerencial." onRetry={loadFilters} />
      )}

      {!filters && !filtersError && <Skeleton className="h-14 w-full rounded-xl" />}

      {filters && months && (
        <FilterBar
          filters={filters}
          months={months}
          zoneId={zoneId}
          repId={repId}
          onMonthsChange={setMonths}
          onZoneChange={handleZoneChange}
          onRepChange={handleRepChange}
          onClear={handleClear}
        />
      )}

      {!filtersError && (
        <div className="grid grid-cols-2 lg:grid-cols-4 gap-3" role="tablist" aria-label="Solapas de la vista gerencial">
          {tabCards.map((c) => {
            const active = c.key === tab;
            return (
              <button
                key={c.key}
                type="button"
                role="tab"
                aria-selected={active}
                onClick={() => setTab(c.key)}
                className={`min-w-0 rounded-xl border p-4 text-left transition-colors ${
                  active
                    ? "border-transparent bg-[#4A392B] text-white dark:bg-[#5A4532]"
                    : "border-border bg-card text-card-foreground hover:border-espert-gold/60"
                }`}
              >
                <p className={`text-[10px] font-semibold uppercase tracking-wider ${active ? "text-white/75" : "text-muted-foreground"}`}>
                  {TAB_TITLE[c.key]}
                </p>
                <p className={`mt-1 text-2xl font-bold tabular-nums transition-opacity ${
                  CENSO_TABS.includes(c.key) && censoLoading ? "opacity-50" : ""
                }`}>{c.value}</p>
                <p className={`mt-1 text-xs ${active ? "text-white/75" : "text-muted-foreground"}`}>{c.label}</p>
              </button>
            );
          })}
        </div>
      )}

      {!isCensoTab && error && (
        <ErrorCard text="No se pudo cargar la vista gerencial." onRetry={() => setReloadKey((k) => k + 1)} />
      )}
      {isCensoTab && censoError && (
        <ErrorCard text="No se pudo cargar el último censo." onRetry={() => setReloadKey((k) => k + 1)} />
      )}

      {!filtersError && ((!isCensoTab && !error && !hasData) || (isCensoTab && !censoError && !censo)) && (
        <div className="space-y-4" aria-busy="true" aria-label="Cargando">
          <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
            {[0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-24 rounded-xl" />)}
          </div>
          <Skeleton className="h-72 w-full rounded-xl" />
        </div>
      )}

      {!isCensoTab && !error && hasData && (
        <section className={`space-y-4 transition-opacity ${loading ? "opacity-50 pointer-events-none" : ""}`} aria-busy={loading}>
          <SectionTitle title={TAB_TITLE[tab]} context={context} />
          {tab === "universo" ? (
            <UniversoTab data={universo} context={context} onSelectZone={handleZoneChange} />
          ) : (
            <EquipoTab
              data={equipo}
              censo={censo}
              censoLoading={censoLoading}
              censoError={censoError}
              onRetryCenso={() => setReloadKey((k) => k + 1)}
              zoneId={zoneId}
              repId={repId}
              context={context}
              subtab={subtab}
              onSubtabChange={setSubtab}
              onSelectRep={handleSelectRepRow}
            />
          )}
        </section>
      )}

      {isCensoTab && !censoError && censo && (
        <section className={`space-y-4 transition-opacity ${censoLoading ? "opacity-50 pointer-events-none" : ""}`} aria-busy={censoLoading}>
          <SectionTitle title={TAB_TITLE[tab]} context={context} />
          {tab === "marcas" ? <MarcasTab data={censo} onSelectZone={handleZoneChange} /> : <ProductoTab data={censo} />}
        </section>
      )}
    </div>
  );
}

function ErrorCard({ text, onRetry }: { text: string; onRetry: () => void }) {
  return (
    <Card>
      <CardContent className="p-6 text-center space-y-3">
        <p className="text-sm text-muted-foreground">{text}</p>
        <button
          onClick={onRetry}
          className="inline-flex items-center gap-1.5 text-xs font-semibold text-espert-gold hover:underline"
        >
          <RefreshCw size={12} /> Reintentar
        </button>
      </CardContent>
    </Card>
  );
}
