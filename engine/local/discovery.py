"""Discover local inference servers and the models they serve (docs/HYBRID_LOCAL_PLAN.md section 3.1).

Every fact comes from the server: its health/version endpoints, its model list, and per-model metadata.
Capabilities are tri-state (yes | no | unknown) with a `source`; anything the server does not declare stays
"unknown" until an explicit probe (engine/local/probes.py) measures it. Nothing is inferred from model names.
"""

from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx

from engine.router.config import is_banned_model

SERVER_KINDS = ("nim", "vllm", "ollama", "openai")
BANNED_REASON = "Chinese-origin model: allowed for benchmarks only (project rule), not selectable for agents"


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


@dataclass
class Cap:
    value: str = "unknown"  # yes | no | unknown
    source: str = "not_declared"

    @classmethod
    def declared(cls, yes: bool, source: str) -> Cap:
        return cls("yes" if yes else "no", source)


@dataclass
class ModelInfo:
    id: str
    endpoint_id: str
    server_kind: str
    context_window: int | None = None
    context_source: str = "not_declared"
    tool_calling: Cap = field(default_factory=Cap)
    streaming: Cap = field(default_factory=Cap)
    json_schema: Cap = field(default_factory=Cap)
    reasoning: Cap = field(default_factory=Cap)
    vision: Cap = field(default_factory=Cap)
    metadata: dict = field(default_factory=dict)
    allowed: bool = True
    blocked_reason: str | None = None
    benchmarks: list = field(default_factory=list)  # filled only by a real scripts/bench_local.py run

    @property
    def key(self) -> str:
        return f"{self.endpoint_id}::{self.id}"

    def to_dict(self) -> dict:
        d = asdict(self)
        d["key"] = self.key
        return d

    @classmethod
    def from_dict(cls, d: dict) -> ModelInfo:
        d = {k: v for k, v in d.items() if k != "key"}
        for k in ("tool_calling", "streaming", "json_schema", "reasoning", "vision"):
            if isinstance(d.get(k), dict):
                d[k] = Cap(**d[k])
        return cls(**d)


@dataclass
class EndpointProbe:
    url: str
    kind: str | None = None  # nim | vllm | ollama | openai | None (nothing recognised)
    status: str = "down"     # up | down | error
    version: str | None = None
    error: str | None = None
    latency_s: float | None = None
    checked_at: str = field(default_factory=now_iso)
    models: list[ModelInfo] = field(default_factory=list)
    server_metadata: dict = field(default_factory=dict)


def root_of(url: str) -> str:
    u = url.strip().rstrip("/")
    return u.removesuffix("/v1")


async def probe_endpoint(url: str, endpoint_id: str, api_key: str | None = None, timeout_s: float = 6.0,
                         transport: httpx.AsyncBaseTransport | None = None) -> EndpointProbe:
    """Identify the server at `url` and list its models. Never raises for network problems."""
    root = root_of(url)
    out = EndpointProbe(url=root)
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    t0 = asyncio.get_running_loop().time()
    try:
        async with httpx.AsyncClient(timeout=timeout_s, headers=headers, transport=transport) as c:
            for detect in (_ollama, _nim, _vllm, _openai):
                found = await detect(c, root, endpoint_id, out)
                if found:
                    out.status = "up"
                    break
            else:
                if out.error is None:
                    out.error = "no recognised inference API (tried Ollama, NIM, vLLM, OpenAI-compatible /v1/models)"
                out.status = "error" if out.error and "connect" not in out.error.lower() else "down"
    except httpx.HTTPError as e:
        out.status, out.error = "down", f"{type(e).__name__}: {e}"[:300]
    out.latency_s = round(asyncio.get_running_loop().time() - t0, 3)
    for m in out.models:
        if is_banned_model(m.id):
            m.allowed, m.blocked_reason = False, BANNED_REASON
    return out


async def _get_json(c: httpx.AsyncClient, url: str, out: EndpointProbe) -> Any | None:
    try:
        r = await c.get(url)
    except httpx.ConnectError as e:
        out.error = f"cannot connect: {e}"[:300]
        raise
    except httpx.HTTPError as e:
        out.error = f"{type(e).__name__}: {e}"[:300]
        return None
    if r.status_code in (401, 403):
        out.error = f"HTTP {r.status_code} from {url}: the server needs an API key"
        return None
    if r.status_code != 200:
        return None
    try:
        return r.json()
    except ValueError:
        return None


async def _ollama(c, root, eid, out: EndpointProbe) -> bool:
    ver = await _get_json(c, f"{root}/api/version", out)
    if not (isinstance(ver, dict) and "version" in ver):
        return False
    out.kind, out.version = "ollama", str(ver["version"])
    tags = await _get_json(c, f"{root}/api/tags", out) or {}
    for t in tags.get("models", []):
        name = t.get("model") or t.get("name")
        m = ModelInfo(id=name, endpoint_id=eid, server_kind="ollama",
                      streaming=Cap("yes", "server_api: Ollama /api/chat streams for every model"),
                      metadata={k: t.get(k) for k in ("size", "digest", "modified_at")} | {"details": t.get("details")})
        try:
            r = await c.post(f"{root}/api/show", json={"model": name})
            show = r.json() if r.status_code == 200 else {}
        except (httpx.HTTPError, ValueError):
            show = {}
        info = show.get("model_info") or {}
        ctx = next((v for k, v in info.items() if k.endswith(".context_length")), None)
        if isinstance(ctx, int):
            m.context_window, m.context_source = ctx, "ollama /api/show model_info"
        caps = show.get("capabilities")
        if isinstance(caps, list):
            src = "declared_by_server: /api/show capabilities"
            m.tool_calling = Cap.declared("tools" in caps, src)
            m.reasoning = Cap.declared("thinking" in caps, src)
            m.vision = Cap.declared("vision" in caps, src)
            m.metadata["capabilities"] = caps
        m.metadata["parameter_size"] = (show.get("details") or {}).get("parameter_size")
        m.metadata["quantization"] = (show.get("details") or {}).get("quantization_level")
        out.models.append(m)
    return True


async def _nim(c, root, eid, out: EndpointProbe) -> bool:
    try:
        r = await c.get(f"{root}/v1/health/ready")
    except httpx.ConnectError as e:
        out.error = f"cannot connect: {e}"[:300]
        raise
    except httpx.HTTPError:
        return False
    if r.status_code != 200:
        return False
    meta = await _get_json(c, f"{root}/v1/metadata", out)
    if not isinstance(meta, dict):  # /v1/health/ready alone is not specific enough to call it NIM
        return False
    out.kind, out.server_metadata = "nim", meta
    out.version = str(meta.get("version") or (meta.get("modelInfo") or [{}])[0].get("version") or "") or None
    await _list_openai_models(c, root, eid, "nim", out)
    return True


async def _vllm(c, root, eid, out: EndpointProbe) -> bool:
    ver = await _get_json(c, f"{root}/version", out)
    if not (isinstance(ver, dict) and "version" in ver):
        return False
    try:
        h = await c.get(f"{root}/health")
    except httpx.HTTPError:
        return False
    if h.status_code != 200:
        return False
    out.kind, out.version = "vllm", str(ver["version"])
    await _list_openai_models(c, root, eid, "vllm", out)
    return True


async def _openai(c, root, eid, out: EndpointProbe) -> bool:
    data = await _get_json(c, f"{root}/v1/models", out)
    if not (isinstance(data, dict) and isinstance(data.get("data"), list)):
        return False
    out.kind = "openai"
    _models_from_list(data, eid, "openai", out)
    return True


async def _list_openai_models(c, root, eid, kind, out: EndpointProbe) -> None:
    data = await _get_json(c, f"{root}/v1/models", out)
    if isinstance(data, dict):
        _models_from_list(data, eid, kind, out)


def _models_from_list(data: dict, eid: str, kind: str, out: EndpointProbe) -> None:
    for d in data.get("data", []):
        if not isinstance(d, dict) or not d.get("id"):
            continue
        m = ModelInfo(id=d["id"], endpoint_id=eid, server_kind=kind,
                      metadata={k: d[k] for k in ("owned_by", "created", "root", "parent") if k in d})
        if kind in ("vllm", "nim"):
            m.streaming = Cap("yes", f"server_api: {kind} /v1/chat/completions supports stream=true")
        if isinstance(d.get("max_model_len"), int):
            m.context_window, m.context_source = d["max_model_len"], f"{kind} /v1/models max_model_len"
        elif isinstance(d.get("context_length"), int):
            m.context_window, m.context_source = d["context_length"], "/v1/models context_length"
        out.models.append(m)
