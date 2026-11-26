// Shared building blocks for the Security, Models, Databases, MCP and Tasks pages (same tokens as the dashboard).
import type { InputHTMLAttributes, ReactNode, SelectHTMLAttributes, TextareaHTMLAttributes } from "react";
import type { Tone } from "../../lib/status";
import type { Severity } from "../../api/platform";

export function PageHeader({ eyebrow, title, subtitle, actions }: {
  eyebrow: string; title: string; subtitle: string; actions?: ReactNode;
}) {
  return (
    <header className="flex flex-wrap items-end justify-between gap-4">
      <div>
        <span className="eyebrow">{eyebrow}</span>
        <h1 className="mt-2 text-3xl font-semibold tracking-[-0.03em] sm:text-4xl">{title}</h1>
        <p className="mt-2 max-w-2xl text-subtle">{subtitle}</p>
      </div>
      {actions && <div className="flex flex-wrap gap-2">{actions}</div>}
    </header>
  );
}

const INPUT = "mt-1 w-full rounded-lg border border-line bg-ink-900 px-3 text-sm text-fg focus:border-nv-500/60 focus:outline-none focus:ring-2 focus:ring-nv-500/20";

export function Field({ label, hint, ...rest }: InputHTMLAttributes<HTMLInputElement> & { label: string; hint?: ReactNode }) {
  return (
    <label className="block text-sm">
      <span className="text-muted">{label}</span>
      <input {...rest} className={`${INPUT} h-9 ${rest.className ?? ""}`} />
      {hint && <span className="mt-1 block text-xs text-subtle">{hint}</span>}
    </label>
  );
}

export function TextArea({ label, hint, ...rest }: TextareaHTMLAttributes<HTMLTextAreaElement> & { label: string; hint?: ReactNode }) {
  return (
    <label className="block text-sm">
      <span className="text-muted">{label}</span>
      <textarea {...rest} className={`${INPUT} py-2 ${rest.className ?? ""}`} />
      {hint && <span className="mt-1 block text-xs text-subtle">{hint}</span>}
    </label>
  );
}

export function Select({ label, options, ...rest }: SelectHTMLAttributes<HTMLSelectElement> & {
  label?: string; options: [string, string][];
}) {
  const el = (
    <select {...rest} className={`${INPUT} h-9 ${label ? "" : "mt-0"} ${rest.className ?? ""}`}>
      {options.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
    </select>
  );
  return label ? <label className="block text-sm"><span className="text-muted">{label}</span>{el}</label> : el;
}

export function Check({ label, checked, onChange, hint }: {
  label: ReactNode; checked: boolean; onChange: (v: boolean) => void; hint?: ReactNode;
}) {
  return (
    <label className="flex items-start gap-2 text-sm">
      <input type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)}
        className="mt-0.5 size-4 rounded border-line-strong accent-[#76b900]" />
      <span>{label}{hint && <span className="block text-xs text-subtle">{hint}</span>}</span>
    </label>
  );
}

export const SEV_TONE: Record<Severity, Tone> = { critical: "bad", high: "bad", medium: "warn", low: "neutral", info: "neutral" };
export const SEV_ORDER: Severity[] = ["critical", "high", "medium", "low", "info"];

export function statusTone(s: string): Tone {
  if (["completed", "connected", "verified_fixed", "applied", "ok", "passed", "allow"].includes(s)) return "ok";
  if (["failed", "error", "blocked", "deny", "open", "denied"].includes(s)) return "bad";
  if (["running", "queued", "pending"].includes(s)) return "live";
  if (["ask", "done_unverified", "incomplete", "accepted_risk", "fixed_unverified"].includes(s)) return "warn";
  return "neutral";
}

export function Pre({ children, className = "" }: { children: ReactNode; className?: string }) {
  return <pre className={`max-h-80 overflow-auto whitespace-pre-wrap break-words rounded-lg border border-line bg-ink-800 p-3 font-mono text-xs text-fg ${className}`}>{children}</pre>;
}

export function Table({ head, children, empty }: { head: string[]; children: ReactNode; empty?: ReactNode }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[36rem] text-left text-sm">
        <thead><tr className="border-b border-line text-[11px] uppercase tracking-wider text-subtle">
          {head.map((h) => <th key={h} scope="col" className="px-2 py-2 font-medium">{h}</th>)}
        </tr></thead>
        <tbody className="divide-y divide-line/70">{children}</tbody>
      </table>
      {empty}
    </div>
  );
}

export function fmtTime(iso?: string | null): string {
  if (!iso) return "-";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
}

export function errMsg(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}
