import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { Link, useSearchParams } from "react-router";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CircleStop, Cpu, File, Folder, FolderPlus, Send, ShieldAlert, Terminal } from "lucide-react";
import { ACTIVE_SESSION, localApi, streamSessionEvents, type LocalSession, type Outcome, type SessionEvent } from "../api/local";
import { useLocalStatus } from "../components/local/ModeChrome";
import { Badge } from "../components/ui/Badge";
import { Button } from "../components/ui/Button";
import { Panel } from "../components/ui/Panel";
import { EmptyState, ErrorState, Loading } from "../components/ui/States";
import { Tabs } from "../components/ui/Tabs";
import { useModeState } from "../state/mode";
import { fmtTime } from "../lib/format";

const OUTCOME_TONE: Record<string, "ok" | "warn" | "bad" | "live" | "neutral"> = {
  completed: "ok", done_unverified: "warn", failed: "bad", blocked: "warn", incomplete: "warn", cancelled: "neutral",
  running: "live", waiting_approval: "live", starting: "live",
};
const OUTCOME_LABEL: Record<string, string> = {
  completed: "completed (verified)", done_unverified: "done, not verified", incomplete: "incomplete",
  waiting_approval: "waiting for your approval",
};

export default function LocalWorkspacePage() {
  const status = useLocalStatus();
  const [params, setParams] = useSearchParams();
  const ws = params.get("ws") ?? "";
  const sessionId = params.get("session") ?? "";
  const set = (k: string, v: string | null) => {
    const next = new URLSearchParams(params);
    if (v) next.set(k, v); else next.delete(k);
    if (k === "ws") next.delete("session");
    setParams(next, { replace: true });
  };

  if (status.isLoading) return <Loading label="Checking local mode" />;
  if (status.isError) return <div className="p-6"><ErrorState error={status.error} what="local mode status" onRetry={() => status.refetch()} /></div>;
  if (!status.data?.enabled) {
    return <div className="p-6"><EmptyState icon={<Cpu className="size-5" />} title="Local mode is not enabled on this server">
      {status.data?.disabled_reason}</EmptyState></div>;
  }
  if (!status.data.exec?.reachable) {
    return <div className="p-6"><EmptyState icon={<Cpu className="size-5" />} title="The execution machine is not reachable">
      {status.data.exec?.error ?? "Configure AGENTFORGE_EXEC_URL and AGENTFORGE_EXEC_TOKEN_FILE on the server."} Local agents
      cannot run without it, and AgentForge does not fall back to the cloud.</EmptyState></div>;
  }

  return (
    <div className="mx-auto grid max-w-[1500px] gap-4 p-4 lg:grid-cols-12">
      <div className="space-y-4 lg:col-span-4">
        <WorkspacePicker ws={ws} onPick={(v) => set("ws", v)} />
        {ws && <FileExplorer ws={ws} sessionId={sessionId} />}
      </div>
      <div className="space-y-4 lg:col-span-8">
        {ws ? <AgentPanel ws={ws} sessionId={sessionId} onSession={(id) => set("session", id)} />
          : <Panel><EmptyState title="Pick or create a workspace">A workspace is a project folder on the execution machine.</EmptyState></Panel>}
      </div>
    </div>
  );
}

function WorkspacePicker({ ws, onPick }: { ws: string; onPick: (ws: string) => void }) {
  const qc = useQueryClient();
  const list = useQuery({ queryKey: ["local", "workspaces"], queryFn: ({ signal }) => localApi.workspaces(signal) });
  const [name, setName] = useState("");
  const create = useMutation({ mutationFn: localApi.createWorkspace, onSuccess: (r) => {
    setName(""); qc.invalidateQueries({ queryKey: ["local", "workspaces"] }); onPick(r.name);
  } });
  return (
    <Panel title="Project" id="project">
      {list.isError ? <ErrorState compact error={list.error} what="workspaces" /> : (
        <div className="space-y-3">
          <select aria-label="Workspace" value={ws} onChange={(e) => onPick(e.target.value)}
            className="h-9 w-full rounded-xl border border-line-strong bg-white px-3 text-sm">
            <option value="">{list.isLoading ? "Loading…" : "Select a workspace"}</option>
            {list.data?.workspaces.map((w) => <option key={w.name} value={w.name}>{w.name}{w.git ? " (git)" : ""}</option>)}
          </select>
          <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); if (name.trim()) create.mutate(name.trim()); }}>
            <input value={name} onChange={(e) => setName(e.target.value)} placeholder="new-project" aria-label="New workspace name"
              className="h-9 min-w-0 flex-1 rounded-xl border border-line-strong bg-white px-3 text-sm" />
            <Button type="submit" size="md" icon={<FolderPlus className="size-4" aria-hidden />} loading={create.isPending}>Create</Button>
          </form>
          {create.isError && <ErrorState compact error={create.error} what="the workspace" />}
        </div>
      )}
    </Panel>
  );
}

function FileExplorer({ ws, sessionId }: { ws: string; sessionId: string }) {
  const tree = useQuery({ queryKey: ["local", "tree", ws, sessionId], queryFn: ({ signal }) => localApi.tree(ws, signal),
    refetchInterval: 5_000 });
  const [open, setOpen] = useState<string | null>(null);
  const file = useQuery({ queryKey: ["local", "file", ws, open], enabled: !!open,
    queryFn: ({ signal }) => localApi.file(ws, open!, signal) });
  return (
    <Panel title="Files" id="files" bodyClassName="p-0">
      {tree.isLoading ? <Loading /> : tree.isError ? <div className="p-3"><ErrorState compact error={tree.error} what="files" /></div> : (
        <ul className="max-h-72 overflow-y-auto py-1 text-sm">
          {tree.data!.entries.length === 0 && <li className="px-4 py-2 text-subtle">Empty workspace</li>}
          {tree.data!.entries.map((e) => {
            const depth = e.path.split("/").length - 1;
            return (
              <li key={e.path}>
                <button disabled={e.type === "dir"} onClick={() => setOpen(e.path)}
                  className={`flex w-full items-center gap-1.5 px-3 py-0.5 text-left ${open === e.path ? "bg-nv-500/10" : "hover:bg-ink-800"} disabled:cursor-default`}
                  style={{ paddingLeft: 12 + depth * 14 }}>
                  {e.type === "dir" ? <Folder className="size-3.5 text-subtle" aria-hidden /> : <File className="size-3.5 text-subtle" aria-hidden />}
                  <span className={`num truncate ${e.skipped ? "text-subtle" : ""}`}>{e.path.split("/").pop()}</span>
                </button>
              </li>
            );
          })}
        </ul>
      )}
      {open && (
        <div className="border-t border-line/70">
          <div className="num px-4 py-1.5 text-xs text-subtle">{open}</div>
          {file.isLoading ? <Loading /> : file.isError ? <div className="p-3"><ErrorState compact error={file.error} what={open} /></div> : (
            <pre className="max-h-96 overflow-auto bg-ink-900 px-4 py-2 text-xs leading-5 text-fg">
              {file.data?.binary ? "(binary file)" : file.data?.content}
            </pre>
          )}
        </div>
      )}
    </Panel>
  );
}

function useSessionEvents(sessionId: string, active: boolean, onEnd: () => void) {
  const [events, setEvents] = useState<SessionEvent[]>([]);
  const lastId = useRef<string | undefined>(undefined);
  const endRef = useRef(onEnd);
  endRef.current = onEnd;
  useEffect(() => {
    setEvents([]);
    lastId.current = undefined;
  }, [sessionId]);
  useEffect(() => {
    if (!sessionId) return;
    const ctl = new AbortController();
    streamSessionEvents(sessionId, (ev) => {
      lastId.current = ev.id;
      setEvents((prev) => (prev.some((p) => p.id === ev.id) ? prev : [...prev, ev]));
    }, ctl.signal, lastId.current).then(() => { if (!ctl.signal.aborted) endRef.current(); }).catch(() => endRef.current());
    return () => ctl.abort();
  }, [sessionId, active]);
  return events;
}

function AgentPanel({ ws, sessionId, onSession }: { ws: string; sessionId: string; onSession: (id: string) => void }) {
  const qc = useQueryClient();
  const { localModelKey } = useModeState();
  const sessions = useQuery({ queryKey: ["local", "sessions"], queryFn: ({ signal }) => localApi.sessions(signal), refetchInterval: 10_000 });
  const session = useQuery({ queryKey: ["local", "session", sessionId], enabled: !!sessionId,
    queryFn: ({ signal }) => localApi.session(sessionId, signal),
    refetchInterval: (q) => (q.state.data && ACTIVE_SESSION.has(q.state.data.status) ? 2_000 : false) });
  const s = session.data;
  const active = !!s && ACTIVE_SESSION.has(s.status);
  const events = useSessionEvents(sessionId, active, () => qc.invalidateQueries({ queryKey: ["local"] }));
  const [text, setText] = useState("");
  const [verify, setVerify] = useState("");
  const start = useMutation({
    mutationFn: () => s && !active
      ? localApi.message(s.id, text)
      : localApi.createSession({ workspace: ws, model_key: localModelKey!, goal: text,
          limits: verify.trim() ? { verify_command: verify.trim() } : undefined }),
    onSuccess: (r: LocalSession) => { setText(""); onSession(r.id); qc.invalidateQueries({ queryKey: ["local"] }); },
  });
  const cancel = useMutation({ mutationFn: () => localApi.cancel(sessionId), onSettled: () => qc.invalidateQueries({ queryKey: ["local"] }) });
  const mine = sessions.data?.items.filter((x) => x.workspace === ws) ?? [];
  const submit = (e: FormEvent) => { e.preventDefault(); if (text.trim().length >= 3) start.mutate(); };

  return (
    <>
      <Panel title="Agent" id="agent" actions={
        <div className="flex items-center gap-2">
          <select aria-label="Session" value={sessionId} onChange={(e) => onSession(e.target.value)}
            className="h-7 max-w-56 rounded-full border border-line-strong bg-white px-2 text-xs">
            <option value="">New session</option>
            {mine.map((x) => <option key={x.id} value={x.id}>{fmtTime(x.created_at)} · {x.status}</option>)}
          </select>
          {active && <Button size="sm" variant="danger" icon={<CircleStop className="size-3.5" aria-hidden />}
            loading={cancel.isPending} onClick={() => cancel.mutate()}>Cancel</Button>}
        </div>}>
        {s && (
          <div className="mb-3 flex flex-wrap items-center gap-2 text-xs text-subtle">
            <Badge tone={OUTCOME_TONE[s.status] ?? "neutral"} dot pulse={active}>{OUTCOME_LABEL[s.status] ?? s.status}</Badge>
            <span className="num">{s.model_id}</span> on <span>{s.machine.name}</span>
            {s.skills.length > 0 && <span>· skills: {s.skills.join(", ")}</span>}
          </div>
        )}
        {s?.turns.map((t, i) => <Turn key={i} goal={t.goal} outcome={t.outcome} />)}
        {s?.pending_approval && <ApprovalCard session={s} />}
        <form onSubmit={submit} className="mt-3 space-y-2">
          <textarea value={text} onChange={(e) => setText(e.target.value)} rows={3} disabled={active}
            placeholder={active ? "The agent is working…" : s ? "Follow-up instruction" : "What should the agent do in this project?"}
            aria-label="Instruction" className="w-full rounded-2xl border border-line-strong bg-white p-3 text-sm disabled:opacity-60" />
          {!s && (
            <input value={verify} onChange={(e) => setVerify(e.target.value)} aria-label="Verification command"
              placeholder="Optional verification command, e.g. python -m pytest -q (the task only counts as completed if it passes)"
              className="h-9 w-full rounded-xl border border-line-strong bg-white px-3 text-xs" />
          )}
          <div className="flex items-center justify-between gap-2">
            <span className="text-xs text-subtle">
              {localModelKey ? <>Model: <span className="num">{localModelKey.split("::").slice(1).join("::")}</span></>
                : <>No model selected — <Link className="text-nv-700 hover:underline" to="/local/models">choose one</Link></>}
            </span>
            <Button type="submit" variant="primary" icon={<Send className="size-4" aria-hidden />} loading={start.isPending}
              disabled={active || !localModelKey || text.trim().length < 3}>{s && !active ? "Send" : "Start"}</Button>
          </div>
          {start.isError && <ErrorState compact error={start.error} what="the agent session" />}
        </form>
      </Panel>
      {sessionId && <Activity events={events} />}
    </>
  );
}

function Turn({ goal, outcome }: { goal: string; outcome: Outcome | null }) {
  return (
    <div className="mb-3 space-y-2">
      <div className="ml-auto max-w-[85%] rounded-2xl bg-fg px-3 py-2 text-sm text-white">{goal}</div>
      {outcome && (
        <div className="max-w-[90%] rounded-2xl border border-line bg-white px-3 py-2 text-sm">
          <div className="mb-1 flex items-center gap-2">
            <Badge tone={OUTCOME_TONE[outcome.status] ?? "neutral"}>{OUTCOME_LABEL[outcome.status] ?? outcome.status}</Badge>
            {outcome.iterations != null && <span className="text-xs text-subtle">{outcome.iterations} steps</span>}
          </div>
          <p className="whitespace-pre-wrap">{outcome.summary}</p>
          {outcome.verification && (
            <p className={`mt-1 text-xs ${outcome.verification.passed ? "text-emerald-700" : "text-rose-700"}`}>
              Verification <code>{outcome.verification.command}</code>: {outcome.verification.passed ? "passed" : `failed (exit ${outcome.verification.exit_code})`}
            </p>
          )}
          {outcome.error && <p className="mt-1 text-xs text-rose-700">{outcome.error.kind}{outcome.error.detail ? `: ${outcome.error.detail}` : ""}</p>}
        </div>
      )}
    </div>
  );
}

function ApprovalCard({ session }: { session: LocalSession }) {
  const qc = useQueryClient();
  const a = session.pending_approval!;
  const decide = useMutation({ mutationFn: (d: "approve" | "deny") => localApi.decide(session.id, a.id, d),
    onSettled: () => qc.invalidateQueries({ queryKey: ["local", "session", session.id] }) });
  return (
    <div role="alertdialog" aria-label="Approval required" className="rounded-2xl border border-amber-400/50 bg-amber-50 p-3 text-sm">
      <div className="flex items-center gap-2 font-medium text-amber-900"><ShieldAlert className="size-4" aria-hidden /> The agent wants to run a protected action</div>
      <pre className="num mt-2 whitespace-pre-wrap rounded-xl bg-white/80 p-2 text-xs">{a.summary}</pre>
      <p className="mt-1 text-xs text-amber-900">Why approval is needed: {a.reasons.join("; ")}</p>
      <div className="mt-2 flex gap-2">
        <Button size="sm" variant="danger" loading={decide.isPending && decide.variables === "approve"} onClick={() => decide.mutate("approve")}>Approve once</Button>
        <Button size="sm" loading={decide.isPending && decide.variables === "deny"} onClick={() => decide.mutate("deny")}>Deny</Button>
      </div>
      {decide.isError && <ErrorState compact error={decide.error} what="the decision" />}
    </div>
  );
}

function Activity({ events }: { events: SessionEvent[] }) {
  const [tab, setTab] = useState<"timeline" | "terminal" | "tools">("timeline");
  const terminal = useMemo(() => events.filter((e) => e.type === "tool_result" && (e.data.name === "run_command")), [events]);
  const tools = useMemo(() => events.filter((e) => e.type === "tool_result"), [events]);
  return (
    <Panel bodyClassName="p-0">
      <div className="pt-2">
        <Tabs active={tab} onChange={setTab} label="Session activity"
          tabs={[{ key: "timeline", label: `Timeline (${events.length})` }, { key: "terminal", label: `Terminal (${terminal.length})` },
                 { key: "tools", label: `Tools (${tools.length})` }]} />
      </div>
      <div className="max-h-[560px] overflow-y-auto">
        {tab === "timeline" && <Timeline events={events} />}
        {tab === "terminal" && <TerminalView events={terminal} />}
        {tab === "tools" && (
          <ul className="divide-y divide-line/70 text-sm">
            {tools.map((e) => (
              <li key={e.id} className="flex items-center gap-2 px-4 py-1.5">
                <Badge tone={e.data.ok ? "ok" : "bad"}>{e.data.ok ? "ok" : String(e.data.error ?? "error")}</Badge>
                <span className="num">{String(e.data.name)}</span>
                <span className="ml-auto num text-xs text-subtle">{String(e.data.duration_s)}s</span>
              </li>
            ))}
            {tools.length === 0 && <li className="px-4 py-3 text-subtle">No tool calls yet</li>}
          </ul>
        )}
      </div>
    </Panel>
  );
}

function Timeline({ events }: { events: SessionEvent[] }) {
  const shown = events.filter((e) => !["model_call", "iteration"].includes(e.type));
  return (
    <ol className="divide-y divide-line/60 text-sm">
      {shown.map((e) => <li key={e.id} className="px-4 py-2"><EventLine ev={e} /></li>)}
      {shown.length === 0 && <li className="px-4 py-3 text-subtle">Waiting for events…</li>}
    </ol>
  );
}

function EventLine({ ev }: { ev: SessionEvent }) {
  const d = ev.data as Record<string, any>; // eslint-disable-line @typescript-eslint/no-explicit-any
  const t = <span className="num mr-2 text-xs text-subtle">{fmtTime(ev.timestamp)}</span>;
  switch (ev.type) {
    case "plan": return <div>{t}<strong>{d.revised ? "Plan revised" : "Plan"}</strong><pre className="mt-1 whitespace-pre-wrap text-xs">{d.plan}</pre></div>;
    case "assistant": return <div>{t}<span className="whitespace-pre-wrap">{d.text}</span></div>;
    case "tool_call": return <div>{t}<Badge tone="neutral">{d.name}</Badge> <code className="text-xs text-subtle">{d.args}</code></div>;
    case "tool_result": return <div>{t}<Badge tone={d.ok ? "ok" : "bad"}>{d.ok ? "ok" : d.error}</Badge>
      <pre className="mt-1 max-h-40 overflow-auto whitespace-pre-wrap rounded-lg bg-ink-900 p-2 text-xs">{String(d.output ?? "").slice(0, 3000)}</pre></div>;
    case "model_result": return <div className="text-xs text-subtle">{t}model replied in {d.latency_s}s · {d.output_tokens ?? "?"} tokens · tools: {d.tool_mode}</div>;
    case "model_error": return <div className="text-rose-700">{t}model error: {d.kind} — {d.detail}</div>;
    case "recovery": return <div className="text-amber-800">{t}recovery: {d.reason}{d.tool ? ` (${d.tool})` : ""}</div>;
    case "context_compacted": return <div className="text-xs text-subtle">{t}context compacted (~{d.est_tokens} of {d.context_window} tokens)</div>;
    case "approval_required": return <div className="text-amber-800">{t}approval required: <code>{d.summary}</code></div>;
    case "approval_decided": return <div>{t}approval {d.decision}</div>;
    case "verification_started": return <div>{t}verifying with <code>{d.command}</code></div>;
    case "verification_finished": return <div className={d.passed ? "text-emerald-700" : "text-rose-700"}>{t}verification {d.passed ? "passed" : "failed"} (exit {String(d.exit_code)})</div>;
    case "finished": return <div>{t}<strong>Finished: {OUTCOME_LABEL[d.status] ?? d.status}</strong> — {d.summary}</div>;
    case "session_started": return <div>{t}Session started: <span className="num">{d.model}</span> on {d.machine?.name} · context {d.context_window ?? "unknown"} · tools {d.tool_mode}</div>;
    default: return <div className="text-xs text-subtle">{t}{ev.type}</div>;
  }
}

function TerminalView({ events }: { events: SessionEvent[] }) {
  if (!events.length) return <EmptyState icon={<Terminal className="size-5" />} title="No commands yet" />;
  return (
    <div className="space-y-3 bg-[#111318] p-4 font-mono text-xs leading-5 text-[#e6e8ee]">
      {events.map((e) => {
        const d = e.data.data as Record<string, unknown> | undefined;
        return (
          <div key={e.id}>
            <div className="text-[#9be15d]">$ {String(d?.command ?? "")} <span className="text-[#8a90a0]">(cwd {String(d?.cwd ?? ".")})</span></div>
            <pre className="whitespace-pre-wrap">{String(d?.stdout ?? "")}</pre>
            {d?.stderr ? <pre className="whitespace-pre-wrap text-[#ff9b9b]">{String(d.stderr)}</pre> : null}
            <div className={e.data.ok ? "text-[#8a90a0]" : "text-[#ff9b9b]"}>
              [{d?.timed_out ? "timed out" : `exit ${String(d?.exit_code)}`} · {String(d?.duration_s)}s]
            </div>
          </div>
        );
      })}
    </div>
  );
}
