import asyncio
import json
from pathlib import Path
import tempfile

from engine.agents.backend import BackendAgent
from engine.router import ModelRouter, RouterConfig
from tests.fakes import FakeClient, ok
from tests.fakes import planner_reply

ROOT = Path("D:/agentforge")
CONTRACT = ROOT / "examples" / "arcade_openapi.yaml"
from tests.test_backend_agent import GOOD

async def test():
    cfg = RouterConfig.load("config/profiles/web-light.toml", env={})
    client = FakeClient()
    client.script("nvidia/Nemotron-3_5-Lightning", ok(GOOD, 3000, 2500))
    router = ModelRouter(cfg, client, run_id="debug_test")
    agent = BackendAgent(router)

    from engine.schemas import TaskAssignment
    task = TaskAssignment(
        stage_id="test",
        agent="backend",
        contract_ref=str(CONTRACT),
        instructions="Build the arcade backend.",
        files_allowed=["backend/**"],
        failed_attempts=0,
        reviewer_failures=[],
        budget_context={},
    )

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        result = await agent.run(task, root)
        print(f"Status: {result.status}")
        print(f"Notes: {result.notes}")
        print(f"Files changed: {result.files_changed}")
        print(f"Checks:")
        for c in result.checks:
            print(f"  {c.name}: passed={c.passed}")
            if c.log:
                print(f"    Log: {c.log[:500]}")
        print(f"Models used: {result.models_used}")
        print(f"Tokens: {result.tokens}, Cost: {result.cost_usd}")

asyncio.run(test())
