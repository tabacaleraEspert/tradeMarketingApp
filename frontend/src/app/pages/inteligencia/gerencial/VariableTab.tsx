import { useEffect, useRef, useState } from "react";
import { RefreshCw } from "lucide-react";
import { intelligenceApi, type GerencialVariable, type GerencialVariableKpi, type GerencialVariableRep } from "@/lib/api";
import { Card } from "../../../components/ui/card";
import { Skeleton } from "../../../components/ui/skeleton";
import { DASH, dec1, nf, pct } from "./format";
import { MiniBar, ROW_CLICK, SortTH, TableCard, TD, rowKeyHandler } from "./parts";
import { useSort, type SortValue } from "./sort";

// Orden de la variable mensual (KPI 1 a 5) y nombre corto para el encabezado.
const KPI_ORDER: Array<{ key: string; short: string }> = [
  { key: "cobertura_skus", short: "SKUs prioritarios" },
  { key: "efectividad_visitas", short: "Efectividad" },
  { key: "penetracion_sueltos", short: "Sueltos" },
  { key: "pop_colocado", short: "Material POP" },
  { key: "activaciones_promo", short: "Activaciones" },
];
const MESES = ["Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio", "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre"];
const OK = "bg-green-100 text-green-800 dark:bg-green-500/20 dark:text-green-300";
const BAD = "bg-red-100 text-red-800 dark:bg-red-500/20 dark:text-red-300";
const PILL = "inline-block min-w-[2.75rem] rounded-full px-2 py-0.5 text-center text-[11px] font-semibold tabular-nums";

const kpiOf = (r: GerencialVariableRep, key: string) => r.kpis.find((k) => k.key === key);

const COLS: Record<string, (r: GerencialVariableRep) => SortValue> = {
  nombre: (r) => r.nombre,
  area: (r) => r.area,
  variable: (r) => r.variable,
};
for (const k of KPI_ORDER) {
  COLS[k.key] = (r) => {
    const kpi = kpiOf(r, k.key);
    return kpi && kpi.denominator ? kpi.actual : null;
  };
}

function KpiPill({ kpi }: { kpi: GerencialVariableKpi | undefined }) {
  if (!kpi || !kpi.denominator) return <span className="text-muted-foreground">{DASH}</span>;
  return (
    <span className={`${PILL} ${kpi.achieved ? OK : BAD}`} title={`${nf(kpi.numerator)} de ${nf(kpi.denominator)} PDVs · meta ${dec1(kpi.target)}%`}>
      {pct(kpi.actual)}
    </span>
  );
}

/**
 * Variable mensual del mes en curso: los 5 KPIs del motor (los mismos que ve el
 * TM Rep en "Mis objetivos"). El servidor calcula de a tandas; mientras queden
 * `pendientes` se vuelve a pedir y la tabla se va completando.
 */
export function VariableTab({
  zoneId,
  repId,
  onSelectRep,
}: {
  zoneId: number | null;
  repId: number | null;
  onSelectRep: (rep: { id: number; zoneId: number | null }) => void;
}) {
  const [data, setData] = useState<GerencialVariable | null>(null);
  const [error, setError] = useState(false);
  const [reloadKey, setReloadKey] = useState(0);
  const seq = useRef(0);

  useEffect(() => {
    const mine = ++seq.current;
    let timer: ReturnType<typeof setTimeout> | undefined;
    setData(null);
    setError(false);
    const load = () => {
      intelligenceApi
        .gerencialVariable({ zone_id: zoneId ?? undefined, user_id: repId ?? undefined })
        .then((d) => {
          if (mine !== seq.current) return;
          setData(d);
          if (d.pendientes > 0) timer = setTimeout(load, 400);
        })
        .catch(() => {
          if (mine === seq.current) setError(true);
        });
    };
    load();
    return () => {
      seq.current++;
      if (timer) clearTimeout(timer);
    };
  }, [zoneId, repId, reloadKey]);

  const { sorted: rows, sort, toggle } = useSort(data?.reps ?? [], COLS, { key: "variable", dir: "desc" });
  const h = { sort, onSort: toggle };

  if (error) {
    return (
      <Card className="p-6 text-center space-y-3">
        <p className="text-sm text-muted-foreground">No se pudo cargar la variable mensual.</p>
        <button onClick={() => setReloadKey((k) => k + 1)} className="inline-flex items-center justify-center gap-1.5 text-xs font-semibold text-espert-gold hover:underline">
          <RefreshCw size={12} /> Reintentar
        </button>
      </Card>
    );
  }
  if (!data) return <Skeleton className="h-72 w-full rounded-xl" aria-label="Cargando la variable mensual" />;

  const mes = `${MESES[data.month - 1]} ${data.year}`;
  // Meta y peso se resuelven por TM Rep (puede haber ajustes por zona o usuario):
  // el encabezado los muestra solo si son iguales para todos los de la tabla.
  const metaDe = (key: string): string => {
    const all = data.reps.map((r) => kpiOf(r, key)).filter((k): k is GerencialVariableKpi => k != null);
    const first = all[0];
    if (!first) return "";
    return all.every((k) => k.target === first.target && k.weight === first.weight)
      ? `meta ${dec1(first.target)}% · peso ${nf(first.weight)}%`
      : "meta y peso según el TM Rep";
  };
  const single = repId != null && rows.length === 1 ? rows[0] : null;

  return (
    <div className="space-y-3">
      <p className="text-xs text-muted-foreground">
        {mes}
        {data.day != null && data.daysInMonth != null && `, día ${data.day} de ${data.daysInMonth}: el mes no cerró`}. Verde: alcanza la meta y suma su peso. Rojo: no alcanza y suma 0. Es el mismo cálculo de "Mis objetivos"; no depende del período elegido arriba.
      </p>
      {data.pendientes > 0 && (
        <p className="flex items-center gap-2 text-xs font-medium text-espert-gold" role="status">
          <RefreshCw size={12} className="animate-spin" aria-hidden />
          Calculando… faltan {nf(data.pendientes)} TM Reps. La tabla se va completando.
        </p>
      )}

      {data.errores.length > 0 && (
        <p className="text-xs text-amber-700 dark:text-amber-400" role="alert">
          No se pudo calcular la variable de: {data.errores.join(", ")}.
        </p>
      )}

      {single ? (
        <RepDetalle rep={single} mes={mes} />
      ) : (
        <TableCard title="Cumplimiento por TM Rep" hint="Tocá un TM Rep para ver su detalle, o un título para ordenar.">
          <table className="w-full text-xs tabular-nums">
            <thead>
              <tr>
                <SortTH label="TM Rep" col="nombre" align="left" {...h} />
                <SortTH label="Área" col="area" align="left" {...h} />
                {KPI_ORDER.map((k) => <SortTH key={k.key} label={k.short} col={k.key} align="center" {...h} />)}
                <SortTH label="Variable" col="variable" {...h} />
              </tr>
              {data.reps.length > 0 && (
                <tr>
                  <th colSpan={2} />
                  {KPI_ORDER.map((k) => (
                    <th key={k.key} className="px-3 pb-2 text-center text-[10px] font-normal text-muted-foreground whitespace-nowrap">
                      {metaDe(k.key)}
                    </th>
                  ))}
                  <th />
                </tr>
              )}
            </thead>
            <tbody>
              {rows.length === 0 && (
                <tr className="border-t border-border/60">
                  <td colSpan={KPI_ORDER.length + 3} className="px-3 py-6 text-center text-muted-foreground">
                    {data.pendientes > 0 ? "Calculando…" : "No hay TM Reps con cartera en ruta foco para este filtro."}
                  </td>
                </tr>
              )}
              {rows.map((r) => {
                const click = () => onSelectRep(r);
                return (
                  <tr key={r.id} className={`${ROW_CLICK} text-right`} onClick={click} onKeyDown={rowKeyHandler(click)} tabIndex={0} title={`Ver el detalle de ${r.nombre}`}>
                    <td className={`${TD} text-left font-medium text-foreground`}>{r.nombre}</td>
                    <td className={`${TD} text-left text-muted-foreground max-w-[7.5rem] truncate`} title={r.area}>{r.area || DASH}</td>
                    {KPI_ORDER.map((k) => (
                      <td key={k.key} className={`${TD} text-center`}><KpiPill kpi={kpiOf(r, k.key)} /></td>
                    ))}
                    <td className={TD}>
                      <span className="inline-flex items-center gap-2">
                        <span className="font-bold text-foreground">{nf(r.variable)}%</span>
                        <MiniBar pct={r.variable} className="w-14" />
                      </span>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </TableCard>
      )}
    </div>
  );
}

function RepDetalle({ rep, mes }: { rep: GerencialVariableRep; mes: string }) {
  const logrados = rep.kpis.filter((k) => k.achieved).length;
  const ring = { background: `conic-gradient(var(--espert-gold, #A8803A) ${rep.variable * 3.6}deg, var(--muted, #e5e5e5) 0deg)` };
  return (
    <div className="space-y-3">
      <Card className="flex-row items-center gap-4 p-4">
        <div className="grid h-14 w-14 shrink-0 place-items-center rounded-full" style={ring} aria-hidden>
          <div className="grid h-10 w-10 place-items-center rounded-full bg-card text-[11px] font-bold tabular-nums text-foreground">{nf(rep.variable)}%</div>
        </div>
        <div className="min-w-0">
          <p className="text-base font-bold text-foreground">Variable mensual: {nf(rep.variable)}% de cumplimiento</p>
          <p className="text-xs text-muted-foreground">{rep.nombre} · {mes} · {logrados} de {rep.kpis.length} KPIs en meta</p>
          {rep.configWarning && <p className="mt-1 text-xs text-amber-700 dark:text-amber-400">{rep.configWarning}</p>}
        </div>
      </Card>
      <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-5 gap-3">
        {KPI_ORDER.map((k, i) => {
          const kpi = kpiOf(rep, k.key);
          if (!kpi) return null;
          const sinDatos = !kpi.denominator;
          const diff = Math.round(kpi.actual - kpi.target);
          return (
            <Card key={k.key} className="gap-0 p-4 min-w-0">
              <p className="flex items-center justify-between gap-2 text-[10px] font-semibold uppercase tracking-wider text-muted-foreground">
                KPI {i + 1} · peso {nf(kpi.weight)}%
                {sinDatos ? (
                  <span className="rounded-full bg-muted px-2 py-0.5 normal-case">Sin datos</span>
                ) : (
                  <span className={diff >= 0 ? "text-green-700 dark:text-green-400" : "text-red-700 dark:text-red-400"}>{diff >= 0 ? "+" : ""}{diff}pp</span>
                )}
              </p>
              <p className="mt-1 text-sm font-bold text-foreground">{kpi.name}</p>
              <p className="mt-2">
                <span className={`text-2xl font-bold tabular-nums ${sinDatos ? "text-muted-foreground" : kpi.achieved ? "text-green-700 dark:text-green-400" : "text-red-700 dark:text-red-400"}`}>
                  {sinDatos ? DASH : pct(kpi.actual)}
                </span>
                <span className="text-xs text-muted-foreground"> / meta {dec1(kpi.target)}%</span>
              </p>
              <div className="relative mt-2 h-1.5 rounded-full bg-muted">
                <div className={`h-full rounded-full ${kpi.achieved ? "bg-green-600" : "bg-red-600"}`} style={{ width: `${Math.max(0, Math.min(100, kpi.actual))}%` }} />
                <span className="absolute -top-1 h-3.5 w-0.5 bg-foreground/60" style={{ left: `${Math.max(0, Math.min(100, kpi.target))}%` }} aria-hidden />
              </div>
              <p className="mt-2 text-xs font-semibold tabular-nums text-foreground">{sinDatos ? DASH : `${nf(kpi.numerator)} / ${nf(kpi.denominator)} PDVs`}</p>
            </Card>
          );
        })}
      </div>
    </div>
  );
}
