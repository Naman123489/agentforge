"""Contract negotiation tests: when the Backend Agent encounters a contract it cannot
implement as written, it must return a ContractChangeRequest instead of crashing or
producing broken code. These tests use the Planner contract loader directly (no model
calls required).
"""

import asyncio
import json
import tempfile
from pathlib import Path

import pytest
import yaml

from engine.agents.backend import BackendAgent
from engine.agents.contract import load_contract, contract_problems
from engine.router import ModelRouter
from engine.schemas import BuildResult, ContractChangeRequest, TaskAssignment
from tests.fakes import FakeClient, ok, load_cfg


ROOT = Path(__file__).resolve().parents[1]


def make_contract(tmp_path: Path, spec: dict) -> Path:
    contract_path = tmp_path / "contract" / "openapi.yaml"
    contract_path.parent.mkdir(parents=True, exist_ok=True)
    contract_path.write_text(yaml.safe_dump(spec), encoding="utf-8")
    return contract_path


def bad_contract_spec() -> dict:
    """A contract with a POST that declares requestBody but no request fields —
    this is invalid and should trigger a ContractChangeRequest."""
    return {
        "openapi": "3.1.0",
        "info": {"title": "Test API", "version": "1.0.0"},
        "paths": {
            "/api/items": {
                "post": {
                    "summary": "Create an item",
                    "security": [{"bearer": []}],
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {"type": "object", "properties": {}}
                            }
                        },
                    },
                    "responses": {
                        "201": {
                            "description": "Created",
                            "content": {
                                "application/json": {
                                    "schema": {"type": "object", "properties": {"id": {"type": "integer"}}}
                                }
                            },
                        }
                    },
                }
            }
        },
    }


def valid_contract_spec() -> dict:
    """A minimal valid contract."""
    return {
        "openapi": "3.1.0",
        "info": {"title": "Test API", "version": "1.0.0"},
        "paths": {
            "/api/health": {
                "get": {
                    "summary": "Health check",
                    "responses": {
                        "200": {
                            "description": "ok",
                            "content": {
                                "application/json": {
                                    "schema": {"type": "object", "properties": {"status": {"type": "string"}}}
                                }
                            },
                        }
                    },
                }
            }
        },
    }


def test_contract_with_invalid_post_returns_ccr(tmp_path):
    """A contract with a POST that has requestBody but no fields should produce a
    ContractChangeRequest instead of a crash or broken code."""
    contract_path = make_contract(tmp_path, bad_contract_spec())
    contract = load_contract(contract_path)
    problems = contract_problems(contract)
    assert problems, "Expected contract validation to find problems"

    client = FakeClient(default=ok("{}"))
    cfg = load_cfg()
    router = ModelRouter(cfg, client, run_id="t")
    agent = BackendAgent(router)

    task = TaskAssignment(
        stage_id="s1",
        agent="backend",
        contract_ref=str(contract_path),
        instructions="Implement the backend.",
        files_allowed=["backend/**"],
        failed_attempts=0,
        reviewer_failures=[],
        budget_context={},
    )

    result = asyncio.run(agent.run(task, tmp_path))
    assert result.status == "contract_change_requested", f"Expected contract_change_requested, got {result.status}: {result.notes}"
    assert result.contract_change is not None
    assert result.contract_change.problem
    assert result.contract_change.reason
    assert "requestBody" in result.contract_change.problem


def test_valid_contract_does_not_trigger_ccr(tmp_path):
    """A valid contract should not produce a ContractChangeRequest from validation alone."""
    contract_path = make_contract(tmp_path, valid_contract_spec())
    contract = load_contract(contract_path)
    problems = contract_problems(contract)
    assert problems == [], f"Expected valid contract to have no problems, got: {problems}"
