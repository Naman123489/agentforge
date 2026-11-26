import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Database, PlugZap, Trash2 } from "lucide-react";
import { platform, type DbConnection, type MigrationPlan, type QueryResult } from "../api/platform";
import { useRuns } from "../state/queries";
import { Badge } from "../components/ui/Badge";
import { Button } from "../components/ui/Button";
import { ConfirmDialog } from "../components/ui/ConfirmDialog";
import { Panel } from "../components/ui/Panel";
import { EmptyState, ErrorState, Loading } from "../components/ui/States";
import { useToast } from "../components/ui/Toast";
import { Check, Field, PageHeader, Pre, Select, Table, TextArea, errMsg, fmtTime, statusTone } from "../components/platform/kit";

export default function DatabasesPage() {
  const conns = useQuery({ queryKey: ["db", "connections"], queryFn: platform.dbConnections });
  const [selected, setSelected] = useState<string | null>(null);
  const items = conns.data?.items ?? [];
  const current = items.find((c) => c.id === selected) ?? items[0];
  return (
    <div className="mx-auto max-w-6xl space-y-6 p-4 sm:p-6 lg:p-10">
      <PageHeader eyebrow="Database ecosystem" title="Databases"
        subtitle="Connect Supabase (first-class) or a local SQLite database, inspect before changing anything, apply analysed migrations with a recorded history, and verify CRUD. Credentials are write-only and never reach the browser again." />
      <div className="grid gap-4 lg:grid-cols-2">
        <Recommend />
        <NewConnection onCreated={(id) => setSelected(id)} />
      </div>
      <Panel title="Connections" id="conns">
        {conns.isPending ? <Loading /> : conns.isError ? <ErrorState compact error={conns.error} what="database connections" onRetry={() => void conns.refetch()} /> :
          items.length === 0 ? <EmptyState title="No database connected" icon={<Database className="size-5" />}>Add a Supabase project or a SQLite file above.</EmptyState> : (
            <div className="flex flex-wrap gap-2">
              {items.map((c) => (
                <button key={c.id} type="button" onClick={() => setSelected(c.id)} aria-pressed={current?.id === c.id}
                  className={`rounded-xl border px-3 py-2 text-left text-sm ${current?.id === c.id ? "border-nv-500/60 bg-nv-50/50" : "border-line hover:border-nv-500/40"}`}>
                  <span className="font-medium">{c.name}</span> <Badge>{c.adapter}</Badge> <Badge tone={c.environment === "production" ? "warn" : "neutral"}>{c.environment}</Badge>
                  {c.last_test && <Badge tone={c.last_test.ok ? "ok" : "bad"} dot className="ml-1">{c.last_test.ok ? "reachable" : "failed"}</Badge>}
                </button>
              ))}
            </div>
          )}
      </Panel>
      {current && <ConnectionDetail key={current.id} c={current} />}
    </div>
  );
}

function Recommend() {
  const [text, setText] = useState("");
  const m = useMutation({ mutationFn: () => platform.dbRecommend(text) });
  const adapters = useQuery({ queryKey: ["db", "adapters"], queryFn: platform.dbAdapters });
  return (
    <Panel title="Which database?" id="recommend">
      <form className="space-y-2" onSubmit={(e) => { e.preventDefault(); m.mutate(); }}>
        <TextArea label="Describe the app's data needs" rows={3} value={text} onChange={(e) => setText(e.target.value)}
          placeholder="e.g. multi-user task app with file uploads and live updates" />
        <Button type="submit" size="sm" loading={m.isPending} disabled={text.trim().length < 3}>Recommend</Button>
      </form>
      {m.data && <p className="mt-3 text-sm"><Badge tone="brand">{m.data.recommended}</Badge> {m.data.reason}.
        {!m.data.available_in_agentforge && " (Not yet connectable in AgentForge.)"} <span className="text-subtle">{m.data.note}</span></p>}
      {m.isError && <ErrorState compact error={m.error} what="the recommendation" />}
      <ul className="mt-4 flex flex-wrap gap-1.5">
        {(adapters.data?.adapters ?? []).map((a) => (
          <li key={a.key}><Badge tone={a.available ? "ok" : "neutral"} title={a.reason ?? a.kind}>{a.name}{a.available ? "" : " (planned)"}</Badge></li>
        ))}
      </ul>
    </Panel>
  );
}

function NewConnection({ onCreated }: { onCreated: (id: string) => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [adapter, setAdapter] = useState<"supabase" | "sqlite">("supabase");
  const [name, setName] = useState("");
  const [ref, setRef] = useState("");
  const [path, setPath] = useState("db/sqlite/app.db");
  const [token, setToken] = useState("");
  const [env, setEnv] = useState("development");
  const m = useMutation({
    mutationFn: () => platform.dbCreate({ name, adapter, environment: env,
      config: adapter === "supabase" ? { project_ref: ref.trim() } : { path: path.trim() },
      credential: adapter === "supabase" ? token.trim() : undefined }),
    onSuccess: (c) => { setToken(""); void qc.invalidateQueries({ queryKey: ["db", "connections"] }); onCreated(c.id); toast("ok", `Connection ${c.name} saved. Test it next.`); },
    onError: (e) => toast("bad", errMsg(e)),
  });
  return (
    <Panel title="Add a connection" id="new-conn">
      <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); m.mutate(); }}>
        <div className="grid gap-3 sm:grid-cols-2">
          <Select label="Database" value={adapter} onChange={(e) => setAdapter(e.target.value as "supabase" | "sqlite")} options={[["supabase", "Supabase"], ["sqlite", "SQLite (local file)"]]} />
          <Select label="Environment" value={env} onChange={(e) => setEnv(e.target.value)} options={[["development", "Development"], ["staging", "Staging"], ["production", "Production (every migration confirmed)"]]} />
        </div>
        <Field label="Name" value={name} onChange={(e) => setName(e.target.value)} required maxLength={80} />
        {adapter === "supabase" ? (
          <>
            <Field label="Project ref" value={ref} onChange={(e) => setRef(e.target.value)} placeholder="20 characters, Project Settings -> General" pattern="[a-z0-9]{20}" required />
            <Field label="Personal access token" type="password" autoComplete="off" value={token} onChange={(e) => setToken(e.target.value)} required
              hint={<>Create one at supabase.com/dashboard/account/tokens. Stored server-side only; or enter <code>env:SUPABASE_ACCESS_TOKEN</code> to use a server environment variable. The service-role key is never needed.</>} />
          </>
        ) : (
          <Field label="File path (inside the AgentForge data folder)" value={path} onChange={(e) => setPath(e.target.value)} required hint="e.g. db/sqlite/app.db or runs/<run id>/project/backend/app.db" />
        )}
        <Button type="submit" variant="primary" loading={m.isPending} disabled={!name.trim()}>Save connection</Button>
      </form>
    </Panel>
  );
}

function ConnectionDetail({ c }: { c: DbConnection }) {
  const qc = useQueryClient();
  const toast = useToast();
  const refresh = () => void qc.invalidateQueries({ queryKey: ["db", "connections"] });
  const test = useMutation({ mutationFn: () => platform.dbTest(c.id), onSuccess: (r) => { refresh(); toast(r.ok ? "ok" : "bad", r.detail); }, onError: (e) => toast("bad", errMsg(e)) });
  const schema = useMutation({ mutationFn: () => platform.dbSchema(c.id), onSuccess: refresh, onError: (e) => toast("bad", errMsg(e)) });
  const types = useMutation({ mutationFn: () => platform.dbTypes(c.id), onError: (e) => toast("bad", errMsg(e)) });
  const [confirmVerify, setConfirmVerify] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const verify = useMutation({ mutationFn: () => platform.dbVerify(c.id), onSettled: () => setConfirmVerify(false), onError: (e) => toast("bad", errMsg(e)) });
  const del = useMutation({ mutationFn: () => platform.dbDelete(c.id), onSuccess: () => { refresh(); toast("ok", "Connection removed (the database itself was not touched)."); } });
  return (
    <div className="space-y-4">
      <Panel title={`${c.name} (${c.adapter})`} id="detail" actions={
        <div className="flex flex-wrap gap-2">
          <Button size="sm" icon={<PlugZap className="size-3.5" />} loading={test.isPending} onClick={() => test.mutate()}>Test</Button>
          <Button size="sm" loading={schema.isPending} onClick={() => schema.mutate()}>Inspect schema</Button>
          <Button size="sm" loading={types.isPending} onClick={() => types.mutate()}>Generate types</Button>
          <Button size="sm" onClick={() => setConfirmVerify(true)}>Verify CRUD</Button>
          <Button size="sm" variant="danger" icon={<Trash2 className="size-3.5" />} onClick={() => setConfirmDelete(true)}>Remove</Button>
        </div>}>
        <dl className="grid gap-2 text-sm sm:grid-cols-3">
          <div><dt className="text-subtle">Config</dt><dd className="font-mono text-xs">{JSON.stringify(c.config)}</dd></div>
          <div><dt className="text-subtle">Credential</dt><dd>{c.credential.set ? <Badge tone="ok">{c.credential.source === "stored" ? `stored ${c.credential.hint ?? ""}` : c.credential.source}</Badge> : <Badge tone={c.adapter === "sqlite" ? "neutral" : "warn"}>{c.adapter === "sqlite" ? "not needed" : "missing"}</Badge>}</dd></div>
          <div><dt className="text-subtle">Last test</dt><dd>{c.last_test ? `${c.last_test.ok ? "ok" : "failed"}: ${c.last_test.detail}` : "never"}</dd></div>
        </dl>
        {verify.data && (
          <div className="mt-3 text-sm"><Badge tone={verify.data.verified ? "ok" : "bad"} dot>{verify.data.verified ? "CRUD verified" : "CRUD verification failed"}</Badge>
            <span className="ml-2 text-subtle">{verify.data.steps.map((s) => `${s.step} ${s.passed ? "✓" : "✗"}`).join(" · ")}</span>
            {verify.data.steps.find((s) => s.error) && <Pre className="mt-2">{verify.data.steps.find((s) => s.error)?.error}</Pre>}</div>
        )}
      </Panel>
      {schema.data && (
        <Panel title={`Schema (${schema.data.tables.length} tables, inspected ${fmtTime(schema.data.inspected_at)})`} id="schema">
          {schema.data.lint.tables_without_rls.length > 0 && <p className="mb-2 text-sm text-rose-700">Tables without row-level security: {schema.data.lint.tables_without_rls.join(", ")}</p>}
          {schema.data.lint.policies_allowing_all_rows.length > 0 && <p className="mb-2 text-sm text-amber-700">Policies allowing every row: {schema.data.lint.policies_allowing_all_rows.join(", ")}</p>}
          <Table head={["Table", "Columns", "Relations", "RLS", "Rows"]}>
            {schema.data.tables.map((t) => (
              <tr key={`${t.schema_name}.${t.name}`}>
                <td className="px-2 py-1.5 font-mono text-xs">{t.schema_name}.{t.name}</td>
                <td className="px-2 py-1.5 text-xs">{t.columns.map((col) => `${col.name}${col.primary_key ? "*" : ""}: ${col.type}`).join(", ")}</td>
                <td className="px-2 py-1.5 text-xs">{t.foreign_keys.map((f) => `${f.column} → ${f.ref_table}`).join(", ") || "-"}</td>
                <td className="px-2 py-1.5">{t.rls_enabled == null ? <span className="text-xs text-subtle">n/a</span> : <Badge tone={t.rls_enabled ? "ok" : "bad"}>{t.rls_enabled ? `on (${t.policies.length})` : "off"}</Badge>}</td>
                <td className="num px-2 py-1.5">{t.row_estimate ?? "-"}</td>
              </tr>
            ))}
          </Table>
          {Object.keys(schema.data.extras).length > 0 && <details className="mt-3 text-sm"><summary className="cursor-pointer text-muted">Storage, functions, auth and advisors</summary><Pre>{JSON.stringify(schema.data.extras, null, 2)}</Pre></details>}
        </Panel>
      )}
      {types.data && <Panel title="TypeScript types" id="types"><Pre>{types.data.content || "(empty)"}</Pre></Panel>}
      <div className="grid gap-4 lg:grid-cols-2">
        <QueryConsole id={c.id} />
        <Migrations c={c} />
      </div>
      {c.history.length > 0 && (
        <Panel title="Migration history" id="mig-history">
          <Table head={["#", "Name", "Status", "Destructive", "When"]}>
            {c.history.slice().reverse().map((h) => (
              <tr key={h.seq}><td className="num px-2 py-1.5">{h.seq}</td><td className="px-2 py-1.5">{h.name} <span className="font-mono text-[11px] text-subtle">{h.file}</span></td>
                <td className="px-2 py-1.5"><Badge tone={statusTone(h.status)}>{h.status}</Badge></td><td className="px-2 py-1.5">{h.destructive ? <Badge tone="warn">yes</Badge> : "no"}</td>
                <td className="px-2 py-1.5 text-xs text-subtle">{fmtTime(h.at)}</td></tr>
            ))}
          </Table>
        </Panel>
      )}
      <ConfirmDialog open={confirmVerify} title="Verify CRUD on this database?" confirmLabel="Run verification" busy={verify.isPending}
        onConfirm={() => verify.mutate()} onClose={() => setConfirmVerify(false)}>
        <p>AgentForge creates a temporary table <code>af_verify_*</code>, inserts, reads, updates and deletes one row, then drops the table. No existing data is touched.</p>
        {c.environment === "production" && <p className="font-medium text-amber-800">This is a production connection.</p>}
      </ConfirmDialog>
      <ConfirmDialog open={confirmDelete} title="Remove this connection?" confirmLabel="Remove" danger busy={del.isPending}
        onConfirm={() => del.mutate()} onClose={() => setConfirmDelete(false)}>
        <p>The stored credential is deleted. The database and its data are not changed.</p>
      </ConfirmDialog>
    </div>
  );
}

function QueryConsole({ id }: { id: string }) {
  const [sql, setSql] = useState("select 1 as ok");
  const m = useMutation<QueryResult>({ mutationFn: () => platform.dbQuery(id, sql) });
  return (
    <Panel title="Read-only query" id="query">
      <form className="space-y-2" onSubmit={(e) => { e.preventDefault(); m.mutate(); }}>
        <TextArea label="SELECT / WITH / EXPLAIN only" rows={4} value={sql} onChange={(e) => setSql(e.target.value)} className="font-mono" />
        <Button type="submit" size="sm" loading={m.isPending}>Run</Button>
      </form>
      {m.isError && <ErrorState compact error={m.error} what="the query" />}
      {m.data && (
        <div className="mt-3">
          <Table head={m.data.columns}>
            {m.data.rows.map((r, i) => <tr key={i}>{r.map((v, j) => <td key={j} className="px-2 py-1 font-mono text-xs">{v === null ? "null" : String(v)}</td>)}</tr>)}
          </Table>
          <p className="mt-1 text-xs text-subtle">{m.data.row_count} row(s){m.data.truncated ? " (truncated)" : ""}</p>
        </div>
      )}
    </Panel>
  );
}

function Migrations({ c }: { c: DbConnection }) {
  const qc = useQueryClient();
  const toast = useToast();
  const runs = useRuns(50);
  const [name, setName] = useState("");
  const [sql, setSql] = useState("");
  const [plan, setPlan] = useState<MigrationPlan | null>(null);
  const [ack, setAck] = useState(false);
  const [runId, setRunId] = useState("");
  const design = useMutation({ mutationFn: () => platform.dbDesign(runId, c.adapter === "supabase" ? "postgres" : "sqlite"),
    onSuccess: (d) => { setSql(d.sql); setName(name || "initial_schema"); setPlan(null); }, onError: (e) => toast("bad", errMsg(e)) });
  const planM = useMutation({ mutationFn: () => platform.dbPlan(c.id, sql), onSuccess: (p) => { setPlan(p); setAck(false); }, onError: (e) => toast("bad", errMsg(e)) });
  const apply = useMutation({
    mutationFn: () => platform.dbApply(c.id, { name, sql, confirm_token: plan?.requires_confirmation ? plan.confirm_token : null }),
    onSuccess: (r) => { toast("ok", `Migration applied${r.warnings.length ? ` with ${r.warnings.length} warning(s)` : ""}.`); setPlan(null); void qc.invalidateQueries({ queryKey: ["db", "connections"] }); },
    onError: (e) => toast("bad", errMsg(e)),
  });
  const done = (runs.data?.items ?? []).filter((r) => r.status === "done");
  return (
    <Panel title="Migrations" id="migrations">
      <div className="mb-3 flex flex-wrap items-end gap-2">
        <div className="min-w-[12rem] flex-1"><Select label="Generate from a run's API contract" value={runId} onChange={(e) => setRunId(e.target.value)}
          options={[["", "Choose a verified run"], ...done.map((r) => [r.id, r.prompt.slice(0, 48)] as [string, string])]} /></div>
        <Button size="sm" disabled={!runId} loading={design.isPending} onClick={() => design.mutate()}>Generate schema</Button>
      </div>
      <form className="space-y-2" onSubmit={(e) => { e.preventDefault(); planM.mutate(); }}>
        <Field label="Migration name" value={name} onChange={(e) => setName(e.target.value)} placeholder="add_tasks_table" />
        <TextArea label="SQL" rows={8} value={sql} onChange={(e) => { setSql(e.target.value); setPlan(null); }} className="font-mono" />
        <Button type="submit" size="sm" loading={planM.isPending} disabled={!sql.trim()}>Analyse</Button>
      </form>
      {plan && (
        <div className="mt-3 space-y-2 text-sm">
          <p>{plan.analysis.statements.length} statement(s). {plan.analysis.destructive ? <Badge tone="bad">destructive</Badge> : <Badge tone="ok">non-destructive</Badge>}</p>
          {plan.reasons.length > 0 && <ul className="list-disc pl-5 text-rose-700">{plan.reasons.map((r) => <li key={r}>{r}</li>)}</ul>}
          {plan.analysis.warnings.length > 0 && <ul className="list-disc pl-5 text-amber-800">{plan.analysis.warnings.map((w) => <li key={w}>{w}</li>)}</ul>}
          {plan.requires_confirmation && <Check checked={ack} onChange={setAck} label="I reviewed this migration and authorise it on this database." />}
          <Button variant="primary" size="sm" loading={apply.isPending} disabled={!name.trim() || (plan.requires_confirmation && !ack)} onClick={() => apply.mutate()}>Apply migration</Button>
        </div>
      )}
    </Panel>
  );
}
