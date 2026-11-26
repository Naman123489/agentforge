// Cloud / Local mode and the selected local model, per browser. The server is still the authority: cloud pages
// call /runs, local pages call /local/*, so the two modes never share requests or storage.
import { useSyncExternalStore } from "react";

export type Mode = "cloud" | "local";
interface ModeState { mode: Mode; localModelKey: string | null }

const KEY = "agentforge:mode";
const listeners = new Set<() => void>();

function read(): ModeState {
  try {
    const v = JSON.parse(localStorage.getItem(KEY) || "{}") as Partial<ModeState>;
    return { mode: v.mode === "local" ? "local" : "cloud", localModelKey: v.localModelKey ?? null };
  } catch {
    return { mode: "cloud", localModelKey: null };
  }
}

let state: ModeState = read();

function write(next: ModeState) {
  state = next;
  try {
    localStorage.setItem(KEY, JSON.stringify(next));
  } catch { /* private mode: keep in memory */ }
  listeners.forEach((l) => l());
}

export function setMode(mode: Mode) {
  if (mode !== state.mode) write({ ...state, mode });
}

export function setLocalModel(localModelKey: string | null) {
  write({ ...state, localModelKey });
}

export function useModeState(): ModeState {
  return useSyncExternalStore((cb) => {
    listeners.add(cb);
    return () => listeners.delete(cb);
  }, () => state);
}
