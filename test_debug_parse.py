import re
from tests.test_backend_agent import GOOD

START_RE = re.compile(r"^\s*={3,}\s*FILE:\s*(.+?)\s*={3,}\s*$")
END_RE = re.compile(r"^\s*={3,}\s*END(\s+FILE)?\b.*$")
SECTION_RE = re.compile(r"^\s*={3,}\s*(NOTES|CONTRACT_CHANGE_REQUEST)\s*={3,}\s*$")

text = GOOD
print(f"Text length: {len(text)}")
print(f"First 200 chars: {repr(text[:200])}")
print()

# Test the regex directly
for i, line in enumerate(text.splitlines()):
    m = START_RE.match(line)
    if m:
        print(f"Line {i}: MATCH -> {m.group(1)!r}")
    elif line.strip().startswith("==="):
        print(f"Line {i}: {line[:80]!r}")

print()
print(f"Total lines: {len(text.splitlines())}")

# Also test full parse_output
from engine.agents.backend import parse_output
candidate, problems, ccr = parse_output(GOOD)
print(f"\nparse_output result:")
print(f"  files: {list(candidate.keys()) if candidate else 'EMPTY'}")
print(f"  problems: {problems}")
print(f"  ccr: {ccr}")
