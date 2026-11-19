import { useMemo, useState } from "react";
import { toast } from "sonner";
import { Modal } from "../../../components/ui/modal";
import { SearchInput } from "../../../components/ui/search-input";
import type { BoardRep, BoardRoute } from "@/lib/api/routeBoard";
import { routesForDate, shortDate } from "./boardUtils";

/**
 * "+" de una celda: planificar ese día una ruta vigente para ese trade. Por defecto, las
 * suyas; con "Ver rutas de otros trades" se le puede PRESTAR ese día una ruta ajena (la
 * ruta sigue siendo de su dueño; el día lo trabaja y le cuenta a este trade).
 */
export function AddDayDialog({
  rep,
  date,
  routes,
  repNames,
  plannedRouteIds,
  onClose,
  onPick,
}: {
  rep: BoardRep;
  date: string;
  routes: BoardRoute[];
  /** Nombre de cada trade (para mostrar de quién es una ruta ajena). */
  repNames: Map<number, string>;
  /** Rutas que ese trade ya tiene planificadas en esa fecha (no se repiten). */
  plannedRouteIds: Set<number>;
  onClose: () => void;
  onPick: (route: BoardRoute) => Promise<void>;
}) {
  const [search, setSearch] = useState("");
  const [savingId, setSavingId] = useState<number | null>(null);
  const [showAll, setShowAll] = useState(false);

  const candidates = useMemo(() => routesForDate(routes, date), [routes, date]);
  const own = useMemo(() => candidates.filter((r) => r.assignedUserId === rep.userId), [candidates, rep.userId]);
  const pool = showAll ? candidates : own;
  const list = useMemo(() => {
    const q = search.trim().toLowerCase();
    return pool
      .filter((r) => !q || r.name.toLowerCase().includes(q))
      .sort((a, b) => Number(b.assignedUserId === rep.userId) - Number(a.assignedUserId === rep.userId) || a.name.localeCompare(b.name));
  }, [pool, search, rep.userId]);

  const pick = async (route: BoardRoute) => {
    setSavingId(route.routeId);
    try {
      await onPick(route);
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "No se pudo planificar el día");
    } finally {
      setSavingId(null);
    }
  };

  return (
    <Modal isOpen onClose={onClose} title={`Planificar ${shortDate(date)} · ${rep.name}`} size="md">
      <div className="space-y-3" data-testid="add-day-dialog">
        {pool.length > 5 && <SearchInput value={search} onChange={setSearch} placeholder="Buscar ruta..." autoFocus />}
        <label className="flex items-center gap-2 text-sm text-foreground cursor-pointer select-none">
          <input
            type="checkbox"
            checked={showAll}
            onChange={(e) => setShowAll(e.target.checked)}
            data-testid="add-day-show-all"
            className="size-4 accent-[var(--espert-gold,#b8860b)]"
          />
          Ver rutas de otros trades (prestarle el día)
        </label>
        {showAll && (
          <p className="text-xs text-muted-foreground">
            Una ruta de otro trade queda como <strong>día prestado</strong>: ese día la trabaja {rep.name} y cuenta
            para {rep.name} en los 5 KPIs del variable (esos PDVs entran en su mes). La ruta sigue siendo de su dueño.
          </p>
        )}
        <ul className="max-h-[50vh] overflow-y-auto divide-y divide-border rounded-lg border border-border">
          {list.length === 0 && (
            <li className="px-4 py-8 text-center text-sm text-muted-foreground" data-testid="add-day-empty">
              {pool.length === 0
                ? showAll ? "No hay rutas vigentes para ese día" : `${rep.name} no tiene rutas vigentes para ese día`
                : "Ninguna ruta coincide con la búsqueda"}
            </li>
          )}
          {list.map((r) => {
            const planned = plannedRouteIds.has(r.routeId);
            const foreign = r.assignedUserId != null && r.assignedUserId !== rep.userId;
            return (
              <li key={r.routeId}>
                <button
                  type="button"
                  disabled={planned || savingId !== null}
                  onClick={() => pick(r)}
                  data-testid={`pick-route-${r.routeId}`}
                  className="w-full px-4 py-2.5 text-left transition-colors hover:bg-espert-gold/5 disabled:opacity-50 disabled:hover:bg-transparent"
                >
                  <span className="flex items-center gap-2">
                    <span className="font-medium text-foreground truncate">{r.name}</span>
                    {r.routeType === "campaign" && (
                      <span className="rounded bg-sky-100 text-sky-800 dark:bg-sky-950/60 dark:text-sky-300 px-1.5 text-[10px] font-semibold leading-4 shrink-0">
                        Campaña
                      </span>
                    )}
                    {foreign && (
                      <span className="rounded bg-violet-100 text-violet-800 dark:bg-violet-950/60 dark:text-violet-300 px-1.5 text-[10px] font-semibold leading-4 shrink-0 max-w-[45%] truncate">
                        de {repNames.get(r.assignedUserId!) ?? "otro trade"}
                      </span>
                    )}
                    <span className="flex-1" />
                    <span className="text-xs text-muted-foreground tabular-nums shrink-0">
                      {savingId === r.routeId ? "Planificando..." : planned ? "Ya planificada ese día" : `${r.pdvCount ?? 0} PDV`}
                    </span>
                  </span>
                </button>
              </li>
            );
          })}
        </ul>
      </div>
    </Modal>
  );
}
