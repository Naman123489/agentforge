"""Suite-wide defaults. The Security agent's scan runs in every pipeline test, but its model-driven parts (repair
rounds, triage) are off unless a test enables them: scripted fake model replies must not be consumed by them."""

import os

os.environ.setdefault("AF_SECURITY_REPAIR_ROUNDS", "0")
os.environ.setdefault("AF_SECURITY_TRIAGE", "0")
