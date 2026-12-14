"""Shared formatting, git status, pricing, and speed-tracking utilities for CLI statuslines."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import unicodedata
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
PRICING_PATH = ROOT_DIR / "pricing.json"
STATE_DIR = Path(tempfile.gettempdir()) / "cli-statusline-state"

_PRICING_CACHE: tuple[float, dict[str, Any]] | None = None
_GIT_MEM_CACHE: dict[str, tuple[float, dict[str, Any] | None]] = {}


def ensure_state_dir() -> Path:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    return STATE_DIR


def load_pricing() -> dict[str, Any]:
    global _PRICING_CACHE
    try:
        mtime = PRICING_PATH.stat().st_mtime
        if _PRICING_CACHE and _PRICING_CACHE[0] == mtime:
            return _PRICING_CACHE[1]
        data = json.loads(PRICING_PATH.read_text(encoding="utf-8"))
        _PRICING_CACHE = (mtime, data)
        return data
    except Exception:
        return {
            "models": {},
            "default": {"input": 2.0, "cache_read": 0.2, "cache_write": 2.0, "output": 12.0},
        }


def lookup_rate(model_name: str | None) -> tuple[dict[str, float], bool]:
    """Return (rate_dict, matched_exact_or_family)."""
    pricing = load_pricing()
    models: dict[str, dict[str, float]] = pricing.get("models", {})
    default = pricing.get("default", {"input": 2.0, "cache_read": 0.2, "cache_write": 2.0, "output": 12.0})
    if not model_name:
        return default, False

    key = model_name.lower().strip()
    # Normalize spaces/parentheses for display names like "Gemini 4 Neon (High)"
    norm = re.sub(r"[\s_]+", "-", key)
    best_match = None
    best_len = -1
    for pattern, rate in models.items():
        p = pattern.lower()
        if (p in key or p in norm) and len(p) > best_len:
            best_match = rate
            best_len = len(p)
    if best_match is not None:
        return best_match, True
    return default, False


def estimate_cost_usd(
    model_name: str | None,
    *,
    uncached_input: int = 0,
    cache_read: int = 0,
    cache_write: int = 0,
    output: int = 0,
) -> float:
    rate, _ = lookup_rate(model_name)
    in_cost = max(0, uncached_input) * rate.get("input", 2.0) / 1_000_000.0
    cr_cost = max(0, cache_read) * rate.get("cache_read", 0.2) / 1_000_000.0
    cw_cost = max(0, cache_write) * rate.get("cache_write", rate.get("input", 2.0)) / 1_000_000.0
    out_cost = max(0, output) * rate.get("output", 12.0) / 1_000_000.0
    return in_cost + cr_cost + cw_cost + out_cost


def estimate_cache_savings_usd(model_name: str | None, cache_read: int) -> float:
    if cache_read <= 0:
        return 0.0
    rate, _ = lookup_rate(model_name)
    diff = max(0.0, rate.get("input", 2.0) - rate.get("cache_read", 0.2))
    return cache_read * diff / 1_000_000.0


def fmt_tokens(n: int | float | None) -> str:
    if n is None:
        return "0"
    v = float(n)
    if v < 0:
        v = 0.0
    if v < 1_000:
        return str(int(round(v)))
    if v < 10_000:
        return f"{v / 1_000:.1f}k".replace(".0k", "k")
    if v < 1_000_000:
        return f"{int(round(v / 1_000))}k"
    if v < 10_000_000:
        return f"{v / 1_000_000:.2f}M".rstrip("0").rstrip(".") + ("" if False else "")
    return f"{v / 1_000_000:.1f}M"


def fmt_tokens_clean(n: int | float | None) -> str:
    if n is None:
        return "0"
    v = max(0.0, float(n))
    if v < 1_000:
        return str(int(round(v)))
    if v < 10_000:
        s = f"{v / 1_000:.1f}"
        return f"{s[:-2] if s.endswith('.0') else s}k"
    if v < 1_000_000:
        return f"{int(round(v / 1_000))}k"
    if v < 10_000_000:
        s = f"{v / 1_000_000:.2f}"
        s = s.rstrip("0").rstrip(".")
        return f"{s}M"
    s = f"{v / 1_000_000:.1f}"
    return f"{s[:-2] if s.endswith('.0') else s}M"


def fmt_window_size(n: int | float | None) -> str:
    """Format context window sizes cleanly (e.g., 1048576 -> 1M, 2097152 -> 2M, 272000 -> 272k)."""
    if not n:
        return "0"
    v = int(round(float(n)))
    if 1_000_000 <= v <= 1_050_000:
        return "1M"
    if 2_000_000 <= v <= 2_100_000:
        return "2M"
    return fmt_tokens_clean(v)


def fmt_cost(usd: float | None, *, estimated: bool = False) -> str:
    if usd is None:
        return "–"
    prefix = "~$" if estimated else "$"
    if usd == 0:
        return f"{prefix}0.00"
    if usd < 0.01:
        return f"{prefix}{usd:.3f}"
    if usd < 100:
        return f"{prefix}{usd:.2f}"
    return f"{prefix}{usd:.1f}"


def fmt_duration_sec(seconds: float | None) -> str:
    if seconds is None or seconds < 0:
        return ""
    s = int(round(seconds))
    if s < 60:
        return f"{s}s"
    m, rem = divmod(s, 60)
    if m < 60:
        return f"{m}m{rem:02d}s" if rem else f"{m}m"
    h, m = divmod(m, 60)
    if h < 24:
        return f"{h}h{m:02d}m" if m else f"{h}h"
    d, h = divmod(h, 24)
    return f"{d}d{h}h" if h else f"{d}d"


def fmt_ms(ms: float | None) -> str:
    if ms is None or ms < 0:
        return "–"
    if ms < 1000:
        return f"{int(round(ms))}ms"
    if ms < 60_000:
        sec = ms / 1000.0
        s = f"{sec:.1f}"
        return f"{s[:-2] if s.endswith('.0') else s}s"
    total_s = int(round(ms / 1000.0))
    m, s = divmod(total_s, 60)
    return f"{m}m{s}s"


def fmt_reset_countdown(reset_seconds: float | None) -> str:
    if reset_seconds is None or reset_seconds <= 0:
        return ""
    s = int(reset_seconds)
    if s < 60:
        return "<1m"
    m = s // 60
    if m < 60:
        return f"{m}m"
    h, rem_m = divmod(m, 60)
    if h < 48:
        return f"{h}h{rem_m}m" if rem_m and h < 6 else f"{h}h"
    d, rem_h = divmod(h, 24)
    return f"{d}d{rem_h}h" if rem_h else f"{d}d"


def build_progress_bar(pct: float | None, width: int = 10) -> tuple[str, str]:
    """Return (filled_str, empty_str) using sleek slanted block glyphs ▰▱."""
    if pct is None:
        return "", "▱" * width
    clamped = max(0.0, min(100.0, float(pct)))
    filled = int(round((clamped / 100.0) * width))
    if clamped > 0 and filled == 0:
        filled = 1
    filled = min(width, filled)
    return "▰" * filled, "▱" * (width - filled)


def pretty_model_name(raw: str | None, effort: str | None = None) -> tuple[str, str | None]:
    """Return (clean_display_name, clean_effort_lowercase)."""
    if not raw:
        return "Unknown", effort.lower() if effort else None

    s = raw.strip()
    # Strip routing provider prefixes like "auto/", "openai/", "codex/", "original-gpt-key/"
    if "/" in s and not s.startswith("http"):
        parts = s.split("/")
        s = parts[-1]
    # Strip trailing " · ..." suffixes from Magpie display names
    if " · " in s:
        s = s.split(" · ", 1)[0].strip()

    extracted_effort = effort.lower() if effort else None
    m_paren = re.search(r"\s*\((none|minimal|low|medium|high|xhigh|max|ultra|persistent)\)\s*$", s, re.I)
    if m_paren:
        if not extracted_effort:
            extracted_effort = m_paren.group(1).lower()
        s = s[: m_paren.start()].strip()

    # Strip trailing effort in slug like gemini-4-neon-high or claude-opus-5-5-high
    m_slug_eff = re.search(r"-(none|minimal|low|medium|high|xhigh|max|ultra)$", s, re.I)
    if m_slug_eff and "-" in s and " " not in s:
        if not extracted_effort:
            extracted_effort = m_slug_eff.group(1).lower()
        s = s[: m_slug_eff.start()]

    # Prettify known model slugs when no space exists
    if " " not in s:
        m_claude = re.match(r"^claude-(opus|sonnet|haiku|fable)-(\d+)(?:[-.](\d{1,2}))?", s, re.I)
        if m_claude:
            fam = m_claude.group(1).capitalize()
            ver = m_claude.group(2) + (f".{m_claude.group(3)}" if m_claude.group(3) else "")
            return f"{fam} {ver}", extracted_effort

        m_gem = re.match(r"^gemini-(\d+(?:\.\d+)?)-([a-z]+)", s, re.I)
        if m_gem:
            return f"Gemini {m_gem.group(1)} {m_gem.group(2).capitalize()}", extracted_effort

        m_gpt = re.match(r"^gpt-(\d+(?:\.\d+)?)(?:-(.+))?$", s, re.I)
        if m_gpt:
            tail = m_gpt.group(2)
            if tail:
                pretty_tail = " ".join(w.capitalize() for w in tail.split("-"))
                return f"GPT-{m_gpt.group(1)} {pretty_tail}", extracted_effort
            return f"GPT-{m_gpt.group(1)}", extracted_effort

    # Simplify "Claude Opus 5.5" -> "Opus 5.5" for compactness
    if s.startswith("Claude "):
        s = s[len("Claude ") :]

    return s, extracted_effort


def parse_git_porcelain_v2(stdout: str) -> dict[str, Any]:
    head = ""
    oid = ""
    ahead = 0
    behind = 0
    staged = 0
    unstaged = 0
    untracked = 0
    for line in stdout.splitlines():
        if line.startswith("# branch.head "):
            head = line[len("# branch.head ") :].strip()
        elif line.startswith("# branch.oid "):
            oid = line[len("# branch.oid ") :].strip()
        elif line.startswith("# branch.ab "):
            m = re.search(r"\+(\d+)\s+-(\d+)", line)
            if m:
                ahead = int(m.group(1))
                behind = int(m.group(2))
        elif line.startswith("? "):
            untracked += 1
        elif line.startswith(("1 ", "2 ", "u ")):
            xy = line[2:4]
            if len(xy) == 2:
                if xy[0] != ".":
                    staged += 1
                if xy[1] != ".":
                    unstaged += 1
    branch = oid[:7] if head == "(detached)" and oid else head
    changed = staged + unstaged + untracked
    return {
        "branch": branch,
        "ahead": ahead,
        "behind": behind,
        "changed": changed,
        "staged": staged,
        "unstaged": unstaged,
        "untracked": untracked,
    }


def get_git_status(cwd: str | None, ttl_sec: float = 3.0, use_disk_cache: bool = True) -> dict[str, Any] | None:
    if not cwd or not os.path.isdir(cwd):
        return None
    now = time.time()

    mem = _GIT_MEM_CACHE.get(cwd)
    if mem and (now - mem[0]) < ttl_sec:
        return mem[1]

    cache_file: Path | None = None
    if use_disk_cache:
        h = hashlib.sha1(cwd.encode("utf-8", errors="ignore")).hexdigest()[:12]
        cache_file = ensure_state_dir() / f"git-{h}.json"
        try:
            if cache_file.exists():
                cached = json.loads(cache_file.read_text(encoding="utf-8"))
                if (now - float(cached.get("ts", 0))) < ttl_sec:
                    info = cached.get("info")
                    _GIT_MEM_CACHE[cwd] = (now, info)
                    return info
        except Exception:
            pass

    info: dict[str, Any] | None = None
    try:
        proc = subprocess.run(
            ["git", "--no-optional-locks", "status", "--porcelain=2", "--branch"],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=1.2,
        )
        if proc.returncode == 0:
            info = parse_git_porcelain_v2(proc.stdout)
    except Exception:
        info = None

    _GIT_MEM_CACHE[cwd] = (now, info)
    if cache_file is not None:
        try:
            tmp = cache_file.with_suffix(".tmp")
            tmp.write_text(json.dumps({"ts": now, "info": info}), encoding="utf-8")
            tmp.replace(cache_file)
        except Exception:
            pass
    return info


def basename_clean(path: str | None) -> str:
    if not path:
        return ""
    p = path.rstrip("/")
    if not p:
        return "/"
    return os.path.basename(p)


ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*m")


def display_width(text: str) -> int:
    """Compute approximate terminal column width, stripping ANSI codes and counting wide glyphs."""
    plain = ANSI_ESCAPE_RE.sub("", text)
    width = 0
    for ch in plain:
        if unicodedata.combining(ch):
            continue
        eaw = unicodedata.east_asian_width(ch)
        width += 2 if eaw in ("W", "F") else 1
    return width


def detect_terminal_width(payload_width: Any = None, default: int = 110) -> int:
    """Detect terminal width from payload, $COLUMNS, /dev/tty ioctl, or fallback default."""
    if payload_width is not None:
        try:
            w = int(payload_width)
            if 20 <= w <= 500:
                return w
        except (TypeError, ValueError):
            pass

    env_cols = os.environ.get("COLUMNS")
    if env_cols:
        try:
            w = int(env_cols)
            if 20 <= w <= 500:
                return w
        except (TypeError, ValueError):
            pass

    # Query controlling terminal directly even when stdin/stdout are pipes
    try:
        import fcntl
        import termios

        fd = os.open("/dev/tty", os.O_RDONLY)
        try:
            packed = fcntl.ioctl(fd, termios.TIOCGWINSZ, b"\x00" * 8)
            _rows, cols, _xp, _yp = struct.unpack("HHHH", packed)
            if 20 <= cols <= 500:
                return cols
        finally:
            os.close(fd)
    except Exception:
        pass

    try:
        cols = shutil.get_terminal_size(fallback=(0, 0)).columns
        if 20 <= cols <= 500:
            return cols
    except Exception:
        pass

    return default


def compact_model_name(label: str) -> str:
    """Shorten model display name for ultra-narrow mobile screens."""
    s = label.strip()
    s = re.sub(r"^Gemini\s+(\d+(?:\.\d+)?)\s+", r"G\1 ", s, flags=re.I)
    s = re.sub(r"^GPT-(\d+(?:\.\d+)?)\s+", r"\1 ", s, flags=re.I)
    s = re.sub(r"^Claude\s+", "", s, flags=re.I)
    return s


def join_fitting(segments: list[str], sep: str, max_width: int) -> str:
    """Join segments in priority order, dropping lowest-priority trailing segments if width overflows."""
    if not segments:
        return ""
    sep_w = display_width(sep)
    kept: list[str] = []
    used = 0
    for seg in segments:
        if not seg:
            continue
        seg_w = display_width(seg)
        needed = seg_w if not kept else (sep_w + seg_w)
        if kept and (used + needed) > max_width:
            continue
        kept.append(seg)
        used += needed
    return sep.join(kept)


def load_json_state(name: str) -> dict[str, Any]:
    path = ensure_state_dir() / f"{name}.json"
    try:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        pass
    return {}


def save_json_state(name: str, data: dict[str, Any]) -> None:
    path = ensure_state_dir() / f"{name}.json"
    try:
        tmp = path.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except Exception:
        pass


def update_speed_tracker(
    state: dict[str, Any],
    *,
    now: float,
    is_active: bool,
    total_output_tokens: int,
    min_tokens: int = 30,
    min_decode_sec: float = 0.25,
) -> dict[str, Any]:
    """
    Incremental live speed & TTFT tracker across frequent statusline snapshots.

    Tracks:
    - session_start_ts: first seen timestamp of the session
    - active_start_ts: timestamp when agent entered working/thinking state
    - first_tok_ts: first timestamp when output_tokens grew during current active burst
    - last_tok_ts: last timestamp when output_tokens grew
    - last_out: last observed cumulative output_tokens
    - burst_start_out: output_tokens at start of current burst
    - last_tps: most recent measurable step/turn tok/s
    - avg_output_tokens & avg_decode_sec: cumulative measurable output / decode duration
    - last_ttft_ms: most recent observed TTFT in milliseconds
    """
    if "session_start_ts" not in state:
        state["session_start_ts"] = now
    if "last_out" not in state:
        state["last_out"] = total_output_tokens
        state["was_active"] = is_active
        state["active_start_ts"] = now if is_active else None
        state["first_tok_ts"] = None
        state["last_tok_ts"] = None
        state["burst_start_out"] = total_output_tokens
        state.setdefault("last_tps", None)
        state.setdefault("avg_output_tokens", 0)
        state.setdefault("avg_decode_sec", 0.0)
        state.setdefault("last_ttft_ms", None)
        return state

    prev_active = bool(state.get("was_active", False))
    prev_out = int(state.get("last_out", 0))

    # Reset if tokens went backwards (new/cleared conversation reusing slot)
    if total_output_tokens < prev_out:
        state["last_out"] = total_output_tokens
        state["burst_start_out"] = total_output_tokens
        state["active_start_ts"] = now if is_active else None
        state["first_tok_ts"] = None
        state["last_tok_ts"] = None
        state["last_tps"] = None
        state["avg_output_tokens"] = 0
        state["avg_decode_sec"] = 0.0
        state["last_ttft_ms"] = None
        state["was_active"] = is_active
        return state

    # Entering active state from idle
    if is_active and not prev_active:
        state["active_start_ts"] = now
        state["first_tok_ts"] = None
        state["last_tok_ts"] = None
        state["burst_start_out"] = total_output_tokens

    delta_out = total_output_tokens - prev_out
    if delta_out > 0:
        active_start = state.get("active_start_ts")
        first_tok = state.get("first_tok_ts")
        last_tok = state.get("last_tok_ts")

        if first_tok is None:
            # First token arrival in this turn/burst
            if active_start is not None:
                ttft_s = max(0.0, now - float(active_start))
                if 0.05 <= ttft_s <= 120.0:
                    state["last_ttft_ms"] = round(ttft_s * 1000.0)
                # If tokens arrived in one step-completion jump (common in Codex/AGY),
                # measure step throughput against active_start when delta is substantial
                if delta_out >= min_tokens and ttft_s >= min_decode_sec:
                    tps = delta_out / ttft_s
                    if 1.0 <= tps <= 1500.0:
                        state["last_tps"] = round(tps, 1)
                        state["avg_output_tokens"] = int(state.get("avg_output_tokens", 0)) + delta_out
                        state["avg_decode_sec"] = float(state.get("avg_decode_sec", 0.0)) + ttft_s
            state["first_tok_ts"] = now
            state["last_tok_ts"] = now
            state["burst_start_out"] = prev_out
        else:
            # Subsequent token update inside the same turn
            ref_t = float(last_tok) if last_tok is not None else float(first_tok)
            step_dt = now - ref_t
            if delta_out >= min_tokens and step_dt >= min_decode_sec:
                tps = delta_out / step_dt
                if 1.0 <= tps <= 1500.0:
                    state["last_tps"] = round(tps, 1)
                    state["avg_output_tokens"] = int(state.get("avg_output_tokens", 0)) + delta_out
                    state["avg_decode_sec"] = float(state.get("avg_decode_sec", 0.0)) + step_dt
            state["last_tok_ts"] = now

    # Leaving active state -> finalize burst if we streamed over a window
    if prev_active and not is_active:
        state["active_start_ts"] = None
        state["first_tok_ts"] = None
        state["last_tok_ts"] = None

    state["last_out"] = total_output_tokens
    state["was_active"] = is_active
    return state


def get_avg_tps(state: dict[str, Any]) -> int | None:
    sec = float(state.get("avg_decode_sec", 0.0))
    toks = int(state.get("avg_output_tokens", 0))
    if sec >= 0.25 and toks >= 30:
        return int(round(toks / sec))
    return None
