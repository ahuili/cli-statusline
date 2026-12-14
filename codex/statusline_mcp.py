#!/usr/bin/env python3
"""Codex CLI custom MCP statusline provider (newline-delimited JSON-RPC over stdio).

Implements the Codex TUI `tui_extensions_statusline` protocol (`openai/ui` statusline
entrypoint + `com.openai/codex-statusline-state`) to render a theme-adaptive 2-row
footer with model, git status, context bar, tokens, cache %, API-equivalent cost,
throughput (tok/s & avg), TTFT, and 5h/7d rate limits.
"""

from __future__ import annotations

import glob
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.common import (  # noqa: E402
    basename_clean,
    build_progress_bar,
    estimate_cost_usd,
    fmt_cost,
    fmt_duration_sec,
    fmt_ms,
    fmt_reset_countdown,
    fmt_tokens_clean,
    fmt_window_size,
    get_avg_tps,
    get_git_status,
    load_json_state,
    pretty_model_name,
    save_json_state,
    update_speed_tracker,
)

URI = "ui://cli-statusline/footer"
TOOL = {
    "name": "statusline",
    "title": "CLI Statusline (Usage · Cost · Speed)",
    "description": "Two-row rich footer showing model, git, context bar, tokens, cache %, API cost, tok/s, TTFT, and rate limits.",
    "inputSchema": {"type": "object", "properties": {}},
    "_meta": {
        "openai/ui": {"entrypoints": [{"type": "statusline", "resourceUri": URI}]}
    },
}

# In-memory per-thread speed state + rollout seed cache
_THREAD_STATES: dict[str, dict[str, Any]] = {}
_SEEDED_THREADS: set[str] = set()
_LAST_PERSIST: dict[str, float] = {}


def txt(
    children: list[Any] | str,
    *,
    color: str | None = None,
    weight: str | None = None,
    italic: bool | None = None,
) -> dict[str, Any]:
    props: dict[str, Any] = {}
    if color is not None:
        props["color"] = color
    if weight is not None:
        props["weight"] = weight
    if italic is not None:
        props["italic"] = italic
    node: dict[str, Any] = {
        "type": "text",
        "children": [children] if isinstance(children, str) else children,
    }
    if props:
        node["props"] = props
    return node


def badge(label: str, color: str = "secondary") -> dict[str, Any]:
    return {"type": "badge", "props": {"color": color}, "children": [label]}


def _parse_iso_ts(raw: str | None) -> float | None:
    if not raw or not isinstance(raw, str):
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def _seed_from_rollout(thread_id: str, state: dict[str, Any]) -> None:
    """Seed initial tok/s average for a resumed thread from its local rollout jsonl (best-effort)."""
    if not thread_id or thread_id in _SEEDED_THREADS or state.get("last_tps") is not None:
        _SEEDED_THREADS.add(thread_id)
        return
    _SEEDED_THREADS.add(thread_id)

    try:
        codex_home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        sessions_dir = codex_home / "sessions"
        if not sessions_dir.is_dir():
            return

        # Fast check across recent year/month directories for matching thread_id filename
        pattern = str(sessions_dir / "*" / "*" / "*" / f"*{thread_id}*.jsonl")
        matches = glob.glob(pattern)
        if not matches:
            return
        rollout_path = matches[-1]
    except OSError:
        return
    try:
        prev_ts: float | None = None
        last_tps: float | None = None
        tot_out = 0
        tot_sec = 0.0
        with open(rollout_path, "r", encoding="utf-8", errors="ignore") as f:
            for idx, line in enumerate(f):
                if idx > 8000:
                    break
                if '"token_usage_record"' not in line and '"task_started"' not in line:
                    continue
                try:
                    ev = json.loads(line)
                except Exception:
                    continue
                ts = _parse_iso_ts(ev.get("timestamp"))
                ev_type = ev.get("type")
                if ev_type == "token_usage_record":
                    usage = (ev.get("payload") or {}).get("usage") or {}
                    out_t = int(usage.get("output_tokens") or 0)
                    if ts is not None and prev_ts is not None and out_t >= 40:
                        dt = ts - prev_ts
                        if 0.3 <= dt <= 90.0:
                            tps = out_t / dt
                            if 3.0 <= tps <= 1000.0:
                                last_tps = round(tps, 1)
                                tot_out += out_t
                                tot_sec += dt
                if ts is not None:
                    prev_ts = ts
        if last_tps is not None:
            state["last_tps"] = last_tps
            state["avg_output_tokens"] = tot_out
            state["avg_decode_sec"] = tot_sec
    except Exception:
        return


def _get_thread_state(thread_id: str) -> dict[str, Any]:
    safe_id = re.sub(r"[^A-Za-z0-9._-]", "_", thread_id or "default")[:48]
    if safe_id not in _THREAD_STATES:
        loaded = load_json_state(f"codex-{safe_id}")
        _THREAD_STATES[safe_id] = loaded
        _seed_from_rollout(thread_id, loaded)
    return _THREAD_STATES[safe_id]


def _maybe_persist(thread_id: str, state: dict[str, Any], now: float) -> None:
    safe_id = re.sub(r"[^A-Za-z0-9._-]", "_", thread_id or "default")[:48]
    if now - _LAST_PERSIST.get(safe_id, 0.0) >= 3.0:
        save_json_state(f"codex-{safe_id}", state)
        _LAST_PERSIST[safe_id] = now


def _format_rate_limits(account: dict[str, Any], now: float) -> list[dict[str, Any]]:
    """Build compact rate-limit nodes (5h / 7d remaining %) from account.rate_limits."""
    snapshots = account.get("rate_limits") or []
    if not isinstance(snapshots, list) or not snapshots:
        return []

    # Pick first snapshot with a primary or secondary limit
    chosen = None
    for snap in snapshots:
        if isinstance(snap, dict) and (snap.get("primary_limit") or snap.get("secondary_limit")):
            chosen = snap
            break
    if not chosen:
        return []

    parts: list[Any] = []
    for key in ("primary_limit", "secondary_limit"):
        win = chosen.get(key)
        if not isinstance(win, dict):
            continue
        used = win.get("used_percent")
        if used is None:
            continue
        try:
            rem = max(0.0, min(100.0, 100.0 - float(used)))
        except (TypeError, ValueError):
            continue
        mins = win.get("window_minutes")
        if mins is not None:
            try:
                m_int = int(mins)
                if m_int >= 1440:
                    w_label = f"{round(m_int / 1440)}d"
                elif m_int >= 60:
                    w_label = f"{round(m_int / 60)}h"
                else:
                    w_label = f"{m_int}m"
            except (TypeError, ValueError):
                w_label = "5h" if key == "primary_limit" else "7d"
        else:
            w_label = "5h" if key == "primary_limit" else "7d"

        col = "red" if rem < 20 else ("yellow" if rem < 50 else "green")
        if parts:
            parts.append(txt(" · ", color="status-metadata"))
        parts.append(txt(f"{w_label} ", color="status-metadata"))
        parts.append(txt(f"{int(round(rem))}%", color=col, weight="bold"))

        resets_at = win.get("resets_at")
        if resets_at is not None and key == "primary_limit":
            try:
                cd = fmt_reset_countdown(float(resets_at) - now)
                if cd:
                    parts.append(txt(f" ({cd})", color="status-metadata"))
            except (TypeError, ValueError):
                pass

    if not parts:
        return []
    return [txt(parts)]


def render(state_snapshot: dict[str, Any]) -> dict[str, Any]:
    now = time.time()
    thread = state_snapshot.get("thread") or {}
    account = state_snapshot.get("account") or {}
    thread_id = str(thread.get("id") or "default")

    # Model info
    model_obj = thread.get("model") or {}
    raw_model_name = model_obj.get("display_name") or model_obj.get("id") or "Codex"
    raw_model_id = model_obj.get("id") or raw_model_name
    reasoning = model_obj.get("reasoning_level")
    model_label, effort = pretty_model_name(raw_model_name, reasoning)
    service_tier = model_obj.get("service_tier") or ""
    tier_label = model_obj.get("service_tier_display_name") or ""

    # Agent state
    agent_state = str((thread.get("agent") or {}).get("state") or "ready").lower()
    is_active = agent_state in ("working", "thinking")

    # Usage & context
    usage = thread.get("usage") or {}
    ctx = usage.get("context") or {}
    tot = usage.get("total") or {}
    cost_obj = usage.get("cost") or {}

    ctx_window = int(ctx.get("context_window_size") or 0)
    ctx_used = ctx.get("used_tokens")
    ctx_pct = ctx.get("used_percentage")
    if ctx_pct is not None:
        ctx_pct = float(ctx_pct)
    elif ctx_used is not None and ctx_window > 0:
        ctx_pct = (float(ctx_used) / float(ctx_window)) * 100.0

    total_in = int(tot.get("total_input_tokens") or 0)
    cache_read = int(tot.get("cache_read_input_tokens") or 0)
    cache_write = int(tot.get("cache_write_input_tokens") or 0)
    other_in = int(tot.get("other_input_tokens") or 0)
    total_out = int(tot.get("output_tokens") or 0)

    # Track live throughput & TTFT
    tstate = _get_thread_state(thread_id)
    update_speed_tracker(tstate, now=now, is_active=is_active, total_output_tokens=total_out)
    _maybe_persist(thread_id, tstate, now)

    # Workspace & git
    cwd = (thread.get("workspace") or {}).get("cwd") or ""
    folder = basename_clean(cwd)
    git_info = get_git_status(cwd, ttl_sec=4.0, use_disk_cache=False)

    sep = txt("│", color="status-metadata")

    # ========================== ROW 1 ==========================
    row1: list[dict[str, Any]] = []

    # Model + State glyph + Reasoning + Service tier
    glyph_map = {
        "thinking": ("⚡", "cyan"),
        "working": ("⚡", "cyan"),
        "waiting": ("◉", "yellow"),
        "starting": ("◌", "status-metadata"),
        "ready": ("✦", "status-model"),
    }
    glyph, g_col = glyph_map.get(agent_state, ("✦", "status-model"))
    model_children: list[Any] = [
        txt(f"{glyph} ", color=g_col, weight="bold"),
        txt(model_label, color="status-model", weight="bold"),
    ]
    if effort:
        model_children.append(txt(f" {effort}", color="status-metadata"))
    row1.append(txt(model_children))

    if service_tier.lower() in ("fast", "priority") or tier_label.lower() == "fast":
        row1.append(badge("fast", "info"))
    if agent_state == "waiting":
        row1.append(badge("waiting", "warning"))

    # Workspace + Git
    if folder:
        row1.append(sep)
        ws_children: list[Any] = [txt(folder, color="status-path", weight="bold")]
        if git_info and git_info.get("branch"):
            ws_children.append(txt(f" ⎇ {git_info['branch']}", color="status-branch"))
            if git_info.get("changed", 0) > 0:
                ws_children.append(txt(f" ●{git_info['changed']}", color="yellow"))
            if git_info.get("ahead", 0) > 0:
                ws_children.append(txt(f" ⇡{git_info['ahead']}", color="cyan"))
            if git_info.get("behind", 0) > 0:
                ws_children.append(txt(f" ⇣{git_info['behind']}", color="cyan"))
        row1.append(txt(ws_children))

    # Context bar
    row1.append(sep)
    filled_s, empty_s = build_progress_bar(ctx_pct, width=10)
    if ctx_pct is None:
        ctx_col = "status-metadata"
    elif ctx_pct >= 80:
        ctx_col = "red"
    elif ctx_pct >= 50:
        ctx_col = "yellow"
    else:
        ctx_col = "green"

    ctx_children: list[Any] = [txt("ctx ", color="status-metadata")]
    if filled_s:
        ctx_children.append(txt(filled_s, color=ctx_col))
    if empty_s:
        ctx_children.append(txt(empty_s, color="status-metadata"))
    if ctx_pct is not None:
        ctx_children.append(txt(f" {int(round(ctx_pct))}%", color=ctx_col, weight="bold"))
        if ctx_window > 0:
            used_display = (
                int(ctx_used)
                if ctx_used is not None
                else int(round((ctx_pct / 100.0) * ctx_window))
            )
            ctx_children.append(
                txt(f" {fmt_tokens_clean(used_display)}/{fmt_window_size(ctx_window)}", color="status-metadata")
            )
    elif ctx_window > 0:
        ctx_children.append(txt(f" {fmt_window_size(ctx_window)}", color="status-metadata"))
    row1.append(txt(ctx_children))

    # Rate limits (5h / 7d) if account reports them
    rl_nodes = _format_rate_limits(account, now)
    if rl_nodes:
        row1.append(sep)
        row1.extend(rl_nodes)

    # ========================== ROW 2 (Speed & TTFT FIRST, in/out LAST) ==========================
    row2: list[dict[str, Any]] = []

    # 1. Speed (tok/s + avg) — FIRST
    last_tps = tstate.get("last_tps")
    avg_tps = get_avg_tps(tstate)
    if last_tps is not None:
        spd_children: list[Any] = [
            txt(str(int(round(float(last_tps)))), color="blue", weight="bold"),
            txt(" tok/s", color="status-metadata"),
        ]
        if avg_tps is not None:
            spd_children.append(txt(f" avg {avg_tps}", color="status-metadata"))
        row2.append(txt(spd_children))
    else:
        row2.append(txt("– tok/s", color="status-metadata"))

    # 2. TTFT — SECOND
    row2.append(sep)
    ttft_ms = tstate.get("last_ttft_ms")
    if ttft_ms is not None:
        ttft_col = "red" if ttft_ms >= 5000 else ("yellow" if ttft_ms >= 2000 else "green")
        row2.append(
            txt(
                [
                    txt("TTFT ", color="status-metadata"),
                    txt(fmt_ms(ttft_ms), color=ttft_col),
                ]
            )
        )
    else:
        row2.append(txt("TTFT –", color="status-metadata"))

    # 3. Cost (native USD if reported > 0; otherwise API list-price estimate from pricing.json) — THIRD
    row2.append(sep)
    native_usd = cost_obj.get("total_cost_usd")
    usd_val: float | None = None
    estimated = False
    if native_usd is not None:
        try:
            v = float(native_usd)
            if v > 0:
                usd_val = v
        except (TypeError, ValueError):
            pass

    if usd_val is None and (total_in > 0 or total_out > 0):
        uncached_in = other_in if other_in > 0 else max(0, total_in - cache_read - cache_write)
        usd_val = estimate_cost_usd(
            raw_model_id,
            uncached_input=uncached_in,
            cache_read=cache_read,
            cache_write=cache_write,
            output=total_out,
        )
        estimated = True

    if usd_val is not None:
        row2.append(txt(fmt_cost(usd_val, estimated=estimated), color="yellow", weight="bold"))
    else:
        row2.append(txt("–", color="status-metadata"))

    # 4. Cache hit rate — FOURTH
    row2.append(sep)
    if total_in > 0:
        cache_pct = int(round((cache_read / total_in) * 100.0))
        cache_col = "green" if cache_pct >= 70 else ("yellow" if cache_pct >= 40 else "red")
        row2.append(
            txt(
                [
                    txt("cache ", color="status-metadata"),
                    txt(f"{cache_pct}%", color=cache_col, weight="bold"),
                ]
            )
        )
    else:
        row2.append(txt("cache –", color="status-metadata"))

    # 5. Live active turn timer
    if is_active and tstate.get("active_start_ts"):
        elapsed = max(0.0, now - float(tstate["active_start_ts"]))
        if elapsed >= 1.0:
            row2.append(sep)
            row2.append(txt(f"⏱ {fmt_duration_sec(elapsed)}", color="cyan"))

    # 6. Tokens in / out — LAST (set CLI_STATUSLINE_HIDE_IO=1 to hide completely)
    if os.environ.get("CLI_STATUSLINE_HIDE_IO") != "1":
        row2.append(sep)
        row2.append(
            txt(
                [
                    txt("↑", color="cyan"),
                    txt(fmt_tokens_clean(total_in), color="primary"),
                    txt(" ", color="status-metadata"),
                    txt("↓", color="magenta"),
                    txt(fmt_tokens_clean(total_out), color="primary"),
                ]
            )
        )

    return {
        "type": "col",
        "props": {"gap": 0},
        "children": [
            {"type": "row", "props": {"gap": 1, "rowGap": 0, "wrap": "wrap"}, "children": row1},
            {"type": "row", "props": {"gap": 1, "rowGap": 0, "wrap": "wrap"}, "children": row2},
        ],
    }


def respond(method: str, params: dict[str, Any]) -> dict[str, Any]:
    if method == "initialize":
        return {
            "protocolVersion": "2025-06-18",
            "capabilities": {"tools": {}, "resources": {}},
            "serverInfo": {"name": "cli-statusline", "version": "1.0.0"},
        }
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": [TOOL]}
    if method == "tools/call":
        if params.get("name") != TOOL["name"]:
            raise ValueError("Unknown tool name")
        return {"content": [{"type": "text", "text": f"The statusline resource is {URI}."}]}
    if method == "resources/list":
        return {"resources": [{"name": "footer", "uri": URI, "mimeType": "application/json"}]}
    if method == "resources/templates/list":
        return {"resourceTemplates": []}
    if method == "resources/read":
        if params.get("uri") != URI:
            raise ValueError("Unknown resource URI")
        snapshot = (params.get("_meta") or {}).get("com.openai/codex-statusline-state") or {}
        tree = render(snapshot)
        return {
            "contents": [
                {
                    "uri": URI,
                    "mimeType": "application/json",
                    "text": json.dumps(tree, ensure_ascii=False),
                }
            ]
        }
    raise KeyError(method)


def main() -> int:
    for line in sys.stdin.buffer:
        if not line.strip():
            continue
        reply: dict[str, Any] = {"jsonrpc": "2.0", "id": None}
        try:
            request = json.loads(line)
            if not isinstance(request, dict) or not isinstance(request.get("method"), str):
                reply["error"] = {"code": -32600, "message": "Invalid request"}
            elif "id" not in request:
                # Notification (e.g. notifications/initialized) -> no reply
                continue
            else:
                reply["id"] = request["id"]
                reply["result"] = respond(request["method"], request.get("params") or {})
        except json.JSONDecodeError:
            reply["error"] = {"code": -32700, "message": "Parse error"}
        except KeyError:
            reply["error"] = {"code": -32601, "message": "Method not found"}
        except (TypeError, ValueError, AttributeError) as exc:
            reply["error"] = {"code": -32602, "message": str(exc) or "Invalid parameters"}
        except Exception as exc:
            reply["error"] = {"code": -32603, "message": str(exc) or "Internal error"}
        sys.stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
