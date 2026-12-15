#!/usr/bin/env python3
"""Automated unit, mobile-width, and protocol verification tests for AGY, Codex, and Claude statuslines."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.common import display_width  # noqa: E402

AGY_SCRIPT = ROOT / "agy" / "statusline.py"
CODEX_SCRIPT = ROOT / "codex" / "statusline_mcp.py"
CLAUDE_SCRIPT = ROOT / "claude" / "statusline.py"

ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")

VALID_COLORS = {
    "primary", "surface", "accent",
    "black", "red", "green", "yellow", "blue", "magenta", "cyan", "white",
    "status-model", "status-path", "status-branch", "status-state",
    "status-usage", "status-limit", "status-metadata", "status-mode",
    "status-thread", "status-progress",
}
VALID_BADGE_COLORS = {"secondary", "info", "success", "warning", "danger"}
VALID_TYPES = {
    "text", "link", "row", "list", "list-item", "spacer",
    "icon", "badge", "box", "col", "bold", "italic", "underline", "code",
}


def validate_codex_ui_tree(node, depth=0) -> tuple[int, int]:
    assert depth <= 16, f"Depth exceeded 16: {depth}"
    if node is None:
        return 0, 0
    if isinstance(node, str):
        return 0, len(node.encode("utf-8"))
    assert isinstance(node, dict), f"Invalid node type: {type(node)}"
    ntype = node.get("type")
    assert ntype in VALID_TYPES, f"Unknown element type: {ntype}"
    props = node.get("props") or {}
    if ntype in ("row", "col"):
        assert isinstance(props.get("gap"), int) and props["gap"] >= 0
    if ntype == "text":
        col = props.get("color")
        if col is not None:
            assert col in VALID_COLORS or re.match(r"^#[0-9a-fA-F]{6}$", col), f"Invalid color: {col}"
    if ntype == "badge":
        col = props.get("color", "secondary")
        assert col in VALID_BADGE_COLORS, f"Invalid badge color: {col}"
        children = node.get("children") or []
        assert 1 <= len(children) <= 2, f"Invalid badge children count: {children}"
    count = 1
    text_bytes = 0
    for ch in node.get("children") or []:
        c_n, c_b = validate_codex_ui_tree(ch, depth + 1)
        count += c_n
        text_bytes += c_b
    return count, text_bytes


def flatten_codex_tree(node) -> str:
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    t = node.get("type")
    children = node.get("children") or []
    if t == "col":
        return "\n".join(flatten_codex_tree(c) for c in children)
    if t == "row":
        gap = " " * int((node.get("props") or {}).get("gap", 1))
        return gap.join(flatten_codex_tree(c) for c in children)
    if t == "badge":
        return "[" + "".join(flatten_codex_tree(c) for c in children) + "]"
    return "".join(flatten_codex_tree(c) for c in children)


def test_agy_statusline() -> None:
    print("=== Test 1: Antigravity CLI statusline (Desktop + Mobile widths) ===")
    with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False) as tf:
        tf.write(json.dumps({"type": "USER_INPUT", "created_at": "2026-12-14T11:00:00Z"}) + "\n")
        tf.write(json.dumps({
            "type": "PLANNER_RESPONSE",
            "created_at": "2026-12-14T11:00:08Z",
            "input_tokens": 12000,
            "cache_read_tokens": 180000,
            "output_tokens": 880,
        }) + "\n")
        transcript_path = tf.name

    try:
        conv_id = f"test-agy-{os.getpid()}"
        payload = {
            "cwd": str(ROOT),
            "conversation_id": conv_id,
            "transcript_path": transcript_path,
            "model": {"id": "gemini-4-neon-high", "display_name": "Gemini 4 Neon (High)", "effort": "high"},
            "workspace": {"current_dir": str(ROOT)},
            "context_window": {
                "total_input_tokens": 192000,
                "total_output_tokens": 880,
                "context_window_size": 1048576,
                "used_percentage": 18.3,
                "current_usage": {
                    "input_tokens": 12000,
                    "cache_read_input_tokens": 180000,
                    "cache_creation_input_tokens": 0,
                    "output_tokens": 880,
                },
            },
            "quota": {"gemini-weekly": {"remaining_fraction": 0.94, "reset_in_seconds": 10800}},
            "agent_state": "working",
            "cycle_mode": "plan",
            "artifact_count": 2,
            "task_count": 1,
            "terminal_width": 125,
            "cost": {"total_usd": 0.42, "subagent_usd": 0, "estimated": False},
        }
        p1 = subprocess.run([sys.executable, str(AGY_SCRIPT)], input=json.dumps(payload), capture_output=True, text=True, timeout=5)
        assert p1.returncode == 0, p1.stderr
        lines1 = [l for l in p1.stdout.splitlines() if l.strip()]
        assert len(lines1) == 2
        row2_plain = ANSI_RE.sub("", lines1[1])
        print("Wide (125):\n" + p1.stdout.rstrip())
        # Verify desktop order: in/out -> cache -> cost -> tok/s -> TTFT
        assert row2_plain.index("↑") < row2_plain.index("cache") < row2_plain.index("$0.42") < row2_plain.index("tok/s") < row2_plain.index("TTFT")

        # Live token delta -> measure TTFT & tok/s
        time.sleep(0.35)
        payload["context_window"]["total_output_tokens"] = 1380
        payload["agent_state"] = "idle"
        # Medium width (90): in/out dropped!
        payload["terminal_width"] = 90
        p2 = subprocess.run([sys.executable, str(AGY_SCRIPT)], input=json.dumps(payload), capture_output=True, text=True, timeout=5)
        assert p2.returncode == 0
        lines2 = [l for l in p2.stdout.splitlines() if l.strip()]
        r2_med = ANSI_RE.sub("", lines2[1])
        print("\nMedium (90):\n" + p2.stdout.rstrip())
        assert "↑" not in r2_med and "↓" not in r2_med
        assert "TTFT" in r2_med and "TTFT –" not in r2_med

        # Mobile Portrait (48 cols): full labels (no abbreviations), no in/out, fits <= 48 cols!
        payload["terminal_width"] = 48
        p3 = subprocess.run([sys.executable, str(AGY_SCRIPT)], input=json.dumps(payload), capture_output=True, text=True, timeout=5)
        assert p3.returncode == 0
        lines3 = [l for l in p3.stdout.splitlines() if l.strip()]
        print("\nMobile Portrait (48):\n" + p3.stdout.rstrip())
        for l in lines3:
            w = display_width(l)
            assert w <= 48, f"Overflowed 48 cols (got {w}): {ANSI_RE.sub('', l)}"
        r1_mob = ANSI_RE.sub("", lines3[0])
        r2_mob = ANSI_RE.sub("", lines3[1])
        assert "Gemini 4 Neon high" in r1_mob and "ctx" in r1_mob
        assert "cache 94%" in r2_mob and "$0.42" in r2_mob and "tok/s" in r2_mob and "TTFT" in r2_mob and "↑" not in r2_mob
        assert r2_mob.index("cache") < r2_mob.index("$0.42") < r2_mob.index("tok/s") < r2_mob.index("TTFT")
    finally:
        os.unlink(transcript_path)


def test_claude_statusline() -> None:
    print("\n=== Test 2: Claude Code native statusline (Desktop + Mobile) ===")
    with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False) as tf:
        tf.write(json.dumps({"type": "user", "timestamp": "2026-12-14T11:00:00Z"}) + "\n")
        tf.write(json.dumps({
            "type": "assistant",
            "timestamp": "2026-12-14T11:00:06Z",
            "requestId": "req_1",
            "message": {
                "id": "msg_1",
                "model": "claude-opus-5-5",
                "usage": {
                    "input_tokens": 5000,
                    "cache_read_input_tokens": 195000,
                    "cache_creation_input_tokens": 0,
                    "output_tokens": 720,
                },
            },
        }) + "\n")
        transcript_path = tf.name

    try:
        now = int(time.time())
        payload = {
            "cwd": str(ROOT),
            "session_id": f"test-cc-{os.getpid()}",
            "transcript_path": transcript_path,
            "model": {"id": "claude-opus-5-5", "display_name": "Opus 5.5", "effort": "high"},
            "workspace": {"current_dir": str(ROOT)},
            "context_window": {
                "total_input_tokens": 200000,
                "total_output_tokens": 720,
                "context_window_size": 1000000,
                "used_percentage": 20.0,
                "current_usage": {
                    "input_tokens": 5000,
                    "cache_read_input_tokens": 195000,
                    "cache_creation_input_tokens": 0,
                    "output_tokens": 720,
                },
            },
            "rate_limits": {
                "five_hour": {"used_percentage": 22, "resets_at": now + 7200},
                "seven_day": {"used_percentage": 35, "resets_at": now + 300000},
            },
            "cost": {
                "total_cost_usd": 1.35,
                "total_api_duration_ms": 6000,
                "total_lines_added": 45,
                "total_lines_removed": 7,
            },
            "terminal_width": 125,
        }
        p1 = subprocess.run([sys.executable, str(CLAUDE_SCRIPT)], input=json.dumps(payload), capture_output=True, text=True, timeout=5)
        assert p1.returncode == 0, p1.stderr
        lines1 = [l for l in p1.stdout.splitlines() if l.strip()]
        assert len(lines1) == 2
        plain1 = ANSI_RE.sub("", p1.stdout)
        print("Wide (125):\n" + p1.stdout.rstrip())
        assert "Opus 5.5" in plain1
        assert "5h 78%" in plain1
        assert "cache 98%" in plain1
        assert "$1.35" in plain1
        assert "120 tok/s" in plain1
        row2 = ANSI_RE.sub("", lines1[1])
        assert row2.index("↑") < row2.index("cache") < row2.index("$1.35") < row2.index("tok/s") < row2.index("TTFT")

        # Mobile Portrait (48 cols)
        payload["terminal_width"] = 48
        p2 = subprocess.run([sys.executable, str(CLAUDE_SCRIPT)], input=json.dumps(payload), capture_output=True, text=True, timeout=5)
        assert p2.returncode == 0
        lines2 = [l for l in p2.stdout.splitlines() if l.strip()]
        print("\nMobile Portrait (48):\n" + p2.stdout.rstrip())
        for l in lines2:
            w = display_width(l)
            assert w <= 48, f"Claude mobile overflow ({w}): {ANSI_RE.sub('', l)}"
        assert "↑" not in ANSI_RE.sub("", lines2[1])
    finally:
        os.unlink(transcript_path)


def test_codex_mcp_statusline() -> None:
    print("\n=== Test 3: Codex CLI MCP statusline provider ===")
    proc = subprocess.Popen(
        [sys.executable, "-u", str(CODEX_SCRIPT)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert proc.stdin and proc.stdout

    def rpc(req: dict) -> dict:
        proc.stdin.write(json.dumps(req) + "\n")
        proc.stdin.flush()
        line = proc.stdout.readline()
        assert line, f"EOF from MCP server; stderr={proc.stderr.read() if proc.stderr else ''}"
        return json.loads(line)

    try:
        r_init = rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        assert r_init["result"]["serverInfo"]["name"] == "cli-statusline"
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
        proc.stdin.flush()

        assert rpc({"jsonrpc": "2.0", "id": 2, "method": "ping", "params": {}})["result"] == {}
        r_tools = rpc({"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {}})
        uri = r_tools["result"]["tools"][0]["_meta"]["openai/ui"]["entrypoints"][0]["resourceUri"]

        tid = f"test-codex-{os.getpid()}"
        now = int(time.time())
        snap = {
            "account": {
                "rate_limits": [{
                    "limit_id": "codex",
                    "limit_name": "Codex",
                    "primary_limit": {"used_percent": 18, "window_minutes": 300, "resets_at": now + 9000},
                    "secondary_limit": {"used_percent": 32, "window_minutes": 10080, "resets_at": now + 400000},
                }]
            },
            "app": {"cli_version": "0.177.4", "display_mode": "standard"},
            "config": {"statusline_items": []},
            "thread": {
                "id": tid,
                "name": "Test thread",
                "agent": {"state": "thinking"},
                "model": {
                    "display_name": "GPT-6.3-Astra",
                    "id": "gpt-6.3-astra",
                    "provider": "openai",
                    "reasoning_level": "high",
                    "service_tier": "fast",
                },
                "workspace": {"cwd": str(ROOT)},
                "usage": {
                    "context": {"context_window_size": 272000, "used_tokens": 44000, "used_percentage": 16.2},
                    "total": {
                        "total_input_tokens": 1_200_000,
                        "cache_read_input_tokens": 1_104_000,
                        "cache_write_input_tokens": 0,
                        "other_input_tokens": 96_000,
                        "output_tokens": 35_000,
                    },
                    "cost": {},
                },
            },
        }
        rpc({"jsonrpc": "2.0", "id": 4, "method": "resources/read", "params": {"uri": uri, "_meta": {"com.openai/codex-statusline-state": snap}}})
        time.sleep(0.35)
        snap["thread"]["agent"]["state"] = "ready"
        snap["thread"]["usage"]["total"]["output_tokens"] = 35_120
        r_read2 = rpc({"jsonrpc": "2.0", "id": 5, "method": "resources/read", "params": {"uri": uri, "_meta": {"com.openai/codex-statusline-state": snap}}})
        raw_tree = r_read2["result"]["contents"][0]["text"]
        tree = json.loads(raw_tree)
        nodes, leaf_bytes = validate_codex_ui_tree(tree)
        assert nodes <= 256 and leaf_bytes <= 16 * 1024 and len(raw_tree.encode("utf-8")) < 64 * 1024

        flat = flatten_codex_tree(tree)
        print(f"Validated UI tree: {nodes} nodes, {len(raw_tree)} bytes JSON")
        print("Flattened preview:\n" + flat)
        row2 = flat.splitlines()[1]
        # Verify desktop order: in/out -> cache -> cost -> tok/s -> TTFT
        assert row2.index("↑") < row2.index("cache") < row2.index("~$") < row2.index("tok/s") < row2.index("TTFT")
    finally:
        proc.terminate()
        proc.wait(timeout=3)


if __name__ == "__main__":
    test_agy_statusline()
    test_claude_statusline()
    test_codex_mcp_statusline()
    print("\nALL TESTS PASSED!")
