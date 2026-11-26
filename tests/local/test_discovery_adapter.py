"""Discovery parsers and adapter helpers.

Server responses for NIM / vLLM / OpenAI-compatible servers are replayed through httpx.MockTransport with the
shapes those servers return (no such server runs on this machine). Ollama is also tested live in
test_live_local.py when one is reachable.
"""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from engine.local.discovery import probe_endpoint
from engine.local.registry import RegistryError, is_private_host
from engine.models import toolcall_fallback as fb
from engine.models.base import AdapterBase, extract_json
from engine.models.types import ChatResult, ModelError, ToolSpec, Usage


def transport(routes: dict):
    def handler(req: httpx.Request):
        key = f"{req.method} {req.url.path}"
        if key not in routes:
            return httpx.Response(404, json={"detail": "not found"})
        status, body = routes[key] if isinstance(routes[key], tuple) else (200, routes[key])
        return httpx.Response(status, json=body)
    return httpx.MockTransport(handler)


def probe(routes, url="http://10.0.0.5:8000"):
    return asyncio.run(probe_endpoint(url, "ep", transport=transport(routes)))


def test_detects_vllm_with_context_window():
    r = probe({"GET /version": {"version": "0.27.1"}, "GET /health": {},
               "GET /v1/models": {"data": [{"id": "nvidia/nemotron-3-super", "max_model_len": 262144, "owned_by": "vllm"}]}})
    assert (r.kind, r.status, r.version) == ("vllm", "up", "0.27.1")
    m = r.models[0]
    assert m.context_window == 262144 and "max_model_len" in m.context_source
    assert m.tool_calling.value == "unknown"  # vLLM does not declare it; only a probe can tell
    assert m.streaming.value == "yes"


def test_detects_nim_with_metadata():
    r = probe({"GET /v1/health/ready": {"status": "ready"}, "GET /v1/metadata": {"version": "1.8.0", "modelInfo": []},
               "GET /v1/models": {"data": [{"id": "nvidia/llama-3.3-nemotron-super-49b-v1"}]}})
    assert r.kind == "nim" and r.version == "1.8.0" and r.models[0].context_window is None
    assert r.models[0].context_source == "not_declared"


def test_generic_openai_server():
    r = probe({"GET /v1/models": {"object": "list", "data": [{"id": "my-model"}]}})
    assert r.kind == "openai" and [m.id for m in r.models] == ["my-model"]
    assert r.models[0].streaming.value == "unknown"


def test_ollama_capabilities_and_banned_models():
    def handler(req: httpx.Request):
        if req.url.path == "/api/version":
            return httpx.Response(200, json={"version": "0.40.14"})
        if req.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "nemotron-mini:latest", "model": "nemotron-mini:latest"},
                                                        {"name": "qwen3.5:4b", "model": "qwen3.5:4b"}]})
        if req.url.path == "/api/show":
            name = json.loads(req.content)["model"]
            return httpx.Response(200, json={"model_info": {"x.context_length": 4096}, "capabilities":
                                             ["completion", "tools"] if "nemotron" in name else ["completion"],
                                             "details": {"parameter_size": "4.2B"}})
        return httpx.Response(404)
    r = asyncio.run(probe_endpoint("http://127.0.0.1:11434", "ep", transport=httpx.MockTransport(handler)))
    nm, qw = r.models
    assert r.kind == "ollama" and nm.context_window == 4096
    assert nm.tool_calling.value == "yes" and qw.tool_calling.value == "no"
    assert nm.allowed and not qw.allowed and "Chinese-origin" in qw.blocked_reason


def test_auth_required_and_down():
    r = probe({"GET /v1/models": (401, {"error": "unauthorized"})})
    assert r.status != "up" and "API key" in (r.error or "")
    r = asyncio.run(probe_endpoint("http://127.0.0.1:9", "ep", timeout_s=2))
    assert r.status == "down" and r.models == []


def test_private_host_check():
    assert is_private_host("127.0.0.1") and is_private_host("localhost") and is_private_host("spark.local")
    assert is_private_host("192.168.1.20") and not is_private_host("8.8.8.8")
    with pytest.raises(RegistryError):
        is_private_host("no-such-host.invalid")


# ---- tool-calling fallback ------------------------------------------------------------------------------
TOOLS = [ToolSpec("read_file", "Read a file", {"type": "object", "properties": {"path": {"type": "string"}},
                                              "required": ["path"], "additionalProperties": False})]


def test_parse_fenced_and_tag_tool_calls():
    calls, errs = fb.parse_tool_calls('ok\n```tool_call\n{"name": "read_file", "arguments": {"path": "a.py"}}\n```', TOOLS)
    assert [(c.name, c.arguments) for c in calls] == [("read_file", {"path": "a.py"})] and not errs
    calls, _ = fb.parse_tool_calls('<toolcall> {"name": "read_file", "arguments": {"path": "b"}} </toolcall>', TOOLS)
    assert calls[0].arguments == {"path": "b"}


def test_parse_rejects_bad_calls():
    _, errs = fb.parse_tool_calls('```tool_call\n{"name": "rm", "arguments": {}}\n```', TOOLS)
    assert "unknown tool" in errs[0]
    _, errs = fb.parse_tool_calls('```tool_call\n{"name": "read_file", "arguments": {}}\n```', TOOLS)
    assert "missing required" in errs[0]
    _, errs = fb.parse_tool_calls('```tool_call\n{not json}\n```', TOOLS)
    assert "not valid JSON" in errs[0]


def test_unwrap_envelope_arguments():
    assert fb.unwrap_arguments({"type": "function", "functionName": "x", "arguments": {"path": "a"}}) == {"path": "a"}
    assert fb.unwrap_arguments({"path": "a", "arguments": {"x": 1}}) == {"path": "a", "arguments": {"x": 1}}


def test_prompted_history_rewrite():
    msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "go"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function",
                                                                "function": {"name": "read_file", "arguments": '{"path": "a"}'}}]},
            {"role": "tool", "tool_call_id": "c1", "name": "read_file", "content": "hello"}]
    out = fb.to_prompted_messages(msgs, TOOLS)
    assert "read_file" in out[0]["content"] and "```tool_call" in out[2]["content"]
    assert out[3]["role"] == "user" and "TOOL RESULT" in out[3]["content"]
    assert all("tool_calls" not in m for m in out)


def test_swallowed_native_call_detection_and_context_precheck():
    a = AdapterBase("http://x", "m", context_window=100)
    assert a.swallowed_tool_call(ChatResult(text=" ", usage=Usage(10, 24)), TOOLS)
    assert not a.swallowed_tool_call(ChatResult(text="hi", usage=Usage(10, 24)), TOOLS)
    with pytest.raises(ModelError) as e:
        a.check_context([{"role": "user", "content": "x" * 2000}], None, 50)
    assert e.value.kind.value == "context_length"


def test_extract_json():
    assert extract_json('Sure:\n```json\n{"a": 1}\n```') == {"a": 1}
    assert extract_json('result {"a": 2} done') == {"a": 2}
    with pytest.raises(ModelError):
        extract_json("no json here")


def test_parse_bare_tool_call_marker():
    text = ' tool_call: {"name": "read_file", "arguments": {"path": "mathx.py"}}'
    calls, errs = fb.parse_tool_calls(text, TOOLS)
    assert [(c.name, c.arguments) for c in calls] == [("read_file", {"path": "mathx.py"})] and not errs
    assert fb.parse_tool_calls("I will use tool_call: maybe later", TOOLS) == ([], [])
