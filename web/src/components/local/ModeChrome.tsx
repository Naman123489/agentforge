import { useNavigate } from "react-router";
import { useQuery } from "@tanstack/react-query";
import { Cloud, Cpu, Server } from "lucide-react";
import { localApi } from "../../api/local";
import { useModels } from "../../state/queries";
import { setMode, useModeState, type Mode } from "../../state/mode";

export const useLocalStatus = () =>
  useQuery({ queryKey: ["local", "status"], queryFn: ({ signal }) => localApi.status(signal), refetchInterval: 15_000,
    retry: false });

/** Cloud | Local segmented switch. Switching changes which pages (and so which API and storage) are used. */
export function ModeSwitch({ onNavigate }: { onNavigate?: () => void }) {
  const { mode } = useModeState();
  const navigate = useNavigate();
  const go = (m: Mode) => {
    setMode(m);
    navigate(m === "cloud" ? "/runs" : "/local/workspace");
    onNavigate?.();
  };
  return (
    <div role="radiogroup" aria-label="Execution mode" className="grid grid-cols-2 gap-1 rounded-full border border-line bg-white/70 p-1 text-xs font-medium">
      {(["cloud", "local"] as const).map((m) => {
        const on = mode === m;
        const Icon = m === "cloud" ? Cloud : Cpu;
        return (
          <button key={m} role="radio" aria-checked={on} onClick={() => go(m)}
            className={`flex h-7 items-center justify-center gap-1.5 rounded-full transition ${on ? "bg-fg text-white" : "text-muted hover:text-fg"}`}>
            <Icon className="size-3.5" aria-hidden /> {m === "cloud" ? "Cloud" : "Local"}
          </button>
        );
      })}
    </div>
  );
}

/** Always-visible strip: active mode, model and the machine that executes the work. */
export function ContextStrip() {
  const { mode, localModelKey } = useModeState();
  const cloudModels = useModels();
  const local = useLocalStatus();
  if (mode === "cloud") {
    const coding = cloudModels.data?.models.find((m) => m.slot === "coding") ?? cloudModels.data?.models[0];
    return (
      <Strip tone="cloud" mode="Cloud" model={coding ? `${coding.model_id} (+ router slots)` : "Nebius Token Factory"}
        machine="AgentForge server (Nebius Token Factory inference)" />
    );
  }
  const model = localModelKey ? localModelKey.split("::").slice(1).join("::") : "no model selected";
  const ex = local.data?.exec;
  const machine = !local.data ? "checking…" : !local.data.enabled ? "local mode disabled on the server"
    : ex?.reachable ? `${ex.machine} (${ex.os})` : `execution machine unreachable${ex?.url ? ` at ${ex.url}` : ""}`;
  return <Strip tone={ex?.reachable ? "local" : "warn"} mode="Local" model={model} machine={machine} />;
}

function Strip({ tone, mode, model, machine }: { tone: "cloud" | "local" | "warn"; mode: string; model: string; machine: string }) {
  const color = tone === "warn" ? "border-amber-400/40 bg-amber-50 text-amber-900"
    : tone === "local" ? "border-nv-500/30 bg-nv-500/5 text-fg" : "border-line bg-white/60 text-fg";
  return (
    <div role="status" aria-label="Active execution context"
      className={`flex flex-wrap items-center gap-x-4 gap-y-1 border-b px-4 py-1.5 text-xs ${color}`}>
      <span className="inline-flex items-center gap-1.5 font-semibold">
        {mode === "Cloud" ? <Cloud className="size-3.5" aria-hidden /> : <Cpu className="size-3.5" aria-hidden />} {mode} mode
      </span>
      <span className="min-w-0 truncate"><span className="text-subtle">Model </span><span className="num">{model}</span></span>
      <span className="inline-flex min-w-0 items-center gap-1 truncate"><Server className="size-3.5 text-subtle" aria-hidden />
        <span className="text-subtle">Runs on </span>{machine}</span>
    </div>
  );
}
