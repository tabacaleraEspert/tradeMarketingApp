import { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { getCurrentUser } from "./auth";
import {
  downloadOfflineData, offlineDownloadOf, offlineDownloadRunning, todayYMD, type OfflineDownloadStatus,
} from "@/lib/offlineDownload";

/** Descarga manual de datos offline: estado, progreso y el disparo. La usan el
 *  Perfil (tarjeta "Modo offline") y el Inicio (aviso "Sin datos offline"). */
export function useOfflineDownload() {
  const [status, setStatus] = useState<OfflineDownloadStatus | null>(() => offlineDownloadOf(Number(getCurrentUser().id)));
  const [progress, setProgress] = useState<{ done: number; total: number } | null>(
    // Si se salió de la pantalla con la descarga corriendo, sigue corriendo.
    () => (offlineDownloadRunning() ? { done: 0, total: 0 } : null),
  );

  useEffect(() => {
    if (!offlineDownloadRunning()) return;
    let alive = true;
    const user = getCurrentUser();
    downloadOfflineData({ userId: Number(user.id), zoneId: user.zoneId }).then((s) => {
      if (!alive) return;
      setStatus(s);
      setProgress(null);
    });
    return () => { alive = false; };
  }, []);

  const download = useCallback(async () => {
    if (!navigator.onLine) {
      toast.error("Sin conexión: no se puede descargar ahora");
      return;
    }
    const user = getCurrentUser();
    if (!Number(user.id)) {
      toast.error("Iniciá sesión de nuevo para descargar");
      return;
    }
    setProgress({ done: 0, total: 0 });
    try {
      const s = await downloadOfflineData({
        userId: Number(user.id),
        zoneId: user.zoneId,
        onProgress: (done, total) => setProgress({ done, total }),
      });
      setStatus(s);
      if (s.complete) toast.success("Datos offline listos");
      else toast.error("La descarga quedó incompleta. Probá de nuevo con mejor señal.");
    } finally {
      setProgress(null);
    }
  }, []);

  /** Descarga completa hecha para la ruta de HOY. */
  const readyToday = !!status && status.complete && status.date === todayYMD();
  return { status, progress, download, readyToday };
}
