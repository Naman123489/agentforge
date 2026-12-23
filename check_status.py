import urllib.request
import json
import time

RUN_ID = "run_da73d923e550"
TOKEN = "aCleOYxc67_tUdRd4gIdgPNXBjCV2gOO"

def api_get(path):
    url = f"http://localhost:8000/api/v1/{path}"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {TOKEN}"})
    resp = urllib.request.urlopen(req, timeout=10)
    return json.loads(resp.read().decode())

# Poll status
for i in range(60):  # up to 5 minutes
    run = api_get(f"runs/{RUN_ID}")
    status = run["status"]
    current = run.get("current_stage_id", "none")
    print(f"[{i*5}s] status={status} current_stage={current}")
    
    if status in ("done", "failed", "stopped", "cancelled"):
        print(f"\nFinal status: {status}")
        if run.get("error"):
            print(f"Error: {run['error']}")
        # Show stages
        for s in run.get("stages", []):
            print(f"  Stage {s['name']} ({s['agent']}): {s['status']} attempt={s.get('attempt')}")
        break
    time.sleep(5)
