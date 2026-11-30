import { useState } from "react";
import { Tabs, TabsList, TabsTrigger } from "../../../components/ui/tabs";
import type { GerencialCenso, GerencialEquipo } from "@/lib/api";
import { Skeleton } from "../../../components/ui/skeleton";
import { CategorizacionTable } from "./CategorizacionTable";
import { CoberturaTable } from "./CoberturaTable";
import { VariableTab } from "./VariableTab";
import { ActividadTable } from "./ActividadTable";
import { EjecucionTable } from "./EjecucionTable";
import { EquipoDetalleModal, type EquipoDetalle } from "./EquipoDetalleModal";
import { dec1, nf, pct } from "./format";
import { HeatLegend } from "./HeatPill";
import { StatCard } from "./parts";

export const EQUIPO_SUBTABS = ["actividad", "ejecucion", "cobertura", "categorizacion", "variable"] as const;
export type EquipoSubtab = (typeof EQUIPO_SUBTABS)[number];

const SUBTAB_LABEL: Record<EquipoSubtab, string> = {
  actividad: "Actividad",
  ejecucion: "Ejecución en PDV",
  cobertura: "Cobertura",
  categorizacion: "Categorización",
  variable: "Variable mensual",
};

export type RepRef = { id: number; zoneId: number | null };

export function EquipoTab({
  data,
  censo,
  censoLoading,
  censoError,
  onRetryCenso,
  zoneId,
  repId,
  context,
  subtab,
  onSubtabChange,
  onSelectRep,
}: {
  data: GerencialEquipo;
  /** Último censo (Cobertura y Categorización); null en la primera carga. */
  censo: GerencialCenso | null;
  /** Hay un pedido en curso: si `censo` no es null, es el del filtro anterior. */
  censoLoading: boolean;
  censoError: boolean;
  onRetryCenso: () => void;
  zoneId: number | null;
  repId: number | null;
  /** Filtro vigente en texto, para el encabezado de los detalles. */
  context: string;
  subtab: EquipoSubtab;
  onSubtabChange: (s: EquipoSubtab) => void;
  onSelectRep: (rep: RepRef) => void;
}) {
  const c = data.cards;
  const [detalle, setDetalle] = useState<EquipoDetalle | null>(null);
  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 md:grid-cols-3 xl:grid-cols-5 gap-3">
        <StatCard label="Visitas planificadas" value={nf(c.planificadas)} sub={`en ${data.periodoLabel}`} onClick={() => setDetalle("planificadas")} />
        <StatCard
          label="Visitas realizadas"
          value={nf(c.realizadas)}
          barPct={c.cumplimientoPct}
          sub={c.cumplimientoPct == null ? "sin visitas planificadas" : `${pct(c.cumplimientoPct)} de lo planificado`}
          onClick={() => setDetalle("realizadas")}
        />
        <StatCard
          label="Visitas por día por rep"
          value={dec1(c.visitasPorDiaRep)}
          sub={`${nf(data.diasHabiles)} días hábiles del período`}
          onClick={() => setDetalle("visitasPorDia")}
        />
        <StatCard
          label="Tiempo promedio de visita"
          value={c.duracionMin == null ? "—" : `${nf(c.duracionMin)} min`}
          sub="por visita realizada"
          onClick={() => setDetalle("duracion")}
        />
        <StatCard
          label="Efectividad"
          value={pct(c.efectividadPct)}
          barPct={c.efectividadPct}
          sub={`PDVs efectivos sobre visitados · ${nf(c.efectivos)} de ${nf(c.visitados)}`}
          onClick={() => setDetalle("efectividad")}
        />
      </div>
      <EquipoDetalleModal detalle={detalle} data={data} context={context} onClose={() => setDetalle(null)} />

      <div className="overflow-x-auto [contain:inline-size]">
        <Tabs value={subtab} onValueChange={(v) => onSubtabChange(v as EquipoSubtab)}>
          <TabsList>
            {EQUIPO_SUBTABS.map((t) => (
              <TabsTrigger key={t} value={t} className="px-3">{SUBTAB_LABEL[t]}</TabsTrigger>
            ))}
          </TabsList>
        </Tabs>
      </div>

      {subtab !== "variable" && <HeatLegend />}

      {subtab === "actividad" && <ActividadTable reps={data.reps} onSelectRep={onSelectRep} />}
      {subtab === "ejecucion" && <EjecucionTable reps={data.reps} onSelectRep={onSelectRep} />}
      {(subtab === "cobertura" || subtab === "categorizacion") && !censo && (
        censoError ? (
          <div className="rounded-xl border border-border bg-card p-6 text-center space-y-3">
            <p className="text-sm text-muted-foreground">No se pudo cargar el último censo.</p>
            <button onClick={onRetryCenso} className="text-xs font-semibold text-espert-gold hover:underline">Reintentar</button>
          </div>
        ) : (
          <Skeleton className="h-72 w-full rounded-xl" aria-label="Cargando el censo" />
        )
      )}
      {(subtab === "cobertura" || subtab === "categorizacion") && censo && (
        <div className={`transition-opacity ${censoLoading ? "opacity-50 pointer-events-none" : ""}`} aria-busy={censoLoading}>
          {subtab === "cobertura"
            ? <CoberturaTable data={censo} onSelectRep={onSelectRep} />
            : <CategorizacionTable data={censo} onSelectRep={onSelectRep} />}
        </div>
      )}
      {subtab === "variable" && <VariableTab zoneId={zoneId} repId={repId} onSelectRep={onSelectRep} />}
    </div>
  );
}
