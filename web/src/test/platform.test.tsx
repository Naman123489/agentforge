import { describe, expect, it } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import SecurityPage from "../pages/SecurityPage";
import McpPage from "../pages/McpPage";
import DatabasesPage from "../pages/DatabasesPage";
import TasksPage from "../pages/TasksPage";
import ModelConfigPage from "../pages/ModelConfigPage";
import { json, mockApi, renderApp, runDetail } from "./utils";

const finding = {
  id: "sf_1", rule_id: "PY-SQLI", name: "SQL built with string formatting", category: "sqli", severity: "critical",
  file: "backend/app.py", line: 12, component: null, explanation: "f-string SQL", impact: "data theft",
  evidence: "conn.execute(f\"...\")", remediation: "use placeholders", tool: "python_ast", confidence: "high",
  verification_status: "open", cwe: "CWE-89", owasp: "A03:2021",
};
const report = {
  id: "sec_1", target: "run_1", project_kind: "web", policy: { name: "web", network: true }, created_at: "2026-11-22T10:00:00Z",
  findings: [finding], tools: [{ tool: "secret_scan", executed: true, findings: 0, duration_ms: 3, note: "" },
    { tool: "osv_cve_lookup", executed: false, findings: 0, duration_ms: 0, note: "network not allowed" }],
  counts: { critical: 1, high: 0, medium: 0, low: 0, info: 0 }, summary: "1 unresolved finding(s): 1 critical. Not a guarantee.",
  acceptances: [], threat_model: null, triage: null, history: [],
};

describe("Security page", () => {
  it("shows the blocked gate, tools that did not run, and records a documented risk acceptance", async () => {
    const calls = mockApi({
      "GET /runs": () => json({ items: [runDetail({ status: "done" })], next_cursor: null }),
      "GET /security/overview": () => json({ items: [{ run_id: "run_1", project_name: "arcade", created_at: "x", counts: report.counts,
        gate_allowed: false, gate_reason: "1 unresolved critical finding(s)", project_kind: "web", tools_not_executed: ["osv_cve_lookup"] }] }),
      "GET /runs/run_1/security": () => json({ run_id: "run_1", report, gate: { allowed: false, reason: "1 unresolved critical finding(s)", blocking: ["sf_1"], accepted: [] } }),
      "POST /runs/run_1/security/findings/sf_1/accept": () => json({ run_id: "run_1",
        report: { ...report, findings: [{ ...finding, verification_status: "accepted_risk" }], counts: { ...report.counts, critical: 0 } },
        gate: { allowed: true, reason: "no unresolved critical findings (1 accepted risk(s))", blocking: [], accepted: ["sf_1"] } }),
    });
    renderApp(<SecurityPage />, { path: "/security?run=run_1", route: "/security" });
    expect(await screen.findByText("Deploy blocked")).toBeInTheDocument();
    expect(screen.getByText("not executed")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /SQL built with string formatting/ }));
    await userEvent.click(screen.getByRole("button", { name: "Accept risk…" }));
    const submit = screen.getByRole("button", { name: "Record decision" });
    expect(submit).toBeDisabled();  // a reason is required
    await userEvent.type(screen.getByLabelText(/Why is this risk acceptable/), "internal demo only, no real data");
    await userEvent.click(submit);
    expect(await screen.findByText("Deploy allowed")).toBeInTheDocument();
    expect(calls.find((c) => c.url.endsWith("/accept"))?.body).toEqual({ reason: "internal demo only, no real data" });
  });
});

describe("MCP page", () => {
  const server = {
    id: "mcp_1", name: "Fixture", catalog_key: null, transport: "stdio", command: "python", args: ["s.py"], env: {}, url: null,
    auth_type: "none", enabled: true, status: "connected", last_error: null, last_checked: null, server_info: {}, pinned: {},
    credential: { set: false, source: null, hint: null }, live: true, allowed_paths: [], timeout_s: 60,
    tools: [
      { name: "add", description: "Add", input_schema: {}, permission: "ask", sensitive: false, flag: null, hash: "h" },
      { name: "write_note", description: "Write", input_schema: {}, permission: "ask", sensitive: true, flag: null, hash: "h2" },
    ],
  };
  it("never offers allow for sensitive tools and requires per-call approval for ask tools", async () => {
    const calls = mockApi({
      "GET /mcp/servers": () => json({ items: [server] }),
      "POST /mcp/servers/mcp_1/tools/add/call": () => json({ log_id: "l", is_error: false, text: "[UNTRUSTED MCP OUTPUT]\n5", flags: {} }),
    });
    renderApp(<McpPage />, { path: "/mcp?tab=servers", route: "/mcp" });
    const sensitive = await screen.findByLabelText("permission for write_note");
    expect(within(sensitive).queryByRole("option", { name: "allow" })).toBeNull();
    expect(within(screen.getByLabelText("permission for add")).getByRole("option", { name: "allow" })).toBeInTheDocument();
    await userEvent.click(screen.getAllByRole("button", { name: "Try" })[0]);
    const call = screen.getByRole("button", { name: "Call tool" });
    expect(call).toBeDisabled();
    await userEvent.click(screen.getByLabelText(/I approve this call to add/));
    await userEvent.click(call);
    expect(await screen.findByText(/UNTRUSTED MCP OUTPUT/)).toBeInTheDocument();
    expect(calls.find((c) => c.url.endsWith("/call"))?.body).toEqual({ arguments: {}, confirm: true });
  });

  it("asks for the credential when installing a connector that needs one", async () => {
    mockApi({ "GET /mcp/catalog": () => json({ items: [{ key: "github", name: "GitHub", color: "#000", monogram: "GH", description: "d",
      transport: "streamable_http", url: "https://api.githubcopilot.com/mcp/", auth: { type: "bearer", label: "GitHub token" },
      tools_documented: [], permissions_note: "", docs: "https://x", installed_id: null }] }) });
    renderApp(<McpPage />, { path: "/mcp", route: "/mcp" });
    await userEvent.click(await screen.findByRole("button", { name: "Add" }));
    expect(screen.getByLabelText(/^GitHub token/)).toBeRequired();
  });
});

describe("Databases page", () => {
  it("requires explicit authorisation before applying a destructive migration", async () => {
    const conn = { id: "db_1", name: "local", adapter: "sqlite", environment: "development", config: { path: "db/a.db" }, created_at: "",
      credential: { set: false, source: null, hint: null }, last_test: null, last_inspect: null, history: [] };
    const calls = mockApi({
      "GET /db/connections": () => json({ items: [conn] }),
      "GET /db/adapters": () => json({ adapters: [] }),
      "GET /runs": () => json({ items: [], next_cursor: null }),
      "POST /db/connections/db_1/migrations/plan": () => json({ analysis: { statements: [{ sql: "drop table t", kind: "drop table", destructive: ["drops data"] }],
        destructive: true, warnings: [], sha256: "x" }, requires_confirmation: true, confirm_token: "confirm-abc", reasons: ["drop table: drops data"] }),
      "POST /db/connections/db_1/migrations/apply": () => json({ applied: true, warnings: [] }),
    });
    renderApp(<DatabasesPage />, { path: "/databases", route: "/databases" });
    await userEvent.type(await screen.findByLabelText("Migration name"), "drop_t");
    await userEvent.type(screen.getByLabelText("SQL"), "drop table t");
    await userEvent.click(screen.getByRole("button", { name: "Analyse" }));
    const apply = await screen.findByRole("button", { name: "Apply migration" });
    expect(apply).toBeDisabled();
    await userEvent.click(screen.getByLabelText(/I reviewed this migration/));
    await userEvent.click(apply);
    await waitFor(() => expect(calls.find((c) => c.url.endsWith("/apply"))?.body).toEqual({ name: "drop_t", sql: "drop table t", confirm_token: "confirm-abc" }));
  });
});

describe("Tasks page", () => {
  it("shows pending approvals with working approve/deny buttons", async () => {
    const task = { id: "task_1", prompt: "Research pricing", status: "running", created_at: "", updated_at: "",
      classification: { primary: "research", categories: ["research"], complexity: "simple", confidence: 1, needs_network: true, reason: "" },
      allow_network: false, run_id: null, summary: "", usage: { input_tokens: 0, output_tokens: 0, cost_usd: 0 },
      steps: [{ id: "S1", category: "research", goal: "g", agents: ["general"], tools: [], depends_on: [], status: "running", summary: "", outputs: [], result: null }],
      approvals: [{ id: "ap_1", tool: "web_fetch", summary: "fetch https://example.com", reason: "no network", status: "pending", step_id: "S1" }], files: [] };
    const calls = mockApi({
      "GET /tasks": () => json({ items: [task] }),
      "GET /tasks/task_1": () => json(task),
      "GET /tasks/task_1/timeline": () => json({ items: [], next: 0, status: "completed" }),
      "GET /runs": () => json({ items: [], next_cursor: null }),
      "POST /tasks/task_1/approvals/ap_1": () => json({ ...task.approvals[0], status: "denied" }),
    });
    renderApp(<TasksPage />, { path: "/tasks?task=task_1", route: "/tasks" });
    expect(await screen.findByText(/fetch https:\/\/example.com/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Deny" }));
    await waitFor(() => expect(calls.find((c) => c.url.includes("/approvals/"))?.body).toEqual({ approve: false }));
  });
});

describe("Models page", () => {
  it("saves a slot preference for a task type", async () => {
    const routing = { slots: ["A", "B", "C"].map((s) => ({ slot: s, model_id: `m-${s}`, enabled: true, context_window: 262144, reasoning: 0.8,
      coding: 0.8, timeout_s: 60, price_input_per_1m: 0.3, price_output_per_1m: 0.9 })),
      tasks: [{ task_type: "code_frontend", default_slot: "B", slot: "B", model_id: "m-B", overridden: false, complexity: "medium", risk: "medium", need: "coding" }],
      prompts: { frontend: { current: "v1", versions: { v1: { modules: ["frontend/identity"], digest: "d1" }, v2: { modules: ["frontend/identity", "frontend/quality_v2"], digest: "d2" } } } },
      preferences: { slots: {}, prompts: {} }, note: "only configured slots" };
    const calls = mockApi({
      "GET /models/routing": () => json(routing),
      "PUT /models/routing": () => json(routing),
      "GET /models/performance": () => json({ models: [], agents: [], runs_analyzed: 0 }),
    });
    renderApp(<ModelConfigPage />, { path: "/model-config", route: "/model-config" });
    await userEvent.selectOptions(await screen.findByLabelText("slot for code_frontend"), "A");
    await waitFor(() => expect(calls.find((c) => c.method === "PUT")?.body).toEqual({ slots: { code_frontend: "A" } }));
    await userEvent.selectOptions(screen.getByLabelText("frontend prompt version"), "v2");
    await waitFor(() => expect(calls.filter((c) => c.method === "PUT")[1]?.body).toEqual({ prompts: { frontend: "v2" } }));
  });
});
