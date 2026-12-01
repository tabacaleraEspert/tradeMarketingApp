import { useState, useMemo, useEffect, useRef } from "react";
import { Card, CardContent } from "../../components/ui/card";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { StatusChip } from "../../components/ui/status-chip";
import { Badge } from "../../components/ui/badge";
import { Modal, ConfirmModal } from "../../components/ui/modal";
import { Switch } from "../../components/ui/switch";
import {
  Plus,
  MapPin,
  Phone,
  Edit,
  Trash2,
  CheckCircle,
  XCircle,
  Map as MapIcon,
  List,
  ChevronDown,
  ChevronUp,
  Filter,
  User,
  Clock,
  Eye,
  Navigation,
  BarChart3,
  ArrowRightLeft,
  Store,
} from "lucide-react";
import { useZones, useDistributors, useChannels, useSubChannels, useChains, useUsers, usePaginated, pdvsApi, distributorsApi, reportsApi, type AdminPdv } from "@/lib/api";
import { Settings } from "lucide-react";
import { api } from "@/lib/api/client";
import { SearchInput } from "../../components/ui/search-input";
import { PaginationBar } from "../../components/ui/pagination-bar";
import { GpsCaptureButton } from "../../components/GpsCaptureButton";
import { LocationMap } from "../../components/LocationMap";
import { AddressAutocomplete, type AddressResult } from "../../components/AddressAutocomplete";
import { PdvMapView } from "../../components/PdvMapView";
import { toast } from "sonner";
import { Checkbox } from "../../components/ui/checkbox";
import { getCurrentUser } from "../../lib/auth";
import { PortfolioTransferModal } from "./PortfolioTransferModal";
import { PdvRouteModal } from "./PdvRouteModal";
import { ChainSelect } from "../../components/ChainSelect";
import { chainCreateFields, chainFieldFor, chainSelectionError, chainUpdateFields, type LoadedClassification } from "@/lib/chains";

interface POSData {
  id: string;
  name: string;
  address: string;
  channel: string;
  distributor: string;
  contact: string;
  phone: string;
  zone: string;
  status: "active" | "pending-approval" | "inactive";
  compliance: number;
  lastVisit: string;
  tradeMarketer: string;
  visitCount: number;
  hasCoords: boolean;
  worksEspert: boolean | null;
  sellsLoose: boolean | null;
  chainName: string | null;
  chainKind: string | null;
  isKeyAccount: boolean;
}

type PdvAnalytics = Awaited<ReturnType<typeof reportsApi.pdvAnalytics>>;

function PdvAnalyticsView({ analytics, loading }: { analytics: PdvAnalytics | null; loading: boolean }) {
  if (loading) return <div className="py-12 text-center text-muted-foreground">Cargando analytics...</div>;
  if (!analytics) return <div className="py-12 text-center text-muted-foreground">Sin datos</div>;

  return (
    <div className="space-y-6">
      <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
        <Card className="bg-[#A48242]/10 border-[#A48242]/30"><CardContent className="p-4 text-center">
          <MapPin size={24} className="mx-auto text-[#A48242] mb-1" />
          <p className="text-2xl font-bold">{analytics.total}</p><p className="text-xs text-[#A48242]">PDVs totales</p>
        </CardContent></Card>
        <Card className="bg-green-50 border-green-200"><CardContent className="p-4 text-center">
          <CheckCircle size={24} className="mx-auto text-green-600 mb-1" />
          <p className="text-2xl font-bold text-green-900">{analytics.active}</p><p className="text-xs text-green-600">Activos</p>
        </CardContent></Card>
        <Card className="bg-blue-50 border-blue-200"><CardContent className="p-4 text-center">
          <Eye size={24} className="mx-auto text-blue-600 mb-1" />
          <p className="text-2xl font-bold text-blue-900">{analytics.visited30d}</p><p className="text-xs text-blue-600">Visitados (30d)</p>
        </CardContent></Card>
        <Card className="bg-red-50 border-red-200"><CardContent className="p-4 text-center">
          <XCircle size={24} className="mx-auto text-red-500 mb-1" />
          <p className="text-2xl font-bold text-red-900">{analytics.neverVisited}</p><p className="text-xs text-red-500">Nunca visitados</p>
        </CardContent></Card>
      </div>

      <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
        <Card><CardContent className="p-3 text-center">
          <p className="text-lg font-bold">{analytics.assigned}</p><p className="text-[10px] text-muted-foreground">Con TM asignado</p>
        </CardContent></Card>
        <Card><CardContent className="p-3 text-center">
          <p className="text-lg font-bold">{analytics.withCoords}</p><p className="text-[10px] text-muted-foreground">Con coordenadas</p>
        </CardContent></Card>
        <Card><CardContent className="p-3 text-center">
          <p className="text-lg font-bold">{analytics.inactive}</p><p className="text-[10px] text-muted-foreground">Inactivos</p>
        </CardContent></Card>
        <Card><CardContent className="p-3 text-center">
          <p className="text-lg font-bold">{analytics.total > 0 ? Math.round(analytics.visited30d / analytics.active * 100) : 0}%</p><p className="text-[10px] text-muted-foreground">Cobertura 30d</p>
        </CardContent></Card>
      </div>

      <div className="grid md:grid-cols-3 gap-4">
        {analytics.byChannel.length > 0 && (
          <Card><CardContent className="p-4">
            <h3 className="text-sm font-bold text-muted-foreground uppercase mb-3">Por canal</h3>
            {analytics.byChannel.map((c) => (
              <div key={c.channel} className="flex justify-between py-1.5 border-b border-border last:border-0">
                <span className="text-sm truncate">{c.channel}</span><Badge variant="secondary">{c.count}</Badge>
              </div>
            ))}
          </CardContent></Card>
        )}
        {analytics.byZone.length > 0 && (
          <Card><CardContent className="p-4">
            <h3 className="text-sm font-bold text-muted-foreground uppercase mb-3">Por zona</h3>
            {analytics.byZone.map((z) => (
              <div key={z.zone} className="flex justify-between py-1.5 border-b border-border last:border-0">
                <span className="text-sm truncate">{z.zone}</span><Badge variant="secondary">{z.count}</Badge>
              </div>
            ))}
          </CardContent></Card>
        )}
        {analytics.byCategory.length > 0 && (
          <Card><CardContent className="p-4">
            <h3 className="text-sm font-bold text-muted-foreground uppercase mb-3">Por categoria (volumen)</h3>
            {analytics.byCategory.map((c) => (
              <div key={c.category} className="flex justify-between py-1.5 border-b border-border last:border-0">
                <span className="text-sm truncate">{c.category}</span><Badge variant="secondary">{c.count}</Badge>
              </div>
            ))}
          </CardContent></Card>
        )}
      </div>
    </div>
  );
}

export function POSManagement() {
  const [posActiveTab, setPosActiveTab] = useState<"data" | "config">("data");
  const [pdvAnalytics, setPdvAnalytics] = useState<PdvAnalytics | null>(null);
  const [pdvAnalyticsLoading, setPdvAnalyticsLoading] = useState(false);

  useEffect(() => {
    setPdvAnalyticsLoading(true);
    reportsApi.pdvAnalytics().then(setPdvAnalytics).catch(() => {}).finally(() => setPdvAnalyticsLoading(false));
  }, []);

  const [selectedChannel, setSelectedChannel] = useState<string>("all"); // ChannelId como string
  const [selectedZoneId, setSelectedZoneId] = useState<number | undefined>();
  const [isCreateModalOpen, setIsCreateModalOpen] = useState(false);
  const [selectedPOS, setSelectedPOS] = useState<POSData | null>(null);
  interface ContactFormData {
    ContactName: string;
    ContactPhone: string;
    ContactRole: string;
    DecisionPower: string;
    Birthday: string;
  }
  const emptyContact = (): ContactFormData => ({
    ContactName: "",
    ContactPhone: "",
    ContactRole: "",
    DecisionPower: "",
    Birthday: "",
  });

  const [formData, setFormData] = useState({
    name: "",
    channelId: "" as number | "",
    subChannelId: "" as number | "",
    address: "",
    city: "",
    contacts: [emptyContact()] as ContactFormData[],
    zoneId: "" as number | "",
    distributorIds: [] as number[],
    isActive: true,
    lat: null as number | null,
    lon: null as number | null,
    worksEspert: null as boolean | null,
    sellsLoose: null as boolean | null,
  });
  const [saving, setSaving] = useState(false);
  const [togglingId, setTogglingId] = useState<string | null>(null);
  const [viewMode, setViewMode] = useState<"list" | "map">("list");
  const [allMapData, setAllMapData] = useState<any[]>([]);
  const [mapLoading, setMapLoading] = useState(false);
  const [editingLocationId, setEditingLocationId] = useState<number | null>(null);
  const [locationAddress, setLocationAddress] = useState("");
  const [locationCoords, setLocationCoords] = useState<{ lat: number; lon: number } | null>(null);
  const [savingLocation, setSavingLocation] = useState(false);
  const [creatingDistributor, setCreatingDistributor] = useState(false);
  const [newDistributorName, setNewDistributorName] = useState("");
  const [newDistributorPhone, setNewDistributorPhone] = useState("");
  const [newDistributorType, setNewDistributorType] = useState("");
  const [newDistributorSource, setNewDistributorSource] = useState("");
  const [savingDistributor, setSavingDistributor] = useState(false);

  // Advanced filters
  const [showAdvancedFilters, setShowAdvancedFilters] = useState(false);
  const [selectedTradeMarketer, setSelectedTradeMarketer] = useState<string>("all"); // UserId como string | "unassigned"
  const [selectedDaysSinceVisit, setSelectedDaysSinceVisit] = useState<string>("all");
  const [selectedStatus, setSelectedStatus] = useState<string>("all");
  const [selectedLocation, setSelectedLocation] = useState<string>("all");
  const [selectedVisitFrequency, setSelectedVisitFrequency] = useState<string>("all");
  const [selectedDistributorFilter, setSelectedDistributorFilter] = useState<string>("all");
  const [selectedRouteFilter, setSelectedRouteFilter] = useState<string>("all");
  // Perfil comercial: all | si | no | nd (sin dato)
  const [selectedEspertFilter, setSelectedEspertFilter] = useState<string>("all");
  const [selectedSueltosFilter, setSelectedSueltosFilter] = useState<string>("all");
  // Cadena: all | <ChainId> | missing (canal que exige cadena y no la tiene)
  const [selectedChain, setSelectedChain] = useState<string>("all");
  const [onlyKeyAccounts, setOnlyKeyAccounts] = useState(false);

  // Lista paginada server-side (/pdvs/admin-list): baja UNA página de 50, no
  // los ~7000 PDVs. Todos los filtros de la vista viajan como query params.
  const {
    items: pdvs,
    total,
    page,
    totalPages,
    loading,
    q: searchTerm,
    setQ: setSearchTerm,
    setFilters,
    setPage,
    refetch,
  } = usePaginated<AdminPdv>({ endpoint: "/pdvs/admin-list", pageSize: 50 });

  // Estado de filtros UI → query params del endpoint (resetea a página 1)
  const filterParams = useMemo(() => ({
      zone_id: selectedZoneId,
      channel_id: selectedChannel !== "all" ? Number(selectedChannel) : undefined,
      is_active: selectedStatus !== "all" ? selectedStatus === "active" : undefined,
      assigned_user_id:
        selectedTradeMarketer !== "all" && selectedTradeMarketer !== "unassigned"
          ? Number(selectedTradeMarketer)
          : undefined,
      unassigned: selectedTradeMarketer === "unassigned" ? true : undefined,
      distributor_id:
        selectedDistributorFilter !== "all" && selectedDistributorFilter !== "none"
          ? Number(selectedDistributorFilter)
          : undefined,
      no_distributor: selectedDistributorFilter === "none" ? true : undefined,
      has_coords: selectedLocation !== "all" ? selectedLocation === "with" : undefined,
      has_route: selectedRouteFilter !== "all" ? selectedRouteFilter === "with" : undefined,
      days_since_visit:
        selectedDaysSinceVisit !== "all"
          ? (selectedDaysSinceVisit === "60+" ? "60plus" : selectedDaysSinceVisit)
          : undefined,
      visit_freq:
        selectedVisitFrequency !== "all"
          ? (selectedVisitFrequency === "20+" ? "20plus" : selectedVisitFrequency)
          : undefined,
      works_espert: selectedEspertFilter !== "all" ? selectedEspertFilter : undefined,
      sells_loose: selectedSueltosFilter !== "all" ? selectedSueltosFilter : undefined,
      chain_id: selectedChain !== "all" && selectedChain !== "missing" ? Number(selectedChain) : undefined,
      missing_chain: selectedChain === "missing" ? true : undefined,
      key_account: onlyKeyAccounts ? true : undefined,
  }), [
    selectedChain, onlyKeyAccounts,
    selectedZoneId, selectedChannel, selectedStatus, selectedTradeMarketer,
    selectedDistributorFilter, selectedLocation, selectedRouteFilter,
    selectedDaysSinceVisit, selectedVisitFrequency, selectedEspertFilter, selectedSueltosFilter,
  ]);
  useEffect(() => {
    setFilters(filterParams);
  }, [setFilters, filterParams]);

  // Traspaso masivo entre trades (solo admin): selección múltiple de PDVs
  const isAdmin = getCurrentUser().role === "admin";
  const [selectedIds, setSelectedIds] = useState<Set<number>>(new Set());
  const [transferIds, setTransferIds] = useState<number[] | null | undefined>(undefined); // undefined = cerrado, null = cartera completa
  const [selectingAll, setSelectingAll] = useState(false);
  const [routePdv, setRoutePdv] = useState<{ id: number; name: string; routeId: number | null; routeName: string | null; routeIsCampaign?: boolean } | null>(null);
  const toggleSelected = (id: number, on: boolean) =>
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (on) next.add(id);
      else next.delete(id);
      return next;
    });
  const selectPage = () =>
    setSelectedIds((prev) => new Set([...prev, ...pdvs.map((p) => p.PdvId)]));
  const selectAllFiltered = async () => {
    setSelectingAll(true);
    try {
      const r = await api.get<{ ids: number[]; truncated: boolean }>("/pdvs/admin-ids", { ...filterParams, q: searchTerm || undefined });
      setSelectedIds(new Set(r.ids));
      if (r.truncated) toast.warning(`Se seleccionaron los primeros ${r.ids.length} PDVs; afiná los filtros para el resto`);
    } catch (e: any) {
      toast.error(e?.message || "No se pudo seleccionar");
    } finally {
      setSelectingAll(false);
    }
  };

  const { data: zones } = useZones();
  const { data: distributors, refetch: refetchDistributors } = useDistributors();
  const { data: channels } = useChannels();
  const { data: subchannels } = useSubChannels(formData.channelId || null);
  const { data: chains } = useChains();
  // Clasificación con la que se abrió el modal de edición (solo viaja lo que cambie)
  const loadedClassRef = useRef<(LoadedClassification & { ChainName?: string | null }) | null>(null);
  const chainField = chainFieldFor(
    chains,
    formData.channelId,
    subchannels.find((s) => s.SubChannelId === Number(formData.subChannelId))?.Name,
  );
  // Cadena/bandera actual del PDV en edición: se muestra en el selector aunque esté inactiva
  const loadedForSelect = selectedPOS ? loadedClassRef.current : null;
  const currentChainOption =
    loadedForSelect?.ChainId && loadedForSelect.ChainName
      ? { ChainId: loadedForSelect.ChainId, Name: loadedForSelect.ChainName }
      : null;
  // Opciones del filtro de cadena (acotadas al canal elegido, si hay)
  const chainFilterOptions = useMemo(
    () =>
      chains
        .filter((c) => selectedChannel === "all" || c.ChannelId === Number(selectedChannel))
        .sort((a, b) => a.Name.localeCompare(b.Name, "es", { numeric: true })),
    [chains, selectedChannel]
  );
  const { data: users } = useUsers();

  // Datos del mapa (/reports/pdv-map, todos los pins): solo cuando la vista
  // Mapa está activa — antes cargaba siempre al montar.
  const [mapRefreshKey, setMapRefreshKey] = useState(0);
  useEffect(() => {
    if (viewMode !== "map") return;
    setMapLoading(true);
    api.get<any[]>("/reports/pdv-map", selectedZoneId ? { zone_id: selectedZoneId } : undefined)
      .then(setAllMapData)
      .catch(() => toast.error("Error al cargar datos del mapa"))
      .finally(() => setMapLoading(false));
  }, [viewMode, selectedZoneId, mapRefreshKey]);

  const tradeMarketers = useMemo(() => {
    return users
      .filter((u) => u.IsActive)
      .map((u) => ({ id: u.UserId, name: u.DisplayName }))
      .sort((a, b) => a.name.localeCompare(b.name));
  }, [users]);

  // Count active advanced filters
  const activeFilterCount = useMemo(() => {
    let count = 0;
    if (selectedTradeMarketer !== "all") count++;
    if (selectedDaysSinceVisit !== "all") count++;
    if (selectedStatus !== "all") count++;
    if (selectedLocation !== "all") count++;
    if (selectedVisitFrequency !== "all") count++;
    if (selectedDistributorFilter !== "all") count++;
    if (selectedRouteFilter !== "all") count++;
    if (selectedEspertFilter !== "all") count++;
    if (selectedSueltosFilter !== "all") count++;
    if (selectedChain !== "all") count++;
    if (onlyKeyAccounts) count++;
    return count;
  }, [selectedChain, onlyKeyAccounts, selectedTradeMarketer, selectedDaysSinceVisit, selectedStatus, selectedLocation, selectedVisitFrequency, selectedDistributorFilter, selectedRouteFilter, selectedEspertFilter, selectedSueltosFilter]);

  const clearAdvancedFilters = () => {
    setSelectedTradeMarketer("all");
    setSelectedDaysSinceVisit("all");
    setSelectedStatus("all");
    setSelectedLocation("all");
    setSelectedVisitFrequency("all");
    setSelectedDistributorFilter("all");
    setSelectedRouteFilter("all");
    setSelectedEspertFilter("all");
    setSelectedSueltosFilter("all");
    setSelectedChain("all");
    setOnlyKeyAccounts(false);
  };

  // Filtro client-side SOLO para el mapa (necesita todos los pins a la vez;
  // la lista usa filtros server-side vía /pdvs/admin-list)
  const mapData = useMemo(() => {
    return allMapData.filter((p) => {
      const matchesSearch =
        !searchTerm ||
        p.name.toLowerCase().includes(searchTerm.toLowerCase()) ||
        (p.address && p.address.toLowerCase().includes(searchTerm.toLowerCase()));
      const matchesChannel = selectedChannel === "all" || p.channelId === Number(selectedChannel);

      // Trade marketer — usa assignedTmId (PDV.AssignedUserId, consistente
      // con el dropdown del card), no la asignación route-based
      let matchesTM = true;
      if (selectedTradeMarketer !== "all") {
        if (selectedTradeMarketer === "unassigned") {
          matchesTM = p.assignedTmId == null;
        } else {
          matchesTM = p.assignedTmId === Number(selectedTradeMarketer);
        }
      }

      // Days since last visit
      let matchesDays = true;
      if (selectedDaysSinceVisit !== "all") {
        const daysSince = p.lastVisit
          ? Math.floor((Date.now() - new Date(p.lastVisit).getTime()) / (1000 * 60 * 60 * 24))
          : Infinity;
        switch (selectedDaysSinceVisit) {
          case "7": matchesDays = daysSince <= 7; break;
          case "14": matchesDays = daysSince > 7 && daysSince <= 14; break;
          case "30": matchesDays = daysSince > 14 && daysSince <= 30; break;
          case "60": matchesDays = daysSince > 30 && daysSince <= 60; break;
          case "60+": matchesDays = daysSince > 60; break;
          case "never": matchesDays = daysSince === Infinity; break;
        }
      }

      // Location
      let matchesLoc = true;
      if (selectedLocation !== "all") {
        matchesLoc = selectedLocation === "with" ? p.hasCoords : !p.hasCoords;
      }

      // Visit frequency
      let matchesFreq = true;
      if (selectedVisitFrequency !== "all") {
        const c = p.visitCount ?? 0;
        switch (selectedVisitFrequency) {
          case "0": matchesFreq = c === 0; break;
          case "1-5": matchesFreq = c >= 1 && c <= 5; break;
          case "6-20": matchesFreq = c >= 6 && c <= 20; break;
          case "20+": matchesFreq = c > 20; break;
        }
      }

      // Route assignment
      let matchesRoute = true;
      if (selectedRouteFilter !== "all") {
        const hr = p.hasRoute ?? false;
        matchesRoute = selectedRouteFilter === "with" ? hr : !hr;
      }

      return matchesSearch && matchesChannel && matchesTM && matchesDays && matchesLoc && matchesFreq && matchesRoute;
    });
  }, [allMapData, searchTerm, selectedChannel, selectedTradeMarketer, selectedDaysSinceVisit, selectedLocation, selectedVisitFrequency, selectedRouteFilter]);

  const pdvsWithCoords = useMemo(() => mapData.filter((p: any) => p.hasCoords), [mapData]);
  const pdvsWithoutCoords = useMemo(() => mapData.filter((p: any) => !p.hasCoords), [mapData]);

  const zoneMap = useMemo(() => new Map(zones.map((z) => [z.ZoneId, z.Name])), [zones]);
  const distributorMap = useMemo(
    () => new Map(distributors.map((d) => [d.DistributorId, d.Name])),
    [distributors]
  );

  // La página ya viene filtrada y enriquecida del server — acá solo se mapea al shape del card
  const filteredPOS: POSData[] = useMemo(
    () =>
      pdvs.map((p) => ({
        id: String(p.PdvId),
        name: p.Name,
        address: p.Address || p.City || "-",
        channel: p.ChannelName || p.Channel || "-",
        distributor: p.Distributors && p.Distributors.length > 0
          ? p.Distributors.map((d) => d.Name).join(", ")
          : p.DistributorId ? distributorMap.get(p.DistributorId) || `#${p.DistributorId}` : "-",
        contact: p.ContactName || "-",
        phone: p.ContactPhone || "-",
        zone: p.ZoneId ? zoneMap.get(p.ZoneId) || `#${p.ZoneId}` : "-",
        status: (p.IsActive ? "active" : "inactive") as POSData["status"],
        compliance: 0,
        lastVisit: p.LastVisit || "-",
        tradeMarketer: p.TradeMarketerName ?? "Sin asignar",
        visitCount: p.VisitCount,
        hasCoords: p.HasCoords,
        worksEspert: p.WorksEspertProducts ?? null,
        chainName: p.ChainName ?? null,
        chainKind: p.ChainKind ?? null,
        isKeyAccount: !!p.IsKeyAccount,
        sellsLoose: p.SellsLooseCigarettes ?? null,
      })),
    [pdvs, zoneMap, distributorMap]
  );

  const getStatusChipType = (status: string) => {
    switch (status) {
      case "active":
        return "completed";
      case "pending-approval":
        return "pending";
      case "inactive":
        return "alert";
      default:
        return "pending";
    }
  };

  const [deletingPdvId, setDeletingPdvId] = useState<string | null>(null);

  const handleHardDelete = async () => {
    if (!deletingPdvId) return;
    try {
      await pdvsApi.delete(Number(deletingPdvId));
      toast.success("PDV eliminado permanentemente");
      refetch();
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "Error al eliminar");
    } finally {
      setDeletingPdvId(null);
    }
  };

  const handleToggleActive = async (posId: string, currentActive: boolean) => {
    setTogglingId(posId);
    try {
      await pdvsApi.update(Number(posId), { IsActive: !currentActive });
      toast.success(!currentActive ? "PDV activado" : "PDV desactivado");
      refetch();
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "Error al actualizar");
    } finally {
      setTogglingId(null);
    }
  };

  const openModal = (pos?: POSData) => {
    loadedClassRef.current = null;
    if (pos) {
      setSelectedPOS(pos);
      const pdv = pdvs.find((p) => String(p.PdvId) === pos.id);
      loadedClassRef.current = pdv
        ? { ChannelId: pdv.ChannelId, SubChannelId: pdv.SubChannelId, ChainId: pdv.ChainId, ChainName: pdv.ChainName }
        : null;
      const existingContacts: ContactFormData[] =
        pdv?.Contacts && pdv.Contacts.length > 0
          ? pdv.Contacts.map((c) => ({
              ContactName: c.ContactName || "",
              ContactPhone: c.ContactPhone || "",
              ContactRole: c.ContactRole || "",
              DecisionPower: c.DecisionPower || "",
              Birthday: c.Birthday || "",
            }))
          : [emptyContact()];
      const distIds = pdv?.Distributors && pdv.Distributors.length > 0
        ? pdv.Distributors.map((d) => d.DistributorId)
        : pdv?.DistributorId ? [pdv.DistributorId] : [];
      setFormData({
        name: pos.name,
        channelId: pdv?.ChannelId ?? "",
        subChannelId: pdv?.SubChannelId ?? "",
        chainId: pdv?.ChainId ?? "",
        address: pos.address,
        city: pdv?.City || "",
        contacts: existingContacts,
        zoneId: pdv?.ZoneId ?? "",
        distributorIds: distIds,
        isActive: pos.status === "active",
        lat: pdv?.Lat != null ? Number(pdv.Lat) : null,
        lon: pdv?.Lon != null ? Number(pdv.Lon) : null,
        worksEspert: pdv?.WorksEspertProducts ?? null,
        sellsLoose: pdv?.SellsLooseCigarettes ?? null,
      });
    } else {
      setSelectedPOS(null);
      setFormData({
        name: "",
        channelId: "",
        subChannelId: "",
        chainId: "",
        address: "",
        city: "",
        contacts: [emptyContact()],
        zoneId: "",
        distributorIds: [],
        isActive: true,
        lat: null,
        lon: null,
        worksEspert: null,
        sellsLoose: null,
      });
    }
  };

  const handleSave = async () => {
    if (!formData.name || !formData.channelId) {
      toast.error("Nombre y canal son obligatorios");
      return;
    }
    const loadedClass = selectedPOS ? loadedClassRef.current : null;
    // PDV viejo que ya estaba en el canal sin cadena: no se bloquea (el server tampoco)
    const legacyNoChain = !!loadedClass && !loadedClass.ChainId && loadedClass.ChannelId === Number(formData.channelId);
    const chainError = chainSelectionError(chainField.mode, formData.chainId, legacyNoChain);
    if (chainError) {
      toast.error(chainError);
      return;
    }
    setSaving(true);
    try {
      const validContacts = formData.contacts
        .filter((c) => c.ContactName.trim())
        .map((c) => ({
          ContactName: c.ContactName.trim(),
          ContactPhone: c.ContactPhone || undefined,
          ContactRole: c.ContactRole || undefined,
          DecisionPower: c.DecisionPower || undefined,
          Birthday: c.Birthday || undefined,
        }));
      const payload = {
        Name: formData.name,
        Address: formData.address || undefined,
        City: formData.city || undefined,
        ZoneId: formData.zoneId ? Number(formData.zoneId) : undefined,
        DistributorIds: formData.distributorIds.length > 0 ? formData.distributorIds : [],
        IsActive: formData.isActive,
        Lat: formData.lat ?? undefined,
        Lon: formData.lon ?? undefined,
        // null = "sin dato" (se manda explícito para poder limpiar en edición)
        WorksEspertProducts: formData.worksEspert,
        SellsLooseCigarettes: formData.sellsLoose,
        Contacts: validContacts.length > 0 ? validContacts : undefined,
      };
      if (selectedPOS) {
        await pdvsApi.update(Number(selectedPOS.id), {
          ...payload,
          // Canal / subcanal / cadena: solo lo que cambió respecto de lo cargado
          ...chainUpdateFields(chainField.mode, formData, loadedClass, chains.length > 0),
        });
        toast.success("PDV actualizado");
      } else {
        await pdvsApi.create({
          ...payload,
          ChannelId: Number(formData.channelId),
          ...chainCreateFields(chainField.mode, formData.chainId, formData.subChannelId),
        });
        toast.success("PDV creado");
      }
      setIsCreateModalOpen(false);
      setSelectedPOS(null);
      refetch();
      setMapRefreshKey((k) => k + 1);
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "Error al guardar");
    } finally {
      setSaving(false);
    }
  };

  const handleSaveLocation = async (pdvId: number) => {
    if (!locationCoords) {
      toast.error("Selecciona una dirección del autocompletado");
      return;
    }
    setSavingLocation(true);
    try {
      await pdvsApi.update(pdvId, {
        Lat: locationCoords.lat,
        Lon: locationCoords.lon,
        Address: locationAddress || undefined,
      });
      toast.success("Ubicación actualizada");
      setEditingLocationId(null);
      setLocationAddress("");
      setLocationCoords(null);
      setMapRefreshKey((k) => k + 1);
      refetch();
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "Error al guardar ubicación");
    } finally {
      setSavingLocation(false);
    }
  };

  const getStatusLabel = (status: string) => {
    switch (status) {
      case "active":
        return "Activo";
      case "pending-approval":
        return "Pendiente Aprobación";
      case "inactive":
        return "Inactivo";
      default:
        return status;
    }
  };

  return (
    <div className="space-y-6">
      {/* Page Header with Tabs */}
      <div className="flex items-center justify-between flex-wrap gap-4">
        <div>
          <h1 className="text-3xl font-bold text-foreground mb-1">Gestion de PDV</h1>
          <p className="text-muted-foreground">{posActiveTab === "data" ? "Analytics y distribucion de puntos de venta" : "Administrar puntos de venta"}</p>
        </div>
        <div className="flex items-center gap-2 bg-muted rounded-lg p-1">
          <button onClick={() => setPosActiveTab("data")} className={`flex items-center gap-1.5 px-4 py-2 rounded-md text-sm font-medium transition-colors ${posActiveTab === "data" ? "bg-background shadow text-foreground" : "text-muted-foreground hover:text-foreground"}`}>
            <BarChart3 size={16} /> Datos
          </button>
          <button onClick={() => setPosActiveTab("config")} className={`flex items-center gap-1.5 px-4 py-2 rounded-md text-sm font-medium transition-colors ${posActiveTab === "config" ? "bg-background shadow text-foreground" : "text-muted-foreground hover:text-foreground"}`}>
            <Settings size={16} /> Gestion
          </button>
        </div>
      </div>

      {posActiveTab === "data" ? (
        <PdvAnalyticsView analytics={pdvAnalytics} loading={pdvAnalyticsLoading} />
      ) : (<>
      {/* Original config content */}
      <div className="flex items-center justify-between">
        <div />
        <div className="flex items-center gap-2">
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
          </div>
          {isAdmin && (
            <Button variant="outline" onClick={() => setTransferIds(null)} className="gap-2">
              <ArrowRightLeft size={16} />
              Traspasar cartera
            </Button>
          )}
          <Button onClick={() => { setIsCreateModalOpen(true); openModal(); }} className="gap-2">
            <Plus size={20} />
            Nuevo PDV
          </Button>
        </div>
      </div>

      {/* Filters */}
      <Card>
        <CardContent className="p-4 space-y-4">
          {/* Primary filters */}
          <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
            {/* Search (server-side, debounced por usePaginated) */}
            <SearchInput
              value={searchTerm}
              onChange={setSearchTerm}
              placeholder="Buscar por nombre, dirección o código..."
            />

            {/* Channel Filter */}
            <div>
              <select
                value={selectedChannel}
                onChange={(e) => setSelectedChannel(e.target.value)}
                className="w-full px-3 py-2 border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-espert-gold"
              >
                <option value="all">Todos los canales</option>
                {channels.map((ch) => (
                  <option key={ch.ChannelId} value={String(ch.ChannelId)}>
                    {ch.Name}
                  </option>
                ))}
              </select>
            </div>

            {/* Zone Filter */}
            <div>
              <select
                value={selectedZoneId ?? "all"}
                onChange={(e) =>
                  setSelectedZoneId(e.target.value === "all" ? undefined : Number(e.target.value))
                }
                className="w-full px-3 py-2 border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-espert-gold"
              >
                <option value="all">Todas las zonas</option>
                {zones.map((zone) => (
                  <option key={zone.ZoneId} value={zone.ZoneId}>
                    {zone.Name}
                  </option>
                ))}
              </select>
            </div>
          </div>

          {/* Advanced filters toggle */}
          <div className="flex items-center justify-between">
            <button
              onClick={() => setShowAdvancedFilters(!showAdvancedFilters)}
              className="flex items-center gap-2 text-sm font-medium text-muted-foreground hover:text-foreground transition-colors"
            >
              <Filter size={16} />
              Filtros avanzados
              {activeFilterCount > 0 && (
                <Badge className="bg-[#A48242] text-white text-xs px-1.5 py-0">{activeFilterCount}</Badge>
              )}
              {showAdvancedFilters ? <ChevronUp size={16} /> : <ChevronDown size={16} />}
            </button>
            {activeFilterCount > 0 && (
              <button
                onClick={clearAdvancedFilters}
                className="text-xs text-destructive hover:underline"
              >
                Limpiar filtros
              </button>
            )}
          </div>

          {/* Advanced filters panel */}
          {showAdvancedFilters && (
            <div className="grid grid-cols-1 md:grid-cols-3 lg:grid-cols-6 gap-4 pt-3 border-t border-border">
              {/* Cadena / key accounts */}
              <div>
                <label className="flex items-center gap-1.5 text-xs font-medium text-muted-foreground mb-1.5">
                  <Store size={13} />
                  Cadena
                </label>
                <select
                  value={selectedChain}
                  onChange={(e) => setSelectedChain(e.target.value)}
                  className="w-full px-3 py-2 text-sm border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-espert-gold"
                  data-testid="filter-chain"
                >
                  <option value="all">Todas</option>
                  <option value="missing">Sin cadena (pendientes)</option>
                  {chainFilterOptions.map((c) => (
                    <option key={c.ChainId} value={String(c.ChainId)}>
                      {c.Name}{c.IsKeyAccount ? " ★" : ""}
                    </option>
                  ))}
                </select>
                <label className="flex items-center gap-1.5 text-xs text-muted-foreground mt-2 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={onlyKeyAccounts}
                    onChange={(e) => setOnlyKeyAccounts(e.target.checked)}
                    data-testid="filter-key-accounts"
                  />
                  Solo key accounts
                </label>
              </div>
              {/* Trade Marketer */}
              <div>
                <label className="flex items-center gap-1.5 text-xs font-medium text-muted-foreground mb-1.5">
                  <User size={13} />
                  Trade Marketer
                </label>
                <select
                  value={selectedTradeMarketer}
                  onChange={(e) => setSelectedTradeMarketer(e.target.value)}
                  className="w-full px-3 py-2 text-sm border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-espert-gold"
                >
                  <option value="all">Todos</option>
                  <option value="unassigned">Sin asignar</option>
                  {tradeMarketers.map((tm) => (
                    <option key={tm.id} value={String(tm.id)}>{tm.name}</option>
                  ))}
                </select>
              </div>

              {/* Days since last visit */}
              <div>
                <label className="flex items-center gap-1.5 text-xs font-medium text-muted-foreground mb-1.5">
                  <Clock size={13} />
                  Última visita
                </label>
                <select
                  value={selectedDaysSinceVisit}
                  onChange={(e) => setSelectedDaysSinceVisit(e.target.value)}
                  className="w-full px-3 py-2 text-sm border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-espert-gold"
                >
                  <option value="all">Cualquiera</option>
                  <option value="7">Últimos 7 días</option>
                  <option value="14">8 - 14 días</option>
                  <option value="30">15 - 30 días</option>
                  <option value="60">31 - 60 días</option>
                  <option value="60+">Más de 60 días</option>
                  <option value="never">Nunca visitado</option>
                </select>
              </div>

              {/* Status */}
              <div>
                <label className="flex items-center gap-1.5 text-xs font-medium text-muted-foreground mb-1.5">
                  <Eye size={13} />
                  Estado
                </label>
                <select
                  value={selectedStatus}
                  onChange={(e) => setSelectedStatus(e.target.value)}
                  className="w-full px-3 py-2 text-sm border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-espert-gold"
                >
                  <option value="all">Todos</option>
                  <option value="active">Activos</option>
                  <option value="inactive">Inactivos</option>
                </select>
              </div>

              {/* GPS Location */}
              <div>
                <label className="flex items-center gap-1.5 text-xs font-medium text-muted-foreground mb-1.5">
                  <Navigation size={13} />
                  Ubicación GPS
                </label>
                <select
                  value={selectedLocation}
                  onChange={(e) => setSelectedLocation(e.target.value)}
                  className="w-full px-3 py-2 text-sm border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-espert-gold"
                >
                  <option value="all">Todos</option>
                  <option value="with">Con ubicación</option>
                  <option value="without">Sin ubicación</option>
                </select>
              </div>

              {/* Visit Frequency */}
              <div>
                <label className="flex items-center gap-1.5 text-xs font-medium text-muted-foreground mb-1.5">
                  <BarChart3 size={13} />
                  Frecuencia visitas
                </label>
                <select
                  value={selectedVisitFrequency}
                  onChange={(e) => setSelectedVisitFrequency(e.target.value)}
                  className="w-full px-3 py-2 text-sm border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-espert-gold"
                >
                  <option value="all">Todas</option>
                  <option value="0">Nunca visitado</option>
                  <option value="1-5">1 a 5 visitas</option>
                  <option value="6-20">6 a 20 visitas</option>
                  <option value="20+">Más de 20 visitas</option>
                </select>
              </div>

              {/* Distributor */}
              <div>
                <label className="flex items-center gap-1.5 text-xs font-medium text-muted-foreground mb-1.5">
                  <MapPin size={13} />
                  Distribuidor
                </label>
                <select
                  value={selectedDistributorFilter}
                  onChange={(e) => setSelectedDistributorFilter(e.target.value)}
                  className="w-full px-3 py-2 text-sm border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-espert-gold"
                >
                  <option value="all">Todos</option>
                  <option value="none">Sin distribuidor</option>
                  {distributors.map((d) => (
                    <option key={d.DistributorId} value={String(d.DistributorId)}>
                      {d.Name}
                    </option>
                  ))}
                </select>
              </div>

              {/* Route assignment */}
              <div>
                <label className="flex items-center gap-1.5 text-xs font-medium text-muted-foreground mb-1.5">
                  <Filter size={13} />
                  Asignación a ruta
                </label>
                <select
                  value={selectedRouteFilter}
                  onChange={(e) => setSelectedRouteFilter(e.target.value)}
                  className="w-full px-3 py-2 text-sm border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-espert-gold"
                >
                  <option value="all">Todos</option>
                  <option value="with">Con ruta asignada</option>
                  <option value="without">Sin ruta (huérfanos)</option>
                </select>
              </div>

              {/* Trabaja productos Espert */}
              <div>
                <label className="flex items-center gap-1.5 text-xs font-medium text-muted-foreground mb-1.5">
                  <Filter size={13} />
                  Trabaja productos Espert
                </label>
                <select
                  value={selectedEspertFilter}
                  onChange={(e) => setSelectedEspertFilter(e.target.value)}
                  className="w-full px-3 py-2 text-sm border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-espert-gold"
                >
                  <option value="all">Todos</option>
                  <option value="si">Sí</option>
                  <option value="no">No</option>
                  <option value="nd">Sin dato</option>
                </select>
              </div>

              {/* Vende cigarrillos sueltos */}
              <div>
                <label className="flex items-center gap-1.5 text-xs font-medium text-muted-foreground mb-1.5">
                  <Filter size={13} />
                  Vende cigarrillos sueltos
                </label>
                <select
                  value={selectedSueltosFilter}
                  onChange={(e) => setSelectedSueltosFilter(e.target.value)}
                  className="w-full px-3 py-2 text-sm border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-espert-gold"
                >
                  <option value="all">Todos</option>
                  <option value="si">Sí</option>
                  <option value="no">No</option>
                  <option value="nd">Sin dato</option>
                </select>
              </div>
            </div>
          )}
        </CardContent>
      </Card>

      {/* Results Summary */}
      {loading && (
        <p className="text-sm text-muted-foreground">Cargando PDVs...</p>
      )}
      <div className="flex items-center gap-4 text-sm text-muted-foreground">
        <span>
          Mostrando <span className="font-semibold text-foreground">{filteredPOS.length}</span> de{" "}
          <span className="font-semibold text-foreground">{total}</span> PDV
          {totalPages > 1 && <> · Página {page} de {totalPages}</>}
        </span>
      </div>

      {/* Map View */}
      {viewMode === "map" && (
        <>
          <Card>
            <CardContent className="p-4">
              {mapLoading ? (
                <div className="flex items-center justify-center py-20 text-muted-foreground">
                  Cargando mapa...
                </div>
              ) : pdvsWithCoords.length === 0 ? (
                <div className="flex flex-col items-center justify-center py-20 text-muted-foreground gap-2">
                  <MapIcon size={40} className="opacity-40" />
                  <p>No hay PDVs con coordenadas GPS</p>
                  <p className="text-xs">Agrega ubicación GPS a los PDVs para verlos en el mapa</p>
                </div>
              ) : (
                <PdvMapView pdvs={pdvsWithCoords} height="600px" />
              )}
            </CardContent>
          </Card>

          {/* PDVs sin ubicación */}
          {pdvsWithoutCoords.length > 0 && (
            <Card>
              <CardContent className="p-4">
                <div className="flex items-center justify-between mb-4">
                  <div className="flex items-center gap-2">
                    <MapPin size={18} className="text-destructive" />
                    <h3 className="font-semibold text-foreground">PDVs sin ubicación</h3>
                    <Badge variant="outline" className="text-destructive border-destructive/30">
                      {pdvsWithoutCoords.length}
                    </Badge>
                  </div>
                  <p className="text-xs text-muted-foreground">Agrega la dirección para ubicarlos en el mapa</p>
                </div>

                <div className="space-y-2">
                  {pdvsWithoutCoords.map((pdv: any) => (
                    <div
                      key={pdv.pdvId}
                      className="flex items-center gap-4 p-3 rounded-lg border border-border hover:bg-muted/50 transition-colors"
                    >
                      <div className="flex-1 min-w-0">
                        <div className="flex items-center gap-2">
                          <p className="font-medium text-foreground truncate">{pdv.name}</p>
                          <Badge variant="outline" className="text-xs shrink-0">{pdv.channel}</Badge>
                        </div>
                        <p className="text-sm text-muted-foreground truncate">
                          {pdv.address || "Sin dirección"}
                        </p>
                      </div>

                      {editingLocationId === pdv.pdvId ? (
                        <div className="flex items-center gap-2 flex-1 max-w-lg">
                          <div className="flex-1">
                            <AddressAutocomplete
                              value={locationAddress}
                              onChange={setLocationAddress}
                              onPlaceSelect={(result: AddressResult) => {
                                setLocationAddress(result.address);
                                setLocationCoords({ lat: result.lat, lon: result.lon });
                              }}
                              placeholder="Buscar dirección en Argentina..."
                              className="text-sm"
                            />
                            {locationCoords && (
                              <p className="text-xs text-muted-foreground mt-1">
                                {locationCoords.lat.toFixed(5)}, {locationCoords.lon.toFixed(5)}
                              </p>
                            )}
                          </div>
                          <Button
                            size="sm"
                            onClick={() => handleSaveLocation(pdv.pdvId)}
                            disabled={!locationCoords || savingLocation}
                          >
                            {savingLocation ? "..." : "Guardar"}
                          </Button>
                          <Button
                            size="sm"
                            variant="outline"
                            onClick={() => {
                              setEditingLocationId(null);
                              setLocationAddress("");
                              setLocationCoords(null);
                            }}
                          >
                            Cancelar
                          </Button>
                        </div>
                      ) : (
                        <Button
                          size="sm"
                          variant="outline"
                          className="gap-1.5 shrink-0"
                          onClick={() => {
                            setEditingLocationId(pdv.pdvId);
                            setLocationAddress(pdv.address || "");
                            setLocationCoords(null);
                          }}
                        >
                          <MapPin size={14} />
                          Agregar ubicación
                        </Button>
                      )}
                    </div>
                  ))}
                </div>
              </CardContent>
            </Card>
          )}
        </>
      )}

      {/* POS List */}
      {viewMode === "list" && <div className="grid grid-cols-1 gap-4">
        {isAdmin && (
          <div className="flex items-center flex-wrap gap-2 rounded-lg border border-border bg-card px-4 py-2.5 text-sm">
            <span className="font-medium mr-2">
              {selectedIds.size > 0 ? `${selectedIds.size} PDVs seleccionados` : "Seleccioná PDVs para pasarlos a otro trade"}
            </span>
            <Button variant="outline" size="sm" onClick={selectPage} disabled={pdvs.length === 0}>
              Esta página
            </Button>
            <Button variant="outline" size="sm" onClick={selectAllFiltered} disabled={selectingAll || total === 0}>
              {selectingAll ? "Seleccionando..." : `Los ${total} filtrados`}
            </Button>
            {selectedIds.size > 0 && (
              <>
                <Button variant="ghost" size="sm" onClick={() => setSelectedIds(new Set())}>
                  Limpiar
                </Button>
                <Button size="sm" className="gap-1.5 ml-auto" onClick={() => setTransferIds([...selectedIds])}>
                  <ArrowRightLeft size={14} />
                  Pasar a otro trade
                </Button>
              </>
            )}
          </div>
        )}
        {filteredPOS.map((pos) => (
          <Card key={pos.id} className="hover:shadow-md transition-shadow">
            <CardContent className="p-6">
              <div className="flex items-start justify-between mb-4">
                <div className="flex-1">
                  <div className="flex items-center gap-3 mb-2">
                    {isAdmin && (
                      <Checkbox
                        checked={selectedIds.has(Number(pos.id))}
                        onCheckedChange={(v) => toggleSelected(Number(pos.id), v === true)}
                        aria-label={`Seleccionar ${pos.name}`}
                      />
                    )}
                    <h3 className="text-lg font-bold text-foreground">{pos.name} <span className="text-sm font-normal text-muted-foreground">#{pos.id}</span></h3>
                    <StatusChip
                      status={getStatusChipType(pos.status) as any}
                      label={getStatusLabel(pos.status)}
                      size="sm"
                    />
                  </div>
                  <div className="space-y-1 text-sm text-muted-foreground">
                    <p className="flex items-center gap-2">
                      <MapPin size={14} />
                      {pos.address}
                    </p>
                    <p className="flex items-center gap-2">
                      <Phone size={14} />
                      {pos.contact} - {pos.phone}
                    </p>
                  </div>
                </div>

                <div className="flex items-center gap-3">
                  <div className="flex items-center gap-2">
                    <span className="text-xs text-muted-foreground">Activo</span>
                    <Switch
                      checked={pos.status === "active"}
                      onCheckedChange={() => handleToggleActive(pos.id, pos.status === "active")}
                      disabled={togglingId === pos.id}
                    />
                  </div>
                  <Button variant="outline" size="sm" onClick={() => { setSelectedPOS(pos); openModal(pos); }}>
                    <Edit size={16} />
                  </Button>
                  <Button variant="outline" size="sm" onClick={() => setDeletingPdvId(pos.id)} className="text-red-600 hover:text-red-700 hover:bg-red-50">
                    <Trash2 size={16} />
                  </Button>
                  <Button variant="outline" size="sm">
                    <MapIcon size={16} />
                  </Button>
                </div>
              </div>

              <div className="grid grid-cols-2 md:grid-cols-8 gap-4 pt-4 border-t border-border">
                <div>
                  <p className="text-xs text-muted-foreground mb-1">Canal</p>
                  <Badge variant="outline">{pos.channel}</Badge>
                  {pos.chainName && (
                    <div className="flex flex-wrap gap-1 mt-1" data-testid="pdv-card-chain">
                      <Badge variant="outline" className="text-[10px] border-[#A48242]/50 text-[#7a5f2d]">
                        {pos.chainKind === "bandera" ? "Bandera" : "Cadena"}: {pos.chainName}
                      </Badge>
                      {pos.isKeyAccount && (
                        <Badge className="bg-[#A48242]/15 text-[#7a5f2d] border-[#A48242]/40 text-[10px]">Key account</Badge>
                      )}
                    </div>
                  )}
                </div>
                <div>
                  <p className="text-xs text-muted-foreground mb-1">Perfil</p>
                  <div className="flex flex-wrap gap-1">
                    <span className={`text-[10px] px-1.5 py-0.5 rounded font-medium ${
                      pos.worksEspert == null ? "bg-slate-100 text-slate-400" :
                      pos.worksEspert ? "bg-emerald-100 text-emerald-800" : "bg-rose-100 text-rose-700"
                    }`} title="¿Trabaja productos Espert?">
                      Espert {pos.worksEspert == null ? "?" : pos.worksEspert ? "Sí" : "No"}
                    </span>
                    <span className={`text-[10px] px-1.5 py-0.5 rounded font-medium ${
                      pos.sellsLoose == null ? "bg-slate-100 text-slate-400" :
                      pos.sellsLoose ? "bg-emerald-100 text-emerald-800" : "bg-rose-100 text-rose-700"
                    }`} title="¿Vende cigarrillos sueltos?">
                      Sueltos {pos.sellsLoose == null ? "?" : pos.sellsLoose ? "Sí" : "No"}
                    </span>
                  </div>
                </div>
                <div>
                  <p className="text-xs text-muted-foreground mb-1">Zona</p>
                  <p className="text-sm font-semibold text-foreground">{pos.zone}</p>
                </div>
                <div>
                  <p className="text-xs text-muted-foreground mb-1">Distribuidor</p>
                  <p className="text-sm font-semibold text-foreground">{pos.distributor}</p>
                </div>
                <div>
                  <p className="text-xs text-muted-foreground mb-1">Trade Marketer</p>
                  <select
                    className={`text-sm font-semibold px-2 py-1 border border-transparent hover:border-border rounded-lg bg-transparent focus:border-[#A48242] focus:ring-1 focus:ring-[#A48242] cursor-pointer ${
                      pos.tradeMarketer === "Sin asignar" ? "text-destructive" : "text-foreground"
                    }`}
                    value={pdvs.find((p) => String(p.PdvId) === pos.id)?.AssignedUserId ?? ""}
                    onChange={async (e) => {
                      const newUserId = e.target.value ? Number(e.target.value) : null;
                      try {
                        await pdvsApi.update(Number(pos.id), { AssignedUserId: newUserId });
                        toast.success(newUserId ? "TM asignado" : "TM desasignado");
                        refetch();
                      } catch (err) { toast.error(err instanceof Error ? err.message : "Error"); }
                    }}
                  >
                    <option value="">Sin asignar</option>
                    {users.filter((u) => u.IsActive).map((u) => (
                      <option key={u.UserId} value={u.UserId}>{u.DisplayName}</option>
                    ))}
                  </select>
                </div>
                <div>
                  <p className="text-xs text-muted-foreground mb-1">Ruta</p>
                  {(() => {
                    const raw = pdvs.find((p) => String(p.PdvId) === pos.id);
                    return (
                      <button
                        type="button"
                        title="Cambiar de ruta"
                        onClick={() => setRoutePdv({ id: Number(pos.id), name: pos.name, routeId: raw?.RouteId ?? null, routeName: raw?.RouteName ?? null, routeIsCampaign: raw?.RouteIsCampaign })}
                        className={`max-w-full truncate text-left text-sm font-semibold px-2 py-1 border border-transparent hover:border-border rounded-lg cursor-pointer ${
                          raw?.RouteName ? "text-foreground" : "text-destructive"
                        }`}
                      >
                        {raw?.RouteName ?? "Sin ruta"}
                        {raw?.RouteIsCampaign && <span className="ml-1 text-[10px] font-medium text-muted-foreground">(campaña)</span>}
                      </button>
                    );
                  })()}
                </div>
                <div>
                  <p className="text-xs text-muted-foreground mb-1">Visitas</p>
                  <p className="text-sm font-semibold text-foreground">
                    {pos.visitCount > 0 ? pos.visitCount : "-"}
                  </p>
                </div>
                <div>
                  <p className="text-xs text-muted-foreground mb-1">Última Visita</p>
                  <p className={`text-sm font-semibold ${
                    pos.lastVisit !== "-" &&
                    Math.floor((Date.now() - new Date(pos.lastVisit).getTime()) / (1000 * 60 * 60 * 24)) > 30
                      ? "text-destructive"
                      : "text-foreground"
                  }`}>
                    {pos.lastVisit !== "-"
                      ? new Date(pos.lastVisit).toLocaleDateString("es-AR")
                      : "-"}
                  </p>
                </div>
              </div>

              {pos.status === "pending-approval" && (
                <div className="flex items-center gap-2 mt-4 pt-4 border-t border-border">
                  <Button size="sm" className="gap-2">
                    <CheckCircle size={16} />
                    Aprobar
                  </Button>
                  <Button variant="outline" size="sm" className="gap-2">
                    <XCircle size={16} />
                    Rechazar
                  </Button>
                </div>
              )}
            </CardContent>
          </Card>
        ))}
        <PaginationBar
          page={page}
          totalPages={totalPages}
          total={total}
          onPageChange={setPage}
          loading={loading}
        />
      </div>}

      <PortfolioTransferModal
        isOpen={transferIds !== undefined}
        onClose={() => setTransferIds(undefined)}
        pdvIds={transferIds ?? null}
        users={tradeMarketers}
        onDone={() => {
          setSelectedIds(new Set());
          refetch();
        }}
      />

      <PdvRouteModal pdv={routePdv} onClose={() => setRoutePdv(null)} onDone={refetch} />

      {/* Create/Edit Modal */}
      <Modal
        isOpen={isCreateModalOpen || selectedPOS !== null}
        onClose={() => {
          setIsCreateModalOpen(false);
          setSelectedPOS(null);
        }}
        title={selectedPOS ? "Editar PDV" : "Nuevo PDV"}
        size="lg"
        footer={
          <>
            <Button
              variant="outline"
              onClick={() => {
                setIsCreateModalOpen(false);
                setSelectedPOS(null);
              }}
            >
              Cancelar
            </Button>
            <Button onClick={handleSave} disabled={saving}>
              {saving ? "Guardando..." : "Guardar"}
            </Button>
          </>
        }
      >
        <div className="space-y-4">
          <div className="flex items-center justify-between pb-4 border-b border-border">
            <label className="text-sm font-medium text-muted-foreground">PDV activo</label>
            <Switch
              checked={formData.isActive}
              onCheckedChange={(checked) => setFormData((f) => ({ ...f, isActive: checked }))}
            />
          </div>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div>
              <label className="block text-sm font-medium text-muted-foreground mb-1">
                Nombre del PDV
              </label>
              <Input
                placeholder="Ej: Kiosco El Rápido"
                value={formData.name}
                onChange={(e) => setFormData((f) => ({ ...f, name: e.target.value }))}
              />
            </div>
            <div>
              <label className="block text-sm font-medium text-muted-foreground mb-1">Canal</label>
              <select
                className="w-full px-3 py-2 border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-espert-gold"
                value={formData.channelId}
                onChange={(e) =>
                  setFormData((f) => ({
                    ...f,
                    channelId: e.target.value ? Number(e.target.value) : "",
                    subChannelId: "",
                    chainId: "",
                  }))
                }
              >
                <option value="">Seleccionar canal</option>
                {channels.map((ch) => (
                  <option key={ch.ChannelId} value={ch.ChannelId}>
                    {ch.Name}
                  </option>
                ))}
              </select>
            </div>
            {chainField.mode === "cadena" ? (
            <div>
              <label className="block text-sm font-medium text-muted-foreground mb-1">
                Cadena <span className="text-red-500">*</span>
              </label>
              <ChainSelect
                mode="cadena"
                options={chainField.options}
                value={formData.chainId}
                onChange={(chainId) => setFormData((f) => ({ ...f, chainId }))}
                current={currentChainOption}
              />
            </div>
            ) : (
            <div>
              <label className="block text-sm font-medium text-muted-foreground mb-1">Sub-canal</label>
              <select
                className="w-full px-3 py-2 border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-espert-gold"
                value={formData.subChannelId}
                onChange={(e) =>
                  setFormData((f) => ({
                    ...f,
                    subChannelId: e.target.value ? Number(e.target.value) : "",
                  }))
                }
                disabled={!formData.channelId}
              >
                <option value="">Seleccionar subcanal</option>
                {subchannels.map((sc) => (
                  <option key={sc.SubChannelId} value={sc.SubChannelId}>
                    {sc.Name}
                  </option>
                ))}
              </select>
            </div>
            )}
            {chainField.mode === "bandera" && (
            <div>
              <label className="block text-sm font-medium text-muted-foreground mb-1">Bandera</label>
              <ChainSelect
                mode="bandera"
                options={chainField.options}
                value={formData.chainId}
                onChange={(chainId) => setFormData((f) => ({ ...f, chainId }))}
                current={currentChainOption}
              />
            </div>
            )}
          </div>

          <div>
            <label className="block text-sm font-medium text-muted-foreground mb-1">Dirección</label>
            <AddressAutocomplete
              value={formData.address}
              onChange={(addr) => setFormData((f) => ({ ...f, address: addr }))}
              onPlaceSelect={(result: AddressResult) =>
                setFormData((f) => ({ ...f, address: result.address, lat: result.lat, lon: result.lon }))
              }
              placeholder="Buscar dirección en Argentina..."
            />
            <GpsCaptureButton
              onCapture={({ lat, lon }) =>
                setFormData((f) => ({ ...f, lat, lon }))
              }
              className="w-full mt-2"
            >
              Capturar ubicación GPS
            </GpsCaptureButton>
            {formData.lat != null && formData.lon != null && (
              <>
                <p className="text-xs text-muted-foreground mt-1">
                  Coordenadas: {Number(formData.lat).toFixed(6)}, {Number(formData.lon).toFixed(6)}
                </p>
                <LocationMap
                  lat={Number(formData.lat)}
                  lon={Number(formData.lon)}
                  height="160px"
                  className="mt-2"
                  popupText="Ubicación del PDV"
                />
              </>
            )}
          </div>

          {/* Perfil comercial: chips Sí/No tri-estado (tocar de nuevo = sin dato) */}
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            {([
              { key: "worksEspert" as const, label: "¿Trabaja productos Espert?" },
              { key: "sellsLoose" as const, label: "¿Vende cigarrillos sueltos?" },
            ]).map(({ key, label }) => (
              <div key={key}>
                <label className="block text-sm font-medium text-muted-foreground mb-1.5">{label}</label>
                <div className="flex gap-2">
                  {([{ v: true, t: "Sí" }, { v: false, t: "No" }]).map(({ v, t }) => (
                    <button
                      key={t}
                      type="button"
                      onClick={() => setFormData((f) => ({ ...f, [key]: f[key] === v ? null : v }))}
                      className={`px-4 py-1.5 rounded-full text-sm font-medium border transition-colors ${
                        formData[key] === v
                          ? v ? "bg-[#A48242] text-white border-[#A48242]" : "bg-foreground text-background border-foreground"
                          : "bg-background text-muted-foreground border-border hover:bg-muted"
                      }`}
                    >
                      {t}
                    </button>
                  ))}
                </div>
                {formData[key] == null && (
                  <p className="text-[11px] text-muted-foreground mt-1">Sin dato</p>
                )}
              </div>
            ))}
          </div>

          {/* Contactos */}
          <div className="space-y-3">
            <div className="flex items-center justify-between">
              <label className="text-sm font-medium text-muted-foreground">Contactos</label>
              <Button
                type="button"
                variant="outline"
                size="sm"
                className="gap-1.5 text-xs"
                onClick={() =>
                  setFormData((f) => ({ ...f, contacts: [...f.contacts, emptyContact()] }))
                }
              >
                <Plus size={14} />
                Agregar contacto
              </Button>
            </div>

            {formData.contacts.map((contact, idx) => (
              <div key={idx} className="p-3 border border-border rounded-lg space-y-3 bg-muted/30">
                <div className="flex items-center justify-between">
                  <span className="text-xs font-semibold text-muted-foreground">
                    Contacto {idx + 1}
                  </span>
                  {formData.contacts.length > 1 && (
                    <button
                      type="button"
                      onClick={() =>
                        setFormData((f) => ({
                          ...f,
                          contacts: f.contacts.filter((_, i) => i !== idx),
                        }))
                      }
                      className="text-destructive hover:text-destructive/80 transition-colors"
                    >
                      <Trash2 size={14} />
                    </button>
                  )}
                </div>

                <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                  <div>
                    <label className="block text-xs text-muted-foreground mb-1">Nombre *</label>
                    <Input
                      placeholder="Nombre del contacto"
                      value={contact.ContactName}
                      onChange={(e) =>
                        setFormData((f) => ({
                          ...f,
                          contacts: f.contacts.map((c, i) =>
                            i === idx ? { ...c, ContactName: e.target.value } : c
                          ),
                        }))
                      }
                    />
                  </div>
                  <div>
                    <label className="block text-xs text-muted-foreground mb-1">Teléfono</label>
                    <Input
                      placeholder="+54 11 1234-5678"
                      value={contact.ContactPhone}
                      onChange={(e) =>
                        setFormData((f) => ({
                          ...f,
                          contacts: f.contacts.map((c, i) =>
                            i === idx ? { ...c, ContactPhone: e.target.value } : c
                          ),
                        }))
                      }
                    />
                  </div>
                </div>

                <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
                  <div>
                    <label className="block text-xs text-muted-foreground mb-1">Rol</label>
                    <select
                      className="w-full px-3 py-2 text-sm border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-espert-gold"
                      value={contact.ContactRole}
                      onChange={(e) =>
                        setFormData((f) => ({
                          ...f,
                          contacts: f.contacts.map((c, i) =>
                            i === idx ? { ...c, ContactRole: e.target.value } : c
                          ),
                        }))
                      }
                    >
                      <option value="">Seleccionar rol</option>
                      <option value="dueño">Dueño</option>
                      <option value="encargado">Encargado</option>
                      <option value="empleado">Empleado</option>
                      <option value="temporal">Temporal</option>
                      <option value="repositor">Repositor</option>
                    </select>
                  </div>
                  <div>
                    <label className="block text-xs text-muted-foreground mb-1">Poder de decisión</label>
                    <select
                      className="w-full px-3 py-2 text-sm border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-espert-gold"
                      value={contact.DecisionPower}
                      onChange={(e) =>
                        setFormData((f) => ({
                          ...f,
                          contacts: f.contacts.map((c, i) =>
                            i === idx ? { ...c, DecisionPower: e.target.value } : c
                          ),
                        }))
                      }
                    >
                      <option value="">Seleccionar</option>
                      <option value="alto">Alto - Decide compras</option>
                      <option value="medio">Medio - Influye</option>
                      <option value="bajo">Bajo - No decide</option>
                    </select>
                  </div>
                  <div>
                    <label className="block text-xs text-muted-foreground mb-1">Cumpleaños</label>
                    <Input
                      type="date"
                      value={contact.Birthday}
                      onChange={(e) =>
                        setFormData((f) => ({
                          ...f,
                          contacts: f.contacts.map((c, i) =>
                            i === idx ? { ...c, Birthday: e.target.value } : c
                          ),
                        }))
                      }
                    />
                  </div>
                </div>
              </div>
            ))}
          </div>

          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div>
              <label className="block text-sm font-medium text-muted-foreground mb-1">Ciudad</label>
              <AddressAutocomplete
                value={formData.city}
                onChange={(val) => setFormData((f) => ({ ...f, city: val }))}
                onPlaceSelect={(result: AddressResult) =>
                  setFormData((f) => ({ ...f, city: result.address }))
                }
                placeholder="Buscar ciudad en Argentina..."
                id="city"
                searchType="cities"
              />
            </div>
            <div>
              <label className="block text-sm font-medium text-muted-foreground mb-1">
                Distribuidores
              </label>

              {/* Chips de distribuidores seleccionados */}
              {formData.distributorIds.length > 0 && (
                <div className="flex flex-wrap gap-1.5 mb-2">
                  {formData.distributorIds.map((dId) => {
                    const dist = distributors.find((d) => d.DistributorId === dId);
                    return (
                      <span
                        key={dId}
                        className="inline-flex items-center gap-1 px-2 py-1 text-xs font-medium bg-[#A48242]/10 text-[#A48242] border border-[#A48242]/30 rounded-full"
                      >
                        {dist?.Name || `#${dId}`}
                        <button
                          type="button"
                          onClick={() =>
                            setFormData((f) => ({
                              ...f,
                              distributorIds: f.distributorIds.filter((id) => id !== dId),
                            }))
                          }
                          className="hover:text-destructive transition-colors ml-0.5"
                        >
                          <XCircle size={13} />
                        </button>
                      </span>
                    );
                  })}
                </div>
              )}

              {/* Selector + crear nuevo */}
              {creatingDistributor ? (
                <div className="space-y-2 p-3 border border-border rounded-lg bg-muted/30">
                  <p className="text-xs font-semibold text-muted-foreground uppercase tracking-wide">Nuevo distribuidor</p>
                  <Input
                    placeholder="Nombre *"
                    value={newDistributorName}
                    onChange={(e) => setNewDistributorName(e.target.value)}
                    autoFocus
                    onKeyDown={(e) => {
                      if (e.key === "Escape") {
                        setCreatingDistributor(false);
                        setNewDistributorName("");
                        setNewDistributorPhone("");
                        setNewDistributorType("");
                        setNewDistributorSource("");
                      }
                    }}
                  />
                  <div className="grid grid-cols-2 gap-2">
                    <Input
                      placeholder="Teléfono"
                      value={newDistributorPhone}
                      onChange={(e) => setNewDistributorPhone(e.target.value)}
                    />
                    <select
                      value={newDistributorType}
                      onChange={(e) => setNewDistributorType(e.target.value)}
                      className="h-10 px-3 border border-border rounded-md text-sm bg-background"
                    >
                      <option value="">Tipo...</option>
                      <option value="Distribuidor">Distribuidor</option>
                      <option value="Mayorista">Mayorista</option>
                      <option value="Intermediario">Intermediario</option>
                    </select>
                  </div>
                  <Input
                    placeholder="De dónde se abastece (ej: directo de fábrica)"
                    value={newDistributorSource}
                    onChange={(e) => setNewDistributorSource(e.target.value)}
                  />
                  <div className="flex items-center justify-end gap-2 pt-1">
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() => {
                        setCreatingDistributor(false);
                        setNewDistributorName("");
                        setNewDistributorPhone("");
                        setNewDistributorType("");
                        setNewDistributorSource("");
                      }}
                    >
                      Cancelar
                    </Button>
                    <Button
                      size="sm"
                      disabled={!newDistributorName.trim() || savingDistributor}
                      onClick={async () => {
                        setSavingDistributor(true);
                        try {
                          const created = await distributorsApi.create({
                            Name: newDistributorName.trim(),
                            Phone: newDistributorPhone.trim() || undefined,
                            DistributorType: newDistributorType || undefined,
                            SupplierSource: newDistributorSource.trim() || undefined,
                          });
                          await refetchDistributors();
                          setFormData((f) => ({
                            ...f,
                            distributorIds: [...f.distributorIds, created.DistributorId],
                          }));
                          setCreatingDistributor(false);
                          setNewDistributorName("");
                          setNewDistributorPhone("");
                          setNewDistributorType("");
                          setNewDistributorSource("");
                          toast.success("Distribuidor creado");
                        } catch (e) {
                          toast.error(e instanceof Error ? e.message : "Error al crear distribuidor");
                        } finally {
                          setSavingDistributor(false);
                        }
                      }}
                    >
                      {savingDistributor ? "..." : "Crear"}
                    </Button>
                  </div>
                </div>
              ) : (
                <div className="flex items-center gap-2">
                  <select
                    className="flex-1 px-3 py-2 border border-border rounded-lg focus:outline-none focus:ring-2 focus:ring-espert-gold"
                    value=""
                    onChange={(e) => {
                      const id = Number(e.target.value);
                      if (id && !formData.distributorIds.includes(id)) {
                        setFormData((f) => ({
                          ...f,
                          distributorIds: [...f.distributorIds, id],
                        }));
                      }
                    }}
                  >
                    <option value="">Agregar distribuidor...</option>
                    {distributors
                      .filter((d) => !formData.distributorIds.includes(d.DistributorId))
                      .map((d) => (
                        <option key={d.DistributorId} value={d.DistributorId}>
                          {d.Name}
                        </option>
                      ))}
                  </select>
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    className="shrink-0"
                    onClick={() => setCreatingDistributor(true)}
                    title="Crear nuevo distribuidor"
                  >
                    <Plus size={16} />
                  </Button>
                </div>
              )}
            </div>
          </div>
        </div>
      </Modal>
      </>)}

      <ConfirmModal
        isOpen={deletingPdvId !== null}
        onClose={() => setDeletingPdvId(null)}
        onConfirm={handleHardDelete}
        title="Eliminar PDV"
        message="¿Eliminar permanentemente este PDV y todos sus datos (visitas, fotos, cobertura, etc.)? Esta acción no se puede deshacer."
        confirmText="Eliminar"
        type="danger"
      />
    </div>
  );
}
