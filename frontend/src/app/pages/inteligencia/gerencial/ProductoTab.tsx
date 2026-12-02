import { useState } from "react";
import type { GerencialCenso, GerencialProductoCell } from "@/lib/api";
import { Card } from "../../../components/ui/card";
import { DASH, nf, pct } from "./format";

/** Semáforo del quiebre: menos es mejor. */
function quiebreCls(v: number | null): string {
  if (v == null) return "text-muted-foreground";
  if (v < 4) return "text-green-700 dark:text-green-400";
  if (v < 8) return "text-amber-700 dark:text-amber-400";
  return "text-red-700 dark:text-red-400";
}

const CELL = "rounded-lg bg-muted/60 px-3 py-2.5";
const ROW_LABEL = "text-[10px] font-semibold uppercase tracking-wider text-muted-foreground self-center";

/**
 * Cobertura, quiebre y precio por marca, sobre el último censo de cada PDV.
 * Cada marca tiene su selector de SKU: "Todos" = al menos un SKU de la marca.
 */
export function ProductoTab({ data }: { data: GerencialCenso }) {
  const [sku, setSku] = useState<Record<string, number | null>>({});
  const marcas = data.producto.marcas;
  const cells: GerencialProductoCell[] = marcas.map((m) => {
    const chosen = sku[m.marca];
    return (chosen != null && m.skus.find((s) => s.id === chosen)) || m.todos;
  });
  // Rótulo + una columna por marca; en pantallas angostas scrollea adentro.
  const grid = {
    gridTemplateColumns: `6.5rem repeat(${marcas.length}, minmax(0, 1fr))`,
    minWidth: `${6.5 + marcas.length * 8.25}rem`,
  };

  return (
    <Card className="gap-0 p-4 min-w-0">
      <p className="mb-3 text-xs text-muted-foreground">
        Sobre {nf(data.enRutaFoco)} PDVs en ruta foco ({nf(data.censados)} con censo). Elegí un SKU en cada marca para ver solo ese producto.
      </p>
      <div className="overflow-x-auto pb-1 [contain:inline-size]">
        <div className="grid gap-x-2 gap-y-2" style={grid}>
          <span />
          {marcas.map((m) => (
            <div key={m.marca} className="min-w-0">
              <p className="text-[11px] font-bold uppercase tracking-wider text-espert-gold">{m.marca}</p>
              <select
                aria-label={`SKU de ${m.marca}`}
                value={sku[m.marca] ?? ""}
                onChange={(e) => setSku((s) => ({ ...s, [m.marca]: e.target.value ? Number(e.target.value) : null }))}
                disabled={m.skus.length < 2}
                className="mt-1 w-full truncate rounded-md border border-border bg-background px-2 py-1 text-xs text-foreground disabled:opacity-60"
              >
                <option value="">SKU: Todos</option>
                {m.skus.map((s) => <option key={s.id} value={s.id}>{s.nombre}</option>)}
              </select>
            </div>
          ))}

          <span className={ROW_LABEL}>Cobertura</span>
          {cells.map((c, i) => (
            <div key={marcas[i].marca} className={CELL}>
              <p className="text-xl font-bold tabular-nums text-foreground">{pct(c.coberturaPct)}</p>
              <p className="text-[11px] text-muted-foreground">{nf(c.pdvs)} PDVs</p>
            </div>
          ))}

          <span className={ROW_LABEL}>Disponibilidad (quiebre)</span>
          {cells.map((c, i) => (
            <div key={marcas[i].marca} className={CELL}>
              <p className={`text-xl font-bold tabular-nums ${quiebreCls(c.quiebrePct)}`}>{pct(c.quiebrePct)}</p>
              <p className="text-[11px] text-muted-foreground">
                {c.pdvs ? `${nf(c.quiebrePdvs)} de ${nf(c.pdvs)} en quiebre` : "sin PDVs que lo trabajen"}
              </p>
            </div>
          ))}

          <span className={ROW_LABEL}>Precio</span>
          {cells.map((c, i) => (
            <div key={marcas[i].marca} className={CELL}>
              <p className="text-xl font-bold tabular-nums text-foreground">{c.precio == null ? DASH : `$${nf(c.precio)}`}</p>
              <p className="text-[11px] text-muted-foreground">
                {c.precio == null ? "sin precios cargados" : `mediana · ${nf(c.precios)} precios`}
              </p>
            </div>
          ))}
        </div>
      </div>
    </Card>
  );
}
