import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { PuchiAssistant } from "@/app/components/assistant/PuchiAssistant";
import { PuchiPanel } from "@/app/components/assistant/PuchiPanel";
import { __resetAssistantStoreForTests, getSnapshot } from "@/app/components/assistant/assistantStore";
import type { ChatMessage } from "@/app/components/assistant/useAssistant";
import { assistantApi } from "@/lib/api/assistant";

const loginAs = (id: string) => localStorage.setItem("user", JSON.stringify({ id, name: "Admin", role: "admin" }));
const flush = () => act(async () => { await Promise.resolve(); await Promise.resolve(); });

beforeEach(() => {
  __resetAssistantStoreForTests();
  vi.spyOn(assistantApi, "status").mockResolvedValue({ enabled: true });
  vi.spyOn(assistantApi, "warm").mockResolvedValue({ warming: true });
});
afterEach(() => {
  vi.restoreAllMocks();
  vi.useRealTimers();
});

describe("PuchiAssistant entre montajes", () => {
  it("el panel sigue abierto al remontar y el precalentado no se repite", async () => {
    loginAs("7");
    const first = render(<PuchiAssistant />);
    await flush();
    expect(screen.queryByRole("dialog")).toBeNull();
    fireEvent.click(screen.getByRole("button"));
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(assistantApi.warm).toHaveBeenCalledTimes(1);

    first.unmount();
    render(<PuchiAssistant />);
    // Abierto desde el primer render, sin esperar la consulta de estado.
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    await flush();
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(assistantApi.warm).toHaveBeenCalledTimes(1);
  });

  it("si se monta con otro usuario no muestra nada del anterior", async () => {
    loginAs("7");
    const first = render(<PuchiAssistant />);
    await flush();
    fireEvent.click(screen.getByRole("button"));
    expect(getSnapshot().open).toBe(true);
    first.unmount();

    loginAs("8");
    render(<PuchiAssistant />);
    expect(screen.queryByRole("dialog")).toBeNull();
    await flush();
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(getSnapshot().open).toBe(false);
    // El usuario nuevo sí ve el botón (el backend volvió a decir enabled).
    expect(screen.getByRole("button")).toBeInTheDocument();
  });
});

describe("PuchiPanel: tiempo transcurrido", () => {
  const messages: ChatMessage[] = [{ id: 1, role: "user", content: "hola" }];
  const panel = (toolLabel: string | null, questionStartedAt: number | null, answering = true) => (
    <PuchiPanel
      assistant={{ messages, status: answering ? "answering" : "idle", toolLabel, send: async () => {}, reset: () => {} }}
      avatarState="thinking"
      questionStartedAt={questionStartedAt}
      onClose={() => {}}
    />
  );

  it("aparece pasados los 10 s y avanza de a un segundo", () => {
    vi.useFakeTimers();
    const start = Date.now();
    render(panel("revisando el tablero…", start));
    expect(screen.getByText("revisando el tablero…")).toBeInTheDocument();

    act(() => { vi.advanceTimersByTime(10_000); });
    expect(screen.queryByText(/\d+ s$/)).toBeNull();

    act(() => { vi.advanceTimersByTime(1_000); });
    expect(screen.getByRole("log")).toHaveTextContent("revisando el tablero… 11 s");

    act(() => { vi.advanceTimersByTime(3_000); });
    expect(screen.getByRole("log")).toHaveTextContent("revisando el tablero… 14 s");
  });

  it("al montarse a mitad de una respuesta arranca desde el inicio real de la pregunta", () => {
    vi.useFakeTimers();
    render(panel(null, Date.now() - 25_000));
    expect(screen.getByRole("log")).toHaveTextContent("pensando… 25 s");
  });
});
