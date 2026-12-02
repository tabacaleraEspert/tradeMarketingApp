import type { GerencialCenso, GerencialCensoArea } from "@/lib/api";
import { DASH, nf, pct } from "./format";
import { ROW_CLICK, SortTH, StatCard, TableCard, TD, rowKeyHandler } from "./parts";
import { useSort, type SortValue } from "./sort";

const CARD_LABEL: Record<string, string> = {
  Espert: "Cobertura Espert (al menos 1 SKU)",
  Cápsulas: "Cobertura cápsulas (todas)",
};

/** Celda de cobertura: cuanto más alto el %, más intenso el dorado. */
export function ShadePill({ value }: { value: number | null }) {
  if (value == null) return <span className="text-muted-foreground">{DASH}</span>;
  const alpha = 0.08 + 0.5 * Math.min(1, Math.max(0, value / 100));
  return (
    <span
      className="inline-block min-w-[2.75rem] rounded-md px-2 py-0.5 text-center text-[11px] font-semibold tabular-nums text-foreground"
      style={{ backgroundColor: `rgba(168, 128, 58, ${alpha.toFixed(2)})` }}
    >
      {pct(value)}
    </span>
  );
}

export function MarcasTab({
  data,
  onSelectZone,
}: {
  data: GerencialCenso;
  onSelectZone: (zoneId: number | null) => void;
}) {
  const families = ["Espert", ...data.familias];
  const cols: Record<string, (r: GerencialCensoArea) => SortValue> = {
    area: (r) => r.area,
    enRutaFoco: (r) => r.enRutaFoco,
  };
  for (const f of families) cols[f] = (r) => r[f] as number | null;
  const { sorted: rows, sort, toggle } = useSort(data.marcas.areas, cols, { key: "enRutaFoco", dir: "desc" });
  const h = { sort, onSort: toggle };

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
        {data.marcas.cards.map((c) => (
          <StatCard
            key={c.key}
            label={CARD_LABEL[c.key] ?? `Cobertura flia. ${c.key}`}
            value={pct(c.pct)}
            barPct={c.pct}
            sub={`${nf(c.pdvs)} de ${nf(data.enRutaFoco)} PDVs en ruta foco`}
          />
        ))}
      </div>

      <TableCard
        title="Cobertura por área y familia"
        hint="% de PDVs en ruta foco con al menos un SKU de la familia (los que no tienen censo cuentan como sin cobertura). Tocá un área para filtrar, o un título para ordenar."
      >
        <table className="w-full text-xs tabular-nums">
          <thead>
            <tr>
              <SortTH label="Área" col="area" align="left" {...h} />
              <SortTH label="En ruta foco" col="enRutaFoco" {...h} />
              {families.map((f) => <SortTH key={f} label={f} col={f} align="center" {...h} />)}
            </tr>
          </thead>
          <tbody>
            {rows.length === 0 && (
              <tr className="border-t border-border/60">
                <td colSpan={families.length + 2} className="px-3 py-6 text-center text-muted-foreground">
                  No hay PDVs en ruta foco para este filtro.
                </td>
              </tr>
            )}
            {rows.map((r) => {
              const clickable = r.zoneId != null;
              const click = () => onSelectZone(r.zoneId);
              return (
                <tr
                  key={r.zoneId ?? "sin-zona"}
                  className={clickable ? `${ROW_CLICK} text-right` : "border-t border-border/60 text-right"}
                  onClick={clickable ? click : undefined}
                  onKeyDown={clickable ? rowKeyHandler(click) : undefined}
                  tabIndex={clickable ? 0 : undefined}
                  title={clickable ? `Filtrar por ${r.area}` : undefined}
                >
                  <td className={`${TD} text-left font-medium text-foreground`}>{r.area}</td>
                  <td className={TD}>{nf(r.enRutaFoco)}</td>
                  {families.map((f) => (
                    <td key={f} className={`${TD} text-center`}><ShadePill value={r[f] as number | null} /></td>
                  ))}
                </tr>
              );
            })}
          </tbody>
        </table>
      </TableCard>
    </div>
  );
}
