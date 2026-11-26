"""Live tests against a real local inference server. Skipped when none is reachable.

    AF_LIVE_LOCAL_URL    default http://127.0.0.1:11434
    AF_LIVE_LOCAL_MODEL  default: the first allowed model the server lists
"""

from __future__ import annotations

import asyncio
import os

import pytest

from engine.local.discovery import probe_endpoint
from engine.models import make_adapter
from engine.models.types import ToolSpec

URL = os.environ.get("AF_LIVE_LOCAL_URL", "http://127.0.0.1:11434")


def _discover():
    return asyncio.run(probe_endpoint(URL, "live", timeout_s=3))


@pytest.fixture(scope="module")
def live():
    r = _discover()
    if r.status != "up":
        pytest.skip(f"no local inference server at {URL}: {r.error}")
    allowed = [m for m in r.models if m.allowed]
    want = os.environ.get("AF_LIVE_LOCAL_MODEL")
    m = next((x for x in allowed if x.id == want or x.id.startswith(want or "")), None) if want else (allowed or [None])[0]
    if not m:
        pytest.skip("the local server has no model allowed for agents")
    return r, m


def test_live_discovery_reads_real_metadata(live):
    r, m = live
    assert r.kind in ("ollama", "vllm", "nim", "openai") and r.version
    assert m.context_window is None or m.context_window > 0


def test_live_chat_and_stream(live):
    r, m = live
    a = make_adapter(r.kind, URL, m.id, info=m, timeout_s=120)
    res = asyncio.run(a.chat([{"role": "user", "content": "Reply with the word ready."}], max_tokens=20, temperature=0))
    assert res.text.strip() and res.usage.output_tokens

    async def stream():
        chunks = []
        async for d in a.stream([{"role": "user", "content": "Count 1 to 3."}], max_tokens=30, temperature=0):
            chunks.append(d)
        return chunks
    chunks = asyncio.run(stream())
    assert chunks[-1].done and chunks[-1].result.text


def test_live_tool_call_native_or_fallback(live):
    r, m = live
    a = make_adapter(r.kind, URL, m.id, info=m, timeout_s=120)
    tool = ToolSpec("read_file", "Read a text file from the project.",
                    {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]})
    res = asyncio.run(a.chat([{"role": "system", "content": "You are a coding agent. Use tools."},
                              {"role": "user", "content": "Read the file app.py."}], tools=[tool], max_tokens=200,
                             temperature=0))
    assert res.tool_calls, f"no tool call (mode {res.tool_mode}): {res.text!r}"
    assert res.tool_calls[0].name == "read_file" and "app.py" in res.tool_calls[0].arguments.get("path", "")


def test_live_server_down_is_classified():
    a = make_adapter("ollama", "http://127.0.0.1:9", "x", timeout_s=3)
    from engine.models.types import ModelError
    with pytest.raises(ModelError) as e:
        asyncio.run(a.chat([{"role": "user", "content": "hi"}]))
    assert e.value.kind.value in ("connection", "timeout")
