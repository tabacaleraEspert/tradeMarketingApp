/**
 * Estado de Puchi a nivel módulo. Cada sección del admin monta su propio
 * `AdminLayout` (y con él su propio widget): si la conversación viviera en el
 * componente, navegar la borraba y cortaba la respuesta en curso. Acá sobrevive
 * al desmontaje: el stream sigue llenando el store y el widget que se monte
 * después lo muestra en vivo.
 *
 * Vive solo en memoria (nunca en localStorage/sessionStorage): recargar la
 * página la borra, se reinicia sola 1 hora después de su primer mensaje y se
 * descarta al cerrar sesión o cuando entra otro usuario.
 */
import { ask, AssistantError, type AssistantHistoryMessage } from "@/lib/api/assistant";

export const MAX_QUESTION_CHARS = 4000;
export const MAX_HISTORY_MESSAGES = 24;
export const CONVERSATION_TTL_MS = 60 * 60 * 1000;
export const WARM_EVERY_MS = 10 * 60 * 1000;
export const CUT_MESSAGE = "Se cortó la consulta antes de terminar. Probá de nuevo.";

export interface ChatMessage {
  id: number;
  role: "user" | "assistant" | "error";
  content: string;
  /** Respuesta todavía llegando por el stream. */
  streaming?: boolean;
  /**
   * Fuera del historial que se manda al backend: la pregunta de un turno que
   * falló, o el texto parcial de una respuesta que no llegó a `end`.
   */
  excluded?: boolean;
  durationMs?: number;
  costUsd?: number;
}

export type AssistantStatusState = "idle" | "answering";

export interface AssistantSnapshot {
  messages: ChatMessage[];
  status: AssistantStatusState;
  toolLabel: string | null;
  /** Panel abierto: se conserva al navegar entre secciones. */
  open: boolean;
  /** Momento (ms) en que salió la pregunta en curso; null si no hay ninguna. */
  questionStartedAt: number | null;
  /** Último `enabled` que informó el backend, para no esconder el widget en cada navegación. */
  enabled: boolean;
}

/** Historial para el backend: solo turnos completos (pregunta + respuesta final), últimos 24 mensajes. */
export function buildHistory(messages: ChatMessage[]): AssistantHistoryMessage[] {
  return messages
    .filter((m) => m.role !== "error" && !m.excluded && !m.streaming)
    .map((m) => ({ role: m.role as "user" | "assistant", content: m.content }))
    .slice(-MAX_HISTORY_MESSAGES);
}

const INITIAL: AssistantSnapshot = {
  messages: [],
  status: "idle",
  toolLabel: null,
  open: false,
  questionStartedAt: null,
  enabled: false,
};

// El snapshot se reemplaza entero en cada cambio (lo exige useSyncExternalStore).
let state: AssistantSnapshot = INITIAL;
const listeners = new Set<() => void>();

// Estado que no se renderiza.
let abortController: AbortController | null = null;
let nextId = 1;
let conversationStartedAt: number | null = null;
let expiryTimer: ReturnType<typeof setTimeout> | null = null;
let lastWarm = 0;
let ownerUserId: string | null = null;

function setState(patch: Partial<AssistantSnapshot>) {
  state = { ...state, ...patch };
  listeners.forEach((l) => l());
}

const setMessages = (update: (prev: ChatMessage[]) => ChatMessage[]) => setState({ messages: update(state.messages) });

export function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function getSnapshot(): AssistantSnapshot {
  return state;
}

/** "Empezar de nuevo": corta la consulta en curso y vacía la conversación. No cierra el panel. */
export function reset(): void {
  abortController?.abort();
  abortController = null;
  if (expiryTimer) clearTimeout(expiryTimer);
  expiryTimer = null;
  conversationStartedAt = null;
  setState({ messages: [], toolLabel: null, status: "idle", questionStartedAt: null });
}

function scheduleExpiry(delayMs: number) {
  if (expiryTimer) clearTimeout(expiryTimer);
  expiryTimer = setTimeout(() => {
    // Con una consulta en curso no se borra nada (se llevaría la respuesta
    // apenas llega): la conversación vencida se limpia en el próximo `send`.
    if (state.status !== "answering") reset();
  }, delayMs);
}

/** Silencio máximo del servidor durante una respuesta antes de darla por cortada. */
export const STALL_TIMEOUT_MS = 150_000;

export async function send(rawQuestion: string): Promise<void> {
  const question = rawQuestion.trim().slice(0, MAX_QUESTION_CHARS);
  if (!question || state.status === "answering") return;

  if (conversationStartedAt !== null && Date.now() - conversationStartedAt >= CONVERSATION_TTL_MS) reset();
  if (conversationStartedAt === null) {
    conversationStartedAt = Date.now();
    scheduleExpiry(CONVERSATION_TTL_MS);
  }

  const history = buildHistory(state.messages);
  const userId = nextId++;
  const answerId = nextId++;
  setState({
    messages: [...state.messages, { id: userId, role: "user", content: question }],
    toolLabel: null,
    status: "answering",
    questionStartedAt: Date.now(),
  });

  const controller = new AbortController();
  abortController = controller;

  let acc = "";
  let ended = false;
  let errorMessage: string | null = null;
  // Si la conexión queda colgada sin cerrarse, nadie más va a destrabar el
  // estado "respondiendo" (ya no se corta al navegar): se corta por silencio.
  let stalled = false;
  let stallTimer: ReturnType<typeof setTimeout> | null = null;
  const armStallTimer = () => {
    if (stallTimer) clearTimeout(stallTimer);
    stallTimer = setTimeout(() => {
      stalled = true;
      controller.abort();
    }, STALL_TIMEOUT_MS);
  };
  armStallTimer();
  const upsertAnswer = (patch: Partial<ChatMessage>, extra: Partial<AssistantSnapshot> = {}) => {
    const base: ChatMessage = { id: answerId, role: "assistant", content: "" };
    const prev = state.messages;
    setState({
      ...extra,
      messages: prev.some((m) => m.id === answerId)
        ? prev.map((m) => (m.id === answerId ? { ...m, ...patch } : m))
        : [...prev, { ...base, ...patch }],
    });
  };

  try {
    await ask(
      { question, history },
      {
        signal: controller.signal,
        onEvent: (ev) => {
          if (controller.signal.aborted || ended) return;
          armStallTimer();
          if (ev.type === "tool") {
            setState({ toolLabel: ev.label });
          } else if (ev.type === "text") {
            acc += ev.delta;
            upsertAnswer({ content: acc, streaming: true }, { toolLabel: null });
          } else if (ev.type === "reset") {
            // Lo mostrado no era la respuesta: se saca la burbuja (vuelve con el próximo texto).
            acc = "";
            setMessages((prev) => prev.filter((m) => m.id !== answerId));
          } else if (ev.type === "error") {
            errorMessage = ev.message;
          } else {
            ended = true;
            // El texto de `end` manda sobre los deltas acumulados.
            upsertAnswer({
              content: ev.text,
              streaming: false,
              durationMs: ev.durationMs,
              costUsd: ev.costUsd,
            });
          }
        },
      }
    );
  } catch (e) {
    if (controller.signal.aborted && !stalled) return;
    if (!stalled) {
      errorMessage =
        e instanceof AssistantError ? e.message : "No pude responder esta consulta. Probá de nuevo en un rato.";
    }
  } finally {
    if (stallTimer) clearTimeout(stallTimer);
  }
  // Abortada por "Empezar de nuevo", logout u otro usuario: ese estado ya no es de este turno.
  if (abortController !== controller || (controller.signal.aborted && !stalled)) return;
  abortController = null;

  if (!ended) {
    // Turno fallido: se muestra el aviso y nada de ese turno va al historial.
    const warning = errorMessage ?? CUT_MESSAGE;
    setMessages((prev) => [
      ...prev.map((m) => (m.id === userId || m.id === answerId ? { ...m, streaming: false, excluded: true } : m)),
      { id: nextId++, role: "error", content: warning },
    ]);
  }
  setState({ toolLabel: null, status: "idle", questionStartedAt: null });
}

export function setOpen(open: boolean): void {
  if (state.open !== open) setState({ open });
}

export function setEnabled(enabled: boolean): void {
  if (state.enabled !== enabled) setState({ enabled });
}

/**
 * Precalentado del censo: devuelve true (y anota el momento) si ya pasaron
 * 10 minutos del último. Quien recibe true es quien dispara el `warm`.
 */
export function claimWarm(now = Date.now()): boolean {
  if (now - lastWarm < WARM_EVERY_MS) return false;
  lastWarm = now;
  return true;
}

/** Descarta todo: conversación, consulta en curso, panel abierto y precalentado. */
function clearAll(): void {
  reset();
  lastWarm = 0;
  setState({ open: false, enabled: false });
}

/**
 * La conversación pertenece a un usuario. El widget avisa quién está logueado
 * al montarse: si es otro que el dueño de lo que hay guardado, se descarta.
 */
export function bindUser(userId: string | null): void {
  if (userId === ownerUserId) return;
  clearAll();
  ownerUserId = userId;
}

/** Dueño de lo que hay guardado (null: nadie todavía). */
export function getOwnerUserId(): string | null {
  return ownerUserId;
}

/** Cierre de sesión: no queda nada del usuario que se fue. */
export function clearOnLogout(): void {
  clearAll();
  ownerUserId = null;
}

/** Solo para tests: deja el módulo como recién cargado. */
export function __resetAssistantStoreForTests(): void {
  clearOnLogout();
  nextId = 1;
  state = INITIAL;
  listeners.clear();
}
