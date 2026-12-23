import urllib.request
import json

RUN_ID = "run_da73d923e550"
TOKEN = "aCleOYxc67_tUdRd4gIdgPNXBjCV2gOO"

url = f"http://localhost:8000/api/v1/runs/{RUN_ID}"
req = urllib.request.Request(url, headers={"Authorization": f"Bearer {TOKEN}"})
resp = urllib.request.urlopen(req, timeout=10)
run = json.loads(resp.read().decode())
print(f"Status: {run['status']}")
print(f"Error: {run.get('error')}")
for s in run.get("stages", []):
    print(f"  {s['name']} ({s['agent']}): {s['status']} attempt={s.get('attempt')}")
