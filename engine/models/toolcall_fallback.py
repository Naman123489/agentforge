"""Prompted tool calling for models without (working) native tool calls.

The tool schemas go into the system prompt and the model answers with fenced blocks:

    ```tool_call
    {"name": "read_file", "arguments": {"path": "app.py"}}
    ```

`parse_tool_calls` also accepts the tag styles several open models emit on their own
(<tool_call>..</tool_call>, <toolcall>..</toolcall>). Calls are validated against the tool
schemas; invalid ones are reported back as errors instead of being guessed at.
"""

from __future__ import annotations

import json
import re
import uuid

from .types import ToolCall, ToolSpec

_BLOCK = re.compile(
    r"```(?:tool_call|toolcall|json\s+tool_call)\s*\n(.*?)```"
    r"|<tool_?call>\s*(.*?)\s*</tool_?call>",
    re.DOTALL | re.IGNORECASE,
)


class ToolCallParseError(ValueError):
    pass


def system_prompt(tools: list[ToolSpec]) -> str:
    lines = [
        "You can use tools. To call a tool, reply with one or more blocks in exactly this form and nothing else "
        "inside them:",
        "```tool_call",
        '{"name": "<tool name>", "arguments": {<arguments as JSON>}}',
        "```",
        "You may write a short explanation before the blocks. The system runs the tools and sends you their "
        "results in the next message. When you need no tool, answer without any tool_call block.",
        "",
        "Available tools (JSON schema of the arguments):",
    ]
    for t in tools:
        lines.append(f"- {t.name}: {t.description}\n  arguments schema: {json.dumps(t.parameters, separators=(',', ':'))}")
    return "\n".join(lines)


def parse_tool_calls(text: str, tools: list[ToolSpec]) -> tuple[list[ToolCall], list[str]]:
    """Return (valid calls, error messages). No blocks -> ([], [])."""
    by_name = {t.name: t for t in tools}
    calls: list[ToolCall] = []
    errors: list[str] = []
    objs: list = []
    for m in _BLOCK.finditer(text or ""):
        raw = (m.group(1) or m.group(2) or "").strip()
        try:
            objs.append(json.loads(raw))
        except json.JSONDecodeError as e:
            errors.append(f"tool_call block is not valid JSON ({e.msg} at char {e.pos})")
    if not objs and not errors:
        objs = _bare_calls(text or "")
    for obj in objs:
        for item in obj if isinstance(obj, list) else [obj]:
            try:
                calls.append(_validate(item, by_name))
            except ToolCallParseError as e:
                errors.append(str(e))
    return calls, errors


_BARE = re.compile(r"tool_?call\s*:\s*(?=[\[{])", re.I)


def _bare_calls(text: str) -> list:
    """Unfenced form some models write: `tool_call: {"name": ..., "arguments": {...}}`. Only a complete JSON
    value directly after the marker counts; anything else is ignored rather than guessed."""
    dec = json.JSONDecoder()
    out = []
    for m in _BARE.finditer(text):
        try:
            obj, _ = dec.raw_decode(text, m.end())
        except json.JSONDecodeError:
            continue
        out.append(obj)
    return out


def unwrap_arguments(args: dict) -> dict:
    """Small models sometimes nest the real arguments in a call envelope:
    {"type": "function", "functionName": "x", "arguments": {...}}. Unwrap that one known shape only."""
    inner = args.get("arguments", args.get("parameters"))
    envelope = {"type", "function", "functionName", "function_name", "name", "arguments", "parameters"}
    if isinstance(inner, dict) and set(args) <= envelope and len(args) > 1:
        return inner
    return args


def strip_tool_calls(text: str) -> str:
    return _BLOCK.sub("", text or "").strip()


def _validate(item: object, by_name: dict[str, ToolSpec]) -> ToolCall:
    if not isinstance(item, dict):
        raise ToolCallParseError("a tool call must be a JSON object with 'name' and 'arguments'")
    name = item.get("name") or (item.get("function") or {}).get("name")
    args = item.get("arguments", item.get("parameters", {}))
    if isinstance(args, str):
        try:
            args = json.loads(args) if args.strip() else {}
        except json.JSONDecodeError:
            raise ToolCallParseError(f"arguments of {name!r} are not valid JSON") from None
    if name not in by_name:
        raise ToolCallParseError(f"unknown tool {name!r}; available: {', '.join(sorted(by_name))}")
    if not isinstance(args, dict):
        raise ToolCallParseError(f"arguments of {name!r} must be a JSON object")
    args = unwrap_arguments(args)
    check_arguments(by_name[name], args)
    return ToolCall(id=f"call_{uuid.uuid4().hex[:10]}", name=name, arguments=args, raw_arguments=json.dumps(args))


def check_arguments(tool: ToolSpec, args: dict) -> None:
    """Minimal JSON-schema check: required keys present, no unknown keys, primitive types match."""
    props = tool.parameters.get("properties", {})
    missing = [k for k in tool.parameters.get("required", []) if k not in args]
    if missing:
        raise ToolCallParseError(f"{tool.name}: missing required argument(s) {missing}")
    if tool.parameters.get("additionalProperties") is False:
        extra = [k for k in args if k not in props]
        if extra:
            raise ToolCallParseError(f"{tool.name}: unknown argument(s) {extra}")
    types = {"string": str, "integer": int, "number": (int, float), "boolean": bool, "array": list, "object": dict}
    for k, v in args.items():
        want = props.get(k, {}).get("type")
        py = types.get(want) if isinstance(want, str) else None
        if py and not isinstance(v, py) or (want in ("integer", "number") and isinstance(v, bool)):
            raise ToolCallParseError(f"{tool.name}: argument {k!r} must be {want}")


def to_prompted_messages(messages: list[dict], tools: list[ToolSpec]) -> list[dict]:
    """Rewrite an OpenAI-style history (assistant tool_calls + role=tool results) for a model without tools."""
    out: list[dict] = []
    sys_added = False
    for m in messages:
        role = m.get("role")
        if role == "system" and not sys_added:
            out.append({"role": "system", "content": f"{m.get('content') or ''}\n\n{system_prompt(tools)}"})
            sys_added = True
        elif role == "assistant" and m.get("tool_calls"):
            blocks = "\n".join("```tool_call\n" + json.dumps({"name": c["function"]["name"],
                                                              "arguments": json.loads(c["function"]["arguments"] or "{}")})
                               + "\n```" for c in m["tool_calls"])
            out.append({"role": "assistant", "content": f"{m.get('content') or ''}\n{blocks}".strip()})
        elif role == "tool":
            out.append({"role": "user", "content": f"TOOL RESULT ({m.get('name', 'tool')}, call {m.get('tool_call_id')}):\n"
                                                   f"{m.get('content') or ''}"})
        else:
            out.append({"role": role, "content": m.get("content") or ""})
    if not sys_added:
        out.insert(0, {"role": "system", "content": system_prompt(tools)})
    return _merge_same_role(out)


def _merge_same_role(msgs: list[dict]) -> list[dict]:
    """Some chat templates reject two user turns in a row; tool results become user turns, so merge them."""
    merged: list[dict] = []
    for m in msgs:
        if merged and merged[-1]["role"] == m["role"] == "user":
            merged[-1] = {"role": "user", "content": merged[-1]["content"] + "\n\n" + m["content"]}
        else:
            merged.append(m)
    return merged
