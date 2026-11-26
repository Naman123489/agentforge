import { describe, expect, it } from "vitest";
import { screen, waitFor } from "@testing-library/react";
import { ContextStrip } from "../components/local/ModeChrome";
import LocalModelsPage from "../pages/LocalModelsPage";
import LocalWorkspacePage from "../pages/LocalWorkspacePage";
import { setLocalModel, setMode } from "../state/mode";
import { json, mockApi, renderApp } from "./utils";

const status = (over: object = {}) => ({
  enabled: true, disabled_reason: null, storage: { local_root: "/x" }, endpoints: 1, models: 1,
  exec: { url: "http://127.0.0.1:8765", reachable: true, machine: "spark-1", os: "Linux 6.8" }, ...over,
});

describe("Local mode", () => {
  it("context strip always names mode, model and execution machine", async () => {
    setMode("local");
    setLocalModel("ep::nvidia/nemotron-3-super");
    mockApi({ "GET /local/status": () => json(status()), "GET /models": () => json({ models: [] }) });
    renderApp(<ContextStrip />);
    expect(await screen.findByText(/spark-1/)).toBeInTheDocument();
    expect(screen.getByText("Local mode", { exact: false })).toBeInTheDocument();
    expect(screen.getByText("nvidia/nemotron-3-super")).toBeInTheDocument();
    setMode("cloud");
  });

  it("explains when local mode is disabled instead of falling back", async () => {
    mockApi({ "GET /local/status": () => json(status({ enabled: false, disabled_reason: "local mode is off (set AF_LOCAL_MODE=1 on the server)" })) });
    renderApp(<LocalModelsPage />);
    expect(await screen.findByText(/Local mode is not enabled/)).toBeInTheDocument();
    expect(screen.getByText(/AF_LOCAL_MODE=1/)).toBeInTheDocument();
  });

  it("shows unknown capabilities as unknown and blocks disallowed models", async () => {
    const cap = (value: string, source = "not_declared") => ({ value, source });
    mockApi({
      "GET /local/status": () => json(status()),
      "GET /local/endpoints": () => json({ endpoints: [{ id: "ep", name: "spark vllm", url: "http://10.0.0.5:8000", source: "user",
        trusted_remote: false, api_key_env: null, kind: "vllm", status: "up", version: "0.27.1", error: null,
        checked_at: null, latency_s: 0.02, model_count: 2 }] }),
      "GET /local/models": () => json({ models: [
        { key: "ep::nvidia/nemotron-3-super", id: "nvidia/nemotron-3-super", endpoint_id: "ep", endpoint_name: "spark vllm",
          endpoint_url: "u", endpoint_status: "up", server_kind: "vllm", context_window: 262144, context_source: "max_model_len",
          tool_calling: cap("unknown"), streaming: cap("yes", "server_api"), json_schema: cap("unknown"), reasoning: cap("unknown"),
          vision: cap("unknown"), metadata: {}, allowed: true, blocked_reason: null, benchmarks: [] },
        { key: "ep::qwen-x", id: "qwen-x", endpoint_id: "ep", endpoint_name: "spark vllm", endpoint_url: "u", endpoint_status: "up",
          server_kind: "vllm", context_window: null, context_source: "not_declared", tool_calling: cap("unknown"),
          streaming: cap("unknown"), json_schema: cap("unknown"), reasoning: cap("unknown"), vision: cap("unknown"), metadata: {},
          allowed: false, blocked_reason: "Chinese-origin model: allowed for benchmarks only", benchmarks: [] },
      ] }),
    });
    renderApp(<LocalModelsPage />);
    expect(await screen.findByText("nvidia/nemotron-3-super")).toBeInTheDocument();
    expect(screen.getAllByText("tools: unknown")).toHaveLength(2);
    expect(screen.getByText("context: unknown")).toBeInTheDocument();
    expect(screen.getAllByText("benchmarks: not run")).toHaveLength(2);
    expect(screen.getByText(/Chinese-origin model/)).toBeInTheDocument();
    const buttons = screen.getAllByRole("button", { name: /Use for agent|Selected/ });
    expect(buttons).toHaveLength(2);
    expect(buttons[0]).toBeEnabled();
    expect(buttons[1]).toBeDisabled();
  });

  it("refuses to offer the agent workspace when the execution machine is unreachable", async () => {
    mockApi({ "GET /local/status": () => json(status({ exec: { url: "http://127.0.0.1:8765", reachable: false, error: "connection refused" } })) });
    renderApp(<LocalWorkspacePage />);
    await waitFor(() => expect(screen.getByText(/execution machine is not reachable/)).toBeInTheDocument());
    expect(screen.getByText(/does not fall back to the cloud/)).toBeInTheDocument();
  });
});
