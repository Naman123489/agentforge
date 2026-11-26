import { useState } from "react";
import { useSearchParams } from "react-router";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ExternalLink, PlugZap, Plus, ScrollText, Store, Trash2, Wrench } from "lucide-react";
import { platform, type CatalogEntry, type McpServer, type McpTool, type Permission } from "../api/platform";
import { Badge } from "../components/ui/Badge";
import { Button } from "../components/ui/Button";
import { ConfirmDialog } from "../components/ui/ConfirmDialog";
import { Panel } from "../components/ui/Panel";
import { EmptyState, ErrorState, Loading } from "../components/ui/States";
import { Tabs, type TabDef } from "../components/ui/Tabs";
import { useToast } from "../components/ui/Toast";
import { Check, Field, PageHeader, Pre, Select, Table, TextArea, errMsg, fmtTime, statusTone } from "../components/platform/kit";

type TabKey = "marketplace" | "servers" | "logs";
const TABS: TabDef<TabKey>[] = [
  { key: "marketplace", label: "Marketplace", icon: <Store className="size-4" /> },
  { key: "servers", label: "Servers and tools", icon: <Wrench className="size-4" /> },
  { key: "logs", label: "Execution log", icon: <ScrollText className="size-4" /> },
];

export default function McpPage() {
  const [params, setParams] = useSearchParams();
  const tab = (TABS.find((t) => t.key === params.get("tab"))?.key ?? "marketplace") as TabKey;
  return (
    <div className="mx-auto max-w-6xl space-y-6 p-4 sm:p-6 lg:p-10">
      <PageHeader eyebrow="Model Context Protocol" title="MCP connectors"
        subtitle="Give agents approved tools from MCP servers. Connectors start disconnected; you connect your own accounts. Every tool starts as ask, sensitive tools always need approval, and outputs are treated as untrusted data." />
      <div className="panel overflow-hidden">
        <Tabs tabs={TABS} active={tab} onChange={(k) => setParams({ tab: k })} label="MCP sections" />
        <div id={`panel-${tab}`} role="tabpanel" aria-labelledby={`tab-${tab}`} className="p-4">
          {tab === "marketplace" ? <Marketplace onInstalled={() => setParams({ tab: "servers" })} /> : tab === "servers" ? <Servers /> : <Logs />}
        </div>
      </div>
    </div>
  );
}

function Monogram({ e }: { e: Pick<CatalogEntry, "monogram" | "color" | "name"> }) {
  return <span aria-hidden className="grid size-10 shrink-0 place-items-center rounded-xl text-sm font-bold text-white" style={{ background: e.color }}>{e.monogram}</span>;
}

function Marketplace({ onInstalled }: { onInstalled: () => void }) {
  const q = useQuery({ queryKey: ["mcp", "catalog"], queryFn: platform.mcpCatalog });
  const [open, setOpen] = useState<string | null>(null);
  if (q.isPending) return <Loading />;
  if (q.isError) return <ErrorState error={q.error} what="the MCP catalogue" onRetry={() => void q.refetch()} />;
  return (
    <div className="space-y-6">
      <ul className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {q.data.items.map((e) => (
          <li key={e.key} className="flex flex-col rounded-xl border border-line p-4">
            <div className="flex items-start gap-3">
              <Monogram e={e} />
              <div className="min-w-0">
                <h3 className="font-semibold">{e.name}</h3>
                <p className="text-xs text-subtle">{e.transport === "stdio" ? `local: ${e.command} ${e.args?.join(" ") ?? ""}` : `remote: ${e.url || "your URL"}`}</p>
              </div>
            </div>
            <p className="mt-2 flex-1 text-sm text-muted">{e.description}</p>
            {e.tools_documented.length > 0 && <p className="mt-2 text-xs text-subtle">Tools: {e.tools_documented.join(", ")}</p>}
            <p className="mt-1 text-xs text-subtle">Auth: {e.auth.type === "none" ? (e.auth.label ?? "none") : `${e.auth.label}${e.auth.optional ? " (optional)" : ""}`}</p>
            <p className="mt-1 text-xs text-subtle">{e.permissions_note}</p>
            {e.remote_note && <p className="mt-1 text-xs text-amber-800">{e.remote_note}</p>}
            <div className="mt-3 flex flex-wrap items-center gap-2">
              {e.installed_id ? <Badge tone="ok" dot>added</Badge> :
                <Button size="sm" variant="primary" icon={<Plus className="size-3.5" />} onClick={() => setOpen(open === e.key ? null : e.key)}>Add</Button>}
              <a href={e.docs} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-xs text-nv-700 hover:underline">Docs <ExternalLink className="size-3" /></a>
            </div>
            {open === e.key && <Install e={e} onDone={() => { setOpen(null); onInstalled(); }} />}
          </li>
        ))}
      </ul>
      <CustomServer onDone={onInstalled} />
    </div>
  );
}

function Install({ e, onDone }: { e: CatalogEntry; onDone: () => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [cfg, setCfg] = useState<Record<string, string>>({});
  const [cred, setCred] = useState("");
  const m = useMutation({
    mutationFn: () => platform.mcpInstall(e.key, cfg, cred.trim() || undefined),
    onSuccess: () => { void qc.invalidateQueries({ queryKey: ["mcp"] }); toast("ok", `${e.name} added. Connect it to discover its tools.`); onDone(); },
    onError: (err) => toast("bad", errMsg(err)),
  });
  return (
    <form className="mt-3 space-y-2 border-t border-line/70 pt-3" onSubmit={(ev) => { ev.preventDefault(); m.mutate(); }}>
      {(e.config_fields ?? []).map((f) => (
        <Field key={f.key} label={f.label} value={cfg[f.key] ?? ""} onChange={(ev) => setCfg({ ...cfg, [f.key]: ev.target.value })} required />
      ))}
      {e.auth.type !== "none" && (
        <Field label={e.auth.label ?? "Credential"} type="password" autoComplete="off" value={cred} onChange={(ev) => setCred(ev.target.value)}
          required={!e.auth.optional} hint="Stored on the server only (write-only). You can also enter env:VAR_NAME." />
      )}
      <Button type="submit" size="sm" variant="primary" loading={m.isPending}>Save connector</Button>
    </form>
  );
}

function CustomServer({ onDone }: { onDone: () => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [f, setF] = useState({ name: "", transport: "stdio", command: "", args: "", url: "", auth_type: "none", secret_env: "", auth_header: "", credential: "", timeout_s: "60" });
  const set = (k: keyof typeof f) => (e: { target: { value: string } }) => setF({ ...f, [k]: e.target.value });
  const m = useMutation({
    mutationFn: () => platform.mcpAdd({
      name: f.name, transport: f.transport, command: f.transport === "stdio" ? f.command : null,
      args: f.args.trim() ? f.args.trim().split(/\s+/) : [], url: f.transport === "stdio" ? null : f.url,
      auth_type: f.auth_type, secret_env: f.auth_type === "env" ? f.secret_env : null,
      auth_header: f.auth_type === "header" ? f.auth_header : null, credential: f.credential || null, timeout_s: Number(f.timeout_s) || 60,
    }),
    onSuccess: () => { void qc.invalidateQueries({ queryKey: ["mcp"] }); toast("ok", "Custom server added."); onDone(); },
    onError: (e) => toast("bad", errMsg(e)),
  });
  return (
    <Panel title="Add a custom MCP server" id="custom">
      <form className="grid gap-3 sm:grid-cols-2" onSubmit={(e) => { e.preventDefault(); m.mutate(); }}>
        <Field label="Name" value={f.name} onChange={set("name")} required />
        <Select label="Transport" value={f.transport} onChange={set("transport")} options={[["stdio", "stdio (local command)"], ["streamable_http", "Streamable HTTP (https URL)"]]} />
        {f.transport === "stdio" ? (<>
          <Field label="Command" value={f.command} onChange={set("command")} placeholder="npx, uvx, docker, python" required />
          <Field label="Arguments (space separated)" value={f.args} onChange={set("args")} placeholder="-y @scope/server@1.2.3" />
        </>) : <Field label="URL" value={f.url} onChange={set("url")} placeholder="https://example.com/mcp" required />}
        <Select label="Authentication" value={f.auth_type} onChange={set("auth_type")} options={[["none", "None"], ["bearer", "Bearer token"], ["header", "Custom header"], ["env", "Environment variable (stdio)"]]} />
        {f.auth_type === "env" && <Field label="Variable name" value={f.secret_env} onChange={set("secret_env")} placeholder="SERVICE_TOKEN" pattern="[A-Z_][A-Z0-9_]*" required />}
        {f.auth_type === "header" && <Field label="Header name" value={f.auth_header} onChange={set("auth_header")} required />}
        {f.auth_type !== "none" && <Field label="Credential" type="password" autoComplete="off" value={f.credential} onChange={set("credential")} required hint="Write-only; never shown again." />}
        <Field label="Timeout (seconds)" type="number" min={5} max={600} value={f.timeout_s} onChange={set("timeout_s")} />
        <div className="sm:col-span-2"><Button type="submit" variant="primary" loading={m.isPending} disabled={!f.name.trim()}>Add server</Button></div>
      </form>
    </Panel>
  );
}

function Servers() {
  const q = useQuery({ queryKey: ["mcp", "servers"], queryFn: platform.mcpServers });
  if (q.isPending) return <Loading />;
  if (q.isError) return <ErrorState error={q.error} what="MCP servers" onRetry={() => void q.refetch()} />;
  if (!q.data.items.length) return <EmptyState title="No MCP servers yet" icon={<PlugZap className="size-5" />}>Add one from the marketplace or as a custom server.</EmptyState>;
  return <div className="space-y-4">{q.data.items.map((s) => <ServerCard key={s.id} s={s} />)}</div>;
}

function ServerCard({ s }: { s: McpServer }) {
  const qc = useQueryClient();
  const toast = useToast();
  const update = (d: McpServer) => qc.setQueryData<{ items: McpServer[] }>(["mcp", "servers"], (old) => old ? { items: old.items.map((x) => x.id === d.id ? d : x) } : old);
  const connect = useMutation({ mutationFn: () => platform.mcpConnect(s.id), onSuccess: (d) => { update(d); toast(d.status === "connected" ? "ok" : "bad", d.status === "connected" ? `${d.tools.length} tools discovered.` : d.last_error ?? "connection failed"); }, onError: (e) => toast("bad", errMsg(e)) });
  const health = useMutation({ mutationFn: () => platform.mcpHealth(s.id), onSuccess: (h) => toast(h.ok ? "ok" : "bad", h.ok ? `Healthy (${h.latency_ms} ms)` : h.error ?? "unhealthy"), onError: (e) => toast("bad", errMsg(e)) });
  const toggle = useMutation({ mutationFn: () => platform.mcpPatch(s.id, { enabled: !s.enabled }), onSuccess: update, onError: (e) => toast("bad", errMsg(e)) });
  const [cred, setCred] = useState("");
  const saveCred = useMutation({ mutationFn: () => platform.mcpPatch(s.id, { credential: cred }), onSuccess: (d) => { update(d); setCred(""); toast("ok", "Credential updated."); }, onError: (e) => toast("bad", errMsg(e)) });
  const [confirmDelete, setConfirmDelete] = useState(false);
  const del = useMutation({ mutationFn: () => platform.mcpDelete(s.id), onSuccess: () => { void qc.invalidateQueries({ queryKey: ["mcp"] }); toast("ok", "Server removed and its credential deleted."); } });
  return (
    <Panel title={<span className="flex items-center gap-2">{s.name} <Badge tone={statusTone(s.status)} dot>{s.status}</Badge>{!s.enabled && <Badge tone="warn">disabled</Badge>}</span>} id={`srv-${s.id}`} actions={
      <div className="flex flex-wrap gap-2">
        <Button size="sm" variant="primary" icon={<PlugZap className="size-3.5" />} loading={connect.isPending} disabled={!s.enabled} onClick={() => connect.mutate()}>{s.status === "connected" ? "Reconnect & discover" : "Connect & test"}</Button>
        <Button size="sm" loading={health.isPending} disabled={!s.enabled} onClick={() => health.mutate()}>Health check</Button>
        <Button size="sm" variant="ghost" loading={toggle.isPending} onClick={() => toggle.mutate()}>{s.enabled ? "Disable" : "Enable"}</Button>
        <Button size="sm" variant="danger" icon={<Trash2 className="size-3.5" />} onClick={() => setConfirmDelete(true)}>Remove</Button>
      </div>}>
      <dl className="grid gap-2 text-sm sm:grid-cols-3">
        <div><dt className="text-subtle">Transport</dt><dd className="break-all font-mono text-xs">{s.transport === "stdio" ? `${s.command} ${s.args.join(" ")}` : s.url}</dd></div>
        <div><dt className="text-subtle">Credential</dt><dd>{s.auth_type === "none" ? "none" : s.credential.set ? <Badge tone="ok">{s.credential.source} {s.credential.hint ?? ""}</Badge> : <Badge tone="warn">missing</Badge>}</dd></div>
        <div><dt className="text-subtle">Checked</dt><dd>{fmtTime(s.last_checked)}{Object.keys(s.pinned).length > 0 && <span className="block text-xs text-subtle">pinned: {Object.entries(s.pinned).map(([k, v]) => `${k}@${v}`).join(", ")}</span>}</dd></div>
      </dl>
      {s.last_error && <p className="mt-2 text-sm text-rose-700">{s.last_error}</p>}
      {s.auth_type !== "none" && (
        <form className="mt-3 flex flex-wrap items-end gap-2" onSubmit={(e) => { e.preventDefault(); saveCred.mutate(); }}>
          <div className="min-w-[14rem] flex-1"><Field label="Replace credential" type="password" autoComplete="off" value={cred} onChange={(e) => setCred(e.target.value)} /></div>
          <Button size="sm" type="submit" disabled={!cred.trim()} loading={saveCred.isPending}>Save</Button>
        </form>
      )}
      {s.tools.length > 0 && (
        <div className="mt-4">
          <Table head={["Tool", "Permission", "Flags", ""]}>
            {s.tools.map((t) => <ToolRow key={t.name} s={s} t={t} onServer={update} />)}
          </Table>
        </div>
      )}
      <ConfirmDialog open={confirmDelete} title={`Remove ${s.name}?`} confirmLabel="Remove" danger busy={del.isPending} onConfirm={() => del.mutate()} onClose={() => setConfirmDelete(false)}>
        <p>The server's configuration and stored credential are deleted. Agents lose access to its tools immediately.</p>
      </ConfirmDialog>
    </Panel>
  );
}

function ToolRow({ s, t, onServer }: { s: McpServer; t: McpTool; onServer: (d: McpServer) => void }) {
  const toast = useToast();
  const [tryOpen, setTryOpen] = useState(false);
  const perm = useMutation({ mutationFn: (p: Permission) => platform.mcpPermission(s.id, t.name, p), onSuccess: onServer, onError: (e) => toast("bad", errMsg(e)) });
  return (
    <>
      <tr>
        <td className="px-2 py-1.5"><span className="font-mono text-xs">{t.name}</span><span className="block max-w-md truncate text-xs text-subtle" title={t.description}>{t.description}</span></td>
        <td className="px-2 py-1.5">
          <Select aria-label={`permission for ${t.name}`} value={t.permission} disabled={perm.isPending} className="!w-28"
            onChange={(e) => perm.mutate(e.target.value as Permission)}
            options={[...(t.sensitive ? [] : [["allow", "allow"] as [string, string]]), ["ask", "ask"], ["deny", "deny"]]} />
        </td>
        <td className="px-2 py-1.5 space-x-1">{t.sensitive && <Badge tone="warn">sensitive</Badge>}{t.flag && <Badge tone="bad" title={t.flag}>{t.flag.split(":")[0]}</Badge>}</td>
        <td className="px-2 py-1.5"><Button size="sm" variant="ghost" disabled={t.permission === "deny" || !s.enabled} onClick={() => setTryOpen(!tryOpen)}>Try</Button></td>
      </tr>
      {tryOpen && <tr><td colSpan={4} className="px-2 py-2"><TryTool s={s} t={t} /></td></tr>}
    </>
  );
}

function TryTool({ s, t }: { s: McpServer; t: McpTool }) {
  const [args, setArgs] = useState("{}");
  const [confirm, setConfirm] = useState(false);
  const m = useMutation({ mutationFn: () => platform.mcpCall(s.id, t.name, JSON.parse(args) as Record<string, unknown>, confirm) });
  let valid = true;
  try { JSON.parse(args); } catch { valid = false; }
  return (
    <form className="space-y-2" onSubmit={(e) => { e.preventDefault(); m.mutate(); }}>
      <Pre>{JSON.stringify(t.input_schema, null, 2)}</Pre>
      <TextArea label="Arguments (JSON)" rows={3} value={args} onChange={(e) => setArgs(e.target.value)} className="font-mono" />
      {t.permission === "ask" && <Check checked={confirm} onChange={setConfirm} label={`I approve this call to ${t.name}`} />}
      <Button size="sm" type="submit" loading={m.isPending} disabled={!valid || (t.permission === "ask" && !confirm)}>Call tool</Button>
      {m.isError && <ErrorState compact error={m.error} what="the tool call" />}
      {m.data && <Pre className={m.data.is_error ? "border-rose-300" : ""}>{m.data.text}</Pre>}
    </form>
  );
}

function Logs() {
  const servers = useQuery({ queryKey: ["mcp", "servers"], queryFn: platform.mcpServers });
  const [server, setServer] = useState("");
  const q = useQuery({ queryKey: ["mcp", "logs", server], queryFn: () => platform.mcpLogs(server || undefined), refetchInterval: 10_000 });
  return (
    <div className="space-y-3">
      <div className="max-w-xs"><Select label="Server" value={server} onChange={(e) => setServer(e.target.value)}
        options={[["", "All servers"], ...(servers.data?.items ?? []).map((s) => [s.id, s.name] as [string, string])]} /></div>
      {q.isPending ? <Loading /> : q.isError ? <ErrorState compact error={q.error} what="the MCP log" /> : q.data.items.length === 0 ? <p className="text-sm text-subtle">No MCP activity yet.</p> : (
        <Table head={["When", "Event", "Server / tool", "Actor", "Status", "Detail"]}>
          {q.data.items.map((l, i) => (
            <tr key={i}>
              <td className="px-2 py-1.5 text-xs text-subtle">{fmtTime(l.at)}</td>
              <td className="px-2 py-1.5 text-xs">{l.event}</td>
              <td className="px-2 py-1.5 font-mono text-xs">{l.server_name ?? l.server ?? ""}{l.tool ? ` / ${l.tool}` : ""}</td>
              <td className="px-2 py-1.5 text-xs">{l.actor ?? ""}</td>
              <td className="px-2 py-1.5">{l.status && <Badge tone={statusTone(l.status === "ok" ? "ok" : l.status)}>{l.status}</Badge>}</td>
              <td className="max-w-xs truncate px-2 py-1.5 text-xs text-subtle" title={l.error ?? l.reason ?? l.args ?? ""}>
                {l.injection ? `injection flagged: ${l.injection}` : l.error ?? l.reason ?? (l.ms != null ? `${l.ms} ms` : "")}</td>
            </tr>
          ))}
        </Table>
      )}
    </div>
  );
}
