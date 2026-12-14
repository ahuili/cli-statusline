#!/usr/bin/env python3
"""Antigravity CLI (agy) custom 2-row status line.

Reads the JSON session snapshot from stdin, incrementally tracks session cache,
cost, speed (tok/s & avg), TTFT, git status, quota, and active tasks, and prints
a theme-adaptive (Light + Dark safe) & mobile-responsive 2-row ANSI status line.

Row 2 priority order (left -> right, drops lowest priority on narrow/mobile screens):
  Speed (tok/s) -> TTFT -> Cost ($) -> Cache (%) -> Tokens (in / out)
"""

from __future__ import annotations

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
    compact_model_name,
    detect_terminal_width,
    estimate_cost_usd,
    fmt_cost,
    fmt_duration_sec,
    fmt_ms,
    fmt_reset_countdown,
    fmt_tokens_clean,
    fmt_window_size,
    get_avg_tps,
    get_git_status,
    join_fitting,
    load_json_state,
    pretty_model_name,
    save_json_state,
    update_speed_tracker,
)

# Standard ANSI 16 palette + dim/bold -> crisp on BOTH light & dark terminal themes
RST = "\x1b[0m"
BOLD = "\x1b[1m"
DIM = "\x1b[2m"
RED = "\x1b[31m"
GREEN = "\x1b[32m"
YELLOW = "\x1b[33m"
BLUE = "\x1b[34m"
MAGENTA = "\x1b[35m"
CYAN = "\x1b[36m"


def c(text: str, *codes: str) -> str:
    if not text:
        return ""
    return f"{''.join(codes)}{text}{RST}"


def _parse_iso_ts(raw: str | None) -> float | None:
    if not raw or not isinstance(raw, str):
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def sync_transcript_metrics(transcript_path: str | None, state: dict[str, Any]) -> None:
    """Incrementally scan new bytes of AGY transcript.jsonl for exact cache & step metrics."""
    if not transcript_path or not os.path.isfile(transcript_path):
        return
    try:
        size = os.path.getsize(transcript_path)
    except OSError:
        return

    prev_path = state.get("transcript_path")
    offset = int(state.get("transcript_offset", 0))
    if prev_path != transcript_path or size < offset:
        offset = 0
        state["transcript_path"] = transcript_path
        state["sum_uncached_in"] = 0
        state["sum_cache_read"] = 0
        state["sum_out"] = 0
        state["transcript_steps"] = 0
        state["prev_event_ts"] = None

    if size == offset:
        return

    sum_in = int(state.get("sum_uncached_in", 0))
    sum_cr = int(state.get("sum_cache_read", 0))
    sum_out = int(state.get("sum_out", 0))
    steps = int(state.get("transcript_steps", 0))
    prev_ev_ts = state.get("prev_event_ts")
    seed_tps = state.get("last_tps") is None

    try:
        with open(transcript_path, "rb") as f:
            f.seek(offset)
            chunk = f.read(2 * 1024 * 1024)
    except OSError:
        return

    last_nl = chunk.rfind(b"\n")
    if last_nl == -1:
        return
    consumed = chunk[: last_nl + 1]
    state["transcript_offset"] = offset + len(consumed)

    for raw_line in consumed.splitlines():
        if not raw_line:
            continue
        try:
            ev = json.loads(raw_line)
        except Exception:
            continue
        ev_ts = _parse_iso_ts(ev.get("created_at"))
        if ev.get("type") == "PLANNER_RESPONSE":
            u_in = int(ev.get("input_tokens") or 0)
            c_rd = int(ev.get("cache_read_tokens") or 0)
            out_t = int(ev.get("output_tokens") or 0)
            sum_in += max(0, u_in)
            sum_cr += max(0, c_rd)
            sum_out += max(0, out_t)
            steps += 1
            if seed_tps and ev_ts is not None and prev_ev_ts is not None and out_t >= 50:
                dt = ev_ts - float(prev_ev_ts)
                if 0.5 <= dt <= 90.0:
                    tps = out_t / dt
                    if 5.0 <= tps <= 800.0:
                        state["last_tps"] = round(tps, 1)
                        state["avg_output_tokens"] = int(state.get("avg_output_tokens", 0)) + out_t
                        state["avg_decode_sec"] = float(state.get("avg_decode_sec", 0.0)) + dt
        if ev_ts is not None:
            prev_ev_ts = ev_ts

    state["sum_uncached_in"] = sum_in
    state["sum_cache_read"] = sum_cr
    state["sum_out"] = sum_out
    state["transcript_steps"] = steps
    state["prev_event_ts"] = prev_ev_ts


def pick_primary_quota(quota_obj: dict[str, Any] | None) -> tuple[float, float | None] | None:
    """Return (remaining_pct, reset_in_seconds) for the most constrained active quota bucket."""
    if not isinstance(quota_obj, dict) or not quota_obj:
        return None
    best: tuple[float, float | None] | None = None
    for _bucket_id, info in quota_obj.items():
        if not isinstance(info, dict) or info.get("disabled"):
            continue
        frac = info.get("remaining_fraction")
        if frac is None:
            continue
        try:
            pct = max(0.0, min(100.0, float(frac) * 100.0))
        except (TypeError, ValueError):
            continue
        reset_s = info.get("reset_in_seconds")
        try:
            reset_f = float(reset_s) if reset_s is not None else None
        except (TypeError, ValueError):
            reset_f = None
        if best is None or pct < best[0]:
            best = (pct, reset_f)
    return best


def state_glyph(agent_state: str, confirm_pending: bool) -> tuple[str, str]:
    if confirm_pending:
        return c("◉", BOLD, YELLOW), c("CONFIRM", BOLD, YELLOW)
    st = (agent_state or "idle").lower()
    if st == "working":
        return c("⚡", BOLD, CYAN), ""
    if st == "tool_use":
        return c("⚙", BOLD, YELLOW), ""
    if st == "reviewing":
        return c("◉", BOLD, BLUE), ""
    if st == "error":
        return c("✖", BOLD, RED), c("ERR", BOLD, RED)
    if st in ("authenticating", "initializing"):
        return c("◌", DIM), ""
    return c("✦", BOLD, MAGENTA), ""


def render(payload: dict[str, Any]) -> str:
    now = time.time()
    width = detect_terminal_width(payload.get("terminal_width"), default=115)
    ultra = width < 60
    narrow = width < 82
    medium = 82 <= width < 106
    hide_io = narrow or medium or os.environ.get("CLI_STATUSLINE_HIDE_IO") == "1"

    conv_id = payload.get("conversation_id") or payload.get("session_id") or "default"
    safe_id = re.sub(r"[^A-Za-z0-9._-]", "_", str(conv_id))[:48]
    state_key = f"agy-{safe_id}"
    state = load_json_state(state_key)

    sync_transcript_metrics(payload.get("transcript_path"), state)

    ctx = payload.get("context_window") or {}
    cur_u = ctx.get("current_usage") or {}
    ctx_size = int(ctx.get("context_window_size") or 0)
    used_pct = ctx.get("used_percentage")
    if used_pct is not None:
        used_pct = float(used_pct)

    cur_ctx_tokens = (
        int(cur_u.get("input_tokens") or 0)
        + int(cur_u.get("cache_read_input_tokens") or 0)
        + int(cur_u.get("cache_creation_input_tokens") or 0)
    )
    if cur_ctx_tokens == 0 and used_pct is not None and ctx_size > 0:
        cur_ctx_tokens = int(round((used_pct / 100.0) * ctx_size))

    sum_uncached = int(state.get("sum_uncached_in", 0))
    sum_cache_read = int(state.get("sum_cache_read", 0))
    sum_out_tr = int(state.get("sum_out", 0))

    payload_total_in = int(ctx.get("total_input_tokens") or 0)
    payload_total_out = int(ctx.get("total_output_tokens") or 0)

    total_in = max(payload_total_in, sum_uncached + sum_cache_read)
    total_out = max(payload_total_out, sum_out_tr)

    agent_state = str(payload.get("agent_state") or "idle")
    is_active = agent_state in ("working", "tool_use", "reviewing")
    update_speed_tracker(state, now=now, is_active=is_active, total_output_tokens=total_out)
    save_json_state(state_key, state)

    model_obj = payload.get("model") or {}
    raw_model = model_obj.get("display_name") or model_obj.get("id") or "Antigravity"
    raw_effort = model_obj.get("effort")
    model_label, effort = pretty_model_name(raw_model, raw_effort)
    shown_model = compact_model_name(model_label) if ultra else model_label

    ws = payload.get("workspace") or {}
    cwd = ws.get("current_dir") or payload.get("cwd") or ""
    folder = basename_clean(cwd)
    git_info = get_git_status(cwd, ttl_sec=3.0, use_disk_cache=True)

    sep = c(" · ", DIM) if narrow else c(" │ ", DIM)

    # ========================== ROW 1 (Priority order) ==========================
    row1_parts: list[str] = []

    glyph, state_tag = state_glyph(agent_state, bool(payload.get("tool_confirmation_pending")))
    model_seg = f"{glyph} {c(shown_model, BOLD, MAGENTA)}"
    if effort and not ultra:
        model_seg += f" {c(effort, DIM)}"
    if state_tag:
        model_seg += f" {state_tag}"

    cycle_mode = payload.get("cycle_mode")
    if cycle_mode and not ultra:
        mode_map = {
            "plan": c("PLAN", BOLD, BLUE),
            "auto": c("AUTO", BOLD, GREEN),
            "accept-edits": c("EDITS", BOLD, YELLOW),
        }
        model_seg += f" {mode_map.get(str(cycle_mode).lower(), c(str(cycle_mode).upper(), DIM))}"
    if (payload.get("sandbox") or {}).get("enabled") and not ultra:
        model_seg += f" {c('🔒', YELLOW)}"
    vim_mode = (payload.get("vim") or {}).get("mode")
    if vim_mode and not ultra:
        model_seg += f" {c(str(vim_mode), BOLD, CYAN)}"
    row1_parts.append(model_seg)

    # Context bar (high priority -> keep ahead of folder/git on ultra-narrow mobile!)
    bar_w = 5 if ultra else (6 if narrow else (8 if medium else 10))
    filled_s, empty_s = build_progress_bar(used_pct, width=bar_w)
    if used_pct is None:
        ctx_color = DIM
    elif used_pct >= 80:
        ctx_color = RED
    elif used_pct >= 50:
        ctx_color = YELLOW
    else:
        ctx_color = GREEN

    ctx_prefix = "" if narrow else f"{c('ctx', DIM)} "
    ctx_seg = f"{ctx_prefix}{c(filled_s, ctx_color)}{c(empty_s, DIM)}"
    if used_pct is not None:
        ctx_seg += f" {c(f'{int(round(used_pct))}%', BOLD, ctx_color)}"
        if ctx_size > 0 and not narrow:
            ctx_seg += f" {c(f'{fmt_tokens_clean(cur_ctx_tokens)}/{fmt_window_size(ctx_size)}', DIM)}"
    elif ctx_size > 0:
        ctx_seg += f" {c(fmt_window_size(ctx_size), DIM)}"

    # Workspace + Git segment
    ws_seg = ""
    if git_info and git_info.get("branch"):
        if ultra:
            ws_seg = c("⎇" + git_info["branch"], MAGENTA)
        else:
            ws_seg = (f"{c(folder, BOLD, CYAN)} " if folder else "") + c("⎇ " + git_info["branch"], MAGENTA)
        if git_info.get("changed", 0) > 0:
            ws_seg += f" {c('●' + str(git_info['changed']), YELLOW)}"
        if not narrow:
            if git_info.get("ahead", 0) > 0:
                ws_seg += f" {c('⇡' + str(git_info['ahead']), BLUE)}"
            if git_info.get("behind", 0) > 0:
                ws_seg += f" {c('⇣' + str(git_info['behind']), BLUE)}"
    elif folder and not ultra:
        ws_seg = c(folder, BOLD, CYAN)

    # On desktop/medium: Model │ Folder Git │ Context │ Quota │ Extras
    # On ultra-narrow mobile: Model · Context · Quota · Git (so ctx & quota never get clipped!)
    quota = pick_primary_quota(payload.get("quota"))
    q_seg = ""
    if quota is not None:
        q_pct, q_reset = quota
        q_color = RED if q_pct < 20 else (YELLOW if q_pct < 50 else GREEN)
        q_seg = f"{c('◷', DIM)}{c(f'{int(round(q_pct))}%', BOLD, q_color)}" if ultra else f"{c('◷', DIM)} {c(f'{int(round(q_pct))}%', BOLD, q_color)}"
        if q_reset and not narrow:
            q_seg += f" {c(fmt_reset_countdown(q_reset), DIM)}"

    if ultra:
        row1_parts.append(ctx_seg)
        if q_seg:
            row1_parts.append(q_seg)
        if ws_seg:
            row1_parts.append(ws_seg)
    else:
        if ws_seg:
            row1_parts.append(ws_seg)
        row1_parts.append(ctx_seg)
        if q_seg:
            row1_parts.append(q_seg)

    subagents = payload.get("subagents") or []
    running_subs = sum(1 for s in subagents if isinstance(s, dict) and s.get("status") == "running")
    task_count = int(payload.get("task_count") or 0)
    artifact_count = int(payload.get("artifact_count") or 0)
    pending_in = int(payload.get("pending_input_count") or 0)
    extras: list[str] = []
    if running_subs > 0:
        extras.append(c(f"◈{running_subs}", CYAN))
    if task_count > 0:
        extras.append(c(f"⚙{task_count}", YELLOW))
    if artifact_count > 0 and not narrow:
        extras.append(c(f"❖{artifact_count}", BLUE))
    if pending_in > 0:
        extras.append(c(f"⇣q{pending_in}", MAGENTA))
    if extras:
        row1_parts.append(" ".join(extras))

    row1 = join_fitting(row1_parts, sep, max_width=max(32, width - 1))

    # ========================== ROW 2 (Speed & TTFT FIRST!) ==========================
    row2_parts: list[str] = []

    # 1. Speed (tok/s + avg) — FIRST
    last_tps = state.get("last_tps")
    avg_tps = get_avg_tps(state)
    unit = "t/s" if ultra else "tok/s"
    if last_tps is not None:
        spd_seg = f"{c(str(int(round(float(last_tps)))), BOLD, BLUE)} {c(unit, DIM)}"
        if avg_tps is not None and not narrow:
            spd_seg += f" {c(f'avg {avg_tps}', DIM)}"
        row2_parts.append(spd_seg)
    else:
        row2_parts.append(f"{c('–', DIM)} {c(unit, DIM)}")

    # 2. TTFT — SECOND
    ttft_ms = state.get("last_ttft_ms")
    if ttft_ms is not None:
        tcol = RED if ttft_ms >= 5000 else (YELLOW if ttft_ms >= 2000 else GREEN)
        ttft_lbl = "" if ultra else f"{c('TTFT', DIM)} "
        row2_parts.append(f"{ttft_lbl}{c(fmt_ms(ttft_ms), tcol)}")
    else:
        row2_parts.append(f"{c('TTFT', DIM)} {c('–', DIM)}" if not ultra else c("–ms", DIM))

    # 3. Cost — THIRD
    cost_obj = payload.get("cost") or {}
    native_usd = cost_obj.get("total_usd")
    cost_est = bool(cost_obj.get("estimated", False))
    usd_val: float | None = None
    if native_usd is not None:
        try:
            usd_val = float(native_usd)
        except (TypeError, ValueError):
            usd_val = None
    if (usd_val is None or usd_val == 0.0) and (total_in > 0 or total_out > 0):
        uncached_for_cost = sum_uncached if (sum_uncached + sum_cache_read) > 0 else max(0, total_in - sum_cache_read)
        usd_val = estimate_cost_usd(
            model_obj.get("id") or raw_model,
            uncached_input=uncached_for_cost,
            cache_read=sum_cache_read,
            cache_write=int(cur_u.get("cache_creation_input_tokens") or 0),
            output=total_out,
        )
        cost_est = True

    cost_str = fmt_cost(usd_val, estimated=cost_est)
    row2_parts.append(c(cost_str, BOLD, YELLOW) if usd_val is not None else c("–", DIM))

    # 4. Cache hit rate — FOURTH
    cache_pct: int | None = None
    if sum_uncached + sum_cache_read > 0:
        cache_pct = int(round((sum_cache_read / (sum_uncached + sum_cache_read)) * 100.0))
    else:
        cur_cr = int(cur_u.get("cache_read_input_tokens") or 0)
        cur_in = int(cur_u.get("input_tokens") or 0)
        cur_cw = int(cur_u.get("cache_creation_input_tokens") or 0)
        if cur_cr + cur_in + cur_cw > 0:
            cache_pct = int(round((cur_cr / (cur_cr + cur_in + cur_cw)) * 100.0))

    if cache_pct is not None:
        ccol = GREEN if cache_pct >= 70 else (YELLOW if cache_pct >= 40 else RED)
        if ultra:
            row2_parts.append(f"{c('c', DIM)}{c(f'{cache_pct}%', BOLD, ccol)}")
        else:
            row2_parts.append(f"{c('cache', DIM)} {c(f'{cache_pct}%', BOLD, ccol)}")
    elif not ultra:
        row2_parts.append(f"{c('cache', DIM)} {c('–', DIM)}")

    # 5. Live turn timer while active (compact, high value when working)
    if is_active and state.get("active_start_ts"):
        elapsed = max(0.0, now - float(state["active_start_ts"]))
        if elapsed >= 1.0:
            row2_parts.append(c(f"⏱{fmt_duration_sec(elapsed)}", CYAN))

    # 6. Tokens in / out — LAST, auto-dropped on narrow / medium / mobile screens
    if not hide_io:
        tok_seg = (
            f"{c('↑', CYAN)} {fmt_tokens_clean(total_in)} {c('in', DIM)}"
            f"  {c('↓', MAGENTA)} {fmt_tokens_clean(total_out)} {c('out', DIM)}"
        )
        row2_parts.append(tok_seg)

    row2 = join_fitting(row2_parts, sep, max_width=max(32, width - 1))
    return f"{row1}\n{row2}"


def main() -> int:
    raw = sys.stdin.read()
    if not raw.strip():
        return 0
    try:
        payload = json.loads(raw)
    except Exception:
        return 0
    if not isinstance(payload, dict):
        return 0
    out = render(payload)
    if out:
        sys.stdout.write(out + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
