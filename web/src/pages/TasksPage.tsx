import { useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check as CheckIcon, FileText, ListChecks, Play, Square, Upload, X } from "lucide-react";
import { platform, type TaskDetail, type TaskEvent } from "../api/platform";
import { useRuns } from "../state/queries";
import { Badge } from "../components/ui/Badge";
import { Button } from "../components/ui/Button";
import { Panel } from "../components/ui/Panel";
import { EmptyState, ErrorState, Loading } from "../components/ui/States";
import { useToast } from "../components/ui/Toast";
import { Check, Field, PageHeader, Pre, Select, TextArea, errMsg, fmtTime, statusTone } from "../components/platform/kit";

const RUNNING = ["queued", "running"];

export default function TasksPage() {
  const [params, setParams] = useSearchParams();
  const list = useQuery({ queryKey: ["tasks"], queryFn: platform.tasks, refetchInterval: (q) =>
    (q.state.data?.items ?? []).some((t) => RUNNING.includes(t.status)) ? 3000 : false });
  const selected = params.get("task") ?? list.data?.items[0]?.id ?? null;
  return (
    <div className="mx-auto max-w-6xl space-y-6 p-4 sm:p-6 lg:p-10">
      <PageHeader eyebrow="General intelligence" title="Tasks"
        subtitle="Research, documents, writing, data analysis, charts, file processing, planning and more. The orchestrator classifies each request and routes it to the right agents and tools; app builds go to the build pipeline, audits to the Security agent." />
      <NewTask onCreated={(id) => setParams({ task: id })} />
      <div className="grid gap-4 lg:grid-cols-[18rem_1fr]">
        <Panel title="Recent tasks" id="tasks" bodyClassName="p-2">
          {list.isPending ? <Loading /> : list.isError ? <ErrorState compact error={list.error} what="tasks" onRetry={() => void list.refetch()} /> :
            list.data.items.length === 0 ? <p className="p-2 text-sm text-subtle">No tasks yet.</p> : (
              <ul className="space-y-1">
                {list.data.items.map((t) => (
                  <li key={t.id}>
                    <button type="button" onClick={() => setParams({ task: t.id })} aria-pressed={t.id === selected}
                      className={`w-full rounded-lg px-2 py-1.5 text-left text-sm ${t.id === selected ? "bg-nv-50 text-fg" : "hover:bg-ink-800"}`}>
                      <span className="line-clamp-2">{t.prompt}</span>
                      <span className="mt-1 flex items-center gap-1"><Badge tone={statusTone(t.status)} dot pulse={RUNNING.includes(t.status)}>{t.status.replace("_", " ")}</Badge>
                        <Badge>{t.classification.primary.replace("_", " ")}</Badge></span>
                    </button>
                  </li>
                ))}
              </ul>
            )}
        </Panel>
        {selected ? <TaskView key={selected} id={selected} /> : <EmptyState title="Start a task" icon={<ListChecks className="size-5" />}>Describe what you need above.</EmptyState>}
      </div>
    </div>
  );
}

function NewTask({ onCreated }: { onCreated: (id: string) => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  const runs = useRuns(50);
  const [prompt, setPrompt] = useState("");
  const [files, setFiles] = useState<{ name: string; content: string }[]>([]);
  const [network, setNetwork] = useState(false);
  const [runId, setRunId] = useState("");
  const [budget, setBudget] = useState("0.5");
  const preview = useMutation({ mutationFn: () => platform.classify(prompt, files.length > 0, runId || undefined) });
  const create = useMutation({
    mutationFn: () => platform.createTask({ prompt, inputs: files, allow_network: network, run_id: runId || null, budget_usd: Number(budget) || 0.5 }),
    onSuccess: (t) => { void qc.invalidateQueries({ queryKey: ["tasks"] }); setPrompt(""); setFiles([]); preview.reset(); onCreated(t.id); },
    onError: (e) => toast("bad", errMsg(e)),
  });
  const addFiles = async (list: FileList | null) => {
    const picked = Array.from(list ?? []).slice(0, 10 - files.length);
    const big = picked.find((f) => f.size > 2_000_000);
    if (big) { toast("bad", `${big.name} is larger than 2 MB.`); return; }
    const read = await Promise.all(picked.map(async (f) => ({ name: f.name, content: await f.text() })));
    setFiles([...files, ...read]);
  };
  return (
    <Panel title="New task" id="new-task">
      <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); create.mutate(); }}>
        <TextArea label="What should AgentForge do?" rows={3} value={prompt} onChange={(e) => { setPrompt(e.target.value); preview.reset(); }}
          placeholder="e.g. Analyze the attached sales CSV by region, chart revenue and write a one-page summary" required minLength={3} />
        <div className="grid gap-3 sm:grid-cols-3">
          <div className="text-sm">
            <span className="text-muted">Input files (text, CSV, JSON; up to 10 × 2 MB)</span>
            <label className="mt-1 flex h-9 cursor-pointer items-center gap-2 rounded-lg border border-dashed border-line-strong px-3 text-sm text-muted hover:border-nv-500/50">
              <Upload className="size-4" aria-hidden /> Choose files
              <input type="file" multiple className="sr-only" accept=".csv,.tsv,.json,.txt,.md,.log,.yaml,.yml,.xml,.html"
                onChange={(e) => { void addFiles(e.target.files); e.target.value = ""; }} />
            </label>
          </div>
          <Select label="Project for security / database steps" value={runId} onChange={(e) => setRunId(e.target.value)}
            options={[["", "None"], ...(runs.data?.items ?? []).filter((r) => r.status === "done").map((r) => [r.id, r.prompt.slice(0, 40)] as [string, string])]} />
          <Field label="Budget (USD, Nebius estimate)" type="number" min={0.01} max={20} step={0.05} value={budget} onChange={(e) => setBudget(e.target.value)} />
        </div>
        {files.length > 0 && <ul className="flex flex-wrap gap-1.5">{files.map((f, i) => (
          <li key={i}><Badge>{f.name} <button type="button" aria-label={`Remove ${f.name}`} onClick={() => setFiles(files.filter((_, j) => j !== i))}><X className="size-3" /></button></Badge></li>))}</ul>}
        <Check checked={network} onChange={setNetwork} label="Allow web access without asking each time"
          hint="Public addresses only; private and cloud-metadata addresses are always blocked. Off: every fetch asks for your approval." />
        <div className="flex flex-wrap gap-2">
          <Button type="submit" variant="primary" icon={<Play className="size-4" />} loading={create.isPending} disabled={prompt.trim().length < 3}>Run task</Button>
          <Button onClick={() => preview.mutate()} loading={preview.isPending} disabled={prompt.trim().length < 3}>Preview routing</Button>
        </div>
        {preview.data && (
          <div className="rounded-xl border border-line p-3 text-sm">
            <p><Badge tone="brand">{preview.data.primary.replace("_", " ")}</Badge> {preview.data.complexity} · confidence {Math.round(preview.data.confidence * 100)}% · {preview.data.reason}</p>
            <ol className="mt-2 list-decimal space-y-0.5 pl-5">{preview.data.steps.map((s) => (
              <li key={s.id}>{s.category.replace("_", " ")} → {s.agents.join(", ")} <span className="text-subtle">({s.tools.join(", ")}){s.depends_on.length ? ` after ${s.depends_on.join(", ")}` : ""}</span></li>))}</ol>
          </div>
        )}
      </form>
    </Panel>
  );
}

function TaskView({ id }: { id: string }) {
  const qc = useQueryClient();
  const toast = useToast();
  const q = useQuery({ queryKey: ["task", id], queryFn: () => platform.task(id), refetchInterval: (s) => s.state.data && !RUNNING.includes(s.state.data.status) ? false : 1500 });
  const events = useTimeline(id, q.data?.status);
  const [file, setFile] = useState<string | null>(null);
  const content = useQuery({ queryKey: ["task", id, "file", file], queryFn: () => platform.taskFile(id, file!), enabled: !!file });
  const decide = useMutation({ mutationFn: (a: { id: string; approve: boolean }) => platform.decideApproval(id, a.id, a.approve),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ["task", id] }), onError: (e) => toast("bad", errMsg(e)) });
  const cancel = useMutation({ mutationFn: () => platform.cancelTask(id), onSuccess: () => toast("info", "Cancellation requested."), onError: (e) => toast("bad", errMsg(e)) });
  if (q.isPending) return <Loading />;
  if (q.isError) return <ErrorState error={q.error} what="the task" onRetry={() => void q.refetch()} />;
  const t: TaskDetail = q.data;
  return (
    <div className="min-w-0 space-y-4">
      <Panel title={<span className="flex items-center gap-2">Task <Badge tone={statusTone(t.status)} dot pulse={RUNNING.includes(t.status)}>{t.status.replace("_", " ")}</Badge></span>} id="task-detail"
        actions={RUNNING.includes(t.status) && <Button size="sm" variant="danger" icon={<Square className="size-3.5" />} loading={cancel.isPending} onClick={() => cancel.mutate()}>Cancel</Button>}>
        <p className="text-sm">{t.prompt}</p>
        <p className="mt-2 text-xs text-subtle">Created {fmtTime(t.created_at)} · {t.usage.input_tokens + t.usage.output_tokens > 0 ? `${(t.usage.input_tokens + t.usage.output_tokens).toLocaleString()} tokens · $${t.usage.cost_usd.toFixed(4)} (estimate)` : "no model usage yet"}
          {t.run_id && <> · project <Link className="text-nv-700 hover:underline" to={`/runs/${t.run_id}`}>{t.run_id}</Link></>}</p>
        {t.approvals.length > 0 && (
          <div className="mt-3 space-y-2" role="alert">
            {t.approvals.map((a) => (
              <div key={a.id} className="flex flex-wrap items-center gap-2 rounded-xl border border-amber-400/40 bg-amber-50 px-3 py-2 text-sm">
                <span className="min-w-0 flex-1"><strong>{a.tool}</strong> wants to: <span className="font-mono text-xs">{a.summary}</span> <span className="text-subtle">({a.reason})</span></span>
                <Button size="sm" variant="primary" icon={<CheckIcon className="size-3.5" />} loading={decide.isPending} onClick={() => decide.mutate({ id: a.id, approve: true })}>Approve</Button>
                <Button size="sm" variant="danger" icon={<X className="size-3.5" />} loading={decide.isPending} onClick={() => decide.mutate({ id: a.id, approve: false })}>Deny</Button>
              </div>
            ))}
          </div>
        )}
      </Panel>
      <Panel title="Steps" id="steps">
        <ol className="space-y-2">
          {t.steps.map((s) => (
            <li key={s.id} className="rounded-xl border border-line p-3 text-sm">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-mono text-xs text-subtle">{s.id}</span><span className="font-medium">{s.category.replace("_", " ")}</span>
                <Badge tone={statusTone(s.status)} dot pulse={s.status === "running"}>{s.status.replace("_", " ")}</Badge>
                <span className="text-xs text-subtle">{s.agents.join(", ")}{s.duration_s != null ? ` · ${s.duration_s}s` : ""}</span>
              </div>
              {s.summary && <p className="mt-1 whitespace-pre-wrap text-muted">{s.summary}</p>}
              {s.status === "done_unverified" && <p className="mt-1 text-xs text-amber-800">The agent finished without listing files that could be checked, so the result is not verified.</p>}
            </li>
          ))}
        </ol>
      </Panel>
      {(t.files ?? []).length > 0 && (
        <Panel title="Files" id="files">
          <ul className="flex flex-wrap gap-1.5">{(t.files ?? []).map((f) => (
            <li key={f.path}><button type="button" onClick={() => setFile(f.path)} className={`inline-flex items-center gap-1 rounded-full border px-2.5 py-1 text-xs ${file === f.path ? "border-nv-500/60 bg-nv-50" : "border-line hover:border-nv-500/40"}`}>
              <FileText className="size-3.5" aria-hidden />{f.path}</button></li>))}</ul>
          {file && (content.isPending ? <Loading /> : content.isError ? <ErrorState compact error={content.error} what={file} /> :
            file.endsWith(".svg") ? <img alt={file} className="mt-3 max-h-96 rounded-lg border border-line bg-white" src={`data:image/svg+xml;charset=utf-8,${encodeURIComponent(content.data.content)}`} /> :
              <Pre className="mt-3">{content.data.content}</Pre>)}
        </Panel>
      )}
      <Panel title={`Agent execution (${events.length} events)`} id="timeline">
        <Timeline events={events} />
      </Panel>
    </div>
  );
}

function useTimeline(id: string, status?: string): TaskEvent[] {
  const [events, setEvents] = useState<TaskEvent[]>([]);
  const next = useRef(0);
  useEffect(() => { setEvents([]); next.current = 0; }, [id]);
  useEffect(() => {
    let stop = false;
    const tick = async () => {
      try {
        const r = await platform.taskTimeline(id, next.current);
        if (stop) return;
        if (r.items.length) setEvents((xs) => [...xs, ...r.items]);
        next.current = r.next;
        if (RUNNING.includes(r.status)) setTimeout(() => void tick(), 1500);
      } catch { if (!stop) setTimeout(() => void tick(), 4000); }
    };
    void tick();
    return () => { stop = true; };
  }, [id, status]);
  return events;
}

function Timeline({ events }: { events: TaskEvent[] }) {
  const shown = events.filter((e) => !["model_call", "iteration", "route_decision"].includes(e.type)).slice(-200);
  if (!shown.length) return <p className="text-sm text-subtle">Waiting for events…</p>;
  return (
    <ol className="max-h-[28rem] space-y-1 overflow-auto font-mono text-xs">
      {shown.map((e) => (
        <li key={e.id} className="flex gap-2">
          <span className="shrink-0 text-subtle">{new Date(e.timestamp).toLocaleTimeString()}</span>
          <span className={`shrink-0 ${e.type.includes("fail") || e.type.includes("error") ? "text-rose-700" : e.type.startsWith("tool") ? "text-sky-700" : "text-fg"}`}>{e.type}</span>
          <span className="min-w-0 break-words text-muted">{describe(e)}</span>
        </li>
      ))}
    </ol>
  );
}

function describe(e: TaskEvent): string {
  const d = e.data as Record<string, unknown>;
  switch (e.type) {
    case "tool_call": return `${d.name}(${String(d.args ?? "").slice(0, 160)})`;
    case "tool_result": return `${d.name} ${d.ok ? "ok" : `failed: ${d.error}`} · ${String(d.output ?? "").slice(0, 160)}`;
    case "plan": return String(d.plan ?? "").slice(0, 300);
    case "model_call_ok": return `${d.model_id} · ${d.input_tokens}+${d.output_tokens} tokens · ${d.latency_s}s`;
    case "model_call_failed": return `${d.model_id}: ${d.error_kind} ${String(d.error ?? "").slice(0, 120)}`;
    case "verification_finished": return `${d.passed ? "passed" : "FAILED"}: ${d.output ?? ""}`;
    case "step_finished": case "task_finished": return `${d.status}: ${String(d.summary ?? "").slice(0, 200)}`;
    case "assistant": return String(d.text ?? "").slice(0, 200);
    default: return JSON.stringify(d).slice(0, 200);
  }
}
