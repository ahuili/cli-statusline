#!/usr/bin/env python3
"""Claude Code native `statusLine` command (2-row, theme-adaptive, mobile-responsive).

Reads Claude Code's JSON session payload from stdin, optionally forwards it in the
background to Orca's `claude-statusline.sh` hook when running inside Orca (so Orca
rate-limit telemetry keeps working), incrementally scans the session JSONL transcript
for cumulative cache & speed metrics, and prints a crisp 2-row ANSI status line.

Row 2 priority order (left -> right, drops lowest priority on narrow/mobile screens):
  Speed (tok/s) -> TTFT -> Cost ($) -> Cache (%) -> Tokens (in / out)
"""

from __future__ import annotations

import json
import os
import re
import subprocess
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

# Standard ANSI 16 palette + dim/bold -> readable on BOTH light & dark themes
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


def _forward_to_orca_hook(raw_bytes: bytes) -> None:
    """Non-blocking forward to Orca's claude-statusline.sh so Orca keeps rate_limits telemetry."""
    if not (os.environ.get("ORCA_PANE_KEY") or os.environ.get("ORCA_AGENT_PANE")):
        return
    try:
        hook = Path.home() / ".orca" / "agent-hooks" / "claude-statusline.sh"
        if not (hook.is_file() and os.access(hook, os.X_OK)):
            return
        proc = subprocess.Popen(
            ["/bin/sh", str(hook)],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        if proc.stdin:
            proc.stdin.write(raw_bytes)
            proc.stdin.close()
    except Exception:
        pass


def _lookup_configured_effort(model_id: str | None) -> str | None:
    """Read default effortLevel from ~/.claude/settings.json if present."""
    cfg_dir = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    settings_path = cfg_dir / "settings.json"
    try:
        data = json.loads(settings_path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    ms = data.get("modelSettings") or {}
    if model_id and isinstance(ms, dict):
        # Match exact or prefix (e.g. claude-opus-5-5 -> claude-opus-5-5-2026...)
        for k, v in ms.items():
            if isinstance(v, dict) and (k == model_id or model_id.startswith(k)):
                eff = v.get("effortLevel") or v.get("effort")
                if eff:
                    return str(eff).lower()
    eff_top = data.get("effortLevel") or data.get("effort")
    return str(eff_top).lower() if eff_top else None


def sync_claude_transcript(transcript_path: str | None, state: dict[str, Any]) -> None:
    """Incrementally scan Claude Code JSONL transcript for exact cumulative cache & step speed."""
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
        state["sum_cache_write"] = 0
        state["sum_out"] = 0
        state["seen_req_ids"] = []
        state["prev_event_ts"] = None

    if size == offset:
        return

    sum_in = int(state.get("sum_uncached_in", 0))
    sum_cr = int(state.get("sum_cache_read", 0))
    sum_cw = int(state.get("sum_cache_write", 0))
    sum_out = int(state.get("sum_out", 0))
    seen_ids = set(state.get("seen_req_ids") or [])
    prev_ts = state.get("prev_event_ts")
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
        if not raw_line or b'"usage"' not in raw_line and b'"timestamp"' not in raw_line:
            continue
        try:
            ev = json.loads(raw_line)
        except Exception:
            continue
        ts = _parse_iso_ts(ev.get("timestamp"))
        msg = ev.get("message")
        if isinstance(msg, dict) and isinstance(msg.get("usage"), dict):
            req_id = ev.get("requestId") or msg.get("id")
            if req_id and req_id in seen_ids:
                if ts is not None:
                    prev_ts = ts
                continue
            if req_id:
                seen_ids.add(req_id)
            u = msg["usage"]
            u_in = int(u.get("input_tokens") or 0)
            c_rd = int(u.get("cache_read_input_tokens") or 0)
            c_wr = int(u.get("cache_creation_input_tokens") or 0)
            out_t = int(u.get("output_tokens") or 0)
            sum_in += max(0, u_in)
            sum_cr += max(0, c_rd)
            sum_cw += max(0, c_wr)
            sum_out += max(0, out_t)
            if seed_tps and ts is not None and prev_ts is not None and out_t >= 40:
                dt = ts - float(prev_ts)
                if 0.4 <= dt <= 90.0:
                    tps = out_t / dt
                    if 5.0 <= tps <= 800.0:
                        state["last_tps"] = round(tps, 1)
                        state["avg_output_tokens"] = int(state.get("avg_output_tokens", 0)) + out_t
                        state["avg_decode_sec"] = float(state.get("avg_decode_sec", 0.0)) + dt
        if ts is not None:
            prev_ts = ts

    state["sum_uncached_in"] = sum_in
    state["sum_cache_read"] = sum_cr
    state["sum_cache_write"] = sum_cw
    state["sum_out"] = sum_out
    state["seen_req_ids"] = list(seen_ids)[-500:]
    state["prev_event_ts"] = prev_ts


def format_rate_limits(rate_limits: dict[str, Any] | None, now: float, *, ultra: bool, narrow: bool) -> str:
    if not isinstance(rate_limits, dict) or not rate_limits:
        return ""
    parts: list[str] = []
    for key, label in (("five_hour", "5h"), ("seven_day", "7d")):
        win = rate_limits.get(key)
        if not isinstance(win, dict):
            continue
        used = win.get("used_percentage")
        if used is None:
            continue
        try:
            rem = max(0.0, min(100.0, 100.0 - float(used)))
        except (TypeError, ValueError):
            continue
        col = RED if rem < 20 else (YELLOW if rem < 50 else GREEN)
        seg = f"{c(label, DIM)}{c(f'{int(round(rem))}%', BOLD, col)}" if ultra else f"{c(label, DIM)} {c(f'{int(round(rem))}%', BOLD, col)}"
        resets_at = win.get("resets_at")
        if resets_at is not None and key == "five_hour" and not narrow:
            try:
                cd = fmt_reset_countdown(float(resets_at) - now)
                if cd:
                    seg += f" {c(f'({cd})', DIM)}"
            except (TypeError, ValueError):
                pass
        parts.append(seg)
        if ultra:
            break  # Only 5h on ultra-narrow mobile
    return c(" · ", DIM).join(parts)


def render(payload: dict[str, Any]) -> str:
    now = time.time()
    width = detect_terminal_width(payload.get("terminal_width"), default=110)
    ultra = width < 60
    narrow = width < 82
    medium = 82 <= width < 106
    hide_io = narrow or medium or os.environ.get("CLI_STATUSLINE_HIDE_IO") == "1"

    session_id = payload.get("session_id") or "default"
    safe_id = re.sub(r"[^A-Za-z0-9._-]", "_", str(session_id))[:48]
    state_key = f"claude-{safe_id}"
    state = load_json_state(state_key)

    sync_claude_transcript(payload.get("transcript_path"), state)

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
    sum_cr = int(state.get("sum_cache_read", 0))
    sum_cw = int(state.get("sum_cache_write", 0))
    sum_out_tr = int(state.get("sum_out", 0))

    payload_total_in = int(ctx.get("total_input_tokens") or 0)
    payload_total_out = int(ctx.get("total_output_tokens") or 0)
    total_in = max(payload_total_in, sum_uncached + sum_cr + sum_cw)
    total_out = max(payload_total_out, sum_out_tr)

    # Track live delta speed & TTFT across statusline updates
    cost_obj = payload.get("cost") or {}
    prev_out = int(state.get("last_out", total_out))
    prev_api_ms = float(state.get("last_api_ms") or 0.0)
    cur_api_ms = float(cost_obj.get("total_api_duration_ms") or 0.0)

    # Use native total_api_duration_ms delta when available -> very accurate tok/s!
    if cur_api_ms > prev_api_ms and total_out > prev_out:
        d_out = total_out - prev_out
        d_sec = (cur_api_ms - prev_api_ms) / 1000.0
        if d_out >= 30 and d_sec >= 0.25:
            tps = d_out / d_sec
            if 1.0 <= tps <= 1500.0:
                state["last_tps"] = round(tps, 1)
                state["avg_output_tokens"] = int(state.get("avg_output_tokens", 0)) + d_out
                state["avg_decode_sec"] = float(state.get("avg_decode_sec", 0.0)) + d_sec
    state["last_api_ms"] = cur_api_ms

    # Fallback / TTFT tracker using wall clock changes
    update_speed_tracker(state, now=now, is_active=(total_out > prev_out), total_output_tokens=total_out)
    save_json_state(state_key, state)

    model_obj = payload.get("model") or {}
    raw_model_id = model_obj.get("id") or ""
    raw_model = model_obj.get("display_name") or raw_model_id or "Claude"
    raw_effort = model_obj.get("effort") or _lookup_configured_effort(raw_model_id)
    model_label, effort = pretty_model_name(raw_model, raw_effort)
    shown_model = compact_model_name(model_label) if ultra else model_label

    ws = payload.get("workspace") or {}
    cwd = ws.get("current_dir") or payload.get("cwd") or ""
    folder = basename_clean(cwd)
    git_info = get_git_status(cwd, ttl_sec=3.0, use_disk_cache=True)

    sep = c(" · ", DIM) if narrow else c(" │ ", DIM)

    # ========================== ROW 1 ==========================
    row1_parts: list[str] = []

    model_seg = f"{c('✦', BOLD, MAGENTA)} {c(shown_model, BOLD, MAGENTA)}"
    if effort and not ultra:
        model_seg += f" {c(effort, DIM)}"
    vim_mode = (payload.get("vim") or {}).get("mode")
    if vim_mode and not ultra:
        model_seg += f" {c(str(vim_mode), BOLD, CYAN)}"
    agent_name = (payload.get("agent") or {}).get("name")
    if agent_name and not narrow:
        model_seg += f" {c(f'@{agent_name}', BLUE)}"
    row1_parts.append(model_seg)

    # Context bar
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

    # Workspace + Git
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

    rl_seg = format_rate_limits(payload.get("rate_limits"), now, ultra=ultra, narrow=narrow)

    if ultra:
        row1_parts.append(ctx_seg)
        if rl_seg:
            row1_parts.append(rl_seg)
        if ws_seg:
            row1_parts.append(ws_seg)
    else:
        if ws_seg:
            row1_parts.append(ws_seg)
        row1_parts.append(ctx_seg)
        if rl_seg:
            row1_parts.append(rl_seg)

    # Lines changed pill on wide desktop if non-zero
    added = int(cost_obj.get("total_lines_added") or 0)
    removed = int(cost_obj.get("total_lines_removed") or 0)
    if not narrow and not medium and (added > 0 or removed > 0):
        row1_parts.append(f"{c(f'+{added}', GREEN)}{c('/', DIM)}{c(f'-{removed}', RED)}")

    row1 = join_fitting(row1_parts, sep, max_width=max(32, width - 1))

    # ========================== ROW 2 (Speed & TTFT FIRST, in/out LAST) ==========================
    row2_parts: list[str] = []

    # 1. Speed (tok/s + avg)
    last_tps = state.get("last_tps")
    avg_tps = get_avg_tps(state)
    if avg_tps is None and cur_api_ms >= 500 and total_out >= 30:
        derived = total_out / (cur_api_ms / 1000.0)
        if 1.0 <= derived <= 1500.0:
            avg_tps = int(round(derived))
            if last_tps is None:
                last_tps = round(derived, 1)

    unit = "t/s" if ultra else "tok/s"
    if last_tps is not None:
        spd_seg = f"{c(str(int(round(float(last_tps)))), BOLD, BLUE)} {c(unit, DIM)}"
        if avg_tps is not None and not narrow:
            spd_seg += f" {c(f'avg {avg_tps}', DIM)}"
        row2_parts.append(spd_seg)
    else:
        row2_parts.append(f"{c('–', DIM)} {c(unit, DIM)}")

    # 2. TTFT
    ttft_ms = state.get("last_ttft_ms")
    if ttft_ms is not None:
        tcol = RED if ttft_ms >= 5000 else (YELLOW if ttft_ms >= 2000 else GREEN)
        ttft_lbl = "" if ultra else f"{c('TTFT', DIM)} "
        row2_parts.append(f"{ttft_lbl}{c(fmt_ms(ttft_ms), tcol)}")
    else:
        row2_parts.append(f"{c('TTFT', DIM)} {c('–', DIM)}" if not ultra else c("–ms", DIM))

    # 3. Cost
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
        uncached_for_cost = sum_uncached if (sum_uncached + sum_cr + sum_cw) > 0 else max(0, total_in - sum_cr - sum_cw)
        usd_val = estimate_cost_usd(
            raw_model_id or raw_model,
            uncached_input=uncached_for_cost,
            cache_read=sum_cr,
            cache_write=sum_cw,
            output=total_out,
        )
        estimated = True
    row2_parts.append(c(fmt_cost(usd_val, estimated=estimated), BOLD, YELLOW) if usd_val is not None else c("–", DIM))

    # 4. Cache hit %
    cache_pct: int | None = None
    if sum_uncached + sum_cr + sum_cw > 0:
        cache_pct = int(round((sum_cr / (sum_uncached + sum_cr + sum_cw)) * 100.0))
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

    # 5. Tokens in / out — LAST, auto-hidden on narrow / medium / mobile screens
    if not hide_io:
        tok_seg = (
            f"{c('↑', CYAN)} {fmt_tokens_clean(total_in)} {c('in', DIM)}"
            f"  {c('↓', MAGENTA)} {fmt_tokens_clean(total_out)} {c('out', DIM)}"
        )
        row2_parts.append(tok_seg)

    row2 = join_fitting(row2_parts, sep, max_width=max(32, width - 1))
    return f"{row1}\n{row2}"


def main() -> int:
    raw_bytes = sys.stdin.buffer.read()
    if not raw_bytes.strip():
        return 0
    _forward_to_orca_hook(raw_bytes)
    try:
        payload = json.loads(raw_bytes.decode("utf-8", errors="replace"))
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
