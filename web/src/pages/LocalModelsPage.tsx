import { useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Cpu, FlaskConical, Plus, RefreshCw, Trash2 } from "lucide-react";
import { localApi, type Cap, type LocalModel } from "../api/local";
import { useLocalStatus } from "../components/local/ModeChrome";
import { Badge } from "../components/ui/Badge";
import { Button } from "../components/ui/Button";
import { Panel } from "../components/ui/Panel";
import { EmptyState, ErrorState, Loading } from "../components/ui/States";
import { setLocalModel, useModeState } from "../state/mode";
import { fmtInt, fmtRelative } from "../lib/format";

const statusTone = { up: "ok", down: "bad", error: "warn", unknown: "neutral" } as const;

function CapBadge({ label, cap }: { label: string; cap: Cap }) {
  const tone = cap.value === "yes" ? "ok" : cap.value === "no" ? "bad" : "neutral";
  const how = cap.source.startsWith("probe:") ? "measured by probe" : cap.source === "not_declared" ? "not declared by the server" : cap.source;
  return <Badge tone={tone} title={`${label}: ${cap.value} (${how})`}>{label}: {cap.value}{cap.source.startsWith("probe:") ? " ✓" : ""}</Badge>;
}

export default function LocalModelsPage() {
  const qc = useQueryClient();
  const status = useLocalStatus();
  const enabled = !!status.data?.enabled;
  const endpoints = useQuery({ queryKey: ["local", "endpoints"], queryFn: ({ signal }) => localApi.endpoints(signal), enabled });
  const models = useQuery({ queryKey: ["local", "models"], queryFn: ({ signal }) => localApi.models(signal), enabled });
  const { localModelKey } = useModeState();
  const refreshAll = () => qc.invalidateQueries({ queryKey: ["local"] });
  const discover = useMutation({ mutationFn: localApi.discover, onSettled: refreshAll });
  const remove = useMutation({ mutationFn: localApi.removeEndpoint, onSettled: refreshAll });
  const refresh = useMutation({ mutationFn: localApi.refreshEndpoint, onSettled: refreshAll });
  const probe = useMutation({ mutationFn: localApi.probe, onSettled: refreshAll });

  if (status.isLoading) return <Loading label="Checking local mode" />;
  if (status.isError) return <div className="p-6"><ErrorState error={status.error} what="local mode status" onRetry={() => status.refetch()} /></div>;
  if (!enabled) {
    return (
      <div className="p-6">
        <EmptyState icon={<Cpu className="size-5" />} title="Local mode is not enabled on this server">
          {status.data?.disabled_reason} See docs/LOCAL_MODE.md.
        </EmptyState>
      </div>
    );
  }

  return (
    <div className="mx-auto max-w-6xl space-y-5 p-4 sm:p-6">
      <header className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold tracking-tight">Local models</h1>
          <p className="text-sm text-subtle">Inference servers on your machines (NIM, vLLM, Ollama, OpenAI-compatible). Capabilities come from the
            server or from probes; anything not reported stays “unknown”.</p>
        </div>
        <Button variant="primary" icon={<RefreshCw className="size-4" aria-hidden />} loading={discover.isPending}
          onClick={() => discover.mutate()}>Discover</Button>
      </header>
      {discover.isError && <ErrorState compact error={discover.error} what="discovery" />}

      <Panel title="Endpoints" id="endpoints" bodyClassName="divide-y divide-line/70">
        {endpoints.isLoading ? <Loading /> : endpoints.data?.endpoints.length ? endpoints.data.endpoints.map((e) => (
          <div key={e.id} className="flex flex-wrap items-center gap-3 px-4 py-3 text-sm">
            <Badge tone={statusTone[e.status]} dot>{e.status}</Badge>
            <div className="min-w-0 flex-1">
              <div className="font-medium">{e.name} <span className="num text-xs text-subtle">{e.url}</span></div>
              <div className="text-xs text-subtle">
                {e.kind ? `${e.kind}${e.version ? ` ${e.version}` : ""}` : "server type unknown"} · {e.model_count} model(s)
                {e.checked_at && <> · checked {fmtRelative(e.checked_at)}</>}{e.latency_s != null && <> · {Math.round(e.latency_s * 1000)} ms</>}
                {e.error && <span className="text-rose-700"> · {e.error}</span>}
              </div>
            </div>
            <Button size="sm" variant="ghost" icon={<RefreshCw className="size-3.5" aria-hidden />}
              loading={refresh.isPending && refresh.variables === e.id} onClick={() => refresh.mutate(e.id)}>Refresh</Button>
            <Button size="sm" variant="ghost" icon={<Trash2 className="size-3.5" aria-hidden />} aria-label={`Remove ${e.name}`}
              onClick={() => remove.mutate(e.id)}>Remove</Button>
          </div>
        )) : <EmptyState title="No endpoints yet">Run Discover to scan this server's local ports, or add one below.</EmptyState>}
        <AddEndpointForm onAdded={refreshAll} />
      </Panel>

      <Panel title="Models" id="models" bodyClassName="divide-y divide-line/70">
        {models.isLoading ? <Loading /> : models.data?.models.length ? models.data.models.map((m) => (
          <ModelRow key={m.key} m={m} selected={m.key === localModelKey} probing={probe.isPending && probe.variables === m.key}
            onProbe={() => probe.mutate(m.key)} />
        )) : <EmptyState title="No models found">Start a model on an inference server, then run Discover.</EmptyState>}
        {probe.isError && <div className="p-3"><ErrorState compact error={probe.error} what="the probe" /></div>}
      </Panel>
    </div>
  );
}

function ModelRow({ m, selected, probing, onProbe }: { m: LocalModel; selected: boolean; probing: boolean; onProbe: () => void }) {
  const probes = m.metadata.probes ?? {};
  return (
    <div className="space-y-2 px-4 py-3 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <span className="num font-medium">{m.id}</span>
        <Badge tone="neutral">{m.server_kind}</Badge>
        {m.metadata.parameter_size && <Badge tone="neutral">{String(m.metadata.parameter_size)}</Badge>}
        {m.metadata.quantization && <Badge tone="neutral">{String(m.metadata.quantization)}</Badge>}
        <span className="text-xs text-subtle">on {m.endpoint_name}</span>
        <div className="ml-auto flex gap-2">
          <Button size="sm" variant="ghost" icon={<FlaskConical className="size-3.5" aria-hidden />} loading={probing}
            disabled={!m.allowed} onClick={onProbe} title="Send small real requests to measure tool calling, streaming and JSON output">Probe</Button>
          <Button size="sm" variant={selected ? "brand" : "secondary"} disabled={!m.allowed}
            icon={selected ? <Check className="size-3.5" aria-hidden /> : undefined}
            onClick={() => setLocalModel(m.key)}>{selected ? "Selected" : "Use for agent"}</Button>
        </div>
      </div>
      <div className="flex flex-wrap gap-1.5">
        <Badge tone="neutral" title={m.context_source}>context: {m.context_window ? fmtInt(m.context_window) : "unknown"}</Badge>
        <CapBadge label="tools" cap={m.tool_calling} />
        <CapBadge label="streaming" cap={m.streaming} />
        <CapBadge label="JSON schema" cap={m.json_schema} />
        <CapBadge label="reasoning" cap={m.reasoning} />
        <Badge tone="neutral">benchmarks: {m.benchmarks.length ? m.benchmarks.length : "not run"}</Badge>
      </div>
      {!m.allowed && <p className="text-xs text-rose-700">{m.blocked_reason}</p>}
      {Object.keys(probes).length > 0 && (
        <ul className="space-y-0.5 text-xs text-subtle">
          {Object.entries(probes).map(([k, p]) => <li key={k}><strong>{k}</strong>: {p.outcome} — {p.detail} <span className="num">({fmtRelative(p.at)})</span></li>)}
        </ul>
      )}
    </div>
  );
}

function AddEndpointForm({ onAdded }: { onAdded: () => void }) {
  const [url, setUrl] = useState("");
  const [name, setName] = useState("");
  const [options, setOptions] = useState("");
  const [optError, setOptError] = useState<string | null>(null);
  const add = useMutation({ mutationFn: localApi.addEndpoint,
    onSuccess: () => { setUrl(""); setName(""); setOptions(""); onAdded(); } });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    let extra: Record<string, unknown> | undefined;
    if (options.trim()) {
      try {
        const v: unknown = JSON.parse(options);
        if (!v || typeof v !== "object" || Array.isArray(v)) throw new Error("not an object");
        extra = v as Record<string, unknown>;
      } catch {
        setOptError("Request options must be a JSON object");
        return;
      }
    }
    setOptError(null);
    add.mutate({ url: url.trim(), name: name.trim() || undefined, extra_body: extra });
  };
  return (
    <form onSubmit={submit} className="flex flex-wrap items-end gap-2 px-4 py-3">
      <label className="flex min-w-60 flex-1 flex-col gap-1 text-xs text-subtle">Endpoint URL
        <input required value={url} onChange={(e) => setUrl(e.target.value)} placeholder="http://spark.local:8000"
          className="h-9 rounded-xl border border-line-strong bg-white px-3 text-sm text-fg" />
      </label>
      <label className="flex w-48 flex-col gap-1 text-xs text-subtle">Name (optional)
        <input value={name} onChange={(e) => setName(e.target.value)} placeholder="DGX Spark"
          className="h-9 rounded-xl border border-line-strong bg-white px-3 text-sm text-fg" />
      </label>
      <label className="flex w-full flex-col gap-1 text-xs text-subtle">Request options (optional JSON, sent with every call)
        <input value={options} onChange={(e) => setOptions(e.target.value)}
          placeholder='{"chat_template_kwargs": {"enable_thinking": false}}'
          className="num h-9 rounded-xl border border-line-strong bg-white px-3 text-xs text-fg" />
      </label>
      <Button type="submit" icon={<Plus className="size-4" aria-hidden />} loading={add.isPending}>Add endpoint</Button>
      {optError && <p role="alert" className="w-full text-xs text-rose-700">{optError}</p>}
      {add.isError &&<div className="w-full"><ErrorState compact error={add.error} what="the endpoint" /></div>}
    </form>
  );
}
