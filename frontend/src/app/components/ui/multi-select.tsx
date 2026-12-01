import { useMemo, useState } from "react";
import { ChevronDown, X } from "lucide-react";
import { Popover, PopoverContent, PopoverTrigger } from "./popover";

interface MultiSelectProps {
  options: string[];
  selected: string[];
  onChange: (next: string[]) => void;
  /** Texto cuando no hay nada elegido (= sin filtro). */
  placeholder?: string;
  /** Muestra un buscador arriba de la lista cuando hay más de 8 opciones. */
  searchable?: boolean;
}

/** Selector con casillas: vacío = sin filtro. */
export function MultiSelect({ options, selected, onChange, placeholder = "Todos", searchable = true }: MultiSelectProps) {
  const [q, setQ] = useState("");
  const sel = useMemo(() => new Set(selected), [selected]);
  const shown = useMemo(() => {
    const t = q.trim().toLowerCase();
    return t ? options.filter((o) => o.toLowerCase().includes(t)) : options;
  }, [options, q]);

  const toggle = (o: string) => onChange(sel.has(o) ? selected.filter((s) => s !== o) : [...selected, o]);

  const label =
    selected.length === 0 ? placeholder : selected.length === 1 ? selected[0] : `${selected.length} elegidos`;

  return (
    <Popover onOpenChange={(open) => { if (!open) setQ(""); }}>
      <PopoverTrigger asChild>
        <button
          type="button"
          className={`w-full flex items-center justify-between gap-1 px-2.5 py-1.5 text-sm border rounded-lg bg-background text-left focus:ring-2 focus:ring-espert-gold ${
            selected.length ? "border-espert-gold" : "border-border"
          }`}
        >
          <span className="truncate">{label}</span>
          <span className="flex items-center gap-0.5 shrink-0 text-muted-foreground">
            {selected.length > 0 && (
              <span
                role="button"
                aria-label="Limpiar"
                className="p-0.5 rounded hover:bg-muted"
                onClick={(e) => { e.stopPropagation(); e.preventDefault(); onChange([]); }}
              >
                <X size={14} />
              </span>
            )}
            <ChevronDown size={14} />
          </span>
        </button>
      </PopoverTrigger>
      {/* Sin foco automático: en el celular abría el teclado y tapaba la lista. */}
      <PopoverContent align="start" className="w-64 p-2" onOpenAutoFocus={(e) => e.preventDefault()}>
        {searchable && options.length > 8 && (
          <input
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder="Buscar..."
            className="w-full mb-2 px-2 py-1.5 text-sm border border-border rounded-md"
          />
        )}
        <div className="max-h-64 overflow-y-auto space-y-0.5">
          {shown.length === 0 && <p className="text-xs text-muted-foreground p-2">Sin resultados</p>}
          {shown.map((o) => (
            <label key={o} className="flex items-center gap-2 px-2 py-1.5 text-sm rounded hover:bg-muted cursor-pointer">
              <input type="checkbox" checked={sel.has(o)} onChange={() => toggle(o)} className="rounded" />
              <span className="truncate">{o}</span>
            </label>
          ))}
        </div>
        {selected.length > 0 && (
          <button
            type="button"
            onClick={() => onChange([])}
            className="w-full mt-2 pt-2 border-t border-border text-xs text-muted-foreground hover:text-foreground"
          >
            Limpiar selección
          </button>
        )}
      </PopoverContent>
    </Popover>
  );
}
