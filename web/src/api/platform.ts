// Security, model configuration, databases, MCP and general tasks (contract paths under /security, /models/*,
// /db, /mcp, /tasks). Credentials are only ever sent TO the server (write-only); responses never contain them.
import { request } from "./client";
import { getConnection } from "./config";

const enc = encodeURIComponent;
const modelKeyHeader = (): Record<string, string> => {
  const k = getConnection().modelKey?.trim();
  return k ? { "X-Model-Api-Key": k } : {};
};

// ---- security ----------------------------------------------------------------------------------
export type Severity = "critical" | "high" | "medium" | "low" | "info";
export type VerificationStatus = "open" | "fixed_unverified" | "verified_fixed" | "accepted_risk" | "false_positive";
export interface Finding {
  id: string; rule_id: string; name: string; category: string; severity: Severity; file: string | null;
  line: number | null; component: string | null; explanation: string; impact: string; evidence: string | null;
  remediation: string; tool: string; confidence: string; verification_status: VerificationStatus;
  cwe: string | null; owasp: string | null;
}
export interface ToolRun { tool: string; executed: boolean; findings: number; duration_ms: number; note: string }
export interface SecurityReport {
  id: string; target: string; project_kind: "web" | "non_web"; policy: { name: string; network: boolean };
  created_at: string; findings: Finding[]; tools: ToolRun[]; counts: Record<Severity, number>; summary: string;
  acceptances: { finding_id: string; reason: string; created_at: string }[];
  threat_model: { threats: { category: string; threat: string; mitigation: string }[]; requirements: string[];
    entry_points: string[] } | null;
  triage: { overview?: string; top_risks?: string[]; notes?: Record<string, string>; error?: string } | null;
  history: { report_id: string; created_at: string; counts: Record<Severity, number> }[];
}
export interface Gate { allowed: boolean; reason: string; blocking: string[]; accepted: string[] }
export interface SecurityPayload { run_id: string; report: SecurityReport | null; gate: Gate }
export interface SecurityOverviewItem {
  run_id: string; project_name: string | null; created_at: string; counts: Record<Severity, number>;
  gate_allowed: boolean; gate_reason: string; project_kind: string; tools_not_executed: string[];
}

// ---- models ------------------------------------------------------------------------------------
export interface RoutingInfo {
  slots: { slot: string; model_id: string; enabled: boolean; context_window: number; reasoning: number; coding: number;
    timeout_s: number; price_input_per_1m: number | null; price_output_per_1m: number | null }[];
  tasks: { task_type: string; default_slot: string; slot: string; model_id: string; overridden: boolean;
    complexity: string; risk: string; need: string }[];
  prompts: Record<string, { current: string; versions: Record<string, { modules: string[]; digest: string }> }>;
  preferences: { slots: Record<string, string>; prompts: Record<string, string> };
  note: string;
}
export interface PerfRow {
  key: string; calls: number; failures: number; success_rate: number | null; latency_p50_s: number | null;
  latency_p95_s: number | null; input_tokens: number; output_tokens: number; cost_usd: number;
  tokens_per_s: number | null; errors: Record<string, number>; runs: number;
}

// ---- databases ---------------------------------------------------------------------------------
export interface DbAdapterInfo { key: string; name: string; kind: string; available: boolean; reason?: string;
  auth?: string; config: string[]; capabilities?: string[]; docs: string }
export interface Credential { set: boolean; source: string | null; hint: string | null }
export interface DbConnection {
  id: string; name: string; adapter: "supabase" | "sqlite"; environment: "development" | "staging" | "production";
  config: Record<string, unknown>; created_at: string; credential: Credential;
  last_test: { ok: boolean; detail: string; at: string } | null;
  last_inspect: { at: string; tables: number; tables_without_rls: number } | null;
  history: MigrationEntry[];
}
export interface MigrationEntry { seq: number; name: string; file: string; status: string; destructive: boolean;
  warnings: string[]; at: string; detail: string }
export interface DbTable { schema_name: string; name: string; columns: { name: string; type: string; nullable: boolean;
  primary_key: boolean; default: string | null }[]; foreign_keys: { column: string; ref_table: string; ref_column: string }[];
  indexes: string[]; rls_enabled: boolean | null; policies: Record<string, unknown>[]; row_estimate: number | null }
export interface DbSchema { adapter: string; tables: DbTable[]; extras: Record<string, unknown>; inspected_at: string;
  lint: { tables_without_rls: string[]; policies_allowing_all_rows: string[] } }
export interface MigrationPlan { analysis: { statements: { sql: string; kind: string; destructive: string[] }[];
  destructive: boolean; warnings: string[]; sha256: string }; requires_confirmation: boolean;
  confirm_token: string | null; reasons: string[] }
export interface QueryResult { columns: string[]; rows: unknown[][]; row_count: number; truncated: boolean }

// ---- MCP ---------------------------------------------------------------------------------------
export type Permission = "allow" | "ask" | "deny";
export interface McpTool { name: string; description: string; input_schema: Record<string, unknown>; permission: Permission;
  sensitive: boolean; flag: string | null; hash: string }
export interface McpServer {
  id: string; name: string; catalog_key: string | null; transport: "stdio" | "streamable_http"; command: string | null;
  args: string[]; env: Record<string, string>; url: string | null; auth_type: string; enabled: boolean;
  status: "disconnected" | "connected" | "error"; last_error: string | null; last_checked: string | null;
  server_info: Record<string, unknown>; pinned: Record<string, string>; tools: McpTool[]; credential: Credential;
  live: boolean; allowed_paths: string[]; timeout_s: number;
}
export interface CatalogEntry { key: string; name: string; color: string; monogram: string; description: string;
  transport: string; url?: string; command?: string; args?: string[];
  auth: { type: string; label?: string; optional?: boolean; docs?: string };
  config_fields?: { key: string; label: string; pattern: string }[]; tools_documented: string[];
  permissions_note: string; docs: string; remote_note?: string; installed_id: string | null }
export interface McpLog { at: string; event: string; server?: string; server_name?: string; tool?: string; actor?: string;
  status?: string; error?: string; reason?: string; ms?: number; injection?: string | null; args?: string }
export interface McpCallResult { log_id: string; is_error: boolean; text: string; flags: Record<string, unknown> }

// ---- tasks -------------------------------------------------------------------------------------
export interface TaskStep { id: string; category: string; goal: string; agents: string[]; tools: string[];
  depends_on: string[]; status: string; summary: string; outputs: string[]; result: Record<string, unknown> | null;
  duration_s?: number }
export interface TaskApproval { id: string; tool: string; summary: string; reason: string; status: string; step_id: string }
export interface TaskDetail {
  id: string; prompt: string; status: string; created_at: string; updated_at: string;
  classification: { primary: string; categories: string[]; complexity: string; confidence: number; needs_network: boolean;
    reason: string };
  allow_network: boolean; run_id: string | null; steps: TaskStep[]; summary: string;
  usage: { input_tokens: number; output_tokens: number; cost_usd: number }; approvals: TaskApproval[];
  files?: { path: string; size_bytes: number }[];
}
export interface TaskEvent { id: string; step_id: string | null; type: string; timestamp: string; data: Record<string, unknown> }

export const platform = {
  // security
  securityOverview: () => request<{ items: SecurityOverviewItem[] }>("GET", "/security/overview"),
  securityKb: () => request<{ categories: { key: string; title: string; cwe: string; owasp: string }[] }>("GET", "/security/kb"),
  getSecurity: (runId: string) => request<SecurityPayload>("GET", `/runs/${enc(runId)}/security`),
  scanSecurity: (runId: string, body: { network_authorized: boolean; dynamic?: boolean | null }) =>
    request<SecurityPayload>("POST", `/runs/${enc(runId)}/security/scan`, { body }),
  acceptRisk: (runId: string, findingId: string, reason: string) =>
    request<SecurityPayload>("POST", `/runs/${enc(runId)}/security/findings/${enc(findingId)}/accept`, { body: { reason } }),
  falsePositive: (runId: string, findingId: string, reason: string) =>
    request<SecurityPayload>("POST", `/runs/${enc(runId)}/security/findings/${enc(findingId)}/false-positive`, { body: { reason } }),
  // models
  routing: () => request<RoutingInfo>("GET", "/models/routing"),
  setRouting: (body: { slots?: Record<string, string | null>; prompts?: Record<string, string | null> }) =>
    request<RoutingInfo>("PUT", "/models/routing", { body }),
  performance: () => request<{ models: PerfRow[]; agents: PerfRow[]; runs_analyzed: number }>("GET", "/models/performance"),
  // databases
  dbAdapters: () => request<{ adapters: DbAdapterInfo[] }>("GET", "/db/adapters"),
  dbRecommend: (requirements: string) => request<{ recommended: string; reason: string; available_in_agentforge: boolean;
    runner_up: string | null; note: string }>("POST", "/db/recommend", { body: { requirements } }),
  dbDesign: (runId: string, dialect: "postgres" | "sqlite") =>
    request<{ sql: string; tables: { name: string }[] }>("POST", "/db/design", { body: { run_id: runId, dialect } }),
  dbConnections: () => request<{ items: DbConnection[] }>("GET", "/db/connections"),
  dbCreate: (body: { name: string; adapter: string; environment: string; config: Record<string, unknown>; credential?: string }) =>
    request<DbConnection>("POST", "/db/connections", { body }),
  dbUpdate: (id: string, body: { name?: string; environment?: string; credential?: string }) =>
    request<DbConnection>("PATCH", `/db/connections/${enc(id)}`, { body }),
  dbDelete: (id: string) => request<void>("DELETE", `/db/connections/${enc(id)}`),
  dbTest: (id: string) => request<{ ok: boolean; detail: string }>("POST", `/db/connections/${enc(id)}/test`),
  dbSchema: (id: string) => request<DbSchema>("GET", `/db/connections/${enc(id)}/schema`),
  dbQuery: (id: string, sql: string) => request<QueryResult>("POST", `/db/connections/${enc(id)}/query`, { body: { sql } }),
  dbPlan: (id: string, sql: string) => request<MigrationPlan>("POST", `/db/connections/${enc(id)}/migrations/plan`, { body: { sql } }),
  dbApply: (id: string, body: { name: string; sql: string; confirm_token?: string | null }) =>
    request<{ applied: boolean; warnings: string[] }>("POST", `/db/connections/${enc(id)}/migrations/apply`, { body }),
  dbTypes: (id: string) => request<{ content: string }>("GET", `/db/connections/${enc(id)}/types`),
  dbVerify: (id: string) => request<{ verified: boolean; steps: { step: string; passed: boolean; error?: string }[] }>(
    "POST", `/db/connections/${enc(id)}/verify`, { body: { authorize_write: true } }),
  // MCP
  mcpCatalog: () => request<{ items: CatalogEntry[] }>("GET", "/mcp/catalog"),
  mcpInstall: (key: string, config: Record<string, string>, credential?: string) =>
    request<McpServer>("POST", `/mcp/catalog/${enc(key)}/install`, { body: { config, credential: credential || null } }),
  mcpServers: () => request<{ items: McpServer[] }>("GET", "/mcp/servers"),
  mcpAdd: (body: Record<string, unknown>) => request<McpServer>("POST", "/mcp/servers", { body }),
  mcpPatch: (id: string, body: Record<string, unknown>) => request<McpServer>("PATCH", `/mcp/servers/${enc(id)}`, { body }),
  mcpDelete: (id: string) => request<void>("DELETE", `/mcp/servers/${enc(id)}`),
  mcpConnect: (id: string) => request<McpServer>("POST", `/mcp/servers/${enc(id)}/connect`),
  mcpHealth: (id: string) => request<{ ok: boolean; error: string | null; latency_ms: number }>("POST", `/mcp/servers/${enc(id)}/health`),
  mcpDisconnect: (id: string) => request<McpServer>("POST", `/mcp/servers/${enc(id)}/disconnect`),
  mcpPermission: (id: string, tool: string, permission: Permission) =>
    request<McpServer>("PUT", `/mcp/servers/${enc(id)}/tools/${enc(tool)}/permission`, { body: { permission } }),
  mcpCall: (id: string, tool: string, args: Record<string, unknown>, confirm: boolean) =>
    request<McpCallResult>("POST", `/mcp/servers/${enc(id)}/tools/${enc(tool)}/call`, { body: { arguments: args, confirm } }),
  mcpLogs: (server?: string) => request<{ items: McpLog[] }>("GET", "/mcp/logs", { query: { server, limit: 200 } }),
  // tasks
  classify: (prompt: string, hasFiles: boolean, runId?: string) =>
    request<TaskDetail["classification"] & { steps: TaskStep[] }>("POST", "/tasks/classify",
      { body: { prompt, has_files: hasFiles, run_id: runId || null } }),
  createTask: (body: { prompt: string; inputs: { name: string; content: string }[]; allow_network: boolean;
    run_id?: string | null; budget_usd: number }) =>
    request<TaskDetail>("POST", "/tasks", { body, headers: modelKeyHeader() }),
  tasks: () => request<{ items: TaskDetail[] }>("GET", "/tasks"),
  task: (id: string) => request<TaskDetail>("GET", `/tasks/${enc(id)}`),
  cancelTask: (id: string) => request<{ accepted: boolean }>("DELETE", `/tasks/${enc(id)}`),
  decideApproval: (id: string, approvalId: string, approve: boolean) =>
    request<TaskApproval>("POST", `/tasks/${enc(id)}/approvals/${enc(approvalId)}`, { body: { approve } }),
  taskTimeline: (id: string, after: number) =>
    request<{ items: TaskEvent[]; next: number; status: string }>("GET", `/tasks/${enc(id)}/timeline`, { query: { after } }),
  taskFile: (id: string, path: string) =>
    request<{ path: string; content: string; truncated: boolean }>("GET", `/tasks/${enc(id)}/files/content`, { query: { path } }),
};
