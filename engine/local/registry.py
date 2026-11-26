"""Registry of local inference endpoints and their discovered models (persisted under AGENTFORGE_LOCAL_ROOT).

    endpoints.json            user-registered endpoints (url, name, api_key_env, trusted_remote)
    models/<endpoint>.json    last discovery result for that endpoint, including probe outcomes

Endpoints come from three places: the user (UI/API), AGENTFORGE_LOCAL_ENDPOINTS (comma-separated URLs), and a
scan of well-known local ports when nothing is configured. Only servers that answer are kept from the scan.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import re
import socket
import threading
from urllib.parse import urlparse

from engine.models import make_adapter
from engine.storage import StorageRoots

from .discovery import EndpointProbe, ModelInfo, now_iso, probe_endpoint, root_of
from .probes import probe_model

SCAN_PORTS = (11434, 8000, 8001, 1234, 8080)  # Ollama, vLLM/NIM (deploy/spark uses 8000/8001), LM Studio, llama.cpp


class RegistryError(ValueError):
    pass


def is_private_host(host: str) -> bool:
    if host in ("localhost",) or host.endswith(".local") or host.endswith(".localhost"):
        return True
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        raise RegistryError(f"cannot resolve host {host!r}") from None
    addrs = {ipaddress.ip_address(i[4][0].split("%")[0]) for i in infos}
    return all(a.is_private or a.is_loopback or a.is_link_local for a in addrs)


def _slug(url: str) -> str:
    p = urlparse(url)
    return re.sub(r"[^a-z0-9]+", "-", f"{p.hostname}-{p.port or ''}".lower()).strip("-")


class LocalRegistry:
    def __init__(self, roots: StorageRoots, self_port: int | None = None, env: dict | None = None):
        self.roots = roots
        self.env = os.environ if env is None else env
        self.self_port = self_port  # never scan AgentForge's own API port
        self._lock = threading.Lock()
        self.status: dict[str, EndpointProbe] = {}
        roots.local.mkdir(parents=True, exist_ok=True)
        roots.local_models.mkdir(parents=True, exist_ok=True)
        self._load_cached()

    # ---- endpoints ------------------------------------------------------------------------
    def endpoints(self) -> list[dict]:
        try:
            return json.loads(self.roots.local_endpoints.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []

    def _save_endpoints(self, eps: list[dict]) -> None:
        tmp = self.roots.local_endpoints.with_suffix(".tmp")
        tmp.write_text(json.dumps(eps, indent=1), encoding="utf-8")
        tmp.replace(self.roots.local_endpoints)

    def add_endpoint(self, url: str, name: str | None = None, api_key_env: str | None = None,
                     trusted_remote: bool = False, source: str = "user", extra_body: dict | None = None) -> dict:
        url = root_of(url)
        p = urlparse(url)
        if p.scheme not in ("http", "https") or not p.hostname:
            raise RegistryError("endpoint URL must be http(s)://host[:port]")
        if p.username or p.password:
            raise RegistryError("do not put credentials in the URL; use api_key_env")
        if not is_private_host(p.hostname) and not trusted_remote:
            raise RegistryError(f"{p.hostname} is a public address. Local mode sends prompts and file contents to "
                                "the endpoint; set trusted_remote=true only if you control that machine.")
        if api_key_env and not re.fullmatch(r"[A-Z_][A-Z0-9_]{0,63}", api_key_env):
            raise RegistryError("api_key_env must be an environment variable name")
        check_extra_body(extra_body)
        with self._lock:
            eps = self.endpoints()
            existing = next((e for e in eps if e["url"] == url), None)
            if existing:
                return existing
            eid = _slug(url)
            n = 2
            while any(e["id"] == eid for e in eps):
                eid, n = f"{_slug(url)}-{n}", n + 1
            ep = {"id": eid, "name": name or eid, "url": url, "api_key_env": api_key_env,
                  "trusted_remote": bool(trusted_remote), "source": source, "added_at": now_iso(),
                  "extra_body": extra_body or {}}
            eps.append(ep)
            self._save_endpoints(eps)
        return ep

    def update_endpoint(self, eid: str, extra_body: dict | None) -> dict:
        """Set request options sent with every call to this endpoint (e.g. chat_template_kwargs)."""
        check_extra_body(extra_body)
        with self._lock:
            eps = self.endpoints()
            ep = next((e for e in eps if e["id"] == eid), None)
            if not ep:
                raise KeyError(eid)
            ep["extra_body"] = extra_body or {}
            self._save_endpoints(eps)
        return self._public(ep, self.status.get(eid))

    def remove_endpoint(self, eid: str) -> bool:
        with self._lock:
            eps = self.endpoints()
            keep = [e for e in eps if e["id"] != eid]
            if len(keep) == len(eps):
                return False
            self._save_endpoints(keep)
            self.status.pop(eid, None)
            (self.roots.local_models / f"{eid}.json").unlink(missing_ok=True)
        return True

    def _api_key(self, ep: dict) -> str | None:
        return self.env.get(ep["api_key_env"]) if ep.get("api_key_env") else None

    # ---- discovery --------------------------------------------------------------------------
    async def discover(self, scan_if_empty: bool = True) -> list[dict]:
        configured = self.register_configured()  # every time: SPARK_HOST may be set after other endpoints exist
        if scan_if_empty and not configured and not self.endpoints():
            await self.scan()
        eps = self.endpoints()
        results = await asyncio.gather(*(self._probe(ep) for ep in eps))
        return [self._public(ep, r) for ep, r in zip(eps, results)]

    async def refresh(self, eid: str) -> dict:
        ep = next((e for e in self.endpoints() if e["id"] == eid), None)
        if not ep:
            raise KeyError(eid)
        return self._public(ep, await self._probe(ep))

    def register_configured(self) -> list[str]:
        """Register AGENTFORGE_LOCAL_ENDPOINTS and SPARK_HOST endpoints (idempotent). deploy/spark/serve.sh puts
        Nemotron Super on :8000 and Lightning on :8001."""
        configured = [(u.strip(), None) for u in self.env.get("AGENTFORGE_LOCAL_ENDPOINTS", "").split(",") if u.strip()]
        spark = self.env.get("SPARK_HOST", "").strip()
        if spark:
            configured += [(f"http://{spark}:8000", "DGX Spark :8000 (Super)"),
                           (f"http://{spark}:8001", "DGX Spark :8001 (Lightning)")]
        added = []
        for u, name in configured:
            try:
                self.add_endpoint(u, name=name, source="env", trusted_remote=False)
                added.append(u)
            except RegistryError:
                continue
        return added

    async def scan(self) -> None:
        """Probe well-known local ports and keep the servers that answer."""
        candidates = [f"http://127.0.0.1:{p}" for p in SCAN_PORTS if p != self.self_port]
        found = await asyncio.gather(*(probe_endpoint(u, "scan", timeout_s=2.0) for u in candidates))
        for u, r in zip(candidates, found):
            if r.status == "up":
                self.add_endpoint(u, name=f"{r.kind} on localhost:{urlparse(u).port}", source="scan")

    async def _probe(self, ep: dict) -> EndpointProbe:
        r = await probe_endpoint(ep["url"], ep["id"], api_key=self._api_key(ep))
        old = self.status.get(ep["id"])
        if old:  # keep earlier probe results for models that are still served
            prev = {m.id: m for m in old.models}
            for m in r.models:
                if m.id in prev:
                    _carry_probes(prev[m.id], m)
        self.status[ep["id"]] = r
        self._save_status(ep["id"], r)
        return r

    def _save_status(self, eid: str, r: EndpointProbe) -> None:
        d = {"url": r.url, "kind": r.kind, "status": r.status, "version": r.version, "error": r.error,
             "latency_s": r.latency_s, "checked_at": r.checked_at, "server_metadata": r.server_metadata,
             "models": [m.to_dict() for m in r.models]}
        (self.roots.local_models / f"{eid}.json").write_text(json.dumps(d, indent=1), encoding="utf-8")

    def _load_cached(self) -> None:
        for ep in self.endpoints():
            f = self.roots.local_models / f"{ep['id']}.json"
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            models = [ModelInfo.from_dict(m) for m in d.pop("models", [])]
            # Cached data is history, not health: status becomes "unknown" until the next discovery.
            self.status[ep["id"]] = EndpointProbe(**{**d, "status": "unknown"}, models=models)

    def _public(self, ep: dict, r: EndpointProbe | None) -> dict:
        out = {**ep, "kind": None, "status": "unknown", "version": None, "error": None, "checked_at": None,
               "latency_s": None, "model_count": 0}
        if r:
            out.update(kind=r.kind, status=r.status, version=r.version, error=r.error, checked_at=r.checked_at,
                       latency_s=r.latency_s, model_count=len(r.models))
        return out

    def list_endpoints(self) -> list[dict]:
        return [self._public(ep, self.status.get(ep["id"])) for ep in self.endpoints()]

    # ---- models -----------------------------------------------------------------------------
    def models(self) -> list[dict]:
        out = []
        for ep in self.endpoints():
            r = self.status.get(ep["id"])
            for m in (r.models if r else []):
                out.append({**m.to_dict(), "endpoint_name": ep["name"], "endpoint_url": ep["url"],
                            "endpoint_status": r.status})
        return out

    def model(self, key: str) -> tuple[dict, ModelInfo]:
        eid, _, mid = key.partition("::")
        ep = next((e for e in self.endpoints() if e["id"] == eid), None)
        r = self.status.get(eid)
        m = next((x for x in (r.models if r else []) if x.id == mid), None)
        if not ep or not m:
            raise KeyError(key)
        return ep, m

    def adapter_for(self, key: str, timeout_s: float = 600.0):
        ep, m = self.model(key)
        if not m.allowed:
            raise RegistryError(m.blocked_reason or "model not allowed")
        return make_adapter(m.server_kind, ep["url"], m.id, api_key=self._api_key(ep), info=m, timeout_s=timeout_s,
                            extra_body=ep.get("extra_body") or None)

    async def probe(self, key: str) -> dict:
        ep, m = self.model(key)
        adapter = make_adapter(m.server_kind, ep["url"], m.id, api_key=self._api_key(ep), info=m, timeout_s=600,
                               extra_body=ep.get("extra_body") or None)
        report = await probe_model(m, adapter)
        self._save_status(ep["id"], self.status[ep["id"]])
        return {"model": m.to_dict(), "report": report}


def check_extra_body(extra: dict | None) -> None:
    """Endpoint request options: a small JSON object merged into every request. Fields that would change the
    model, the messages or the tools are refused (those are AgentForge's to set)."""
    if extra is None:
        return
    if not isinstance(extra, dict):
        raise RegistryError("extra_body must be a JSON object")
    if len(json.dumps(extra)) > 4000:
        raise RegistryError("extra_body is too large")
    reserved = {"model", "messages", "tools", "tool_choice", "stream", "prompt"} & set(extra)
    if reserved:
        raise RegistryError(f"extra_body may not set {sorted(reserved)}")


def _carry_probes(old: ModelInfo, new: ModelInfo) -> None:
    for k in ("tool_calling", "streaming", "json_schema"):
        o = getattr(old, k)
        if o.source.startswith("probe:"):
            setattr(new, k, o)
    if old.metadata.get("probes"):
        new.metadata["probes"] = old.metadata["probes"]
    new.benchmarks = old.benchmarks
