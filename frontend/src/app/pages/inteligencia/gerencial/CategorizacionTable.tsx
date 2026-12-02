import { useMemo } from "react";
import type { GerencialCategoria, GerencialCategorias, GerencialCategoriasRep, GerencialCenso } from "@/lib/api";
import { DASH, nf, pct } from "./format";
import { terciles } from "./heat";
import { HeatPill } from "./HeatPill";
import { ROW_CLICK, SortTH, TableCard, TD, rowKeyHandler } from "./parts";
import { useSort, type SortValue } from "./sort";

export const CATEGORIAS: Array<{ key: GerencialCategoria; label: string; color: string }> = [
  { key: "no_cuenta", label: "No cuenta", color: "#C9C2B5" },
  { key: "regular", label: "Regular", color: "#E2B355" },
  { key: "bueno", label: "Bueno", color: "#A8803A" },
  { key: "muy_bueno", label: "Muy bueno", color: "#5E9B6B" },
  { key: "excelente", label: "Excelente", color: "#2F6B45" },
];

const COLS: Record<string, (r: GerencialCategoriasRep) => SortValue> = {
  nombre: (r) => r.nombre,
  area: (r) => r.area,
  enRutaFoco: (r) => r.enRutaFoco,
  buenoOMas: (r) => r.buenoOMasPct,
};
for (const c of CATEGORIAS) COLS[c.key] = (r) => r.pct[c.key];

function Distribucion({ row }: { row: GerencialCategorias }) {
  const title = CATEGORIAS.map((c) => `${c.label}: ${nf(row.conteo[c.key])}`).join(" · ");
  return (
    <div className="flex h-2 w-40 overflow-hidden rounded-full bg-muted" title={title} role="img" aria-label={title}>
      {CATEGORIAS.map((c) => (
        <span key={c.key} style={{ width: `${row.pct[c.key] ?? 0}%`, backgroundColor: c.color }} />
      ))}
    </div>
  );
}

export function CategorizacionTable({
  data,
  onSelectRep,
}: {
  data: GerencialCenso;
  onSelectRep: (rep: { id: number; zoneId: number | null }) => void;
}) {
  const { sorted: rows, sort, toggle } = useSort(data.categorizacion.reps, COLS, { key: "enRutaFoco", dir: "desc" });
  const h = { sort, onSort: toggle };
  const heat = useMemo(() => {
    const out: Record<string, ReturnType<typeof terciles>> = {
      buenoOMas: terciles(rows.map((r) => r.buenoOMasPct)),
    };
    // En "No cuenta" menos es mejor. "Regular" no se colorea: no es ni bueno ni malo.
    for (const c of CATEGORIAS) {
      if (c.key !== "regular") out[c.key] = terciles(rows.map((r) => r.pct[c.key]), { invert: c.key === "no_cuenta" });
    }
    return out;
  }, [rows]);
  const total = data.categorizacion.total;

  return (
    <TableCard
      title="Categorización de PDV por TM Rep"
      hint="Cada PDV en ruta foco del TM Rep cae en una categoría según los productos Espert que trabaja (rúbrica de cobertura de la app, la misma del Tablero TMR). Los que no tienen censo quedan en No cuenta. Las cinco suman el 100%. Último censo de cada PDV."
    >
      <p className="flex flex-wrap items-center gap-x-4 gap-y-1 px-4 pb-2 text-[11px] text-muted-foreground">
        {CATEGORIAS.map((c) => (
          <span key={c.key} className="inline-flex items-center gap-1.5">
            <span className="h-2 w-2 rounded-sm" style={{ backgroundColor: c.color }} aria-hidden />
            <span className="font-semibold text-foreground">{c.label}</span>
          </span>
        ))}
      </p>
      <table className="w-full text-xs tabular-nums">
        <thead>
          <tr>
            <SortTH label="TM Rep" col="nombre" align="left" {...h} />
            <SortTH label="Área" col="area" align="left" {...h} />
            <SortTH label="En ruta foco" col="enRutaFoco" {...h} />
            {CATEGORIAS.map((c) => <SortTH key={c.key} label={c.label} col={c.key} align="center" {...h} />)}
            <SortTH label="Bueno o más" col="buenoOMas" align="center" {...h} />
            <th scope="col" className="px-3 py-2 text-left text-[10px] font-semibold uppercase tracking-wider text-muted-foreground">Distribución</th>
          </tr>
        </thead>
        <tbody>
          {rows.length === 0 && (
            <tr className="border-t border-border/60">
              <td colSpan={CATEGORIAS.length + 5} className="px-3 py-6 text-center text-muted-foreground">
                No hay TM Reps con PDVs en ruta foco para este filtro.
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
                <td className={TD}>{nf(r.enRutaFoco)}</td>
                {CATEGORIAS.map((c) => (
                  <td key={c.key} className={`${TD} text-center`} title={`${nf(r.conteo[c.key])} PDVs`}>
                    {c.key === "regular" ? pct(r.pct[c.key]) : <HeatPill text={pct(r.pct[c.key])} band={heat[c.key][i]} />}
                  </td>
                ))}
                <td className={`${TD} text-center`} title={`${nf(r.buenoOMas)} PDVs`}>
                  <HeatPill text={pct(r.buenoOMasPct)} band={heat.buenoOMas[i]} />
                </td>
                <td className={TD}><Distribucion row={r} /></td>
              </tr>
            );
          })}
        </tbody>
        {rows.length > 1 && (
          <tfoot>
            <tr className="border-t border-border text-right font-semibold text-foreground">
              <td className={`${TD} text-left`} colSpan={2}>Total filtro</td>
              <td className={TD}>{nf(total.enRutaFoco)}</td>
              {CATEGORIAS.map((c) => <td key={c.key} className={`${TD} text-center`}>{pct(total.pct[c.key])}</td>)}
              <td className={`${TD} text-center`}>{pct(total.buenoOMasPct)}</td>
              <td className={TD}><Distribucion row={total} /></td>
            </tr>
          </tfoot>
        )}
      </table>
    </TableCard>
  );
}
