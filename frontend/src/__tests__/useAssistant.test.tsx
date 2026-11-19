import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";
import { act, renderHook } from "@testing-library/react";
import { CUT_MESSAGE, MAX_HISTORY_MESSAGES, useAssistant } from "@/app/components/assistant/useAssistant";
import {
  __resetAssistantStoreForTests,
  bindUser,
  claimWarm,
  clearOnLogout,
  getSnapshot,
  setOpen,
  WARM_EVERY_MS,
} from "@/app/components/assistant/assistantStore";
import { httpResponse, sse, streamResponse } from "./assistant-test-utils";
import { STALL_TIMEOUT_MS } from "@/app/components/assistant/assistantStore";

const mockFetch = vi.fn();
const okTurn = (text: string) => streamResponse([sse("end", { text, durationMs: 1000, costUsd: 0.001 })]);
const sentBody = (call: number) => JSON.parse(mockFetch.mock.calls[call][1].body);

beforeEach(() => {
  __resetAssistantStoreForTests();
  mockFetch.mockReset();
  vi.stubGlobal("fetch", mockFetch);
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("useAssistant", () => {
  it("camino feliz: etiqueta de herramienta, deltas y el texto final de end manda", async () => {
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    const encoder = new TextEncoder();
    const steps = [
      sse("tool", { label: "revisando oportunidades…" }),
      sse("text", { delta: "Hay 12" }),
      sse("text", { delta: " PDV" }),
      sse("end", { text: "Hay 12 PDVs.", durationMs: 3200, costUsd: 0.004 }),
    ];
    let n = 0;
    mockFetch.mockResolvedValueOnce({
      ok: true,
      status: 200,
      body: {
        getReader: () => ({
          read: async () => {
            if (n === 2) await gate; // frena después del primer delta
            return n < steps.length ? { done: false, value: encoder.encode(steps[n++]) } : { done: true, value: undefined };
          },
        }),
      },
    });

    const { result } = renderHook(() => useAssistant());
    let done!: Promise<void>;
    await act(async () => {
      done = result.current.send("  ¿Cuántos PDVs?  ");
      await new Promise((r) => setTimeout(r, 0));
    });

    // A mitad del stream
    expect(result.current.status).toBe("answering");
    expect(result.current.messages.map((m) => [m.role, m.content, !!m.streaming])).toEqual([
      ["user", "¿Cuántos PDVs?", false],
      ["assistant", "Hay 12", true],
    ]);

    await act(async () => {
      release();
      await done;
    });

    expect(result.current.status).toBe("idle");
    expect(result.current.toolLabel).toBeNull();
    expect(result.current.messages).toHaveLength(2);
    expect(result.current.messages[1]).toMatchObject({
      role: "assistant", content: "Hay 12 PDVs.", streaming: false, durationMs: 3200, costUsd: 0.004,
    });
    expect(sentBody(0)).toEqual({ question: "¿Cuántos PDVs?", history: [] });

    // El turno siguiente manda pregunta + respuesta final como historial
    mockFetch.mockResolvedValueOnce(okTurn("Otra."));
    await act(() => result.current.send("¿Y en Cuyo?"));
    expect(sentBody(1).history).toEqual([
      { role: "user", content: "¿Cuántos PDVs?" },
      { role: "assistant", content: "Hay 12 PDVs." },
    ]);
  });

  it("muestra la etiqueta de la herramienta mientras espera texto", async () => {
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    const encoder = new TextEncoder();
    let n = 0;
    mockFetch.mockResolvedValueOnce({
      ok: true,
      status: 200,
      body: {
        getReader: () => ({
          read: async () => {
            if (n === 0) {
              n++;
              return { done: false, value: encoder.encode(sse("tool", { label: "revisando rutas…" })) };
            }
            await gate;
            if (n === 1) {
              n++;
              return { done: false, value: encoder.encode(sse("end", { text: "ok", durationMs: 1, costUsd: 0 })) };
            }
            return { done: true, value: undefined };
          },
        }),
      },
    });
    const { result } = renderHook(() => useAssistant());
    let done!: Promise<void>;
    await act(async () => {
      done = result.current.send("hola");
      await new Promise((r) => setTimeout(r, 0));
    });
    expect(result.current.toolLabel).toBe("revisando rutas…");
    await act(async () => {
      release();
      await done;
    });
    expect(result.current.toolLabel).toBeNull();
  });

  it("evento error: se muestra como aviso y el turno no entra al historial", async () => {
    mockFetch.mockResolvedValueOnce(
      streamResponse([sse("text", { delta: "Empiezo…" }), sse("error", { message: "Llegaste al límite de consultas por hora." })])
    );
    const { result } = renderHook(() => useAssistant());
    await act(() => result.current.send("pregunta que falla"));

    expect(result.current.status).toBe("idle");
    expect(result.current.messages.map((m) => m.role)).toEqual(["user", "assistant", "error"]);
    expect(result.current.messages[2].content).toBe("Llegaste al límite de consultas por hora.");
    expect(result.current.messages[1].streaming).toBe(false);

    mockFetch.mockResolvedValueOnce(okTurn("ok"));
    await act(() => result.current.send("otra"));
    expect(sentBody(1)).toEqual({ question: "otra", history: [] });
  });

  it("stream que termina sin end: avisa que se cortó", async () => {
    mockFetch.mockResolvedValueOnce(streamResponse([sse("tool", { label: "x" }), sse("text", { delta: "a medias" })]));
    const { result } = renderHook(() => useAssistant());
    await act(() => result.current.send("hola"));

    const last = result.current.messages[result.current.messages.length - 1];
    expect(last).toMatchObject({ role: "error", content: CUT_MESSAGE });
    expect(result.current.status).toBe("idle");
    expect(result.current.toolLabel).toBeNull();
  });

  it("respuesta no-200: error amigable en el chat", async () => {
    mockFetch.mockResolvedValueOnce(httpResponse(503));
    const { result } = renderHook(() => useAssistant());
    await act(() => result.current.send("hola"));
    expect(result.current.messages.map((m) => m.role)).toEqual(["user", "error"]);
    expect(result.current.messages[1].content).toMatch(/no está disponible/);
  });

  it("el historial excluye errores y se limita a los últimos 24 mensajes", async () => {
    const { result } = renderHook(() => useAssistant());
    for (let i = 1; i <= 14; i++) {
      // El turno 5 falla: ni su pregunta ni su error van al historial.
      mockFetch.mockResolvedValueOnce(i === 5 ? streamResponse([sse("error", { message: "falló" })]) : okTurn(`r${i}`));
      await act(() => result.current.send(`p${i}`));
    }
    mockFetch.mockResolvedValueOnce(okTurn("fin"));
    await act(() => result.current.send("última"));

    const { history } = sentBody(14);
    expect(history).toHaveLength(MAX_HISTORY_MESSAGES);
    expect(history.some((m: { content: string }) => m.content === "p5" || m.content === "falló")).toBe(false);
    // 13 turnos buenos (26 mensajes) → quedan los últimos 12: del p2 al r14 (sin el 5).
    expect(history[0]).toEqual({ role: "user", content: "p2" });
    expect(history[23]).toEqual({ role: "assistant", content: "r14" });
    expect(history.every((m: { role: string }, i: number) => m.role === (i % 2 === 0 ? "user" : "assistant"))).toBe(true);
  });

  it("no manda preguntas vacías ni dos a la vez; reset limpia", async () => {
    const { result } = renderHook(() => useAssistant());
    await act(() => result.current.send("   "));
    expect(mockFetch).not.toHaveBeenCalled();

    mockFetch.mockResolvedValueOnce(okTurn("ok"));
    await act(async () => {
      const first = result.current.send("una");
      await result.current.send("dos");
      await first;
    });
    expect(mockFetch).toHaveBeenCalledTimes(1);

    act(() => result.current.reset());
    expect(result.current.messages).toEqual([]);
  });

  it("la conversación se reinicia sola 1 hora después del primer mensaje", async () => {
    vi.useFakeTimers();
    mockFetch.mockResolvedValueOnce(okTurn("ok"));
    const { result } = renderHook(() => useAssistant());
    await act(() => result.current.send("hola"));
    expect(result.current.messages).toHaveLength(2);

    act(() => {
      vi.advanceTimersByTime(59 * 60 * 1000);
    });
    expect(result.current.messages).toHaveLength(2);
    act(() => {
      vi.advanceTimersByTime(60 * 1000);
    });
    expect(result.current.messages).toEqual([]);
  });

  it("al desmontar NO cancela la consulta ni borra la conversación; al remontar está intacta", async () => {
    mockFetch.mockResolvedValueOnce(okTurn("Hay 12 PDVs."));
    const first = renderHook(() => useAssistant());
    await act(() => first.result.current.send("¿Cuántos PDVs?"));
    first.unmount();

    const second = renderHook(() => useAssistant());
    expect(second.result.current.status).toBe("idle");
    expect(second.result.current.messages.map((m) => [m.role, m.content])).toEqual([
      ["user", "¿Cuántos PDVs?"],
      ["assistant", "Hay 12 PDVs."],
    ]);

    // La conversación sigue: el turno siguiente manda el historial previo.
    mockFetch.mockResolvedValueOnce(okTurn("Otra."));
    await act(() => second.result.current.send("¿Y en Cuyo?"));
    expect(sentBody(1).history).toEqual([
      { role: "user", content: "¿Cuántos PDVs?" },
      { role: "assistant", content: "Hay 12 PDVs." },
    ]);
  });

  it("un stream en curso sigue llenando el store tras desmontar y se ve en vivo al remontar", async () => {
    const encoder = new TextEncoder();
    const steps = [
      sse("text", { delta: "Hay 12" }),
      sse("text", { delta: " PDV" }),
      sse("end", { text: "Hay 12 PDVs.", durationMs: 3200, costUsd: 0.004 }),
    ];
    // Cada read() espera su compuerta: el test decide cuándo llega cada chunk.
    const gates = steps.map(() => {
      let open!: () => void;
      const promise = new Promise<void>((r) => (open = r));
      return { promise, open };
    });
    let signal: AbortSignal | undefined;
    let n = 0;
    mockFetch.mockImplementationOnce(async (_url: string, init: RequestInit) => {
      signal = init.signal ?? undefined;
      return {
        ok: true,
        status: 200,
        body: {
          getReader: () => ({
            read: async () => {
              if (n >= steps.length) return { done: true, value: undefined };
              await gates[n].promise;
              return { done: false, value: encoder.encode(steps[n++]) };
            },
          }),
        },
      };
    });
    const tick = () => new Promise((r) => setTimeout(r, 0));

    const first = renderHook(() => useAssistant());
    let done!: Promise<void>;
    await act(async () => {
      done = first.result.current.send("¿Cuántos PDVs?");
      gates[0].open();
      await tick();
    });
    expect(first.result.current.messages[1]).toMatchObject({ content: "Hay 12", streaming: true });

    first.unmount();
    expect(signal?.aborted).toBe(false);

    // Sin ningún widget montado llega otro delta: queda en el store.
    gates[1].open();
    await tick();
    expect(getSnapshot().status).toBe("answering");
    expect(getSnapshot().messages[1]).toMatchObject({ content: "Hay 12 PDV", streaming: true });

    // El widget nuevo arranca con lo acumulado y recibe el final en vivo.
    const second = renderHook(() => useAssistant());
    expect(second.result.current.status).toBe("answering");
    expect(second.result.current.messages[1]).toMatchObject({ content: "Hay 12 PDV", streaming: true });

    await act(async () => {
      gates[2].open();
      await done;
    });
    expect(second.result.current.status).toBe("idle");
    expect(second.result.current.messages[1]).toMatchObject({
      role: "assistant", content: "Hay 12 PDVs.", streaming: false, durationMs: 3200, costUsd: 0.004,
    });
    expect(signal?.aborted).toBe(false);
  });

  it("evento reset: descarta lo mostrado sin dejar una burbuja vacía", async () => {
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    const encoder = new TextEncoder();
    const chunks = [sse("text", { delta: "Voy a revisar eso." }), sse("reset", {}), sse("tool", { label: "revisando…" })];
    let i = 0;
    mockFetch.mockResolvedValue({
      ok: true,
      status: 200,
      body: {
        getReader: () => ({
          read: async () => {
            if (i < chunks.length) return { done: false, value: encoder.encode(chunks[i++]) };
            if (i++ === chunks.length) {
              await gate;
              return { done: false, value: encoder.encode(sse("end", { text: "Son 12.", durationMs: 900, costUsd: 0.001 })) };
            }
            return { done: true, value: undefined };
          },
        }),
      },
    });
    const { result } = renderHook(() => useAssistant());
    let pending!: Promise<void>;
    await act(async () => {
      pending = result.current.send("¿cuántos?");
      await new Promise((r) => setTimeout(r, 20));
    });
    // Tras el reset, mientras corre la herramienta: solo la pregunta, sin burbuja vacía.
    expect(result.current.messages.map((m) => m.role)).toEqual(["user"]);
    expect(result.current.toolLabel).toBe("revisando…");
    await act(async () => {
      release();
      await pending;
    });
    expect(result.current.messages.map((m) => m.content)).toEqual(["¿cuántos?", "Son 12."]);
  });

  it("conexión colgada: corta por silencio y deja volver a preguntar", async () => {
    vi.useFakeTimers();
    try {
      mockFetch.mockImplementation((_url: string, init: { signal: AbortSignal }) =>
        Promise.resolve({
          ok: true,
          status: 200,
          body: {
            getReader: () => ({
              read: () =>
                new Promise((_resolve, reject) => {
                  init.signal.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")));
                }),
            }),
          },
        })
      );
      const { result } = renderHook(() => useAssistant());
      await act(async () => {
        void result.current.send("¿hola?");
        await vi.advanceTimersByTimeAsync(STALL_TIMEOUT_MS - 1000);
      });
      expect(result.current.status).toBe("answering");
      await act(async () => {
        await vi.advanceTimersByTimeAsync(2000);
      });
      expect(result.current.status).toBe("idle");
      expect(result.current.messages.at(-1)).toMatchObject({ role: "error", content: CUT_MESSAGE });
    } finally {
      vi.useRealTimers();
    }
  });

  it("guarda el inicio de la pregunta mientras responde y lo limpia al terminar", async () => {
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    mockFetch.mockImplementationOnce(async () => {
      await gate;
      return okTurn("ok");
    });
    const { result } = renderHook(() => useAssistant());
    const before = Date.now();
    let done!: Promise<void>;
    await act(async () => {
      done = result.current.send("hola");
      await new Promise((r) => setTimeout(r, 0));
    });
    expect(getSnapshot().questionStartedAt).toBeGreaterThanOrEqual(before);
    await act(async () => {
      release();
      await done;
    });
    expect(getSnapshot().questionStartedAt).toBeNull();
  });

  it("cambio de usuario: descarta la conversación, corta la consulta en curso y cierra el panel", async () => {
    bindUser("7");
    mockFetch.mockResolvedValueOnce(okTurn("ok"));
    const { result } = renderHook(() => useAssistant());
    await act(() => result.current.send("hola"));
    act(() => setOpen(true));

    // El mismo usuario vuelve a montar el widget: no se toca nada.
    act(() => bindUser("7"));
    expect(result.current.messages).toHaveLength(2);
    expect(getSnapshot().open).toBe(true);

    let signal: AbortSignal | undefined;
    mockFetch.mockImplementationOnce((_url: string, init: RequestInit) => {
      signal = init.signal ?? undefined;
      return new Promise(() => {});
    });
    await act(async () => {
      void result.current.send("otra");
      await new Promise((r) => setTimeout(r, 0));
    });
    expect(result.current.status).toBe("answering");

    act(() => bindUser("8"));
    expect(signal?.aborted).toBe(true);
    expect(result.current.messages).toEqual([]);
    expect(result.current.status).toBe("idle");
    expect(getSnapshot().open).toBe(false);
    expect(getSnapshot().questionStartedAt).toBeNull();
  });

  it("logout: no queda nada, aunque después entre el mismo usuario", async () => {
    bindUser("7");
    mockFetch.mockResolvedValueOnce(okTurn("ok"));
    const { result } = renderHook(() => useAssistant());
    await act(() => result.current.send("hola"));
    act(() => setOpen(true));

    act(() => clearOnLogout());
    expect(result.current.messages).toEqual([]);
    expect(getSnapshot().open).toBe(false);

    act(() => bindUser("7"));
    expect(result.current.messages).toEqual([]);
  });

  it("\"Empezar de nuevo\" no cierra el panel", async () => {
    mockFetch.mockResolvedValueOnce(okTurn("ok"));
    const { result } = renderHook(() => useAssistant());
    act(() => setOpen(true));
    await act(() => result.current.send("hola"));
    act(() => result.current.reset());
    expect(result.current.messages).toEqual([]);
    expect(getSnapshot().open).toBe(true);
  });

  it("precalentado: como mucho una vez cada 10 minutos, y de nuevo tras cambiar de usuario", () => {
    const t0 = 1_000_000_000_000;
    expect(claimWarm(t0)).toBe(true);
    expect(claimWarm(t0 + WARM_EVERY_MS - 1)).toBe(false);
    expect(claimWarm(t0 + WARM_EVERY_MS)).toBe(true);
    expect(claimWarm(t0 + WARM_EVERY_MS + 1)).toBe(false);
    bindUser("9");
    expect(claimWarm(t0 + WARM_EVERY_MS + 2)).toBe(true);
  });

  it("no guarda la conversación en localStorage ni sessionStorage", async () => {
    mockFetch.mockResolvedValueOnce(okTurn("respuesta secreta"));
    const { result } = renderHook(() => useAssistant());
    await act(() => result.current.send("pregunta secreta"));
    expect(localStorage.length).toBe(0);
    expect(sessionStorage.length).toBe(0);
  });
});
