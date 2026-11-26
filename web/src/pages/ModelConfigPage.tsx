import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { RotateCcw } from "lucide-react";
import { platform, type PerfRow, type RoutingInfo } from "../api/platform";
import { Badge } from "../components/ui/Badge";
import { Button } from "../components/ui/Button";
import { Panel } from "../components/ui/Panel";
import { ErrorState, Loading } from "../components/ui/States";
import { useToast } from "../components/ui/Toast";
import { PageHeader, Select, Table, errMsg } from "../components/platform/kit";

const FOCUS = ["code_frontend", "code_backend", "plan", "api_contract", "integration", "test_repair", "debug",
  "security_fix", "security_triage", "general_task", "db_design", "classify_request"];

export default function ModelConfigPage() {
  const qc = useQueryClient();
  const toast = useToast();
  const routing = useQuery({ queryKey: ["models", "routing"], queryFn: platform.routing });
  const perf = useQuery({ queryKey: ["models", "performance"], queryFn: platform.performance, refetchInterval: 30_000 });
  const save = useMutation({
    mutationFn: platform.setRouting,
    onSuccess: (d) => { qc.setQueryData(["models", "routing"], d); toast("ok", "Routing preference saved; it applies to new model calls."); },
    onError: (e) => toast("bad", errMsg(e)),
  });

  return (
    <div className="mx-auto max-w-6xl space-y-6 p-4 sm:p-6 lg:p-10">
      <PageHeader eyebrow="Model intelligence" title="Models and prompts"
        subtitle="Which model handles each task type, which prompt version each agent uses, and how every model has performed on real runs. Only the three slots configured on the server (Nebius Token Factory) can be chosen." />
      {routing.isPending ? <Loading /> : routing.isError ? <ErrorState error={routing.error} what="the model routing" onRetry={() => void routing.refetch()} /> : (
        <>
          <Panel title="Model slots" id="slots">
            <div className="grid gap-3 sm:grid-cols-3">
              {routing.data.slots.map((s) => (
                <div key={s.slot} className="rounded-xl border border-line p-3">
                  <div className="flex items-center justify-between"><span className="text-sm font-semibold">Slot {s.slot}</span>
                    <Badge tone={s.enabled ? "ok" : "warn"} dot>{s.enabled ? "enabled" : "disabled"}</Badge></div>
                  <p className="mt-1 break-all font-mono text-xs">{s.model_id}</p>
                  <p className="mt-2 text-xs text-subtle">reasoning {s.reasoning} · coding {s.coding} · {Math.round(s.context_window / 1024)}k ctx · timeout {s.timeout_s}s</p>
                  {s.price_input_per_1m != null && <p className="text-xs text-subtle">${s.price_input_per_1m} in / ${s.price_output_per_1m} out per 1M tokens</p>}
                </div>
              ))}
            </div>
          </Panel>
          <Routing data={routing.data} busy={save.isPending} onSave={(b) => save.mutate(b)} />
          <Panel title="Prompt versions" id="prompts">
            <p className="mb-3 text-sm text-subtle">Prompts are built from versioned modules. v1 is the original prompt (the evaluation baseline); later versions add modules. Compare versions with <code>scripts/eval_agents.py</code> before switching.</p>
            <div className="grid gap-3 md:grid-cols-3">
              {Object.entries(routing.data.prompts).map(([role, p]) => (
                <div key={role} className="rounded-xl border border-line p-3">
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-sm font-semibold capitalize">{role}</span>
                    <Select aria-label={`${role} prompt version`} value={p.current} disabled={save.isPending}
                      onChange={(e) => save.mutate({ prompts: { [role]: e.target.value } })}
                      options={Object.keys(p.versions).map((v) => [v, v])} className="!w-24" />
                  </div>
                  <ul className="mt-2 space-y-0.5 text-xs text-subtle">
                    {p.versions[p.current]?.modules.map((m) => <li key={m} className="font-mono">{m}</li>)}
                  </ul>
                  <p className="mt-2 text-[11px] text-subtle">digest {p.versions[p.current]?.digest}</p>
                </div>
              ))}
            </div>
          </Panel>
        </>
      )}
      <Panel title="Model performance (from run events)" id="perf">
        {perf.isPending ? <Loading /> : perf.isError ? <ErrorState compact error={perf.error} what="model performance" /> : (
          <div className="space-y-6">
            <p className="text-sm text-subtle">{perf.data.runs_analyzed} runs analysed. Latency is wall time per successful call.</p>
            <PerfTable title="By model" rows={perf.data.models} />
            <PerfTable title="By agent" rows={perf.data.agents} />
          </div>
        )}
      </Panel>
    </div>
  );
}

function Routing({ data, busy, onSave }: { data: RoutingInfo; busy: boolean; onSave: (b: { slots: Record<string, string | null> }) => void }) {
  const rank = (t: string) => (FOCUS.includes(t) ? FOCUS.indexOf(t) : FOCUS.length);
  const rows = [...data.tasks].sort((a, b) => rank(a.task_type) - rank(b.task_type));
  return (
    <Panel title="Routing by task type" id="routing">
      <p className="mb-3 text-sm text-subtle">{data.note}</p>
      <Table head={["Task type", "Needs", "Risk", "Slot", "Model", ""]}>
        {rows.map((t) => (
          <tr key={t.task_type}>
            <td className="px-2 py-1.5 font-mono text-xs">{t.task_type}</td>
            <td className="px-2 py-1.5 text-xs">{t.need} · {t.complexity}</td>
            <td className="px-2 py-1.5 text-xs">{t.risk}</td>
            <td className="px-2 py-1.5">
              <Select aria-label={`slot for ${t.task_type}`} value={t.slot} disabled={busy} className="!w-20"
                onChange={(e) => onSave({ slots: { [t.task_type]: e.target.value === t.default_slot ? null : e.target.value } })}
                options={data.slots.filter((s) => s.enabled).map((s) => [s.slot, s.slot])} />
            </td>
            <td className="px-2 py-1.5 font-mono text-[11px] text-subtle">{t.model_id}</td>
            <td className="px-2 py-1.5">{t.overridden && (
              <Button size="sm" variant="ghost" icon={<RotateCcw className="size-3.5" />} disabled={busy}
                onClick={() => onSave({ slots: { [t.task_type]: null } })}>Default ({t.default_slot})</Button>)}</td>
          </tr>
        ))}
      </Table>
    </Panel>
  );
}

function PerfTable({ title, rows }: { title: string; rows: PerfRow[] }) {
  return (
    <div>
      <h3 className="mb-2 text-sm font-semibold">{title}</h3>
      {rows.length === 0 ? <p className="text-sm text-subtle">No model calls recorded yet.</p> : (
        <Table head={["", "Calls", "Failures", "Success", "p50", "p95", "Tokens in/out", "Tok/s", "Cost"]}>
          {rows.map((r) => (
            <tr key={r.key}>
              <td className="max-w-[18rem] truncate px-2 py-1.5 font-mono text-xs" title={r.key}>{r.key}</td>
              <td className="num px-2 py-1.5">{r.calls}</td>
              <td className="num px-2 py-1.5" title={Object.entries(r.errors).map(([k, v]) => `${k}: ${v}`).join(", ")}>{r.failures}</td>
              <td className="num px-2 py-1.5">{r.success_rate == null ? "-" : `${Math.round(r.success_rate * 100)}%`}</td>
              <td className="num px-2 py-1.5">{r.latency_p50_s ?? "-"}s</td>
              <td className="num px-2 py-1.5">{r.latency_p95_s ?? "-"}s</td>
              <td className="num px-2 py-1.5">{r.input_tokens.toLocaleString()} / {r.output_tokens.toLocaleString()}</td>
              <td className="num px-2 py-1.5">{r.tokens_per_s ?? "-"}</td>
              <td className="num px-2 py-1.5">${r.cost_usd.toFixed(3)}</td>
            </tr>
          ))}
        </Table>
      )}
    </div>
  );
}
