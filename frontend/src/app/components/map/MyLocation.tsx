import { useEffect, useState } from "react";
import { CircleF, MarkerF } from "@react-google-maps/api";
import { LocateFixed } from "lucide-react";

export interface LiveLocation {
  lat: number;
  lng: number;
  /** Radio de precisión en metros. */
  accuracy: number;
  /** Grados desde el norte; solo viene cuando el teléfono se está moviendo. */
  heading: number | null;
}

/**
 * Ubicación en vivo mientras `enabled` (p. ej. solo con el mapa abierto, para
 * no gastar batería en la lista). Sin permiso o sin GPS queda en null.
 */
export function useLiveLocation(enabled: boolean): { location: LiveLocation | null; denied: boolean } {
  const [location, setLocation] = useState<LiveLocation | null>(null);
  const [denied, setDenied] = useState(false);

  useEffect(() => {
    if (!enabled || !navigator.geolocation) return;
    const id = navigator.geolocation.watchPosition(
      (pos) => {
        setDenied(false);
        const h = pos.coords.heading;
        setLocation({
          lat: pos.coords.latitude,
          lng: pos.coords.longitude,
          accuracy: pos.coords.accuracy,
          heading: h != null && !Number.isNaN(h) && (pos.coords.speed ?? 0) > 0.5 ? h : null,
        });
      },
      (err) => { if (err.code === err.PERMISSION_DENIED) setDenied(true); },
      { enableHighAccuracy: true, maximumAge: 5000, timeout: 20000 },
    );
    return () => navigator.geolocation.clearWatch(id);
  }, [enabled]);

  return { location, denied };
}

/** Punto azul tipo Google Maps: círculo de precisión + punto + flecha de rumbo. */
export function MyLocationLayer({ location }: { location: LiveLocation | null }) {
  if (!location) return null;
  const pos = { lat: location.lat, lng: location.lng };
  return (
    <>
      {location.accuracy < 300 && (
        <CircleF
          center={pos}
          radius={location.accuracy}
          options={{
            fillColor: "#4285F4", fillOpacity: 0.12,
            strokeColor: "#4285F4", strokeOpacity: 0.3, strokeWeight: 1,
            clickable: false, zIndex: 1,
          }}
        />
      )}
      {location.heading != null && (
        <MarkerF
          position={pos}
          clickable={false}
          zIndex={999}
          icon={{
            path: google.maps.SymbolPath.FORWARD_CLOSED_ARROW,
            rotation: location.heading,
            fillColor: "#4285F4", fillOpacity: 1,
            strokeColor: "#fff", strokeWeight: 1.5,
            scale: 5,
            anchor: new google.maps.Point(0, 5.5),
          }}
        />
      )}
      <MarkerF
        position={pos}
        clickable={false}
        zIndex={1000}
        title="Estás acá"
        icon={{
          path: google.maps.SymbolPath.CIRCLE,
          fillColor: "#4285F4", fillOpacity: 1,
          strokeColor: "#fff", strokeWeight: 3,
          scale: 8,
        }}
      />
    </>
  );
}

/** Botón flotante "centrar en mí". */
export function CenterOnMeButton({ onClick, disabled, denied }: { onClick: () => void; disabled: boolean; denied: boolean }) {
  return (
    <>
    {denied && (
      <div className="absolute left-3 right-16 top-3 z-10 bg-white/95 rounded-lg shadow px-3 py-2 text-xs text-foreground">
        Activá el permiso de ubicación del navegador para verte en el mapa.
      </div>
    )}
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      aria-label="Centrar en mi ubicación"
      title={denied ? "Activá el permiso de ubicación" : "Centrar en mi ubicación"}
      className="absolute right-3 top-3 z-10 w-11 h-11 rounded-full bg-white shadow-lg flex items-center justify-center text-[#4285F4] disabled:text-gray-400"
    >
      <LocateFixed size={22} />
    </button>
    </>
  );
}
