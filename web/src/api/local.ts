// Local mode API (/api/v1/local/*): local model discovery, the execution machine, agent sessions.
// These calls never carry the Nebius key (X-Model-Api-Key) and never fall back to cloud models.
import { ApiError, rawRequest, request } from "./client";
import { createSseParser } from "./sse";

export type TriState = "yes" | "no" | "unknown";
export interface Cap { value: TriState; source: string }

export interface LocalStatus {
  enabled: boolean;
  disabled_reason: string | null;
  storage: { local_root: string } | null;
  exec: { url: string | null; reachable: boolean; machine?: string; os?: string; error?: string;
          tools?: Record<string, boolean>; free_disk_gb?: number } | null;
  endpoints: number;
  models: number;
}

export interface LocalEndpoint {
  id: string; name: string; url: string; source: string; trusted_remote: boolean; api_key_env: string | null;
  kind: string | null; status: "up" | "down" | "error" | "unknown"; version: string | null; error: string | null;
  checked_at: string | null; latency_s: number | null; model_count: number;
}

export interface LocalModel {
  key: string; id: string; endpoint_id: string; endpoint_name: string; endpoint_url: string; endpoint_status: string;
  server_kind: string; context_window: number | null; context_source: string;
  tool_calling: Cap; streaming: Cap; json_schema: Cap; reasoning: Cap; vision: Cap;
  metadata: Record<string, unknown> & { parameter_size?: string; quantization?: string;
                                        probes?: Record<string, { outcome: string; detail: string; at: string }> };
  allowed: boolean; blocked_reason: string | null; benchmarks: unknown[];
}

export interface Workspace { name: string; git: boolean; modified: number }
export interface TreeEntry { path: string; type: "file" | "dir"; size?: number; skipped?: boolean }
export interface FileContent { path: string; binary: boolean; size: number; content: string | null; total_lines?: number;
                               truncated?: boolean }

export interface Outcome {
  status: string; summary: string; iterations?: number; error?: { kind: string; detail?: string } | null;
  verification?: { command: string; passed: boolean; exit_code: number | null; output: string } | null;
  usage?: { input_tokens: number; output_tokens: number }; plan?: string;
}

export interface LocalSession {
  id: string; mode: "local"; workspace: string; model_key: string; model_id: string; endpoint_url: string;
  machine: { name: string; os: string; url: string }; skills: string[]; status: string; created_at: string;
  updated_at: string; turns: { goal: string; started_at: string; finished_at?: string; outcome: Outcome | null }[];
  pending_approval: Approval | null; last_outcome: Outcome | null; event_count: number;
}

export interface Approval { id: string; tool?: string; action: string; summary: string; reasons: string[];
                            status: string; expires_in_s: number }

export interface SessionEvent { id: string; session_id: string; type: string; timestamp: string;
                                data: Record<string, unknown> }

export interface SkillInfo { name: string; description: string; triggers: string[] }

const enc = encodeURIComponent;

export const localApi = {
  status: (signal?: AbortSignal) => request<LocalStatus>("GET", "/local/status", { signal }),
  endpoints: (signal?: AbortSignal) => request<{ endpoints: LocalEndpoint[] }>("GET", "/local/endpoints", { signal }),
  addEndpoint: (body: { url: string; name?: string; api_key_env?: string; trusted_remote?: boolean;
                        extra_body?: Record<string, unknown> }) =>
    request<LocalEndpoint>("POST", "/local/endpoints", { body }),
  removeEndpoint: (id: string) => request<{ removed: string }>("DELETE", `/local/endpoints/${enc(id)}`),
  refreshEndpoint: (id: string) => request<LocalEndpoint>("POST", `/local/endpoints/${enc(id)}/refresh`),
  discover: () => request<{ endpoints: LocalEndpoint[]; models: LocalModel[] }>("POST", "/local/discover"),
  models: (signal?: AbortSignal) => request<{ models: LocalModel[] }>("GET", "/local/models", { signal }),
  probe: (model_key: string) =>
    request<{ model: LocalModel; report: Record<string, { outcome: string; detail: string }> }>(
      "POST", "/local/models/probe", { body: { model_key } }),
  skills: (signal?: AbortSignal) => request<{ skills: SkillInfo[] }>("GET", "/local/skills", { signal }),
  workspaces: (signal?: AbortSignal) =>
    request<{ workspaces: Workspace[]; root_name: string }>("GET", "/local/workspaces", { signal }),
  createWorkspace: (name: string) => request<{ name: string }>("POST", "/local/workspaces", { body: { name } }),
  tree: (ws: string, signal?: AbortSignal) =>
    request<{ entries: TreeEntry[]; truncated: boolean }>("GET", `/local/workspaces/${enc(ws)}/tree`, { signal }),
  file: (ws: string, path: string, signal?: AbortSignal) =>
    request<FileContent>("GET", `/local/workspaces/${enc(ws)}/file`, { query: { path }, signal }),
  sessions: (signal?: AbortSignal) => request<{ items: LocalSession[] }>("GET", "/local/sessions", { signal }),
  session: (id: string, signal?: AbortSignal) => request<LocalSession>("GET", `/local/sessions/${enc(id)}`, { signal }),
  createSession: (body: { workspace: string; model_key: string; goal: string; skills?: string[];
                          limits?: { max_iterations?: number; verify_command?: string } }) =>
    request<LocalSession>("POST", "/local/sessions", { body }),
  message: (id: string, text: string) => request<LocalSession>("POST", `/local/sessions/${enc(id)}/messages`, { body: { text } }),
  cancel: (id: string) => request<LocalSession>("DELETE", `/local/sessions/${enc(id)}`),
  decide: (id: string, approval_id: string, decision: "approve" | "deny") =>
    request<Approval>("POST", `/local/sessions/${enc(id)}/approvals`, { body: { approval_id, decision } }),
};

/** Stream a session's events (history first, then live). Resolves when the turn ends or `signal` aborts. */
export async function streamSessionEvents(id: string, onEvent: (ev: SessionEvent) => void, signal: AbortSignal,
                                          lastEventId?: string): Promise<void> {
  let res: Response;
  try {
    res = await rawRequest(`/local/sessions/${enc(id)}/events`, {
      signal, headers: { Accept: "text/event-stream", ...(lastEventId ? { "Last-Event-ID": lastEventId } : {}) },
    });
  } catch (e) {
    if ((e as Error)?.name === "AbortError") return;
    throw e;
  }
  if (!res.body) throw new ApiError("unexpected", "Event stream has no body");
  const parse = createSseParser((f) => {
    try {
      const ev = JSON.parse(f.data) as SessionEvent;
      if (ev && typeof ev.type === "string" && ev.id) onEvent(ev);
    } catch { /* ignore malformed frame */ }
  });
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      parse(value);
    }
  } catch (e) {
    if ((e as Error)?.name !== "AbortError") throw e;
  }
}

export const ACTIVE_SESSION = new Set(["starting", "running", "waiting_approval"]);
