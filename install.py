#!/usr/bin/env python3
"""Zero-dependency installer/manager for cli-statusline (Antigravity, Codex, Claude Code).

Usage:
  python3 install.py              # Auto-detect installed CLIs and install
  python3 install.py --all        # Install for agy, codex, and claude
  python3 install.py --agy        # Install only for Antigravity CLI
  python3 install.py --codex      # Install only for Codex CLI
  python3 install.py --claude     # Install only for Claude Code
  python3 install.py --status     # Inspect current installation state
  python3 install.py --preview    # Render Desktop + Mobile previews in terminal
  python3 install.py --uninstall  # Cleanly remove installed statuslines
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
AGY_SCRIPT = ROOT / "agy" / "statusline.py"
CODEX_SCRIPT = ROOT / "codex" / "statusline_mcp.py"
CLAUDE_SCRIPT = ROOT / "claude" / "statusline.py"

AGY_SETTINGS = Path.home() / ".gemini" / "antigravity-cli" / "settings.json"
CODEX_HOME = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
CODEX_CONFIG = CODEX_HOME / "config.toml"
CLAUDE_HOME = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
CLAUDE_SETTINGS = CLAUDE_HOME / "settings.json"
CLAUDE_PREV_STATUSLINE = CLAUDE_HOME / ".cli-statusline-prev.json"


def _ensure_executable(path: Path) -> None:
    mode = path.stat().st_mode
    path.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _backup_once(path: Path) -> None:
    if not path.exists():
        return
    bak = path.with_name(path.name + ".cli-statusline.bak")
    if not bak.exists():
        shutil.copy2(path, bak)


def _load_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _save_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def _detect_clis() -> list[str]:
    found: list[str] = []
    if shutil.which("agy") or AGY_SETTINGS.parent.exists():
        found.append("agy")
    if shutil.which("codex") or CODEX_HOME.exists():
        found.append("codex")
    if shutil.which("claude") or CLAUDE_HOME.exists():
        found.append("claude")
    return found


# --------------------------- Antigravity CLI ---------------------------

def install_agy() -> None:
    _ensure_executable(AGY_SCRIPT)
    _backup_once(AGY_SETTINGS)
    data = _load_json(AGY_SETTINGS)
    data["statusLine"] = {
        "type": "command",
        "command": str(AGY_SCRIPT),
        "enabled": True,
    }
    _save_json(AGY_SETTINGS, data)
    print(f"✓ Antigravity CLI (agy): configured {AGY_SETTINGS}")
    print("  Restart `agy` (or run `/statusline`) to see the new status line.")


def uninstall_agy() -> None:
    if not AGY_SETTINGS.exists():
        print("- Antigravity CLI: settings.json not found, nothing to remove.")
        return
    data = _load_json(AGY_SETTINGS)
    sl = data.get("statusLine")
    if isinstance(sl, dict) and "cli-statusline" in str(sl.get("command", "")):
        del data["statusLine"]
        _save_json(AGY_SETTINGS, data)
        print(f"✓ Antigravity CLI (agy): removed statusLine from {AGY_SETTINGS}")
    else:
        print("- Antigravity CLI: statusLine is not managed by cli-statusline.")


# --------------------------- Codex CLI ---------------------------

def _upsert_toml_section_key(text: str, section: str, key: str, value_toml: str) -> str:
    """Idempotently set `key = value_toml` inside `[section]` in a TOML file."""
    header = f"[{section}]"
    lines = text.splitlines(keepends=True)
    sec_start = -1
    sec_end = len(lines)
    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped == header:
            sec_start = i
            for j in range(i + 1, len(lines)):
                if lines[j].strip().startswith("["):
                    sec_end = j
                    break
            break

    if sec_start == -1:
        suffix = "" if (not text or text.endswith("\n")) else "\n"
        return text + f"{suffix}\n{header}\n{key} = {value_toml}\n"

    key_re = re.compile(rf"^\s*{re.escape(key)}\s*=")
    for i in range(sec_start + 1, sec_end):
        if key_re.match(lines[i]):
            lines[i] = f"{key} = {value_toml}\n"
            return "".join(lines)

    insert_at = sec_end
    while insert_at > sec_start + 1 and lines[insert_at - 1].strip() == "":
        insert_at -= 1
    lines.insert(insert_at, f"{key} = {value_toml}\n")
    return "".join(lines)


def _remove_toml_section(text: str, section: str) -> str:
    header = f"[{section}]"
    lines = text.splitlines(keepends=True)
    sec_start = -1
    sec_end = len(lines)
    for i, line in enumerate(lines):
        if line.strip() == header:
            sec_start = i
            for j in range(i + 1, len(lines)):
                if lines[j].strip().startswith("["):
                    sec_end = j
                    break
            break
    if sec_start == -1:
        return text
    del lines[sec_start:sec_end]
    return "".join(lines)


def install_codex() -> None:
    _ensure_executable(CODEX_SCRIPT)
    CODEX_HOME.mkdir(parents=True, exist_ok=True)
    _backup_once(CODEX_CONFIG)

    codex_bin = shutil.which("codex")
    py_exe = sys.executable or "python3"
    # Prefer plain `python3` if it resolves to a valid Python 3 so venvs don't break Codex
    if shutil.which("python3"):
        py_exe = "python3"

    if codex_bin:
        # Remove old entry first (ignore error if absent) so path updates cleanly
        subprocess.run(
            [codex_bin, "mcp", "remove", "cli-statusline"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        res = subprocess.run(
            [codex_bin, "mcp", "add", "cli-statusline", "--", py_exe, "-u", str(CODEX_SCRIPT)],
            capture_output=True,
            text=True,
        )
        if res.returncode != 0:
            print(f"! Warning: `codex mcp add` failed ({res.stderr.strip()}); writing config.toml directly.")
        subprocess.run(
            [codex_bin, "features", "enable", "tui_extensions_statusline"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    text = CODEX_CONFIG.read_text(encoding="utf-8") if CODEX_CONFIG.exists() else ""
    if "[mcp_servers.cli-statusline]" not in text:
        text = _upsert_toml_section_key(text, "mcp_servers.cli-statusline", "command", json.dumps(py_exe))
        text = _upsert_toml_section_key(
            text, "mcp_servers.cli-statusline", "args", json.dumps(["-u", str(CODEX_SCRIPT)])
        )
    text = _upsert_toml_section_key(text, "features", "tui_extensions_statusline", "true")
    text = _upsert_toml_section_key(text, "tui", "status_line_use_colors", "true")
    text = _upsert_toml_section_key(text, "tui.status_line_provider", "server", '"cli-statusline"')
    text = _upsert_toml_section_key(text, "tui.status_line_provider", "tool", '"statusline"')
    CODEX_CONFIG.write_text(text, encoding="utf-8")

    print(f"✓ Codex CLI (codex): registered MCP `cli-statusline` & updated {CODEX_CONFIG}")
    print("  Restart `codex`. If needed, run `/statusline` -> Choose a status line provider -> CLI Statusline.")


def uninstall_codex() -> None:
    codex_bin = shutil.which("codex")
    if codex_bin:
        subprocess.run(
            [codex_bin, "mcp", "remove", "cli-statusline"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    if CODEX_CONFIG.exists():
        text = CODEX_CONFIG.read_text(encoding="utf-8")
        if 'server = "cli-statusline"' in text:
            text = _remove_toml_section(text, "tui.status_line_provider")
        text = _remove_toml_section(text, "mcp_servers.cli-statusline")
        CODEX_CONFIG.write_text(text, encoding="utf-8")
    print("✓ Codex CLI (codex): removed cli-statusline MCP provider and TUI selection.")


# --------------------------- Claude Code ---------------------------

def install_claude() -> None:
    _ensure_executable(CLAUDE_SCRIPT)
    _backup_once(CLAUDE_SETTINGS)
    data = _load_json(CLAUDE_SETTINGS)

    prev_sl = data.get("statusLine")
    if prev_sl and "cli-statusline" not in str(prev_sl.get("command", "") if isinstance(prev_sl, dict) else ""):
        _save_json(CLAUDE_PREV_STATUSLINE, {"statusLine": prev_sl})

    data["statusLine"] = {
        "type": "command",
        "command": str(CLAUDE_SCRIPT),
    }
    _save_json(CLAUDE_SETTINGS, data)
    print(f"✓ Claude Code (claude): configured {CLAUDE_SETTINGS}")
    print("  (Automatically chains Orca's claude-statusline.sh when running inside Orca.)")

    plugins = data.get("enabledPlugins") or {}
    if isinstance(plugins, dict) and plugins.get("statusline@kadaliao"):
        print("  Note: `statusline@kadaliao` is currently enabled in enabledPlugins.")
        print("        Disable it if you don't want two statuslines displayed at the same time.")


def uninstall_claude() -> None:
    if not CLAUDE_SETTINGS.exists():
        print("- Claude Code: settings.json not found, nothing to remove.")
        return
    data = _load_json(CLAUDE_SETTINGS)
    sl = data.get("statusLine")
    if isinstance(sl, dict) and "cli-statusline" in str(sl.get("command", "")):
        if CLAUDE_PREV_STATUSLINE.exists():
            prev = _load_json(CLAUDE_PREV_STATUSLINE).get("statusLine")
            if prev:
                data["statusLine"] = prev
            else:
                data.pop("statusLine", None)
            CLAUDE_PREV_STATUSLINE.unlink(missing_ok=True)
        else:
            data.pop("statusLine", None)
        _save_json(CLAUDE_SETTINGS, data)
        print(f"✓ Claude Code (claude): restored previous statusLine in {CLAUDE_SETTINGS}")
    else:
        print("- Claude Code: statusLine is not managed by cli-statusline.")


# --------------------------- Status & Preview ---------------------------

def show_status() -> None:
    print(f"Install root: {ROOT}\n")

    agy_ok = False
    if AGY_SETTINGS.exists():
        sl = _load_json(AGY_SETTINGS).get("statusLine") or {}
        agy_ok = isinstance(sl, dict) and "cli-statusline" in str(sl.get("command", ""))
    print(f"  [{'ON ' if agy_ok else 'OFF'}] Antigravity CLI ({AGY_SETTINGS})")

    codex_ok = False
    if CODEX_CONFIG.exists():
        txt = CODEX_CONFIG.read_text(encoding="utf-8")
        codex_ok = "[mcp_servers.cli-statusline]" in txt and 'server = "cli-statusline"' in txt
    print(f"  [{'ON ' if codex_ok else 'OFF'}] Codex CLI       ({CODEX_CONFIG})")

    claude_ok = False
    if CLAUDE_SETTINGS.exists():
        sl = _load_json(CLAUDE_SETTINGS).get("statusLine") or {}
        claude_ok = isinstance(sl, dict) and "cli-statusline" in str(sl.get("command", ""))
    print(f"  [{'ON ' if claude_ok else 'OFF'}] Claude Code     ({CLAUDE_SETTINGS})")


def show_preview() -> None:
    sys.path.insert(0, str(ROOT))
    from agy.statusline import render as render_agy
    from claude.statusline import render as render_claude
    from codex.statusline_mcp import render as render_codex

    now = int(time.time())
    cwd = str(ROOT)

    agy_sample = {
        "cwd": cwd,
        "conversation_id": "preview-agy",
        "model": {"id": "gemini-4-neon-high", "display_name": "Gemini 4 Neon (High)", "effort": "high"},
        "workspace": {"current_dir": cwd},
        "context_window": {
            "total_input_tokens": 192000,
            "total_output_tokens": 1400,
            "context_window_size": 1048576,
            "used_percentage": 18.3,
            "current_usage": {"input_tokens": 12000, "cache_read_input_tokens": 180000, "output_tokens": 880},
        },
        "quota": {"gemini-weekly": {"remaining_fraction": 0.94, "reset_in_seconds": 10800}},
        "agent_state": "idle",
        "cycle_mode": "plan",
        "task_count": 1,
        "artifact_count": 2,
        "cost": {"total_usd": 0.42, "estimated": False},
    }

    claude_sample = {
        "cwd": cwd,
        "session_id": "preview-claude",
        "model": {"id": "claude-opus-5-5", "display_name": "Opus 5.5", "effort": "high"},
        "workspace": {"current_dir": cwd},
        "context_window": {
            "total_input_tokens": 1623000,
            "total_output_tokens": 14200,
            "context_window_size": 1000000,
            "used_percentage": 16.5,
            "current_usage": {"input_tokens": 4000, "cache_read_input_tokens": 161000, "output_tokens": 700},
        },
        "rate_limits": {
            "five_hour": {"used_percentage": 18, "resets_at": now + 9000},
            "seven_day": {"used_percentage": 32, "resets_at": now + 400000},
        },
        "cost": {"total_cost_usd": 1.28, "total_api_duration_ms": 115000, "total_lines_added": 84, "total_lines_removed": 12},
    }

    for label, w in [("Desktop Wide (120 cols)", 120), ("Split Medium (90 cols)", 90), ("Mobile Landscape (68 cols)", 68), ("Mobile Portrait (48 cols)", 48)]:
        print(f"\n=== Antigravity CLI — {label} ===")
        agy_sample["terminal_width"] = w
        print(render_agy(agy_sample))

    for label, w in [("Desktop Wide (120 cols)", 120), ("Mobile Portrait (48 cols)", 48)]:
        print(f"\n=== Claude Code — {label} ===")
        claude_sample["terminal_width"] = w
        print(render_claude(claude_sample))

    codex_snap = {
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
            "id": "preview-codex",
            "name": "Preview",
            "agent": {"state": "ready"},
            "model": {"display_name": "GPT-6.3-Astra", "id": "gpt-6.3-astra", "provider": "openai", "reasoning_level": "high", "service_tier": "fast"},
            "workspace": {"cwd": cwd},
            "usage": {
                "context": {"context_window_size": 272000, "used_tokens": 44000, "used_percentage": 16.2},
                "total": {"total_input_tokens": 1200000, "cache_read_input_tokens": 1104000, "cache_write_input_tokens": 0, "other_input_tokens": 96000, "output_tokens": 35000},
                "cost": {},
            },
        },
    }
    tree = render_codex(codex_snap)

    def _flat(node: Any) -> str:
        if node is None:
            return ""
        if isinstance(node, str):
            return node
        t = node.get("type")
        ch = node.get("children") or []
        if t == "col":
            return "\n".join(_flat(x) for x in ch)
        if t == "row":
            return (" " * int((node.get("props") or {}).get("gap", 1))).join(_flat(x) for x in ch)
        if t == "badge":
            return "[" + "".join(_flat(x) for x in ch) + "]"
        return "".join(_flat(x) for x in ch)

    print("\n=== Codex CLI (UI Tree flattened) ===")
    print(_flat(tree))


def main() -> int:
    parser = argparse.ArgumentParser(description="Install or manage cli-statusline for Antigravity, Codex, and Claude Code.")
    parser.add_argument("--all", action="store_true", help="Target all 3 CLIs (agy, codex, claude)")
    parser.add_argument("--agy", action="store_true", help="Target Antigravity CLI")
    parser.add_argument("--codex", action="store_true", help="Target Codex CLI")
    parser.add_argument("--claude", action="store_true", help="Target Claude Code")
    parser.add_argument("--uninstall", action="store_true", help="Uninstall from targeted CLIs")
    parser.add_argument("--status", action="store_true", help="Show current installation status")
    parser.add_argument("--preview", action="store_true", help="Render terminal previews (desktop + mobile)")
    args = parser.parse_args()

    if args.status:
        show_status()
        return 0
    if args.preview:
        show_preview()
        return 0

    targets: list[str] = []
    if args.all:
        targets = ["agy", "codex", "claude"]
    else:
        if args.agy:
            targets.append("agy")
        if args.codex:
            targets.append("codex")
        if args.claude:
            targets.append("claude")
    if not targets:
        targets = _detect_clis()
        if not targets:
            print("No supported CLIs detected (agy, codex, claude). Pass --agy, --codex, or --claude explicitly.")
            return 1
        print(f"Auto-detected CLIs: {', '.join(targets)}")

    for t in targets:
        if args.uninstall:
            {"agy": uninstall_agy, "codex": uninstall_codex, "claude": uninstall_claude}[t]()
        else:
            {"agy": install_agy, "codex": install_codex, "claude": install_claude}[t]()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
