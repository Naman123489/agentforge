import { useMemo, useState } from "react";
import { useSearchParams } from "react-router";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { RefreshCw, ShieldAlert, ShieldCheck } from "lucide-react";
import { platform, type Finding, type SecurityPayload, type Severity } from "../api/platform";
import { useRuns } from "../state/queries";
import { Badge } from "../components/ui/Badge";
import { Button } from "../components/ui/Button";
import { Metric, Panel } from "../components/ui/Panel";
import { EmptyState, ErrorState, Loading } from "../components/ui/States";
import { useToast } from "../components/ui/Toast";
import { Check, PageHeader, Pre, SEV_ORDER, SEV_TONE, Select, TextArea, errMsg, fmtTime, statusTone } from "../components/platform/kit";

export default function SecurityPage() {
  const [params, setParams] = useSearchParams();
  const runs = useRuns(100);
  const overview = useQuery({ queryKey: ["security", "overview"], queryFn: platform.securityOverview });
  const finished = (runs.data?.items ?? []).filter((r) => ["done", "failed", "stopped", "cancelled"].includes(r.status));
  const runId = params.get("run") ?? overview.data?.items[0]?.run_id ?? finished[0]?.id ?? "";

  return (
    <div className="mx-auto max-w-6xl space-y-6 p-4 sm:p-6 lg:p-10">
      <PageHeader eyebrow="Security Intelligence" title="Security"
        subtitle="Findings come from executed tools: secret scanning, static analysis, dependency and config audits, and safe loopback probes. A model may explain results; it never marks a project secure." />
      <Panel title="Scanned projects" id="sec-overview">
        {overview.isPending ? <Loading /> : overview.isError ? <ErrorState compact error={overview.error} what="the security overview" onRetry={() => void overview.refetch()} /> :
          overview.data.items.length === 0 ? <p className="text-sm text-subtle">No scans yet. Every verified build is scanned automatically; you can also scan a finished run below.</p> : (
            <ul className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
              {overview.data.items.map((it) => (
                <li key={it.run_id}>
                  <button type="button" onClick={() => setParams({ run: it.run_id })} aria-pressed={it.run_id === runId}
                    className={`w-full rounded-xl border p-3 text-left transition ${it.run_id === runId ? "border-nv-500/60 bg-nv-50/50" : "border-line hover:border-nv-500/40"}`}>
                    <div className="flex items-center justify-between gap-2">
                      <span className="truncate font-medium">{it.project_name || it.run_id}</span>
                      <Badge tone={it.gate_allowed ? "ok" : "bad"} dot>{it.gate_allowed ? "gate open" : "blocked"}</Badge>
                    </div>
                    <div className="mt-2 flex flex-wrap gap-1">
                      {SEV_ORDER.filter((s) => it.counts[s]).map((s) => <Badge key={s} tone={SEV_TONE[s]}>{it.counts[s]} {s}</Badge>)}
                      {!SEV_ORDER.some((s) => it.counts[s]) && <Badge tone="ok">no open findings</Badge>}
                    </div>
                  </button>
                </li>
              ))}
            </ul>
          )}
      </Panel>
      <div className="flex flex-wrap items-end gap-3">
        <div className="w-full max-w-sm">
          <Select label="Project (run)" value={runId} onChange={(e) => setParams({ run: e.target.value })}
            options={[["", "Choose a finished run"], ...finished.map((r) => [r.id, `${r.prompt.slice(0, 50)} (${r.id})`] as [string, string])]} />
        </div>
      </div>
      {runId ? <RunSecurity runId={runId} /> : <EmptyState title="No finished runs yet" icon={<ShieldCheck className="size-5" />}>Build a project first; it is scanned when the Reviewer approves it.</EmptyState>}
    </div>
  );
}

function RunSecurity({ runId }: { runId: string }) {
  const qc = useQueryClient();
  const toast = useToast();
  const q = useQuery({ queryKey: ["security", runId], queryFn: () => platform.getSecurity(runId), retry: false });
  const [network, setNetwork] = useState(false);
  const [sev, setSev] = useState<"all" | Severity>("all");
  const [status, setStatus] = useState("unresolved");
  const set = (d: SecurityPayload) => { qc.setQueryData(["security", runId], d); void qc.invalidateQueries({ queryKey: ["security", "overview"] }); };
  const scan = useMutation({
    mutationFn: () => platform.scanSecurity(runId, { network_authorized: network }),
    onSuccess: (d) => { set(d); toast("ok", "Scan finished."); },
    onError: (e) => toast("bad", errMsg(e)),
  });
  const rep = q.data?.report;
  const findings = useMemo(() => (rep?.findings ?? []).filter((f) => (sev === "all" || f.severity === sev) &&
    (status === "all" || (status === "unresolved" ? ["open", "fixed_unverified"].includes(f.verification_status) : f.verification_status === status))), [rep, sev, status]);

  if (q.isPending) return <Loading />;
  if (q.isError) return <ErrorState error={q.error} what="the security report" onRetry={() => void q.refetch()} />;
  const gate = q.data.gate;
  return (
    <div className="space-y-4">
      <Panel title="Release gate" id="gate" actions={
        <div className="flex flex-wrap items-center gap-3">
          <Check label="Allow online CVE lookup" checked={network} onChange={setNetwork} hint="Web projects use it by default; sends package names and versions to OSV.dev." />
          <Button variant="primary" onClick={() => scan.mutate()} loading={scan.isPending} icon={<RefreshCw className="size-4" />}>{rep ? "Re-scan and verify" : "Scan now"}</Button>
        </div>}>
        <div className="flex flex-wrap items-center gap-4">
          {gate.allowed ? <ShieldCheck className="size-8 text-emerald-600" aria-hidden /> : <ShieldAlert className="size-8 text-rose-600" aria-hidden />}
          <div className="min-w-0 flex-1">
            <p className="font-medium">{gate.allowed ? "Deploy allowed" : "Deploy blocked"}</p>
            <p className="text-sm text-subtle">{gate.reason}</p>
          </div>
          {rep && SEV_ORDER.map((s) => <Metric key={s} label={s} value={rep.counts[s]} tone={rep.counts[s] && (s === "critical" || s === "high") ? "bad" : "fg"} />)}
        </div>
        {rep && <p className="mt-3 text-sm text-muted">{rep.summary}</p>}
      </Panel>
      {!rep ? <EmptyState title="Not scanned yet" icon={<ShieldAlert className="size-5" />}>Run a scan to get a structured report.</EmptyState> : (
        <>
          <div className="grid gap-4 lg:grid-cols-2">
            <Panel title="Tools executed" id="tools">
              <ul className="space-y-1.5 text-sm">
                {rep.tools.map((t) => (
                  <li key={t.tool} className="flex items-center justify-between gap-2">
                    <span className="font-mono text-xs">{t.tool}</span>
                    <span className="flex items-center gap-2 text-xs text-subtle">
                      <span className="max-w-[16rem] truncate" title={t.note}>{t.note}</span>
                      <Badge tone={t.executed ? "ok" : "warn"}>{t.executed ? `${t.findings} found` : "not executed"}</Badge>
                    </span>
                  </li>
                ))}
              </ul>
              <p className="mt-3 text-xs text-subtle">Policy: {rep.policy.name} ({rep.project_kind}); network {rep.policy.network ? "allowed" : "off"}. Scanned {fmtTime(rep.created_at)}.</p>
            </Panel>
            <Panel title="Threat model and triage" id="threats">
              {rep.triage?.overview && <p className="mb-3 text-sm">{rep.triage.overview} <span className="text-xs text-subtle">(model explanation; does not change findings)</span></p>}
              {rep.threat_model ? (
                <ul className="space-y-1 text-sm">
                  {rep.threat_model.threats.map((t, i) => <li key={i}><Badge>{t.category}</Badge> {t.threat}: <span className="text-subtle">{t.mitigation}</span></li>)}
                </ul>
              ) : <p className="text-sm text-subtle">No threat model recorded (the run was scanned outside a build).</p>}
            </Panel>
          </div>
          <Panel title={`Findings (${findings.length})`} id="findings" actions={
            <div className="flex gap-2">
              <Select aria-label="Severity filter" value={sev} onChange={(e) => setSev(e.target.value as "all" | Severity)} options={[["all", "All severities"], ...SEV_ORDER.map((s) => [s, s] as [string, string])]} />
              <Select aria-label="Status filter" value={status} onChange={(e) => setStatus(e.target.value)} options={[["unresolved", "Unresolved"], ["all", "All"], ["verified_fixed", "Verified fixed"], ["accepted_risk", "Accepted risk"], ["false_positive", "False positive"]]} />
            </div>}>
            {findings.length === 0 ? <p className="text-sm text-subtle">Nothing matches these filters.</p> :
              <ul className="space-y-2">{findings.map((f) => <FindingRow key={f.id} f={f} runId={runId} onChange={set} note={rep.triage?.notes?.[f.id]} />)}</ul>}
          </Panel>
          {rep.history.length > 0 && (
            <Panel title="Scan history" id="history">
              <ul className="space-y-1 text-sm">{rep.history.slice().reverse().map((h) => (
                <li key={h.report_id} className="flex flex-wrap gap-2"><span className="text-subtle">{fmtTime(h.created_at)}</span>
                  {SEV_ORDER.map((s) => h.counts[s] ? <Badge key={s} tone={SEV_TONE[s]}>{h.counts[s]} {s}</Badge> : null)}</li>))}
              </ul>
            </Panel>
          )}
        </>
      )}
    </div>
  );
}

function FindingRow({ f, runId, onChange, note }: { f: Finding; runId: string; onChange: (d: SecurityPayload) => void; note?: string }) {
  const [open, setOpen] = useState(false);
  const [mode, setMode] = useState<null | "accept" | "fp">(null);
  const [reason, setReason] = useState("");
  const toast = useToast();
  const m = useMutation({
    mutationFn: () => mode === "accept" ? platform.acceptRisk(runId, f.id, reason) : platform.falsePositive(runId, f.id, reason),
    onSuccess: (d) => { onChange(d); setMode(null); setReason(""); toast("ok", "Decision recorded in the report."); },
    onError: (e) => toast("bad", errMsg(e)),
  });
  const where = f.file ? `${f.file}${f.line ? `:${f.line}` : ""}` : f.component ?? "project";
  const unresolved = ["open", "fixed_unverified"].includes(f.verification_status);
  return (
    <li className="rounded-xl border border-line">
      <button type="button" onClick={() => setOpen(!open)} aria-expanded={open} className="flex w-full flex-wrap items-center gap-2 px-3 py-2 text-left">
        <Badge tone={SEV_TONE[f.severity]}>{f.severity}</Badge>
        <span className="min-w-0 flex-1 truncate font-medium">{f.name}</span>
        <span className="font-mono text-xs text-subtle">{where}</span>
        <Badge tone={statusTone(f.verification_status)}>{f.verification_status.replace("_", " ")}</Badge>
      </button>
      {open && (
        <div className="space-y-2 border-t border-line/70 px-3 py-3 text-sm">
          <p>{f.explanation}</p>
          <p><span className="font-medium">Impact:</span> {f.impact}</p>
          <p><span className="font-medium">Remediation:</span> {f.remediation}</p>
          {f.evidence && <Pre>{f.evidence}</Pre>}
          {note && <p className="text-muted"><span className="font-medium">Model note:</span> {note}</p>}
          <p className="text-xs text-subtle">{f.category} · {f.cwe} · {f.owasp} · tool {f.tool} · confidence {f.confidence}</p>
          {unresolved && !mode && (
            <div className="flex gap-2">
              <Button size="sm" onClick={() => setMode("accept")}>Accept risk…</Button>
              {f.severity !== "critical" && <Button size="sm" variant="ghost" onClick={() => setMode("fp")}>Mark false positive…</Button>}
            </div>
          )}
          {mode && (
            <form className="space-y-2" onSubmit={(e) => { e.preventDefault(); m.mutate(); }}>
              <TextArea label={mode === "accept" ? "Why is this risk acceptable? (recorded in the report)" : "Why is this not a real issue?"} rows={2} value={reason} onChange={(e) => setReason(e.target.value)} minLength={10} required />
              <div className="flex gap-2">
                <Button size="sm" type="submit" variant="primary" loading={m.isPending} disabled={reason.trim().length < 10}>Record decision</Button>
                <Button size="sm" variant="ghost" onClick={() => setMode(null)}>Cancel</Button>
              </div>
            </form>
          )}
        </div>
      )}
    </li>
  );
}
