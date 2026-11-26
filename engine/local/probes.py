"""Explicit capability probes: tiny real requests whose outcome is recorded with a timestamp.

A probe result replaces "unknown" (or a server declaration) with what the model actually did. Probes are run
only on request (UI button / POST /local/models/probe), never implicitly, because they cost inference time.
"""

from __future__ import annotations

import json

from engine.models.types import ModelError, ToolSpec

from .discovery import Cap, ModelInfo, now_iso

_TOOL = ToolSpec("get_weather", "Get the current weather for a city.",
                 {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]})
_SCHEMA = {"type": "object", "properties": {"answer": {"type": "integer"}}, "required": ["answer"]}


async def probe_model(info: ModelInfo, adapter, which: tuple[str, ...] = ("tool_calling", "streaming", "json_schema")) -> dict:
    """Run the requested probes; update `info` in place; return a per-probe report."""
    report: dict[str, dict] = {}
    stamp = now_iso()
    if "tool_calling" in which:
        report["tool_calling"] = r = await _probe_tools(adapter)
        if r["outcome"] in ("yes", "no"):
            info.tool_calling = Cap(r["outcome"], f"probe:{stamp}")
    if "streaming" in which:
        report["streaming"] = r = await _probe_stream(adapter)
        if r["outcome"] in ("yes", "no"):
            info.streaming = Cap(r["outcome"], f"probe:{stamp}")
    if "json_schema" in which:
        report["json_schema"] = r = await _probe_json(adapter)
        if r["outcome"] in ("yes", "no"):
            info.json_schema = Cap(r["outcome"], f"probe:{stamp}")
    info.metadata.setdefault("probes", {}).update({k: {**v, "at": stamp} for k, v in report.items()})
    return report


async def _probe_tools(adapter) -> dict:
    saved = adapter.tool_calling, adapter._prompted_tools
    adapter.tool_calling, adapter._prompted_tools = "unknown", False  # force a native attempt
    try:
        res = await adapter.chat([{"role": "user", "content": "What is the weather in Paris? Use the tool."}],
                                 tools=[_TOOL], max_tokens=256, temperature=0, timeout_s=120)
    except ModelError as e:
        return {"outcome": "error", "detail": str(e)[:300]}
    finally:
        adapter.tool_calling, adapter._prompted_tools = saved
    native = res.tool_mode == "native" and any(c.name == "get_weather" for c in res.tool_calls)
    if native:
        return {"outcome": "yes", "detail": f"native call: {res.tool_calls[0].arguments}"}
    if res.tool_calls:  # the model wrote the call as text; the prompted fallback can use it
        return {"outcome": "no", "detail": "no native tool call; text-format call parsed (prompted fallback works)"}
    return {"outcome": "no", "detail": f"no tool call returned; reply: {res.text[:160]!r}"}


async def _probe_stream(adapter) -> dict:
    chunks = 0
    try:
        async for d in adapter.stream([{"role": "user", "content": "Count from 1 to 5."}], max_tokens=64,
                                      temperature=0, timeout_s=120):
            if d.text:
                chunks += 1
    except ModelError as e:
        return {"outcome": "error", "detail": str(e)[:300]}
    return {"outcome": "yes" if chunks > 1 else "no", "detail": f"{chunks} text chunks received"}


async def _probe_json(adapter) -> dict:
    saved = adapter.json_schema
    adapter.json_schema = "yes"  # try the server-side constrained mode
    try:
        res = await adapter.chat([{"role": "user", "content": "What is 2 + 3? Reply as JSON {\"answer\": <int>}."}],
                                 response_schema=_SCHEMA, max_tokens=64, temperature=0, timeout_s=120)
    except ModelError as e:
        return {"outcome": "no" if e.kind.value == "bad_request" else "error", "detail": str(e)[:300]}
    finally:
        adapter.json_schema = saved
    try:
        obj = json.loads(res.text)
        ok = isinstance(obj, dict) and isinstance(obj.get("answer"), int)
    except json.JSONDecodeError:
        ok = False
    return {"outcome": "yes" if ok else "no", "detail": f"reply: {res.text[:120]!r}"}
