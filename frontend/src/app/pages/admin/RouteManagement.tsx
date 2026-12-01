import { useState, useEffect, useMemo, useCallback, useRef } from "react";
import { useNavigate } from "react-router";
import { Card, CardContent } from "../../components/ui/card";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { Badge } from "../../components/ui/badge";
import { Modal } from "../../components/ui/modal";
import { MultiSelect } from "../../components/ui/multi-select";
import {
  Plus,
  MapPin,
  Calendar,
  Edit,
  Trash2,
  Map as MapIcon,
  List,
  User,
  UserX,
  Clock,
  Repeat,
  ChevronRight,
  CalendarDays,
  BarChart3,
  Settings,
  CheckCircle,
  TrendingUp,
  Search,
  ArrowUpDown,
  LayoutGrid,
  Zap,
} from "lucide-react";
import { routesApi, useZones, useUsers, useForms, usePaginated, BEJERMAN_ZONES, reportsApi } from "@/lib/api";
import type { Route, RouteStats } from "@/lib/api";
import { SearchInput } from "../../components/ui/search-input";
import { RouteCalendar } from "../../components/RouteCalendar";
import { api } from "@/lib/api/client";
import { useJsApiLoader, GoogleMap, MarkerF, PolylineF, PolygonF } from "@react-google-maps/api";
import { toast } from "sonner";
import { getCurrentUser } from "../../lib/auth";
import { todayAR } from "../../lib/dateUtils";
import { describeOverlaps } from "@/lib/routeDays";
import { fitMapToPoints, inBox, pointsBox } from "@/lib/mapFit";
import { RouteBoard } from "./route-board/RouteBoard";

const GOOGLE_MAPS_KEY = import.meta.env.VITE_GOOGLE_MAPS_API_KEY as string | undefined;
const DEFAULT_MAP_CENTER = { lat: -34.6, lng: -58.45 };
const LIBRARIES: ("places")[] = ["places"];

// 12 distinct colors for routes
const ROUTE_COLORS = [
  "#A48242", "#2563eb", "#dc2626", "#16a34a", "#9333ea",
  "#ea580c", "#0891b2", "#c026d3", "#4f46e5", "#ca8a04",
  "#059669", "#e11d48",
];

// Convex hull (Graham scan) to create coverage polygon
function convexHull(points: { lat: number; lng: number }[]): { lat: number; lng: number }[] {
  if (points.length < 3) return points;

  const pts = [...points].sort((a, b) => a.lng - b.lng || a.lat - b.lat);

  const cross = (o: { lat: number; lng: number }, a: { lat: number; lng: number }, b: { lat: number; lng: number }) =>
    (a.lng - o.lng) * (b.lat - o.lat) - (a.lat - o.lat) * (b.lng - o.lng);

  const lower: { lat: number; lng: number }[] = [];
  for (const p of pts) {
    while (lower.length >= 2 && cross(lower[lower.length - 2], lower[lower.length - 1], p) <= 0)
      lower.pop();
    lower.push(p);
  }

  const upper: { lat: number; lng: number }[] = [];
  for (const p of pts.reverse()) {
    while (upper.length >= 2 && cross(upper[upper.length - 2], upper[upper.length - 1], p) <= 0)
      upper.pop();
    upper.push(p);
  }

  upper.pop();
  lower.pop();
  return lower.concat(upper);
}

// Expand hull outward by a margin (in degrees, ~0.002 ≈ 200m)
function expandHull(hull: { lat: number; lng: number }[], margin = 0.003): { lat: number; lng: number }[] {
  if (hull.length < 3) return hull;
  // Compute centroid
  const cx = hull.reduce((s, p) => s + p.lat, 0) / hull.length;
  const cy = hull.reduce((s, p) => s + p.lng, 0) / hull.length;

  return hull.map((p) => {
    const dx = p.lat - cx;
    const dy = p.lng - cy;
    const dist = Math.sqrt(dx * dx + dy * dy) || 1;
    return {
      lat: p.lat + (dx / dist) * margin,
      lng: p.lng + (dy / dist) * margin,
    };
  });
}

interface MapRoutePdv {
  pdvId: number;
  name: string;
  address: string;
  city?: string;
  lat: number | null;
  lon: number | null;
  channel: string;
  sortOrder: number;
}

interface MapRoute {
  routeId: number;
  name: string;
  assignedUserName: string | null;
  bejermanZone: string | null;
  /** Zona de la ruta, o la del trade asignado, o la de Bejerman (backend). */
  zoneName?: string | null;
  frequencyType: string | null;
  frequencyConfig: string | null;
  pdvs: MapRoutePdv[];
}

function formatFrequency(type: string | null, config: string | null): string {
  if (!type) return "Sin definir";
  switch (type) {
    case "daily": return "Diaria";
    case "weekly": return "Semanal";
    case "biweekly": return "Quincenal";
    case "monthly": return "Mensual";
    case "specific_days": {
      try {
        const days = JSON.parse(config || "{}").days || [];
        const labels = ["Dom", "Lun", "Mar", "Mié", "Jue", "Vie", "Sáb"];
        return days.length > 0 ? days.map((d: number) => labels[d]).join(", ") : "Sin días";
      } catch { return "Días específicos"; }
    }
    case "every_x_days": {
      try {
        const interval = JSON.parse(config || "{}").interval || 15;
        return `Cada ${interval} días`;
      } catch { return "Cada X días"; }
    }
    default: return type;
  }
}

type RouteAnalytics = Awaited<ReturnType<typeof reportsApi.routeAnalytics>>;

function RouteAnalyticsView({ analytics, loading }: { analytics: RouteAnalytics | null; loading: boolean }) {
  const [search, setSearch] = useState("");
  const [sortField, setSortField] = useState<string>("compliance30d");
  const [sortDir, setSortDir] = useState<"asc" | "desc">("desc");

  if (loading) return <div className="py-12 text-center text-muted-foreground">Cargando analytics...</div>;
  if (!analytics) return <div className="py-12 text-center text-muted-foreground">Sin datos de rutas</div>;

  const filtered = analytics.routes
    .filter((r) => !search || r.Name.toLowerCase().includes(search.toLowerCase()) || r.AssignedUser.toLowerCase().includes(search.toLowerCase()))
    .sort((a, b) => { const av = (a as any)[sortField] ?? 0; const bv = (b as any)[sortField] ?? 0; return sortDir === "asc" ? av - bv : bv - av; });

  const SortHeader = ({ field, children }: { field: string; children: React.ReactNode }) => (
    <th className="py-3 px-3 text-xs font-semibold text-muted-foreground uppercase cursor-pointer hover:text-foreground select-none"
      onClick={() => { if (sortField === field) setSortDir((d) => d === "asc" ? "desc" : "asc"); else { setSortField(field); setSortDir("desc"); } }}>
      <span className="inline-flex items-center gap-1">{children}{sortField === field && <ArrowUpDown size={10} className="text-[#A48242]" />}</span>
    </th>
  );

  return (
    <div className="space-y-6">
      <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
        <Card className="bg-[#A48242]/10 border-[#A48242]/30"><CardContent className="p-4 text-center">
          <Repeat size={24} className="mx-auto text-[#A48242] mb-1" />
          <p className="text-2xl font-bold">{analytics.totalRoutes}</p><p className="text-xs text-[#A48242]">Rutas activas</p>
        </CardContent></Card>
        <Card className="bg-blue-50 border-blue-200"><CardContent className="p-4 text-center">
          <MapPin size={24} className="mx-auto text-blue-600 mb-1" />
          <p className="text-2xl font-bold text-blue-900">{analytics.totalPdvsInRoutes}</p><p className="text-xs text-blue-600">PDVs en rutas</p>
        </CardContent></Card>
        <Card className="bg-green-50 border-green-200"><CardContent className="p-4 text-center">
          <CheckCircle size={24} className="mx-auto text-green-600 mb-1" />
          <p className="text-2xl font-bold text-green-900">{analytics.avgCompliance}%</p><p className="text-xs text-green-600">Cumplimiento prom (30d)</p>
        </CardContent></Card>
        <Card className="bg-amber-50 border-amber-200"><CardContent className="p-4 text-center">
          <TrendingUp size={24} className="mx-auto text-amber-600 mb-1" />
          <p className="text-2xl font-bold text-amber-900">{analytics.totalRoutes > 0 ? Math.round(analytics.totalPdvsInRoutes / analytics.totalRoutes) : 0}</p><p className="text-xs text-amber-600">Prom PDV/ruta</p>
        </CardContent></Card>
      </div>

      <div className="relative">
        <Search size={16} className="absolute left-3 top-1/2 -translate-y-1/2 text-muted-foreground" />
        <Input placeholder="Buscar ruta o usuario..." className="pl-9" value={search} onChange={(e) => setSearch(e.target.value)} />
      </div>

      <Card><CardContent className="p-0"><div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead><tr className="border-b bg-muted">
            <th className="text-left py-3 px-3 text-xs font-semibold text-muted-foreground uppercase">Ruta</th>
            <th className="text-left py-3 px-3 text-xs font-semibold text-muted-foreground uppercase">TM</th>
            <SortHeader field="pdvCount">PDVs</SortHeader>
            <SortHeader field="compliance30d">Cumplimiento</SortHeader>
            <SortHeader field="visits30d">Visitas 30d</SortHeader>
            <SortHeader field="totalDays30d">Dias plan</SortHeader>
            <SortHeader field="completedDays30d">Completados</SortHeader>
            <SortHeader field="futurePlannedDays">Futuros</SortHeader>
          </tr></thead>
          <tbody>{filtered.map((r) => (
            <tr key={r.RouteId} className="border-b hover:bg-muted/50">
              <td className="py-2.5 px-3"><p className="font-semibold">{r.Name}</p><p className="text-[10px] text-muted-foreground">{r.Zone} · {r.FrequencyType}</p></td>
              <td className="py-2.5 px-3 text-muted-foreground text-xs">{r.AssignedUser}</td>
              <td className="py-2.5 px-3 text-center font-medium">{r.pdvCount}</td>
              <td className="py-2.5 px-3 text-center">
                <span className={`font-bold ${r.compliance30d >= 80 ? "text-green-600" : r.compliance30d >= 50 ? "text-amber-600" : "text-red-500"}`}>{r.compliance30d}%</span>
              </td>
              <td className="py-2.5 px-3 text-center">{r.visits30d}</td>
              <td className="py-2.5 px-3 text-center text-muted-foreground">{r.totalDays30d}</td>
              <td className="py-2.5 px-3 text-center text-muted-foreground">{r.completedDays30d}</td>
              <td className="py-2.5 px-3 text-center text-muted-foreground">{r.futurePlannedDays}</td>
            </tr>
          ))}</tbody>
        </table>
      </div></CardContent></Card>
    </div>
  );
}

export function RouteManagement() {
  const navigate = useNavigate();
  const currentUser = getCurrentUser();
  // Tablero de control (semana × trade): pestaña por defecto para quien gestiona equipos.
  const canSeeBoard = ["admin", "regional_manager", "territory_manager", "supervisor"].includes(currentUser.role);
  const [routeActiveTab, setRouteActiveTab] = useState<"board" | "data" | "config">(canSeeBoard ? "board" : "data");
  const [routeAnalytics, setRouteAnalytics] = useState<RouteAnalytics | null>(null);
  const [routeAnalyticsLoading, setRouteAnalyticsLoading] = useState(false);

  useEffect(() => {
    setRouteAnalyticsLoading(true);
    reportsApi.routeAnalytics().then(setRouteAnalytics).catch(() => {}).finally(() => setRouteAnalyticsLoading(false));
  }, []);
  const canDelete = ["admin", "regional_manager", "territory_manager"].includes(currentUser.role);
  const canManage = canDelete; // same permission for reassign/unassign

  // Confirmation modals
  const [deleteRoute, setDeleteRoute] = useState<Route | null>(null);
  const [unassignRoute, setUnassignRoute] = useState<Route | null>(null);
  const [deleting, setDeleting] = useState(false);

  const [isCreateModalOpen, setIsCreateModalOpen] = useState(false);
  const [formName, setFormName] = useState("");
  const [formZoneId, setFormZoneId] = useState<number | "">("");
  const [formFormId, setFormFormId] = useState<number | "">("");
  const [formBejermanZone, setFormBejermanZone] = useState("");
  const [formEstimatedMinutes, setFormEstimatedMinutes] = useState<number | "">("");
  const [formIsActive, setFormIsActive] = useState(true);
  const [saving, setSaving] = useState(false);
  const [viewMode, setViewMode] = useState<"list" | "map" | "calendar">("list");
  const [calendarUserId, setCalendarUserId] = useState<number | null>(null);
  const [mapRoutes, setMapRoutes] = useState<MapRoute[]>([]);
  const [unroutedPdvs, setUnroutedPdvs] = useState<MapRoutePdv[]>([]);
  const [mapLoading, setMapLoading] = useState(false);
  // Map filters
  // Multi-selección: vacío = sin filtro. El mapa no dibuja nada hasta que hay
  // algún filtro: con las ~230 rutas juntas el celular se colgaba (Rodri, 30/11).
  const [mapFilterTM, setMapFilterTM] = useState<string[]>([]);
  const [mapFilterZone, setMapFilterZone] = useState<string[]>([]);
  // Búsqueda propia del mapa: la de la lista es server-side y no mira direcciones.
  const [mapSearch, setMapSearch] = useState("");
  const [mapFilterFreq, setMapFilterFreq] = useState<string>("all");
  const [hiddenRoutes, setHiddenRoutes] = useState<Set<number>>(new Set());
  const [showUnrouted, setShowUnrouted] = useState(false);
  const [showPolygons, setShowPolygons] = useState(true);
  const [showLines, setShowLines] = useState(true);

  // Lista paginada server-side (envelope /routes/admin-list) — no baja todas las rutas
  const {
    items: routes,
    total: routesTotal,
    page,
    totalPages,
    loading,
    q: searchQ,
    setQ: setSearchQ,
    setPage,
    filters: routeFilters,
    setFilters: setRouteFilters,
    refetch: refetchRoutes,
  } = usePaginated<Route, { route_type?: string }>({ endpoint: "/routes/admin-list", pageSize: 50 });
  const canManageCampaigns = currentUser.role === "admin";
  const todayStr = todayAR();

  // Totales para las cards — vienen de /routes/stats, no de la página actual
  const [stats, setStats] = useState<RouteStats | null>(null);
  const loadStats = useCallback(() => {
    routesApi.stats().then(setStats).catch(() => {});
  }, []);
  useEffect(() => { loadStats(); }, [loadStats]);

  // Las mutaciones refrescan lista + totales
  const refetch = useCallback(() => {
    refetchRoutes();
    loadStats();
  }, [refetchRoutes, loadStats]);

  // "Optimizar todas": reordena en bloque las rutas que muestra la lista (mismos filtros),
  // sin entrar una por una al editor.
  const [optimizingAll, setOptimizingAll] = useState(false);
  const optimizeAll = async () => {
    const scope = searchQ.trim() || routeFilters.route_type ? "las rutas filtradas" : "todas las rutas activas";
    if (!window.confirm(`¿Optimizar el orden de visita de ${scope}? Cambia el orden de los días que todavía no empezaron.`)) return;
    setOptimizingAll(true);
    try {
      const r = await api.post<{ optimized: number; skipped: number }>("/routes/optimize-all", {
        q: searchQ.trim() || null,
        route_type: routeFilters.route_type || null,
      });
      toast.success(`${r.optimized} rutas optimizadas${r.skipped ? ` · ${r.skipped} sin permiso, salteadas` : ""}`);
      refetch();
    } catch (e: any) {
      toast.error(e?.message || "No se pudieron optimizar las rutas");
    } finally {
      setOptimizingAll(false);
    }
  };

  const { data: zones } = useZones();
  const { data: users } = useUsers();
  const { data: forms } = useForms();

  const { isLoaded: mapsLoaded } = useJsApiLoader({
    id: "google-map-script-places",
    googleMapsApiKey: GOOGLE_MAPS_KEY || " ",
    libraries: LIBRARIES,
    preventGoogleFontsLoading: true,
  });

  // Load map data: una vez por entrada al mapa (antes se rebajaba entero en
  // cada refetch de la lista, p. ej. al tipear en el buscador).
  useEffect(() => {
    if (viewMode === "map") {
      // Spinner solo en la 1ª carga: los refetch (búsqueda, mutaciones) no desmontan el mapa
      if (mapRoutes.length === 0) setMapLoading(true);
      api.get<{ routes: MapRoute[]; unroutedPdvs: MapRoutePdv[] }>("/routes/map-overview")
        .then((data) => {
          setMapRoutes(data.routes);
          setUnroutedPdvs(data.unroutedPdvs);
        })
        .catch(() => toast.error("Error al cargar datos del mapa"))
        .finally(() => setMapLoading(false));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [viewMode]);

  // Color map for routes
  const routeColorMap = useMemo(() => {
    const map = new Map<number, string>();
    mapRoutes.forEach((r, i) => {
      map.set(r.routeId, ROUTE_COLORS[i % ROUTE_COLORS.length]);
    });
    return map;
  }, [mapRoutes]);

  // Unique TM names and zones for filters
  // Con zonas elegidas, el selector de trades ofrece solo los de esas zonas
  // (más los ya elegidos, para poder destildarlos).
  const uniqueTMs = useMemo(() => {
    const zns = new Set(mapFilterZone);
    const names = new Set<string>(mapFilterTM);
    mapRoutes.forEach((r) => {
      if (!r.assignedUserName) return;
      if (zns.size && !zns.has(r.zoneName ?? r.bejermanZone ?? "")) return;
      names.add(r.assignedUserName);
    });
    return Array.from(names).sort();
  }, [mapRoutes, mapFilterZone, mapFilterTM]);

  const uniqueZones = useMemo(() => {
    const z = new Set<string>();
    mapRoutes.forEach((r) => { const zn = r.zoneName ?? r.bejermanZone; if (zn) z.add(zn); });
    return Array.from(z).sort();
  }, [mapRoutes]);

  // Rutas que pasan los filtros (incluida la búsqueda de la lista: si se buscó
  // "Seba", el mapa muestra solo lo de Seba).
  // La búsqueda también mira dirección, localidad y nombre de los PDVs de la ruta.
  const mapHasFilter =
    mapSearch.trim() !== "" || mapFilterTM.length > 0 || mapFilterZone.length > 0 || mapFilterFreq !== "all";
  const filteredMapRoutes = useMemo(() => {
    if (!mapHasFilter) return [];
    const q = mapSearch.trim().toLowerCase();
    const tms = new Set(mapFilterTM);
    const zns = new Set(mapFilterZone);
    return mapRoutes.filter((r) => {
      const zn = r.zoneName ?? r.bejermanZone;
      if (q && ![r.name, r.assignedUserName, zn].some((v) => v?.toLowerCase().includes(q))
        && !r.pdvs.some((p) => [p.address, p.city, p.name].some((v) => v?.toLowerCase().includes(q)))) return false;
      if (tms.size && !(r.assignedUserName && tms.has(r.assignedUserName))) return false;
      if (zns.size && !(zn && zns.has(zn))) return false;
      if (mapFilterFreq !== "all" && r.frequencyType !== mapFilterFreq) return false;
      return true;
    });
  }, [mapRoutes, mapHasFilter, mapSearch, mapFilterTM, mapFilterZone, mapFilterFreq]);

  const visibleRoutes = useMemo(
    () => filteredMapRoutes.filter((r) => !hiddenRoutes.has(r.routeId)),
    [filteredMapRoutes, hiddenRoutes]
  );

  const toggleRouteVisibility = (routeId: number) => {
    setHiddenRoutes((prev) => {
      const next = new Set(prev);
      if (next.has(routeId)) next.delete(routeId);
      else next.add(routeId);
      return next;
    });
  };

  // Puntos de las rutas filtradas: el mapa se encuadra en ellos (antes centraba
  // en el promedio del país a zoom 12 y quedaba en el medio de la nada).
  const filteredMapPts = useMemo(
    () =>
      filteredMapRoutes.flatMap((r) =>
        r.pdvs.filter((p) => p.lat != null && p.lon != null).map((p) => ({ lat: p.lat!, lng: p.lon! }))
      ),
    [filteredMapRoutes]
  );

  // PDVs sin ruta: solo los del área de las rutas filtradas (+~3 km), no el país.
  const visibleUnrouted = useMemo(() => {
    const box = pointsBox(filteredMapPts, 0.03);
    if (!box) return [];
    return unroutedPdvs.filter((p) => inBox({ lat: p.lat!, lng: p.lon! }, box));
  }, [unroutedPdvs, filteredMapPts]);

  const overviewMapRef = useRef<google.maps.Map | null>(null);
  useEffect(() => {
    if (overviewMapRef.current) fitMapToPoints(overviewMapRef.current, filteredMapPts);
  }, [filteredMapPts]);

  return (
    <div className="space-y-6">
      {/* Page Header with Tabs */}
      <div className="flex items-center justify-between flex-wrap gap-4">
        <div>
          <h1 className="text-3xl font-bold text-foreground mb-1">Rutas Foco</h1>
          <p className="text-muted-foreground">{routeActiveTab === "board" ? "Planificación semanal por trade: qué ruta hace cada uno, cada día" : routeActiveTab === "data" ? "Analytics y cumplimiento de rutas" : "Configurar rutas y asignaciones"}</p>
        </div>
        <div className="flex flex-wrap items-center gap-2 bg-muted rounded-lg p-1 max-w-full">
          {canSeeBoard && (
            <button onClick={() => setRouteActiveTab("board")} className={`flex items-center gap-1.5 px-4 py-2 rounded-md text-sm font-medium transition-colors ${routeActiveTab === "board" ? "bg-background shadow text-foreground" : "text-muted-foreground hover:text-foreground"}`}>
              <LayoutGrid size={16} /> Tablero
            </button>
          )}
          <button onClick={() => setRouteActiveTab("data")} className={`flex items-center gap-1.5 px-4 py-2 rounded-md text-sm font-medium transition-colors ${routeActiveTab === "data" ? "bg-background shadow text-foreground" : "text-muted-foreground hover:text-foreground"}`}>
            <BarChart3 size={16} /> Datos
          </button>
          <button onClick={() => setRouteActiveTab("config")} className={`flex items-center gap-1.5 px-4 py-2 rounded-md text-sm font-medium transition-colors ${routeActiveTab === "config" ? "bg-background shadow text-foreground" : "text-muted-foreground hover:text-foreground"}`}>
            <Settings size={16} /> Gestion
          </button>
        </div>
      </div>

      {routeActiveTab === "board" ? (
        <RouteBoard />
      ) : routeActiveTab === "data" ? (
        <RouteAnalyticsView analytics={routeAnalytics} loading={routeAnalyticsLoading} />
      ) : (<>
      {/* Original config content */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div />
        <div className="flex flex-wrap items-center gap-2 min-w-0">
          {/* View Toggle */}
          <div className="flex rounded-lg border border-border overflow-hidden">
            <button
              onClick={() => setViewMode("list")}
              className={`flex items-center gap-1.5 px-3 py-2 text-sm font-medium transition-colors ${
                viewMode === "list"
                  ? "bg-[#A48242] text-white"
                  : "bg-card text-muted-foreground hover:bg-muted"
              }`}
            >
              <List size={16} />
              Lista
            </button>
            <button
              onClick={() => setViewMode("map")}
              className={`flex items-center gap-1.5 px-3 py-2 text-sm font-medium transition-colors ${
                viewMode === "map"
                  ? "bg-[#A48242] text-white"
                  : "bg-card text-muted-foreground hover:bg-muted"
              }`}
            >
              <MapIcon size={16} />
              Mapa
            </button>
            <button
              onClick={() => setViewMode("calendar")}
              className={`flex items-center gap-1.5 px-3 py-2 text-sm font-medium transition-colors ${
                viewMode === "calendar"
                  ? "bg-[#A48242] text-white"
                  : "bg-card text-muted-foreground hover:bg-muted"
              }`}
            >
              <CalendarDays size={16} />
              Calendario
            </button>
          </div>
          <Button
            onClick={() => {
              setIsCreateModalOpen(true);
              setFormName("");
              setFormZoneId("");
              setFormFormId("");
              setFormBejermanZone("");
              setFormEstimatedMinutes("");
              setFormIsActive(true);
            }}
            className="gap-2"
          >
            <Plus size={20} />
            Nueva Ruta
          </Button>
          {canManage && (
            <Button
              variant="outline"
              onClick={optimizeAll}
              disabled={optimizingAll}
              className="gap-2"
              title="Reordena por cercanía los PDVs de todas las rutas de la lista (respeta búsqueda y tipo)"
            >
              <Zap size={18} />
              {optimizingAll ? "Optimizando..." : "Optimizar todas"}
            </Button>
          )}
          {canManageCampaigns && (
            <Button
              variant="outline"
              onClick={() => navigate("/admin/routes/new?tipo=campana")}
              className="gap-2 border-amber-300 text-amber-800 hover:bg-amber-50 dark:text-amber-300 dark:hover:bg-amber-950/40"
              title="Ruta temporal: usa PDVs de otras rutas sin quitárselos, a cualquier trade"
            >
              <Plus size={20} />
              Nueva campaña
            </Button>
          )}
        </div>
      </div>

      {/* Summary Cards */}
      <div className="grid grid-cols-1 md:grid-cols-4 gap-4">
        <Card>
          <CardContent className="p-4">
            <p className="text-sm text-muted-foreground mb-1">Rutas Activas</p>
            <p className="text-3xl font-bold text-espert-gold">
              {stats?.active_routes ?? "—"}
            </p>
          </CardContent>
        </Card>
        <Card>
          <CardContent className="p-4">
            <p className="text-sm text-muted-foreground mb-1">Total PDV en Rutas</p>
            <p className="text-3xl font-bold text-green-600">
              {stats?.total_pdvs_in_routes ?? "—"}
            </p>
          </CardContent>
        </Card>
        <Card>
          <CardContent className="p-4">
            <p className="text-sm text-muted-foreground mb-1">Total Rutas</p>
            <p className="text-3xl font-bold text-espert-gold">{stats?.total_routes ?? "—"}</p>
          </CardContent>
        </Card>
        <Card>
          <CardContent className="p-4">
            <p className="text-sm text-muted-foreground mb-1">Promedio PDV/Ruta</p>
            <p className="text-3xl font-bold text-muted-foreground">
              {stats?.avg_pdvs_per_route ?? "—"}
            </p>
          </CardContent>
        </Card>
      </div>

      {/* Map View */}
      {viewMode === "map" && (
        <div className="space-y-4">
          {/* Map Filters */}
          <Card>
            <CardContent className="p-4">
              <div className="grid grid-cols-2 md:grid-cols-6 gap-3 items-end">
                <div className="col-span-2 md:col-span-1">
                  <label className="block text-xs font-medium text-muted-foreground mb-1">Buscar</label>
                  <SearchInput value={mapSearch} onChange={setMapSearch} placeholder="Ruta, trade, zona o dirección..." />
                </div>
                <div>
                  <label className="block text-xs font-medium text-muted-foreground mb-1">Trade Marketer</label>
                  <MultiSelect options={uniqueTMs} selected={mapFilterTM} onChange={setMapFilterTM} placeholder="Todos" />
                </div>
                <div>
                  <label className="block text-xs font-medium text-muted-foreground mb-1">Zona</label>
                  <MultiSelect options={uniqueZones} selected={mapFilterZone} onChange={setMapFilterZone} placeholder="Todas" />
                </div>
                <div>
                  <label className="block text-xs font-medium text-muted-foreground mb-1">Frecuencia</label>
                  <select
                    className="w-full px-2.5 py-1.5 text-sm border border-border rounded-lg focus:ring-2 focus:ring-espert-gold"
                    value={mapFilterFreq}
                    onChange={(e) => setMapFilterFreq(e.target.value)}
                  >
                    <option value="all">Todas</option>
                    <option value="daily">Diaria</option>
                    <option value="specific_days">Días específicos</option>
                    <option value="weekly">Semanal</option>
                    <option value="every_x_days">Cada X días</option>
                    <option value="biweekly">Quincenal</option>
                    <option value="monthly">Mensual</option>
                  </select>
                </div>
                <div className="flex flex-col gap-1.5">
                  <label className="flex items-center gap-2 text-xs cursor-pointer">
                    <input type="checkbox" checked={showPolygons} onChange={(e) => setShowPolygons(e.target.checked)} className="rounded" />
                    Zonas de cobertura
                  </label>
                  <label className="flex items-center gap-2 text-xs cursor-pointer">
                    <input type="checkbox" checked={showLines} onChange={(e) => setShowLines(e.target.checked)} className="rounded" />
                    Líneas de ruta
                  </label>
                </div>
                <div className="flex flex-col gap-1.5">
                  <label className="flex items-center gap-2 text-xs cursor-pointer">
                    <input type="checkbox" checked={showUnrouted} onChange={(e) => setShowUnrouted(e.target.checked)} className="rounded" />
                    PDVs sin ruta ({visibleUnrouted.length})
                  </label>
                  <span className="text-xs text-muted-foreground">
                    {visibleRoutes.length} de {mapRoutes.length} rutas
                  </span>
                </div>
              </div>
            </CardContent>
          </Card>

          {/* Map + Legend side by side */}
          <div className="grid grid-cols-1 lg:grid-cols-[1fr_280px] gap-4">
            <Card>
              <CardContent className="p-3">
                {mapLoading || !mapsLoaded || !GOOGLE_MAPS_KEY ? (
                  <div className="flex items-center justify-center py-20 text-muted-foreground">
                    {mapLoading ? "Cargando mapa..." : "Configurar Google Maps API Key"}
                  </div>
                ) : (
                  <div className="relative">
                  {!mapHasFilter && (
                    <div className="absolute inset-0 z-10 flex items-center justify-center pointer-events-none">
                      <div className="bg-background/95 border border-border rounded-lg shadow px-4 py-3 text-sm text-center max-w-xs">
                        <p className="font-semibold text-foreground">Elegí trade, zona o buscá</p>
                        <p className="text-xs text-muted-foreground mt-1">El mapa muestra solo las rutas filtradas ({mapRoutes.length} en total).</p>
                      </div>
                    </div>
                  )}
                  <GoogleMap
                    mapContainerStyle={{ width: "100%", height: "600px", borderRadius: "0.5rem" }}
                    center={DEFAULT_MAP_CENTER}
                    zoom={10}
                    onLoad={(map) => {
                      overviewMapRef.current = map;
                      fitMapToPoints(map, filteredMapPts);
                    }}
                    onUnmount={() => { overviewMapRef.current = null; }}
                    options={{
                      disableDefaultUI: false,
                      zoomControl: true,
                      streetViewControl: false,
                      mapTypeControl: false,
                      styles: [
                        { featureType: "poi", stylers: [{ visibility: "off" }] },
                        { featureType: "transit", stylers: [{ visibility: "off" }] },
                      ],
                    }}
                  >
                    {/* Unrouted PDVs */}
                    {showUnrouted && visibleUnrouted.map((p) => (
                      <MarkerF
                        key={`unrouted-${p.pdvId}`}
                        position={{ lat: p.lat!, lng: p.lon! }}
                        icon={{
                          path: google.maps.SymbolPath.CIRCLE,
                          fillColor: "#9ca3af",
                          fillOpacity: 0.4,
                          strokeColor: "#fff",
                          strokeWeight: 1,
                          scale: 6,
                        }}
                        title={`SIN RUTA: ${p.name} — ${p.address}`}
                      />
                    ))}

                    {/* Routes */}
                    {visibleRoutes.map((route) => {
                      const color = routeColorMap.get(route.routeId) || "#A48242";
                      const pdvsWithCoords = route.pdvs.filter((p) => p.lat != null && p.lon != null);
                      const pts = pdvsWithCoords.map((p) => ({ lat: p.lat!, lng: p.lon! }));
                      const hull = pts.length >= 3 ? expandHull(convexHull(pts)) : pts;

                      return (
                        <span key={route.routeId}>
                          {showPolygons && hull.length >= 3 && (
                            <PolygonF
                              paths={hull}
                              options={{
                                fillColor: color,
                                fillOpacity: 0.15,
                                strokeColor: color,
                                strokeOpacity: 0.6,
                                strokeWeight: 2,
                              }}
                            />
                          )}
                          {showLines && pts.length >= 2 && (
                            <PolylineF
                              path={pts}
                              options={{
                                strokeColor: color,
                                strokeOpacity: 0.7,
                                strokeWeight: 2,
                              }}
                            />
                          )}
                          {pdvsWithCoords.map((p, idx) => (
                            <MarkerF
                              key={`${route.routeId}-${p.pdvId}`}
                              position={{ lat: p.lat!, lng: p.lon! }}
                              label={{
                                text: String(idx + 1),
                                color: "#fff",
                                fontWeight: "bold",
                                fontSize: "11px",
                              }}
                              icon={{
                                path: google.maps.SymbolPath.CIRCLE,
                                fillColor: color,
                                fillOpacity: 1,
                                strokeColor: "#fff",
                                strokeWeight: 2,
                                scale: 13,
                              }}
                              title={`${route.name} → #${idx + 1} ${p.name}`}
                            />
                          ))}
                        </span>
                      );
                    })}
                  </GoogleMap>
                  </div>
                )}
              </CardContent>
            </Card>

            {/* Legend Panel */}
            <Card>
              <CardContent className="p-4">
                <h4 className="text-sm font-semibold text-foreground mb-3">Rutas ({visibleRoutes.length})</h4>
                <div className="space-y-1 max-h-[520px] overflow-y-auto">
                  {!mapHasFilter && (
                    <p className="text-xs text-muted-foreground">Elegí un filtro para listar rutas.</p>
                  )}
                  {filteredMapRoutes.map((route) => {
                    const color = routeColorMap.get(route.routeId) || "#A48242";
                    const pdvCount = route.pdvs.filter((p) => p.lat != null).length;
                    const isVisible = visibleRoutes.some((r) => r.routeId === route.routeId);
                    const isFilteredOut = !isVisible && !hiddenRoutes.has(route.routeId);

                    return (
                      <div
                        key={route.routeId}
                        className={`flex items-center gap-2 p-2 rounded-lg text-sm transition-colors ${
                          isFilteredOut ? "opacity-30" : "hover:bg-muted/50"
                        }`}
                      >
                        <button
                          onClick={() => toggleRouteVisibility(route.routeId)}
                          disabled={isFilteredOut}
                          className="shrink-0"
                        >
                          <span
                            className={`w-3.5 h-3.5 rounded-full inline-block border-2 ${
                              hiddenRoutes.has(route.routeId) ? "border-gray-300 bg-transparent" : ""
                            }`}
                            style={!hiddenRoutes.has(route.routeId) ? { backgroundColor: color, borderColor: color } : undefined}
                          />
                        </button>
                        <button
                          onClick={() => navigate(`/admin/routes/${route.routeId}/edit`)}
                          className="flex-1 text-left min-w-0"
                        >
                          <p className="font-medium text-foreground truncate text-xs">{route.name}</p>
                          <p className="text-[10px] text-muted-foreground truncate">
                            {route.assignedUserName || "Sin TM"} · {pdvCount} PDVs
                          </p>
                        </button>
                      </div>
                    );
                  })}
                </div>

                {/* Coverage stats */}
                <div className="mt-4 pt-3 border-t border-border space-y-2">
                  <h4 className="text-xs font-semibold text-muted-foreground uppercase">Cobertura</h4>
                  <div className="grid grid-cols-2 gap-2 text-xs">
                    <div className="bg-green-50 rounded-lg p-2 text-center">
                      <p className="text-lg font-bold text-green-700">
                        {mapRoutes.reduce((s, r) => s + r.pdvs.filter((p) => p.lat).length, 0)}
                      </p>
                      <p className="text-green-600">En ruta</p>
                    </div>
                    <div className="bg-red-50 rounded-lg p-2 text-center">
                      <p className="text-lg font-bold text-red-600">{unroutedPdvs.length}</p>
                      <p className="text-red-500">Sin ruta</p>
                    </div>
                  </div>
                  {(unroutedPdvs.length + mapRoutes.reduce((s, r) => s + r.pdvs.length, 0)) > 0 && (
                    <div className="w-full bg-gray-200 rounded-full h-2">
                      <div
                        className="bg-green-500 h-2 rounded-full transition-all"
                        style={{
                          width: `${Math.round(
                            (mapRoutes.reduce((s, r) => s + r.pdvs.length, 0) /
                              (mapRoutes.reduce((s, r) => s + r.pdvs.length, 0) + unroutedPdvs.length)) *
                              100
                          )}%`,
                        }}
                      />
                    </div>
                  )}
                  <p className="text-[10px] text-muted-foreground text-center">
                    {Math.round(
                      (mapRoutes.reduce((s, r) => s + r.pdvs.length, 0) /
                        Math.max(1, mapRoutes.reduce((s, r) => s + r.pdvs.length, 0) + unroutedPdvs.length)) *
                        100
                    )}% de PDVs con ruta asignada
                  </p>

                  {showUnrouted && visibleUnrouted.length > 0 && (
                    <div className="flex items-center gap-1.5 mt-1">
                      <span className="w-2.5 h-2.5 rounded-full bg-gray-400/50 inline-block" />
                      <span className="text-[10px] text-muted-foreground">
                        Puntos grises = sin ruta
                      </span>
                    </div>
                  )}
                </div>
              </CardContent>
            </Card>
          </div>
        </div>
      )}

      {/* Calendar View */}
      {viewMode === "calendar" && (
        <div className="space-y-4">
          <p className="text-sm text-muted-foreground">
            Seleccioná un TM Rep para ver su calendario de rutas programadas.
          </p>
          <div className="flex gap-2 flex-wrap">
            {users.filter((u) => u.IsActive).map((u) => (
              <button
                key={u.UserId}
                onClick={() => setCalendarUserId(calendarUserId === u.UserId ? null : u.UserId)}
                className={`px-3 py-1.5 rounded-full text-xs font-medium transition-colors ${
                  calendarUserId === u.UserId
                    ? "bg-[#A48242] text-white"
                    : "bg-muted text-muted-foreground hover:bg-muted/80"
                }`}
              >
                {u.DisplayName}
              </button>
            ))}
          </div>
          {calendarUserId ? (
            <RouteCalendar userId={calendarUserId} />
          ) : (
            <Card>
              <CardContent className="p-8 text-center text-muted-foreground">
                <CalendarDays size={40} className="mx-auto mb-2 opacity-30" />
                <p className="text-sm">Elegí un TM Rep para ver su calendario</p>
              </CardContent>
            </Card>
          )}
        </div>
      )}

      {/* Routes List */}
      {viewMode === "list" && (
        <>
          <div className="flex items-center gap-3 flex-wrap">
            <SearchInput
              value={searchQ}
              onChange={setSearchQ}
              placeholder="Buscar por ruta, trade marketer o zona..."
              className="w-full md:w-80"
            />
            <div className="inline-flex rounded-full bg-muted p-1 text-xs font-semibold" role="tablist" aria-label="Tipo de ruta">
              {([
                { v: "", l: "Todas" },
                { v: "regular", l: "Regulares" },
                { v: "campaign", l: "Campañas" },
              ] as const).map((o) => (
                <button
                  key={o.v}
                  type="button"
                  role="tab"
                  aria-selected={(routeFilters.route_type ?? "") === o.v}
                  onClick={() => setRouteFilters({ route_type: o.v || undefined })}
                  className={`px-3 py-1 rounded-full ${(routeFilters.route_type ?? "") === o.v ? "bg-espert-gold text-white" : "text-muted-foreground"}`}
                >
                  {o.l}
                </button>
              ))}
            </div>
            {loading && <p className="text-sm text-muted-foreground">Cargando rutas...</p>}
          </div>
          <Card>
            <CardContent className="p-0">
              {/* Table header */}
              <div className="grid grid-cols-[1fr_140px_140px_120px_80px_100px_60px] gap-3 px-4 py-3 border-b border-border bg-muted/40 text-xs font-semibold text-muted-foreground uppercase tracking-wide">
                <span>Ruta</span>
                <span>Trade Marketer</span>
                <span>Frecuencia</span>
                <span>Zona</span>
                <span className="text-center">PDVs</span>
                <span>Tiempo</span>
                <span></span>
              </div>

              {/* Rows */}
              {routes.length === 0 && !loading && (
                <div className="flex flex-col items-center justify-center py-16 text-muted-foreground">
                  <MapPin size={40} className="opacity-30 mb-2" />
                  <p className="font-medium">{searchQ ? "Sin resultados" : "No hay rutas creadas"}</p>
                  <p className="text-sm">{searchQ ? "Probá con otro término de búsqueda" : "Creá una nueva ruta para empezar"}</p>
                </div>
              )}
              {routes.map((route) => (
                <div
                  key={route.RouteId}
                  className="grid grid-cols-[1fr_140px_140px_120px_80px_100px_60px] gap-3 px-4 py-3 border-b border-border last:border-b-0 hover:bg-muted/30 transition-colors cursor-pointer items-center"
                  onClick={() => navigate(`/admin/routes/${route.RouteId}/edit`)}
                >
                  {/* Name + status */}
                  <div className="min-w-0">
                    <div className="flex items-center gap-2">
                      <p className="font-semibold text-foreground truncate">{route.Name}</p>
                      <Badge
                        variant={route.IsActive ? "default" : "secondary"}
                        className="text-[10px] px-1.5 py-0 shrink-0"
                      >
                        {route.IsActive ? "Activa" : "Inactiva"}
                      </Badge>
                      {route.IsOptimized && (
                        <Badge className="bg-green-100 text-green-700 border-green-200 text-[10px] px-1.5 py-0 shrink-0" title="Orden de PDVs optimizado">
                          ⚡ Optimizada
                        </Badge>
                      )}
                      {route.RouteType === "campaign" && (
                        <Badge
                          className="bg-sky-100 text-sky-800 border-sky-200 dark:bg-sky-950/50 dark:text-sky-300 text-[10px] px-1.5 py-0 shrink-0"
                          title="Ruta de campaña: temporal, usa PDVs de otras rutas"
                        >
                          Campaña
                        </Badge>
                      )}
                      {route.EndDate && (
                        <Badge
                          variant="outline"
                          className={`text-[10px] px-1.5 py-0 shrink-0 ${route.EndDate < todayStr ? "text-muted-foreground line-through" : ""}`}
                          title={route.EndDate < todayStr ? "Finalizada" : "Fecha de fin"}
                        >
                          {route.EndDate < todayStr ? "Finalizada" : `hasta ${route.EndDate.split("-").reverse().join("/")}`}
                        </Badge>
                      )}
                      {route.IsFocus && (
                        <Badge
                          className="bg-amber-100 text-amber-800 border-amber-200 text-[10px] px-1.5 py-0 shrink-0"
                          title="Ruta foco: define el universo de PDVs para los objetivos de TMR"
                        >
                          Foco
                        </Badge>
                      )}
                    </div>
                    {route.FormId && (
                      <p className="text-xs text-muted-foreground truncate mt-0.5">
                        {forms.find((f) => f.FormId === route.FormId)?.Name ?? ""}
                      </p>
                    )}
                  </div>

                  {/* Trade Marketer — inline dropdown */}
                  <div className="min-w-0" onClick={(e) => e.stopPropagation()}>
                    {canManage ? (
                      <select
                        className="w-full px-2 py-1 text-sm border border-transparent hover:border-border rounded-lg bg-transparent focus:border-[#A48242] focus:ring-1 focus:ring-[#A48242] cursor-pointer"
                        value={route.AssignedUserId ?? ""}
                        onChange={async (e) => {
                          const newUserId = e.target.value ? Number(e.target.value) : null;
                          if (newUserId === null && route.AssignedUserName) {
                            setUnassignRoute(route);
                            return;
                          }
                          try {
                            await routesApi.update(route.RouteId, { AssignedUserId: newUserId });
                            toast.success(newUserId ? "TM reasignado" : "TM desasignado");
                            refetch();
                            if (newUserId) {
                              // Aviso (no restricción): 2 rutas el mismo día están permitidas.
                              routesApi.checkOverlap(route.RouteId).then((o) => {
                                if (o.hasOverlap) {
                                  const name = users.find((u) => u.UserId === newUserId)?.DisplayName ?? "El trade";
                                  toast.warning(`${name} ya tiene otra ruta esos días: ${describeOverlaps(o.overlaps)}`, { duration: 10000 });
                                }
                              }).catch(() => {});
                            }
                          } catch (err) { toast.error(err instanceof Error ? err.message : "Error"); }
                        }}
                      >
                        <option value="">Sin asignar</option>
                        {users.filter((u) => u.IsActive).map((u) => (
                          <option key={u.UserId} value={u.UserId}>{u.DisplayName}</option>
                        ))}
                      </select>
                    ) : (
                      <span className="text-sm text-foreground truncate">
                        {route.AssignedUserName || <span className="text-xs text-destructive">Sin asignar</span>}
                      </span>
                    )}
                  </div>

                  {/* Frequency */}
                  <div className="min-w-0">
                    <div className="flex items-center gap-1.5">
                      <Repeat size={13} className="text-muted-foreground shrink-0" />
                      <span className="text-sm text-foreground truncate">
                        {formatFrequency(route.FrequencyType, route.FrequencyConfig)}
                      </span>
                    </div>
                  </div>

                  {/* Zone */}
                  <div>
                    <span className="text-sm text-foreground">
                      {route.BejermanZone ?? "-"}
                    </span>
                  </div>

                  {/* PDV count */}
                  <div className="text-center">
                    <span className="inline-flex items-center justify-center w-8 h-8 rounded-full bg-[#A48242]/10 text-[#A48242] font-bold text-sm">
                      {route.PdvCount ?? 0}
                    </span>
                  </div>

                  {/* Time */}
                  <div>
                    {route.EstimatedMinutes != null ? (
                      <div className="flex items-center gap-1 text-sm text-foreground">
                        <Clock size={13} className="text-muted-foreground" />
                        {route.EstimatedMinutes} min
                      </div>
                    ) : (
                      <span className="text-xs text-muted-foreground">-</span>
                    )}
                  </div>

                  {/* Actions */}
                  <div className="flex items-center justify-end gap-1">
                    {canDelete && (
                    <button
                      onClick={(e) => { e.stopPropagation(); setDeleteRoute(route); }}
                      className="p-1.5 rounded hover:bg-red-50 text-muted-foreground hover:text-red-600 transition-colors"
                    >
                      <Trash2 size={15} />
                    </button>
                    )}
                    <ChevronRight size={16} className="text-muted-foreground" />
                  </div>
                </div>
              ))}
            </CardContent>
          </Card>

          {/* Pagination */}
          {totalPages > 1 && (
            <div className="flex items-center justify-between flex-wrap gap-2">
              <p className="text-sm text-muted-foreground">
                Página {page} de {totalPages} · {routesTotal} rutas
              </p>
              <div className="flex items-center gap-2">
                <Button variant="outline" size="sm" disabled={page <= 1 || loading} onClick={() => setPage(page - 1)}>
                  Anterior
                </Button>
                <Button variant="outline" size="sm" disabled={page >= totalPages || loading} onClick={() => setPage(page + 1)}>
                  Siguiente
                </Button>
              </div>
            </div>
          )}
        </>
      )}

      {/* Create Modal (la edición vive en /admin/routes/:id/edit) */}
      <Modal
        isOpen={isCreateModalOpen}
        onClose={() => setIsCreateModalOpen(false)}
        title="Nueva Ruta"
        size="lg"
        footer={
          <>
            <Button variant="outline" onClick={() => setIsCreateModalOpen(false)}>
              Cancelar
            </Button>
            <Button
              disabled={saving || !formName.trim()}
              onClick={async () => {
                setSaving(true);
                try {
                  const newRoute = await routesApi.create({
                    Name: formName,
                    ZoneId: formZoneId || undefined,
                    FormId: formFormId || undefined,
                    BejermanZone: formBejermanZone || undefined,
                    EstimatedMinutes: formEstimatedMinutes !== "" ? Number(formEstimatedMinutes) : undefined,
                    IsActive: formIsActive,
                  });
                  toast.success("Ruta creada");
                  setIsCreateModalOpen(false);
                  refetch();
                  navigate(`/admin/routes/${newRoute.RouteId}/edit`);
                } catch (e) {
                  toast.error(e instanceof Error ? e.message : "Error");
                } finally {
                  setSaving(false);
                }
              }}
            >
              {saving ? "Guardando..." : "Guardar Ruta"}
            </Button>
          </>
        }
      >
        <div className="space-y-4">
          <div>
            <label className="block text-sm font-medium text-muted-foreground mb-1">
              Nombre de la Ruta
            </label>
            <Input
              placeholder="Ej: Ruta Norte - Kioscos"
              value={formName}
              onChange={(e) => setFormName(e.target.value)}
            />
          </div>

          <div>
            <label className="block text-sm font-medium text-muted-foreground mb-1">Zona</label>
            <select
              className="w-full px-3 py-2 border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-espert-gold"
              value={formZoneId}
              onChange={(e) =>
                setFormZoneId(e.target.value ? Number(e.target.value) : "")
              }
            >
              <option value="">Sin zona</option>
              {zones.map((z) => (
                <option key={z.ZoneId} value={z.ZoneId}>
                  {z.Name}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label className="block text-sm font-medium text-muted-foreground mb-1">Zona Bejerman</label>
            <select
              className="w-full px-3 py-2 border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-espert-gold"
              value={formBejermanZone}
              onChange={(e) => setFormBejermanZone(e.target.value)}
            >
              <option value="">Sin zona</option>
              {BEJERMAN_ZONES.map((z) => (
                <option key={z} value={z}>
                  {z}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label className="block text-sm font-medium text-muted-foreground mb-1">
              Tiempo estimado (min) — solo Admin
            </label>
            <Input
              type="number"
              placeholder="Ej: 120"
              value={formEstimatedMinutes}
              onChange={(e) =>
                setFormEstimatedMinutes(e.target.value ? Number(e.target.value) : "")
              }
            />
          </div>

          <div>
            <label className="block text-sm font-medium text-muted-foreground mb-1">Formulario</label>
            <select
              className="w-full px-3 py-2 border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-espert-gold"
              value={formFormId}
              onChange={(e) =>
                setFormFormId(e.target.value ? Number(e.target.value) : "")
              }
            >
              <option value="">Sin formulario</option>
              {forms.map((f) => (
                <option key={f.FormId} value={f.FormId}>
                  {f.Name} {f.Channel ? `(${f.Channel})` : ""}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label className="block text-sm font-medium text-muted-foreground mb-1">Estado</label>
            <select
              className="w-full px-3 py-2 border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-espert-gold"
              value={formIsActive ? "active" : "inactive"}
              onChange={(e) => setFormIsActive(e.target.value === "active")}
            >
              <option value="active">Activa</option>
              <option value="inactive">Inactiva</option>
            </select>
          </div>
        </div>
      </Modal>

      {/* Delete Route Confirmation Modal */}
      <Modal
        isOpen={!!deleteRoute}
        onClose={() => setDeleteRoute(null)}
        title="Eliminar ruta"
        size="sm"
        footer={
          <>
            <Button variant="outline" onClick={() => setDeleteRoute(null)}>Cancelar</Button>
            <Button
              variant="destructive"
              disabled={deleting}
              onClick={async () => {
                if (!deleteRoute) return;
                setDeleting(true);
                try {
                  await routesApi.delete(deleteRoute.RouteId);
                  toast.success("Ruta eliminada");
                  setDeleteRoute(null);
                  refetch();
                } catch (err) { toast.error(err instanceof Error ? err.message : "Error"); }
                finally { setDeleting(false); }
              }}
            >
              {deleting ? "Eliminando..." : "Eliminar"}
            </Button>
          </>
        }
      >
        {deleteRoute && (
          <div className="space-y-3">
            <p className="text-sm text-foreground">
              ¿Eliminar la ruta <strong>{deleteRoute.Name}</strong>?
            </p>
            <div className="bg-red-50 rounded-lg p-3 space-y-1 text-sm">
              {deleteRoute.AssignedUserName && (
                <p className="flex items-center gap-2">
                  <User size={14} className="text-red-500" />
                  TM asignado: <strong>{deleteRoute.AssignedUserName}</strong> (se desvincula)
                </p>
              )}
              <p className="flex items-center gap-2">
                <MapPin size={14} className="text-red-500" />
                {deleteRoute.PdvCount ?? 0} PDVs se desvinculan (quedan libres)
              </p>
              <p className="flex items-center gap-2">
                <Calendar size={14} className="text-red-500" />
                Todos los días planificados se eliminan
              </p>
            </div>
            <p className="text-xs text-muted-foreground">
              Los PDVs no se eliminan, solo se desvinculan de esta ruta.
            </p>
          </div>
        )}
      </Modal>

      {/* Unassign TM Confirmation Modal */}
      <Modal
        isOpen={!!unassignRoute}
        onClose={() => setUnassignRoute(null)}
        title="Desasignar Trade Marketer"
        size="sm"
        footer={
          <>
            <Button variant="outline" onClick={() => setUnassignRoute(null)}>Cancelar</Button>
            <Button
              variant="destructive"
              disabled={deleting}
              onClick={async () => {
                if (!unassignRoute) return;
                setDeleting(true);
                try {
                  await routesApi.update(unassignRoute.RouteId, { AssignedUserId: null });
                  toast.success("TM desasignado");
                  setUnassignRoute(null);
                  refetch();
                } catch (err) { toast.error(err instanceof Error ? err.message : "Error"); }
                finally { setDeleting(false); }
              }}
            >
              {deleting ? "Desasignando..." : "Desasignar"}
            </Button>
          </>
        }
      >
        {unassignRoute && (
          <div className="space-y-3">
            <p className="text-sm text-foreground">
              ¿Desasignar a <strong>{unassignRoute.AssignedUserName}</strong> de la ruta <strong>{unassignRoute.Name}</strong>?
            </p>
            <div className="bg-amber-50 rounded-lg p-3 space-y-1 text-sm">
              <p className="flex items-center gap-2">
                <UserX size={14} className="text-amber-600" />
                Se eliminan todos los días planificados futuros
              </p>
              <p className="flex items-center gap-2">
                <MapPin size={14} className="text-amber-600" />
                {unassignRoute.PdvCount ?? 0} PDVs quedan libres (sin asignar)
              </p>
            </div>
          </div>
        )}
      </Modal>
      </>)}
    </div>
  );
}
