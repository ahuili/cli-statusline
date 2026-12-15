# cli-statusline

Unified, zero-dependency 2-row status line for **Antigravity CLI (`agy`)**, **Codex CLI (`codex`)**, and **Claude Code (`claude`)**.

Designed for both **desktop** and **mobile/narrow terminals**, with **Light + Dark theme safety** and **speed/latency-first** layout priority.

---

## Preview

### Desktop (Wide)
```text
# Antigravity CLI
✦ Gemini 4 Neon high   reach ⎇next ●12 ⇡1   ctx ▰▰▱▱▱▱▱▱▱▱ 18% 192k/1M   ◷ 94% 3h
↑ 192k in  ↓ 1.4k out   cache 94%   $0.42   110 tok/s avg 124   TTFT 474ms

# Codex CLI
✦ GPT-6.3 Astra high [fast]   reach ⎇next ●12   ctx ▰▰▱▱▱▱▱▱▱▱ 16% 44k/272k   5h 82% (2h29m) · 7d 68%
↑ 1.2M in  ↓ 35k out   cache 92%   ~$1.04   251 tok/s avg 251   TTFT 478ms

# Claude Code
✦ Opus 5.5 high   reach ⎇next ●12   ctx ▰▰▱▱▱▱▱▱▱▱ 16% 165k/1M   5h 82% (2h29m)  7d 68%   +84/-12
↑ 1.62M in  ↓ 14k out   cache 98%   $1.28   123 tok/s avg 123   TTFT 480ms
```

### Mobile / Narrow Split (< 96 cols)
On narrow/mobile screens, `in / out` tokens are automatically hidden so `cache`, `$cost`, `tok/s`, and `TTFT` all stay cleanly visible on a single line with zero abbreviations:
```text
# Antigravity CLI (48 cols — Mobile Portrait)
✦ Gemini 4 Neon high  ctx ▰▱▱▱▱▱ 18%  ◷ 94%
cache 94%  $0.42  110 tok/s  TTFT 474ms

# Claude Code (48 cols — Mobile Portrait)
✦ Opus 5.5 high  ctx ▰▱▱▱▱▱ 16%  5h 82%
cache 98%  $1.28  124 tok/s  TTFT 480ms
```

---

## Highlights

- **Natural Rhythm & Mobile-Friendly**: Desktop shows `↑ in ↓ out → cache % → $cost → tok/s → TTFT` (aligned neatly with Row 1); narrow/mobile screens (`< 96` cols) automatically hide `in / out` so `cache %`, `$cost`, `tok/s`, and `TTFT` fit cleanly without abbreviations (or set `CLI_STATUSLINE_HIDE_IO=1` to hide `in / out` everywhere).
- **Light & Dark Theme Safe**: Uses terminal ANSI 16 semantic colors (for `agy` & `claude`) and Codex's native theme color tokens (`status-model`, `status-path`, `status-branch`, `status-metadata`) — always crisp whether your terminal is light by day or dark by night.
- **API-Equivalent Cost + Editable Pricing**: Prefers native cost reported by the CLI; for subscription / local gateway sessions without reported cost, estimates API-equivalent spend from [`pricing.json`](./pricing.json) (prefixed with `~$`). Local MLX/Ollama models default to `$0.00`.
- **Quota & Rate-Limit Countdowns**: Shows remaining quota + reset countdown (`◷ 94% 3h` in Antigravity; `5h / 7d` windows in Codex & Claude Code).
- **Orca-Friendly**: Claude Code's `claude/statusline.py` automatically forwards stdin in the background to `~/.orca/agent-hooks/claude-statusline.sh` when running inside Orca, preserving Orca's rate-limit telemetry.
- **Zero Dependencies**: Pure Python 3 standard library (`python3 >= 3.9`).

---

## Quick Install

### One-line install (auto-detects installed CLIs)
```bash
curl -fsSL https://raw.githubusercontent.com/ahuili/cli-statusline/main/install.sh | bash
```

Pass flags after `--` to target specific CLIs:
```bash
# Install for all three CLIs
curl -fsSL https://raw.githubusercontent.com/ahuili/cli-statusline/main/install.sh | bash -s -- --all

# Or pick specific ones
curl -fsSL https://raw.githubusercontent.com/ahuili/cli-statusline/main/install.sh | bash -s -- --agy --codex
```

### Install from a local clone
```bash
git clone https://github.com/ahuili/cli-statusline.git
cd cli-statusline
./install.sh              # auto-detect installed CLIs
./install.sh --all        # install for agy + codex + claude
./install.sh --claude     # install only for Claude Code
./install.sh --preview    # preview Desktop & Mobile layouts in your terminal
./install.sh --status     # check installation state
./install.sh --uninstall  # cleanly revert config changes
```

---

## Post-Install Notes

- **Antigravity CLI (`agy`)**: Restart `agy` to activate. Toggle anytime inside the TUI via `/statusline`.
- **Codex CLI (`codex >= 0.171`)**: Restart `codex`. The installer registers the `cli-statusline` MCP server, enables `[features] tui_extensions_statusline = true`, and selects `[tui.status_line_provider]`. If needed, run `/statusline` → **Choose a status line provider** → **CLI Statusline (Usage · Cost · Speed)**.
- **Claude Code (`claude`)**: Restart `claude`. If you previously enabled a separate statusline plugin (such as `statusline@kadaliao`), disable it in Claude Code to avoid showing two status bars at once.

---

## Customization

- **Model pricing**: Edit [`pricing.json`](./pricing.json) (USD per 1M tokens). Changes take effect immediately on the next tick.
- **Hide `in/out` tokens globally**: Export `CLI_STATUSLINE_HIDE_IO=1` in your shell profile.

---

## Structure

```text
cli-statusline/
├── install.sh              # One-line remote & local installer
├── install.py              # Zero-dependency CLI config manager + preview tool
├── pricing.json            # Editable API list-price table (USD / 1M tokens)
├── core/
│   └── common.py           # Shared formatting, git cache, width fitter, speed/TTFT tracker
├── agy/
│   └── statusline.py       # Antigravity CLI custom statusLine script
├── codex/
│   └── statusline_mcp.py   # Codex CLI MCP statusline provider (stdio JSON-RPC)
├── claude/
│   └── statusline.py       # Claude Code native statusLine script (with Orca chaining)
└── tests/
    └── test_statuslines.py # Unit, mobile-width, and MCP protocol verification suite
```

## Testing

```bash
python3 tests/test_statuslines.py
```

## License

MIT
