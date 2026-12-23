import asyncio
from pathlib import Path
import tempfile

from engine.planner import PlannerAgent, write_artifacts
from engine.router import ModelRouter, RouterConfig
from tests.fakes import FakeClient, ok
from tests.fakes import planner_reply

ROOT = Path("D:/agentforge")
CONTRACT = ROOT / "examples" / "arcade_openapi.yaml"
from tests.test_backend_agent import GOOD

async def test():
    cfg = RouterConfig.load("config/profiles/web-light.toml", env={})
    client = FakeClient()
    # Planner gets planner_reply, Backend gets GOOD
    client.script("nvidia/Nemotron-3_5-Lightning", planner_reply(CONTRACT.read_text()), ok(GOOD, 3000, 2500))
    router = ModelRouter(cfg, client, run_id="debug_test")
    
    planner = PlannerAgent(router)
    
    prompt = "Build an arcade backend with accounts, scores and a leaderboard."
    
    plan_result = await planner.plan(prompt, "planner_stage")
    print(f"Planner result: plan errors={plan_result.problems}")
    print(f"Planner contract_yaml length: {len(plan_result.contract_yaml)}")
    
    # Write artifacts like the pipeline does
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        write_artifacts(root, plan_result, "contract/openapi.yaml")
        
        # Verify contract was written
        contract_path = root / "contract" / "openapi.yaml"
        print(f"Contract exists: {contract_path.exists()}")
        
        # Now run the backend agent
        from engine.schemas import TaskAssignment
        task = TaskAssignment(
            stage_id="backend",
            agent="backend",
            contract_ref="contract/openapi.yaml",
            instructions="Build the arcade backend.",
            files_allowed=["backend/**"],
            failed_attempts=0,
            reviewer_failures=[],
            budget_context={},
        )
        
        agent = BackendAgent(router)
        result = await agent.run(task, root)
        
        print(f"\nBackend result: {result.status}")
        print(f"Backend notes: {result.notes}")
        print(f"Backend files changed: {result.files_changed}")
        print(f"Backend checks:")
        for c in result.checks:
            print(f"  {c.name}: passed={c.passed}")
            if c.log and not c.passed:
                print(f"    Log: {c.log[:500]}")
        
        # List all files
        print(f"\nFiles in workspace:")
        for p in sorted(root.rglob("*")):
            if p.is_file() and "__pycache__" not in p.parts and ".agentforge" not in p.parts:
                print(f"  {p.relative_to(root)}")

asyncio.run(test())
