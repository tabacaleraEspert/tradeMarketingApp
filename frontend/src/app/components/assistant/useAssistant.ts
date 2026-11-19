/**
 * Conversación con Puchi. El estado vive en `assistantStore` (a nivel módulo),
 * así que sobrevive al desmontaje del widget: este hook solo lo lee.
 */
import { useSyncExternalStore } from "react";
import { getSnapshot, reset, send, subscribe } from "./assistantStore";

export {
  buildHistory,
  CONVERSATION_TTL_MS,
  CUT_MESSAGE,
  MAX_HISTORY_MESSAGES,
  MAX_QUESTION_CHARS,
  type AssistantStatusState,
  type ChatMessage,
} from "./assistantStore";

/** Snapshot completo del store (incluye panel abierto e inicio de la pregunta en curso). */
export function useAssistantSnapshot() {
  return useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
}

export function useAssistant() {
  const { messages, status, toolLabel } = useAssistantSnapshot();
  return { messages, status, toolLabel, send, reset };
}
