import { useState, useEffect, useRef } from "react";
import { useNavigate } from "react-router";
import { useJsApiLoader } from "@react-google-maps/api";
import { Card, CardContent } from "../components/ui/card";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import { Label } from "../components/ui/label";
import { Textarea } from "../components/ui/textarea";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "../components/ui/select";
import { Badge } from "../components/ui/badge";
import { ArrowLeft, MapPin, Camera, Send, Plus, Trash2, Search, Crosshair, AlertTriangle, Info } from "lucide-react";
import { Tooltip, TooltipTrigger, TooltipContent } from "../components/ui/tooltip";
import { toast } from "sonner";
import { pdvsApi, pdvPhotosApi, pdvNotesApi, routesApi, ApiError } from "@/lib/api";
import { executeOrEnqueue, queue, writeCache, readCache } from "@/lib/offline";
import { usePhotoCapture } from "@/lib/usePhotoCapture";
import { useChannels, useSubChannels, useChains, useMyRoutes } from "@/lib/api";
import { ChainSelect } from "../components/ChainSelect";
import { chainCreateFields, chainFieldFor, chainInfoFor, chainSelectionError } from "@/lib/chains";
import { LocationMap } from "../components/LocationMap";
import { AddressAutocomplete } from "../components/AddressAutocomplete";
import type { Route } from "@/lib/api/types";
import { getCurrentUser, isShortVisitFlow } from "../lib/auth";
import { api } from "@/lib/api/client";
import { fetchWithCache } from "@/lib/offline";

interface ContactForm {
  contactName: string;
  contactPhone: string;
  contactRole: string;
  decisionPower: string;
  birthday: string;
  notes: string;
  profileNotes: string;
}

export function NewPointOfSale() {
  const navigate = useNavigate();
  const currentUser = getCurrentUser();

  const [formData, setFormData] = useState({
    name: "",
    address: "",
    channelId: "" as number | "",
    subChannelId: "" as number | "",
    chainId: "" as number | "",
    monthlyVolume: "" as number | "",
    // null = sin responder (no bloquea el alta)
    worksEspert: null as boolean | null,
    sellsLoose: null as boolean | null,
    distributorId: "",
    observations: "",
    lat: null as number | null,
    lon: null as number | null,
  });

  // Offline address fields
  const [isOnline, setIsOnline] = useState(navigator.onLine);
  const [offlineAddress, setOfflineAddress] = useState({
    street: "",
    number: "",
    city: "",
    province: "",
    postalCode: "",
  });

  useEffect(() => {
    const on = () => setIsOnline(true);
    const off = () => setIsOnline(false);
    window.addEventListener("online", on);
    window.addEventListener("offline", off);
    return () => { window.removeEventListener("online", on); window.removeEventListener("offline", off); };
  }, []);

  // Sync offline fields → address string
  useEffect(() => {
    if (!isOnline) {
      const parts = [
        offlineAddress.street,
        offlineAddress.number,
        offlineAddress.city,
        offlineAddress.province,
        offlineAddress.postalCode ? `CP ${offlineAddress.postalCode}` : "",
      ].filter(Boolean);
      setFormData((f) => ({ ...f, address: parts.join(", ") }));
    }
  }, [offlineAddress, isOnline]);

  const [contacts, setContacts] = useState<ContactForm[]>([
    { contactName: "", contactPhone: "", contactRole: "", decisionPower: "", birthday: "", notes: "", profileNotes: "" },
  ]);

  // Franjas horarias
  const [timeSlots, setTimeSlots] = useState<{ from: string; to: string; label: string }[]>([
    { from: "08:00", to: "13:00", label: "Mañana" },
  ]);



  const [selectedRouteId, setSelectedRouteId] = useState<number | "">("");
  const [loading, setLoading] = useState(false);
  const submittingRef = useRef(false);
  const { inputRef: photoInputRef, inputProps: photoInputProps, takePhoto: handleTakePhoto, sourceSheet: photoSourceSheet, photos, hasPhotos } = usePhotoCapture({ uploadImmediately: false });

  const userId = Number(currentUser.id) || undefined;
  const { data: ownRoutes } = useMyRoutes(userId);
  // Activadores: las rutas elegibles son las de "Mis rutas" (incluye campañas de su zona)
  // y, dado de alta, el PDV se visita en el momento (check-in directo).
  const shortFlow = isShortVisitFlow();
  const [zoneRoutes, setZoneRoutes] = useState<{ RouteId: number; Name: string; PdvCount: number }[]>([]);
  useEffect(() => {
    if (!shortFlow || !userId) return;
    fetchWithCache(`my_routes_detail_${userId}`, () => api.get<any[]>("/routes/my-routes-detail", { user_id: userId }))
      .then((rs) => setZoneRoutes(rs.map((r) => ({ RouteId: r.RouteId, Name: r.Name, PdvCount: r.PdvCount }))))
      .catch(() => {});
  }, [shortFlow, userId]);
  const myRoutes = shortFlow ? zoneRoutes : ownRoutes;

  const { data: channels } = useChannels();
  const { data: subchannels } = useSubChannels(formData.channelId || null);
  // Cadenas / banderas: mismo cache offline que canales. Sin cache → chainField "none"
  // y el alta viaja sin ChainId (el server no la rechaza).
  const { data: chains } = useChains();
  const chainField = chainFieldFor(
    chains,
    formData.channelId,
    subchannels.find((s) => s.SubChannelId === Number(formData.subChannelId))?.Name,
  );

  const { isLoaded: isMapsLoaded } = useJsApiLoader({
    id: "google-map-script-places",
    googleMapsApiKey: (import.meta.env.VITE_GOOGLE_MAPS_API_KEY as string) || " ",
    libraries: ["places"],
    preventGoogleFontsLoading: true,
  });

  const [geocoding, setGeocoding] = useState(false);
  const [capturingLocation, setCapturingLocation] = useState(false);
  const [capturedGps, setCapturedGps] = useState<{ lat: number; lon: number } | null>(null);
  const ADDRESS_MAX_DISTANCE_M = 300;

  // Haversine distance in meters
  const distanceMetersBetween = (lat1: number, lon1: number, lat2: number, lon2: number) => {
    const R = 6371000;
    const toRad = (d: number) => (d * Math.PI) / 180;
    const dLat = toRad(lat2 - lat1);
    const dLon = toRad(lon2 - lon1);
    const a = Math.sin(dLat / 2) ** 2 + Math.cos(toRad(lat1)) * Math.cos(toRad(lat2)) * Math.sin(dLon / 2) ** 2;
    return 2 * R * Math.asin(Math.sqrt(a));
  };

  const addressDistance =
    capturedGps && formData.lat != null && formData.lon != null
      ? distanceMetersBetween(capturedGps.lat, capturedGps.lon, Number(formData.lat), Number(formData.lon))
      : null;
  const addressOutOfRange = addressDistance !== null && addressDistance > ADDRESS_MAX_DISTANCE_M;

  const handleUseCurrentLocation = () => {
    if (!navigator.geolocation) {
      toast.error("GPS no disponible en este navegador");
      return;
    }
    if (!isMapsLoaded || typeof google === "undefined" || !google.maps) {
      toast.error("Espera a que cargue el mapa");
      return;
    }
    setCapturingLocation(true);
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        const { latitude, longitude } = pos.coords;
        setCapturedGps({ lat: latitude, lon: longitude });
        // Reverse geocode
        const geocoder = new google.maps.Geocoder();
        geocoder.geocode(
          { location: { lat: latitude, lng: longitude } },
          (results, status) => {
            setCapturingLocation(false);
            if (status === "OK" && results?.[0]) {
              const addr = results[0].formatted_address;
              setFormData((f) => ({ ...f, address: addr, lat: latitude, lon: longitude }));
              toast.success("Ubicación capturada");
            } else {
              setFormData((f) => ({ ...f, lat: latitude, lon: longitude }));
              toast.warning("Ubicación capturada, pero no se pudo obtener la dirección");
            }
          }
        );
      },
      (err) => {
        setCapturingLocation(false);
        if (err.code === err.PERMISSION_DENIED) toast.error("Permiso de ubicación denegado");
        else toast.error("No se pudo obtener la ubicación");
      },
      { enableHighAccuracy: true, timeout: 15000 }
    );
  };

  const handleGeocodeAddress = () => {
    const addr = formData.address?.trim();
    if (!addr || !isMapsLoaded || typeof google === "undefined" || !google.maps) {
      toast.error("Escribe una dirección y espera a que cargue el mapa");
      return;
    }
    setGeocoding(true);
    const geocoder = new google.maps.Geocoder();
    geocoder.geocode({ address: addr }, (results, status) => {
      setGeocoding(false);
      if (status === "OK" && results?.[0]) {
        const loc = results[0].geometry.location;
        const lat = loc.lat();
        const lon = loc.lng();
        const formattedAddr = results[0].formatted_address || addr;
        setFormData((f) => ({ ...f, address: formattedAddr, lat, lon }));
        toast.success("Ubicación encontrada");
      } else {
        toast.error("No se pudo encontrar la ubicación. Intenta con una dirección más específica.");
      }
    });
  };


  const addContact = () => {
    setContacts([...contacts, { contactName: "", contactPhone: "", contactRole: "", decisionPower: "", birthday: "", notes: "", profileNotes: "" }]);
  };

  const removeContact = (index: number) => {
    if (contacts.length > 1) {
      setContacts(contacts.filter((_, i) => i !== index));
    }
  };

  const updateContact = (index: number, field: keyof ContactForm, value: string) => {
    setContacts(
      contacts.map((c, i) => (i === index ? { ...c, [field]: value } : c))
    );
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();

    if (submittingRef.current) return;

    if (!formData.name.trim() || !formData.address.trim() || !formData.channelId) {
      toast.error("Por favor completa los campos obligatorios");
      return;
    }

    const chainError = chainSelectionError(chainField.mode, formData.chainId);
    if (chainError) {
      toast.error(chainError);
      return;
    }

    if (addressOutOfRange) {
      toast.error(
        `La dirección está a ${Math.round(addressDistance!)}m de la ubicación capturada (máx. ${ADDRESS_MAX_DISTANCE_M}m)`
      );
      return;
    }

    submittingRef.current = true;
    setLoading(true);
    try {
      const contactsToSend = contacts
        .filter((c) => c.contactName.trim())
        .map((c) => ({
          ContactName: c.contactName.trim(),
          ContactPhone: c.contactPhone.trim() || undefined,
          ContactRole: c.contactRole || undefined,
          DecisionPower: c.decisionPower || undefined,
          Birthday: c.birthday || undefined,
          Notes: c.notes?.trim() || undefined,
          ProfileNotes: c.profileNotes?.trim() || undefined,
        }));

      // Time slots → OpeningTime/ClosingTime (first slot) + TimeSlotsJson (all)
      const validSlots = timeSlots.filter((s) => s.from && s.to);
      const pdvBody = {
        Name: formData.name.trim(),
        Address: formData.address.trim(),
        ChannelId: Number(formData.channelId),
        // SubChannelId / ChainId según el canal (ver lib/chains.ts): con cadena el
        // subcanal es el de la cadena (lo pone el server); sin cadenas conocidas la clave ChainId no viaja.
        ...chainCreateFields(chainField.mode, formData.chainId, formData.subChannelId),
        ZoneId: currentUser.zoneId ?? undefined,
        Lat: formData.lat ?? undefined,
        Lon: formData.lon ?? undefined,
        OpeningTime: validSlots[0]?.from || undefined,
        ClosingTime: validSlots[0]?.to || undefined,
        TimeSlotsJson: validSlots.length > 0 ? JSON.stringify(validSlots) : undefined,
        MonthlyVolume: formData.monthlyVolume !== "" ? Number(formData.monthlyVolume) : undefined,
        WorksEspertProducts: formData.worksEspert ?? undefined,
        SellsLooseCigarettes: formData.sellsLoose ?? undefined,
        Contacts: contactsToSend.length > 0 ? contactsToSend : undefined,
      };

      // Dedup defensivo: si por cualquier motivo (double-submit, quirk de iOS,
      // race del submittingRef) ya hay un pdv_create idéntico encolado en los
      // últimos 30s, no encolamos otro. Esto evita que se creen 2 PDVs.
      try {
        const recent = (await queue.list()).filter((op) =>
          op.kind === "pdv_create"
          && Date.now() - op.createdAt < 30000
          && (op.body as any)?.Name === pdvBody.Name
          && (op.body as any)?.Address === pdvBody.Address
          && (op.body as any)?.ZoneId === pdvBody.ZoneId
        );
        if (recent.length > 0) {
          toast.info("Ese PDV ya está pendiente de sincronizar");
          navigate("/");
          return;
        }
      } catch { /* si falla la lectura, seguimos */ }

      const result = await executeOrEnqueue({
        kind: "pdv_create",
        method: "POST",
        url: "/pdvs",
        body: pdvBody,
        label: `Nuevo PDV: ${pdvBody.Name}`,
      });

      if (!result.queued && result.data) {
        const newPdv = result.data as { PdvId: number; _warning?: string };
        if (newPdv._warning) {
          toast.warning(newPdv._warning, { duration: 8000 });
        }
        // Secondary operations (photos, notes, route) — best effort
        if (photos.length > 0) {
          for (const [i, p] of photos.entries()) {
            try {
              const { compressImage } = await import("@/lib/imageCompression");
              const compressed = await compressImage(p.file);
              await executeOrEnqueue({
                kind: "photo_upload",
                method: "POST",
                url: `/files/photos/pdv/${newPdv.PdvId}`,
                formParts: [
                  { name: "file", value: compressed, filename: `fachada_${i + 1}.jpg` },
                  { name: "photo_type", value: "fachada" },
                  { name: "sort_order", value: String(i + 1) },
                ],
                label: `Foto PDV ${pdvBody.Name}`,
              }).catch(() => {});
            } catch { /* skip */ }
          }
        }

        const obs = formData.observations.trim();
        if (obs) {
          executeOrEnqueue({
            kind: "pdv_note_create",
            method: "POST",
            url: `/pdvs/${newPdv.PdvId}/notes`,
            body: { Content: obs, CreatedByUserId: userId },
            label: "Observación del PDV",
          }).catch(() => {});
        }

        if (selectedRouteId) {
          try {
            await routesApi.addPdv(Number(selectedRouteId), { PdvId: newPdv.PdvId, SortOrder: 999, Priority: 3 });
            toast.success("Agregado a ruta (días de visita creados)");
          } catch (routeErr) {
            toast.error(routeErr instanceof Error ? routeErr.message : "Error al agregar a ruta");
          }
        }

        toast.success("PDV creado correctamente");
        if (shortFlow) {
          navigate(`/pos/${newPdv.PdvId}/checkin`, { replace: true });
          return;
        }
      } else if (result.queued) {
        // Assign temp ID for dependent operations and visibility in search
        const tempPdvId = -(Date.now() % 1000000);
        const op = await queue.get(result.queueId);
        if (op) {
          op._tempPdvId = tempPdvId;
          await queue.update(op);
        }
        // Queue photos with temp PDV ID
        if (photos.length > 0) {
          for (const [i, p] of photos.entries()) {
            try {
              const { compressImage } = await import("@/lib/imageCompression");
              const compressed = await compressImage(p.file);
              await executeOrEnqueue({
                kind: "photo_upload",
                method: "POST",
                url: `/files/photos/pdv/${tempPdvId}`,
                formParts: [
                  { name: "file", value: compressed, filename: `fachada_${i + 1}.jpg` },
                  { name: "photo_type", value: "fachada" },
                  { name: "sort_order", value: String(i + 1) },
                ],
                label: `Foto PDV ${pdvBody.Name}`,
                _tempPdvId: tempPdvId,
              }).catch(() => {});
            } catch { /* skip */ }
          }
        }
        // Queue notes with temp PDV ID
        const obs = formData.observations.trim();
        if (obs) {
          executeOrEnqueue({
            kind: "pdv_note_create",
            method: "POST",
            url: `/pdvs/${tempPdvId}/notes`,
            body: { Content: obs, CreatedByUserId: userId },
            label: "Observación del PDV",
            _tempPdvId: tempPdvId,
          }).catch(() => {});
        }
        // Cache the PDV locally so all flows (detail, census, route) can find it
        const channelName = channels.find((c: any) => c.ChannelId === Number(pdvBody.ChannelId))?.Name ?? null;
        const localPdv = {
          PdvId: tempPdvId,
          Code: null,
          Name: pdvBody.Name,
          BusinessName: null,
          Channel: channelName,
          ChannelId: Number(pdvBody.ChannelId),
          SubChannelId: pdvBody.SubChannelId ? Number(pdvBody.SubChannelId) : null,
          ChannelName: channelName,
          SubChannelName: null,
          ...chainInfoFor(chains, pdvBody.ChainId),
          Address: pdvBody.Address ?? null,
          City: null,
          ZoneId: pdvBody.ZoneId ?? null,
          DistributorId: null,
          Lat: pdvBody.Lat ?? null,
          Lon: pdvBody.Lon ?? null,
          ContactName: null,
          ContactPhone: null,
          OpeningTime: pdvBody.OpeningTime ?? null,
          ClosingTime: pdvBody.ClosingTime ?? null,
          VisitDay: null,
          Contacts: pdvBody.Contacts ?? [],
          Distributors: [],
          MonthlyVolume: pdvBody.MonthlyVolume ?? null,
          WorksEspertProducts: pdvBody.WorksEspertProducts ?? null,
          SellsLooseCigarettes: pdvBody.SellsLooseCigarettes ?? null,
          Category: null,
          DefaultMaterialExternalId: null,
          AssignedUserId: null,
          IsActive: true,
          InactiveReason: null,
          ReactivateOn: null,
          CreatedAt: new Date().toISOString(),
          UpdatedAt: new Date().toISOString(),
          _isPendingSync: true,
        };
        writeCache(`pdv_${tempPdvId}`, localPdv);
        // Inject into the cached PDV list so usePdvs() finds it
        const zoneKey = `pdvs_${currentUser.zoneId ?? "all"}_all`;
        const cachedList = readCache<any[]>(zoneKey);
        if (cachedList) writeCache(zoneKey, [localPdv, ...cachedList]);
        const allKey = "pdvs_all_all";
        const cachedAll = readCache<any[]>(allKey);
        if (cachedAll) writeCache(allKey, [localPdv, ...cachedAll]);

        // Si el usuario eligió una ruta foco, encolar el route_pdv_add con
        // _tempPdvId para que el sync worker reescriba el PdvId al resolverse
        // el pdv_create. Sin esto, offline + ruta seleccionada quedaba en
        // silencio: el PDV se creaba pero nunca se asociaba a la ruta.
        if (selectedRouteId) {
          executeOrEnqueue({
            kind: "route_pdv_add",
            method: "POST",
            url: `/routes/${selectedRouteId}/pdvs`,
            body: { PdvId: tempPdvId, SortOrder: 999, Priority: 3 },
            label: `Agregar a ruta`,
            _tempPdvId: tempPdvId,
          }).catch(() => {});

          // Optimistic insert al caché route_day_{today}_{userId} para que el
          // usuario vea el PDV en su ruta del día sin esperar al sync.
          try {
            const today = new Date();
            const y = today.getFullYear();
            const m = String(today.getMonth() + 1).padStart(2, "0");
            const d = String(today.getDate()).padStart(2, "0");
            const dateStr = `${y}-${m}-${d}`;
            const route = myRoutes.find((r: any) => r.RouteId === Number(selectedRouteId));
            for (const userKey of [userId, undefined]) {
              const cacheKey = `route_day_${dateStr}_${userKey ?? "all"}`;
              const existing = readCache<any[]>(cacheKey);
              if (existing) {
                writeCache(cacheKey, [
                  ...existing,
                  {
                    RouteDayId: null,
                    PdvId: tempPdvId,
                    PlannedOrder: 999,
                    ExecutionStatus: "PENDING",
                    Priority: 3,
                    pdv: localPdv,
                    routeName: route?.Name ?? "Mi ruta",
                    routeId: Number(selectedRouteId),
                  },
                ]);
              }
            }
          } catch { /* noop */ }
        }

        toast.success("PDV guardado. Se creará cuando vuelva la conexión.");
      }

      navigate("/");
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Error al crear el PDV");
    } finally {
      submittingRef.current = false;
      setLoading(false);
    }
  };

  return (
    <div className="min-h-screen bg-background pb-24">
      {/* Photo input — at top level, outside form */}
      <input
        ref={photoInputRef}
        {...photoInputProps}
      />
      {photoSourceSheet}

      {/* Header */}
      <div className="bg-card border-b border-border p-4 sticky top-0 z-10">
        <div className="flex items-center gap-3">
          <button
            onClick={() => navigate("/")}
            className="p-2 hover:bg-muted rounded-lg transition-colors"
          >
            <ArrowLeft size={24} />
          </button>
          <div className="flex-1">
            <h1 className="text-xl font-bold text-foreground">Alta de Nuevo PDV</h1>
            <p className="text-sm text-muted-foreground">Registro rápido en campo</p>
          </div>
        </div>
      </div>

      <form onSubmit={handleSubmit} className="p-4 space-y-4">
        {/* Basic Info */}
        <Card>
          <CardContent className="p-4 space-y-4">
            <div className="flex items-center gap-2 mb-2">
              <h3 className="font-semibold text-foreground">Información Básica</h3>
              <Badge variant="destructive" className="text-xs">Obligatorio</Badge>
            </div>

            <div className="space-y-2">
              <Label htmlFor="name">
                Nombre del Comercio <span className="text-red-600">*</span>
              </Label>
              <Input
                id="name"
                placeholder="Ej: Kiosco La Esquina"
                value={formData.name}
                onChange={(e) => setFormData({ ...formData, name: e.target.value })}
                required
              />
            </div>

            <div className="space-y-2">
              <Label htmlFor="address">
                Dirección <span className="text-red-600">*</span>
              </Label>

              {isOnline ? (
                <>
                  <AddressAutocomplete
                    id="address"
                    value={formData.address}
                    onChange={(address) => setFormData((f) => ({ ...f, address }))}
                    onPlaceSelect={({ address, lat, lon }) =>
                      setFormData((f) => ({ ...f, address, lat, lon }))
                    }
                    placeholder="Buscar dirección (ej: Av. Corrientes 1234)"
                  />
                  {formData.address.trim() && (formData.lat == null || formData.lon == null) && (
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      onClick={handleGeocodeAddress}
                      disabled={geocoding || !isMapsLoaded}
                      className="w-full"
                    >
                      <Search size={16} className="mr-2" />
                      {geocoding ? "Buscando..." : "Buscar ubicación en mapa"}
                    </Button>
                  )}
                </>
              ) : (
                <div className="space-y-2 p-3 bg-muted rounded-lg border border-border">
                  <p className="text-xs text-muted-foreground mb-2">Sin conexión — completá la dirección manualmente:</p>
                  <div className="grid grid-cols-[1fr_80px] gap-2">
                    <Input
                      placeholder="Calle"
                      value={offlineAddress.street}
                      onChange={(e) => setOfflineAddress((a) => ({ ...a, street: e.target.value }))}
                    />
                    <Input
                      placeholder="Altura"
                      value={offlineAddress.number}
                      onChange={(e) => setOfflineAddress((a) => ({ ...a, number: e.target.value }))}
                    />
                  </div>
                  <div className="grid grid-cols-2 gap-2">
                    <Input
                      placeholder="Localidad"
                      value={offlineAddress.city}
                      onChange={(e) => setOfflineAddress((a) => ({ ...a, city: e.target.value }))}
                    />
                    <Input
                      placeholder="Provincia"
                      value={offlineAddress.province}
                      onChange={(e) => setOfflineAddress((a) => ({ ...a, province: e.target.value }))}
                    />
                  </div>
                  <Input
                    placeholder="Código Postal"
                    value={offlineAddress.postalCode}
                    onChange={(e) => setOfflineAddress((a) => ({ ...a, postalCode: e.target.value }))}
                    className="w-32"
                  />
                </div>
              )}

              {formData.lat != null && formData.lon != null && (
                <>
                  <p className="text-xs text-muted-foreground">
                    Coordenadas: {Number(formData.lat).toFixed(6)}, {Number(formData.lon).toFixed(6)}
                  </p>
                  <LocationMap
                    lat={Number(formData.lat)}
                    lon={Number(formData.lon)}
                    height="180px"
                    className="mt-2"
                    popupText={formData.address || "Ubicación de la dirección"}
                  />
                </>
              )}
            </div>

            <div className="space-y-2">
              <div className="flex items-center gap-1.5">
                <Label htmlFor="channel">
                  Canal <span className="text-red-600">*</span>
                </Label>
                {formData.channelId && channels.find((c) => c.ChannelId === Number(formData.channelId))?.Description && (
                  <Tooltip>
                    <TooltipTrigger asChild>
                      <button type="button" className="text-muted-foreground hover:text-foreground">
                        <Info size={14} />
                      </button>
                    </TooltipTrigger>
                    <TooltipContent side="top" className="max-w-[260px]">
                      {channels.find((c) => c.ChannelId === Number(formData.channelId))?.Description}
                    </TooltipContent>
                  </Tooltip>
                )}
              </div>
              <Select
                value={formData.channelId ? String(formData.channelId) : ""}
                onValueChange={(value) =>
                  setFormData({
                    ...formData,
                    channelId: value ? Number(value) : "",
                    subChannelId: "",
                    chainId: "",
                  })
                }
                required
              >
                <SelectTrigger>
                  <SelectValue placeholder="Seleccionar canal" />
                </SelectTrigger>
                <SelectContent>
                  {channels.map((ch) => (
                    <SelectItem key={ch.ChannelId} value={String(ch.ChannelId)}>
                      <span>{ch.Name}</span>
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              {formData.channelId && channels.find((c) => c.ChannelId === Number(formData.channelId))?.Description && (
                <p className="text-xs text-muted-foreground">
                  {channels.find((c) => c.ChannelId === Number(formData.channelId))?.Description}
                </p>
              )}
            </div>

            {chainField.mode === "cadena" && (
              <div className="space-y-2">
                <Label htmlFor="chain">
                  Cadena <span className="text-red-600">*</span>
                </Label>
                <ChainSelect
                  id="chain"
                  mode="cadena"
                  options={chainField.options}
                  value={formData.chainId}
                  onChange={(chainId) => setFormData({ ...formData, chainId })}
                />
              </div>
            )}

            {chainField.mode !== "cadena" && (
            <div className="space-y-2">
              <div className="flex items-center gap-1.5">
                <Label htmlFor="subChannel">Sub-canal</Label>
                {formData.subChannelId && subchannels.find((s) => s.SubChannelId === Number(formData.subChannelId))?.Description && (
                  <Tooltip>
                    <TooltipTrigger asChild>
                      <button type="button" className="text-muted-foreground hover:text-foreground">
                        <Info size={14} />
                      </button>
                    </TooltipTrigger>
                    <TooltipContent side="top" className="max-w-[260px]">
                      {subchannels.find((s) => s.SubChannelId === Number(formData.subChannelId))?.Description}
                    </TooltipContent>
                  </Tooltip>
                )}
              </div>
              <Select
                value={formData.subChannelId ? String(formData.subChannelId) : ""}
                onValueChange={(value) =>
                  setFormData({ ...formData, subChannelId: value ? Number(value) : "" })
                }
                disabled={!formData.channelId}
              >
                <SelectTrigger>
                  <SelectValue placeholder={formData.channelId ? "Seleccionar subcanal" : "Primero selecciona un canal"} />
                </SelectTrigger>
                <SelectContent>
                  {subchannels.map((sc) => (
                    <SelectItem key={sc.SubChannelId} value={String(sc.SubChannelId)}>
                      <span>{sc.Name}</span>
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              {formData.subChannelId && subchannels.find((s) => s.SubChannelId === Number(formData.subChannelId))?.Description && (
                <p className="text-xs text-muted-foreground">
                  {subchannels.find((s) => s.SubChannelId === Number(formData.subChannelId))?.Description}
                </p>
              )}
              {/* SubCategory2 — solo si el subcanal seleccionado lo tiene */}
              {formData.subChannelId && subchannels.find((s) => s.SubChannelId === Number(formData.subChannelId))?.SubCategory2 && (
                <div className="mt-2">
                  <Label>Subcategoría 2</Label>
                  <p className="text-sm font-medium text-[#A48242] mt-0.5">
                    {subchannels.find((s) => s.SubChannelId === Number(formData.subChannelId))?.SubCategory2}
                  </p>
                </div>
              )}
            </div>
            )}

            {chainField.mode === "bandera" && (
              <div className="space-y-2">
                <Label htmlFor="chain">Bandera</Label>
                <ChainSelect
                  id="chain"
                  mode="bandera"
                  options={chainField.options}
                  value={formData.chainId}
                  onChange={(chainId) => setFormData({ ...formData, chainId })}
                />
              </div>
            )}

            <div className="space-y-2">
              <div className="flex items-center gap-1.5">
                <Label htmlFor="monthlyVolume">Volumen mensual (atados)</Label>
                <Tooltip>
                  <TooltipTrigger asChild>
                    <button type="button" className="text-muted-foreground hover:text-foreground">
                      <Info size={14} />
                    </button>
                  </TooltipTrigger>
                  <TooltipContent side="top" className="max-w-[260px]">
                    Estimación de atados de cigarrillos vendidos por mes (toda la categoría). Para PDVs nuevos, estimar en la primera visita.
                  </TooltipContent>
                </Tooltip>
              </div>
              <Input
                id="monthlyVolume"
                type="number"
                min={0}
                placeholder="Ej: 500"
                value={formData.monthlyVolume === "" ? "" : formData.monthlyVolume}
                onChange={(e) =>
                  setFormData({ ...formData, monthlyVolume: e.target.value ? Number(e.target.value) : "" })
                }
              />
              {formData.monthlyVolume !== "" && (
                <Badge
                  variant={
                    formData.monthlyVolume > 1500 ? "default" :
                    formData.monthlyVolume > 800 ? "secondary" : "outline"
                  }
                >
                  {formData.monthlyVolume > 1500 ? "Grande" :
                   formData.monthlyVolume > 800 ? "Mediano" : "Chico"}
                  {" — "}
                  {formData.monthlyVolume > 1500 ? "más de 1.500 atados/mes" :
                   formData.monthlyVolume > 800 ? "800 a 1.500 atados/mes" : "0 a 800 atados/mes"}
                </Badge>
              )}
            </div>

            {/* Perfil comercial: chips Sí/No tri-estado (tocar de nuevo deselecciona) */}
            {([
              { key: "worksEspert" as const, label: "¿Trabaja productos Espert?" },
              { key: "sellsLoose" as const, label: "¿Vende cigarrillos sueltos?" },
            ]).map(({ key, label }) => (
              <div key={key} className="space-y-2">
                <Label>{label}</Label>
                <div className="flex gap-2">
                  {([{ v: true, t: "Sí" }, { v: false, t: "No" }]).map(({ v, t }) => (
                    <button
                      key={t}
                      type="button"
                      onClick={() => setFormData({ ...formData, [key]: formData[key] === v ? null : v })}
                      className={`px-5 py-2 rounded-full text-sm font-medium border transition-colors ${
                        formData[key] === v
                          ? v ? "bg-[#A48242] text-white border-[#A48242]" : "bg-foreground text-background border-foreground"
                          : "bg-background text-muted-foreground border-border hover:bg-muted"
                      }`}
                    >
                      {t}
                    </button>
                  ))}
                </div>
              </div>
            ))}
          </CardContent>
        </Card>

        {/* Franjas horarias */}
        <Card>
          <CardContent className="p-4 space-y-4">
            <div className="flex items-center justify-between">
              <h3 className="font-semibold text-foreground">Horarios de atención</h3>
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => setTimeSlots([...timeSlots, { from: "14:00", to: "18:00", label: "" }])}
              >
                <Plus size={16} className="mr-1" />
                Franja
              </Button>
            </div>

            {/* Quick presets */}
            <div className="flex flex-wrap gap-1.5">
              {[
                { label: "Corrido 8-20", slots: [{ from: "08:00", to: "20:00", label: "Corrido" }] },
                { label: "Mañana + Tarde", slots: [{ from: "08:00", to: "13:00", label: "Mañana" }, { from: "16:00", to: "20:00", label: "Tarde" }] },
                { label: "Mañana sola", slots: [{ from: "08:00", to: "13:00", label: "Mañana" }] },
                { label: "24hs", slots: [{ from: "00:00", to: "23:59", label: "24hs" }] },
              ].map((preset) => (
                <button
                  key={preset.label}
                  type="button"
                  onClick={() => setTimeSlots(preset.slots)}
                  className="px-2.5 py-1 rounded-full text-[11px] font-medium border border-border text-muted-foreground hover:bg-muted transition-colors"
                >
                  {preset.label}
                </button>
              ))}
            </div>

            {timeSlots.map((slot, idx) => {
              const [fromH = "08", fromM = "00"] = slot.from.split(":");
              const [toH = "20", toM = "00"] = slot.to.split(":");
              const updateTime = (field: "from" | "to", h: string, m: string) => {
                const updated = [...timeSlots];
                updated[idx] = { ...slot, [field]: `${h.padStart(2, "0")}:${m.padStart(2, "0")}` };
                setTimeSlots(updated);
              };
              return (
                <div key={idx} className="p-3 bg-muted/50 rounded-lg border border-border space-y-2">
                  <div className="flex items-center justify-between">
                    <Input
                      placeholder="Ej: Mañana"
                      value={slot.label}
                      onChange={(e) => {
                        const updated = [...timeSlots];
                        updated[idx] = { ...slot, label: e.target.value };
                        setTimeSlots(updated);
                      }}
                      className="flex-1 h-8 text-sm"
                    />
                    {timeSlots.length > 1 && (
                      <button
                        type="button"
                        onClick={() => setTimeSlots(timeSlots.filter((_, i) => i !== idx))}
                        className="p-1.5 ml-2 text-red-400 hover:text-red-600"
                      >
                        <Trash2 size={14} />
                      </button>
                    )}
                  </div>
                  <div className="flex items-center gap-2">
                    <div className="flex items-center gap-1 flex-1">
                      <select value={fromH} onChange={(e) => updateTime("from", e.target.value, fromM)} className="h-10 px-2 border border-border rounded-md text-sm bg-background flex-1 text-center">
                        {Array.from({ length: 24 }, (_, i) => String(i).padStart(2, "0")).map((h) => <option key={h} value={h}>{h}</option>)}
                      </select>
                      <span className="text-muted-foreground font-bold">:</span>
                      <select value={fromM} onChange={(e) => updateTime("from", fromH, e.target.value)} className="h-10 px-2 border border-border rounded-md text-sm bg-background flex-1 text-center">
                        {["00", "15", "30", "45"].map((m) => <option key={m} value={m}>{m}</option>)}
                      </select>
                    </div>
                    <span className="text-muted-foreground text-xs font-medium">a</span>
                    <div className="flex items-center gap-1 flex-1">
                      <select value={toH} onChange={(e) => updateTime("to", e.target.value, toM)} className="h-10 px-2 border border-border rounded-md text-sm bg-background flex-1 text-center">
                        {Array.from({ length: 24 }, (_, i) => String(i).padStart(2, "0")).map((h) => <option key={h} value={h}>{h}</option>)}
                      </select>
                      <span className="text-muted-foreground font-bold">:</span>
                      <select value={toM} onChange={(e) => updateTime("to", toH, e.target.value)} className="h-10 px-2 border border-border rounded-md text-sm bg-background flex-1 text-center">
                        {["00", "15", "30", "45"].map((m) => <option key={m} value={m}>{m}</option>)}
                      </select>
                    </div>
                  </div>
                </div>
              );
            })}

            {timeSlots.length === 0 && (
              <p className="text-xs text-muted-foreground">Sin horario definido. Agregá una franja o usá un preset.</p>
            )}
          </CardContent>
        </Card>


        {/* Route assignment */}
        {myRoutes.length > 0 && (
          <Card>
            <CardContent className="p-4 space-y-4">
              <h3 className="font-semibold text-foreground">Agregar a Ruta Foco</h3>
              <Select
                value={selectedRouteId ? String(selectedRouteId) : ""}
                onValueChange={(value) => setSelectedRouteId(value ? Number(value) : "")}
              >
                <SelectTrigger>
                  <SelectValue placeholder="Sin asignar a ruta (opcional)" />
                </SelectTrigger>
                <SelectContent>
                  {myRoutes.map((r) => (
                    <SelectItem key={r.RouteId} value={String(r.RouteId)}>
                      {r.Name} ({r.PdvCount} PDVs)
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </CardContent>
          </Card>
        )}

        {/* Contact Info - múltiples */}
        <Card>
          <CardContent className="p-4 space-y-4">
            <div className="flex items-center justify-between">
              <h3 className="font-semibold text-foreground">Contactos</h3>
              <Button type="button" variant="outline" size="sm" onClick={addContact}>
                <Plus size={16} className="mr-1" />
                Agregar
              </Button>
            </div>

            {contacts.map((contact, index) => (
              <div key={index} className="p-3 bg-muted rounded-lg space-y-3 border border-border">
                <div className="flex justify-between items-center">
                  <span className="text-xs font-bold text-[#A48242] uppercase">Contacto {index + 1}</span>
                  {contacts.length > 1 && (
                    <button
                      type="button"
                      className="p-1 text-red-400 hover:text-red-600"
                      onClick={() => removeContact(index)}
                    >
                      <Trash2 size={14} />
                    </button>
                  )}
                </div>
                <div className="space-y-3">
                  <div>
                    <label className="text-xs text-muted-foreground mb-1 block">Nombre *</label>
                    <Input
                      placeholder="Nombre y apellido"
                      value={contact.contactName}
                      onChange={(e) => updateContact(index, "contactName", e.target.value)}
                    />
                  </div>
                  <div>
                    <label className="text-xs text-muted-foreground mb-1 block">Teléfono</label>
                    <Input
                      type="tel"
                      placeholder="11 1234-5678"
                      value={contact.contactPhone}
                      onChange={(e) => updateContact(index, "contactPhone", e.target.value)}
                    />
                  </div>
                  <div className="grid grid-cols-2 gap-2">
                    <div>
                      <label className="text-xs text-muted-foreground mb-1 block">Rol</label>
                      <select
                        value={contact.contactRole}
                        onChange={(e) => updateContact(index, "contactRole", e.target.value)}
                        className="w-full h-10 rounded-md border border-input bg-background px-3 text-sm"
                      >
                        <option value="">—</option>
                        <option value="dueño">Dueño</option>
                        <option value="empleado">Empleado</option>
                        <option value="encargado">Encargado</option>
                      </select>
                    </div>
                    <div>
                      <label className="text-xs text-muted-foreground mb-1 block">Decisión</label>
                      <select
                        value={contact.decisionPower}
                        onChange={(e) => updateContact(index, "decisionPower", e.target.value)}
                        className="w-full h-10 rounded-md border border-input bg-background px-3 text-sm"
                      >
                        <option value="">—</option>
                        <option value="alto">Alto</option>
                        <option value="medio">Medio</option>
                        <option value="bajo">Bajo</option>
                      </select>
                    </div>
                  </div>
                  <div>
                    <label className="text-xs text-muted-foreground mb-1 block">Cumpleaños</label>
                    <Input
                      type="date"
                      value={contact.birthday}
                      onChange={(e) => updateContact(index, "birthday", e.target.value)}
                    />
                  </div>
                  <div>
                    <label className="text-xs text-muted-foreground mb-1 block">Notas</label>
                    <textarea
                      placeholder="Observaciones operativas..."
                      value={contact.notes}
                      onChange={(e) => updateContact(index, "notes", e.target.value)}
                      rows={2}
                      className="w-full text-sm px-3 py-2 border border-border rounded-md resize-none"
                    />
                  </div>
                  <div>
                    <label className="text-xs text-muted-foreground mb-1 block">Perfil</label>
                    <textarea
                      placeholder="Preferencias, qué evitar..."
                      value={contact.profileNotes}
                      onChange={(e) => updateContact(index, "profileNotes", e.target.value)}
                      rows={2}
                      className="w-full text-sm px-3 py-2 border border-border rounded-md resize-none"
                    />
                  </div>
                </div>
              </div>
            ))}
          </CardContent>
        </Card>

        {/* Photos */}
        <Card>
          <CardContent className="p-4 space-y-4">
            <div className="flex items-center justify-between">
              <h3 className="font-semibold text-foreground">Fotos Iniciales</h3>
              <Badge variant="outline">{photos.length} fotos</Badge>
            </div>
            <p className="text-xs text-muted-foreground -mt-1">
              Sacá una foto del frente del local mostrando el cartel o la fachada completa, así queda identificable el PDV.
            </p>

            <Button type="button" variant="outline" className="w-full" onClick={handleTakePhoto}>
              <Camera size={18} className="mr-2" />
              Tomar Foto del Frente
            </Button>

            {photos.length > 0 && (
              <div className="grid grid-cols-3 gap-2">
                {photos.map((photo, index) => (
                  <img
                    key={index}
                    src={photo.url}
                    alt={`Foto ${index + 1}`}
                    className="w-full h-24 object-cover rounded-lg"
                  />
                ))}
              </div>
            )}
          </CardContent>
        </Card>

        {/* Observations */}
        <Card>
          <CardContent className="p-4 space-y-4">
            <h3 className="font-semibold text-foreground">Observaciones</h3>

            <div className="space-y-2">
              <Label htmlFor="observations">Información Adicional</Label>
              <Textarea
                id="observations"
                placeholder="Cualquier información relevante sobre el punto de venta"
                rows={4}
                value={formData.observations}
                onChange={(e) => setFormData({ ...formData, observations: e.target.value })}
              />
            </div>
          </CardContent>
        </Card>

        {/* Submit Button */}
        <div className="sticky bottom-0 bg-card border-t border-border p-3 pb-[env(safe-area-inset-bottom)]">
          <Button type="submit" className="w-full h-12 text-base font-semibold" disabled={loading || addressOutOfRange}>
            <Send className="mr-2" size={18} />
            {loading ? "Creando..." : "Crear PDV"}
          </Button>
        </div>
      </form>

    </div>
  );
}
