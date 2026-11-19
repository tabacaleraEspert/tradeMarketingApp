import { useEffect } from "react";
import { assistantApi } from "@/lib/api/assistant";
import { getStoredUser } from "@/app/lib/auth";
import { PuchiFab } from "./PuchiFab";
import { PuchiPanel } from "./PuchiPanel";
import type { PuchiState } from "./PuchiAvatar";
import { bindUser, claimWarm, getOwnerUserId, setEnabled, setOpen } from "./assistantStore";
import { useAssistant, useAssistantSnapshot } from "./useAssistant";

/**
 * Puchi completo (FAB + panel). Se monta solo para admin; si el backend dice
 * que está deshabilitado, o la consulta de estado falla, no renderiza nada.
 * El último estado conocido queda en el store: al navegar entre secciones el
 * widget reaparece sin esperar la consulta (que igual se repite y manda).
 */
export function PuchiAssistant() {
  const { enabled } = useAssistantSnapshot();
  const userId = getStoredUser()?.id ?? null;

  useEffect(() => {
    // La conversación guardada es de un usuario: si ahora hay otro, se descarta.
    bindUser(userId);
    let alive = true;
    assistantApi
      .status()
      .then((s) => alive && setEnabled(s.enabled === true))
      .catch(() => {});
    return () => {
      alive = false;
    };
  }, [userId]);

  // Hasta que bindUser descarte lo del usuario anterior no se muestra nada suyo.
  return enabled && getOwnerUserId() === userId ? <PuchiWidget /> : null;
}

function PuchiWidget() {
  const { open, questionStartedAt } = useAssistantSnapshot();
  const assistant = useAssistant();
  const answering = assistant.status === "answering";

  // Al abrir el panel se le pide al servidor que precaliente el censo: armarlo
  // en frío tarda más que un turno entero y la primera pregunta se cortaba.
  // Como mucho una vez cada 10 minutos (la marca vive en el store, no se pierde
  // al navegar); si falla, no pasa nada.
  useEffect(() => {
    if (open && claimWarm()) assistantApi.warm().catch(() => {});
  }, [open]);
  const hasLiveText = assistant.messages.some((m) => m.streaming && m.content);
  const avatarState: PuchiState = !answering ? "idle" : hasLiveText && !assistant.toolLabel ? "talking" : "thinking";

  return (
    <>
      {open && (
        <PuchiPanel
          assistant={assistant}
          avatarState={avatarState}
          questionStartedAt={questionStartedAt}
          onClose={() => setOpen(false)}
        />
      )}
      <PuchiFab open={open} answering={answering} avatarState={avatarState} onClick={() => setOpen(!open)} />
    </>
  );
}
