import { useMemo } from "react";
import type { GerencialCenso, GerencialCensoRep } from "@/lib/api";
import { DASH, nf, pct } from "./format";
import { terciles } from "./heat";
import { HeatPill } from "./HeatPill";
import { ROW_CLICK, SortTH, TableCard, TD, rowKeyHandler } from "./parts";
import { useSort, type SortValue } from "./sort";

export function CoberturaTable({
  data,
  onSelectRep,
}: {
  data: GerencialCenso;
  onSelectRep: (rep: { id: number; zoneId: number | null }) => void;
}) {
  const families = useMemo(() => ["Espert", ...data.familias], [data.familias]);
  const cols: Record<string, (r: GerencialCensoRep) => SortValue> = {
    nombre: (r) => r.nombre,
    area: (r) => r.area,
    censados: (r) => r.censados,
  };
  for (const f of families) cols[f] = (r) => r[f] as number | null;
  const { sorted: rows, sort, toggle } = useSort(data.coberturaReps, cols, { key: "censados", dir: "desc" });
  const h = { sort, onSort: toggle };
  const heat = useMemo(
    () => Object.fromEntries(families.map((f) => [f, terciles(rows.map((r) => r[f] as number | null))])),
    [rows, families],
  );

  return (
    <TableCard
      title="Cobertura de productos por TM Rep"
      hint="% de los PDVs censados de la cartera de cada TM Rep con al menos un SKU de la familia. Último censo de cada PDV: no depende del período."
    >
      <table className="w-full text-xs tabular-nums">
        <thead>
          <tr>
            <SortTH label="TM Rep" col="nombre" align="left" {...h} />
            <SortTH label="Área" col="area" align="left" {...h} />
            <SortTH label="Censados" col="censados" {...h} />
            {families.map((f) => <SortTH key={f} label={f} col={f} align="center" {...h} />)}
          </tr>
        </thead>
        <tbody>
          {rows.length === 0 && (
            <tr className="border-t border-border/60">
              <td colSpan={families.length + 3} className="px-3 py-6 text-center text-muted-foreground">
                No hay TM Reps con cartera censada para este filtro.
              </td>
            </tr>
          )}
          {rows.map((r, i) => {
            const click = () => onSelectRep(r);
            return (
              <tr
                key={r.id}
                className={`${ROW_CLICK} text-right`}
                onClick={click}
                onKeyDown={rowKeyHandler(click)}
                tabIndex={0}
                title={`Filtrar por ${r.nombre}`}
              >
                <td className={`${TD} text-left font-medium text-foreground`}>{r.nombre}</td>
                <td className={`${TD} text-left text-muted-foreground max-w-[7.5rem] truncate`} title={r.area}>{r.area || DASH}</td>
                <td className={TD}>{nf(r.censados)}</td>
                {families.map((f) => (
                  <td key={f} className={`${TD} text-center`}>
                    <HeatPill text={pct(r[f] as number | null)} band={heat[f][i]} />
                  </td>
                ))}
              </tr>
            );
          })}
        </tbody>
      </table>
    </TableCard>
  );
}
