"""Spark-specific behaviour that can be checked without a Spark: endpoint registration from SPARK_HOST, endpoint
request options (thinking switches), execution-machine description, and the typed git tools (real git)."""

from __future__ import annotations

import asyncio
import shutil
import subprocess

import httpx
import pytest

from engine.local.exec_client import ExecClient
from engine.local.registry import LocalRegistry, RegistryError
from engine.runtime.session import describe_machine
from engine.runtime.tools import Toolbox
from engine.storage import StorageRoots
from exec_service.app import create_app
from exec_service.support import ExecConfig


def registry(tmp_path, env):
    return LocalRegistry(StorageRoots(tmp_path / "c", tmp_path / "l"), self_port=8000, env=env)


def test_spark_host_registered_even_when_other_endpoints_exist(tmp_path):
    reg = registry(tmp_path, {})
    reg.add_endpoint("http://127.0.0.1:11434", name="ollama")
    reg.env = {"SPARK_HOST": "192.168.1.50"}
    added = reg.register_configured()
    urls = {e["url"]: e["name"] for e in reg.endpoints()}
    assert added == ["http://192.168.1.50:8000", "http://192.168.1.50:8001"]
    assert urls["http://192.168.1.50:8000"].startswith("DGX Spark") and "http://127.0.0.1:11434" in urls
    assert reg.register_configured() == added and len(reg.endpoints()) == 3  # idempotent


def test_public_spark_host_is_refused_without_trust(tmp_path):
    reg = registry(tmp_path, {"SPARK_HOST": "8.8.8.8"})
    assert reg.register_configured() == []


def test_endpoint_extra_body_validated_and_passed_to_adapter(tmp_path):
    reg = registry(tmp_path, {})
    with pytest.raises(RegistryError):
        reg.add_endpoint("http://127.0.0.1:8000", extra_body={"model": "x"})
    with pytest.raises(RegistryError):
        reg.add_endpoint("http://127.0.0.1:8000", extra_body=["not", "an", "object"])  # type: ignore[arg-type]
    thinking_off = {"chat_template_kwargs": {"enable_thinking": False}}
    ep = reg.add_endpoint("http://127.0.0.1:8000", extra_body=thinking_off)
    from engine.local.discovery import EndpointProbe, ModelInfo
    reg.status[ep["id"]] = EndpointProbe(url=ep["url"], kind="vllm", status="up",
                                         models=[ModelInfo(id="nvidia/nemotron-3-super", endpoint_id=ep["id"],
                                                           server_kind="vllm", context_window=262144)])
    a = reg.adapter_for(f"{ep['id']}::nvidia/nemotron-3-super")
    assert a.extra_body == thinking_off and a.base_url.endswith("/v1") and a.context_window == 262144
    req = a._request([{"role": "user", "content": "hi"}], None, None, 10, None)
    assert req["extra_body"] == thinking_off
    reg.update_endpoint(ep["id"], {"chat_template_kwargs": {"enable_thinking": True, "low_effort": True}})
    assert reg.endpoints()[0]["extra_body"]["chat_template_kwargs"]["low_effort"] is True


def test_describe_machine_for_linux_spark():
    h = {"os": "Linux 6.11.0-nvidia", "arch": "aarch64",
         "tools": {"git": True, "python3": True, "python": False, "node": True, "npm": True, "nvidia-smi": True}}
    text = describe_machine(h)
    assert "Linux" in text and "aarch64" in text and "use python3, not python" in text
    assert "NOT available: python" in text


@pytest.mark.skipif(not shutil.which("git"), reason="git not installed")
def test_git_tools_against_real_repo(tmp_path):
    cfg = ExecConfig(workspace_root=tmp_path / "ws", state_dir=tmp_path / "state")
    token = "g" * 43
    client = ExecClient("http://exec", token, transport=httpx.ASGITransport(app=create_app(cfg, token=token)))
    ws = cfg.workspace_root / "repo"
    ws.mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=ws, check=True)
    (ws / "a.txt").write_text("one\n")
    tb = Toolbox(client, "repo")

    async def go():
        st = await tb.call("git_status", {})
        commit = await tb.call("git_commit", {"message": "add a"})
        (ws / "a.txt").write_text("two\n")
        diff = await tb.call("git_diff", {})
        empty = await tb.call("git_commit", {"message": "  "})
        return st, commit, diff, empty

    st, commit, diff, empty = asyncio.run(go())
    assert st.ok and "a.txt" in st.content
    assert commit.ok, commit.content
    log = subprocess.run(["git", "log", "--oneline"], cwd=ws, capture_output=True, text=True).stdout
    assert "add a" in log
    assert diff.ok and "-one" in diff.content and "+two" in diff.content
    assert not empty.ok and empty.error == "bad_arguments"
