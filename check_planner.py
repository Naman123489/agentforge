from tests.fakes import planner_reply
import json

d = json.loads(planner_reply('openapi: 3.1.0\ninfo:\n  title: Test\n  version: 1.0.0\npaths: {}'))
for t in d['plan']['tasks']:
    if t['owner'] == 'backend':
        print(f"files_allowed for {t['task_id']}: {t['files_allowed']}")
