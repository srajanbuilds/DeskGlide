# DeskGlide

**Free, open-source, paywall-free voice-controlled Windows desktop AI agent.**

Built from scratch in Python + Microsoft Edge WebView2 (`pywebview`) + native Win32/COM APIs. No license keys, no subscriptions, no telemetry, and no paywall.

## Features

- **Talk or type:** Hold **Ctrl+Space** to speak (or type directly in the floating HUD) and DeskGlide reads your screen and executes the steps.
- **Native Windows UI Automation + Vision:** Combines real `IUIAutomation` control trees with high-DPI `mss` screenshots so it clicks real buttons instead of guessing.
- **Gliding Click-Through Overlay:** Draws pulsing click rings and annotation boxes on a transparent layer that is **hidden when idle** (no GPU haze) and **excluded from screenshots** (`WDA_EXCLUDEFROMCAPTURE`).
- **Bring Your Own AI (12 presets):**
  - **Sarvam AI** (`/v2` open-weight & Indian-language models: `gemma4`, `qwen38-27b`, `deepseekv4.1-flash-1214`, `glm5.3-flash`, `sarvam-105b`)
  - Free **Google Gemini** key (`gemini-2.5-flash`)
  - **OpenAI**, **Anthropic Claude**, **xAI Grok**, **OpenRouter**, **Groq**, **Mistral**, **DeepSeek**
  - Local **Ollama** (`http://127.0.0.1:11434/v1`) and **LM Studio** (`http://127.0.0.1:1234/v1`) — 100% offline with zero data leaving your PC
  - Any custom OpenAI-compatible API
- **Voice & Live Mode:**
  - Push-to-talk via **Sarvam Saaras v4** (`saaras:v4`, including Hinglish `codemix`), Gemini / OpenAI / Groq, or a local Whisper server (`http://127.0.0.1:8178/v1`)
  - **Gemini Live** bidirectional WebSocket mode (streams mic + screen frames)
  - English, Hindi, and Hinglish support
  - **Sarvam Bulbul TTS** (`bulbul:v4-flash`) when Sarvam is active, plus built-in Windows TTS (`System.Speech`) replies
- **Safety & Privacy Guardrails:**
  - **Esc×2** emergency stop; moving the mouse pauses execution
  - Blocks typing into password fields, credit-card numbers (Luhn-checked), CAPTCHAs, and elevated Admin windows
  - Confirmation modal before risky actions (send, delete, pay, shutdown, etc.)
  - **Share one app only** and **off-limits app blocklist** (blacked out in screenshots)
  - API keys stored in **Windows Credential Manager** (`keyring`), never plaintext files
  - History & memory stored locally in `%USERPROFILE%\.deskglide` (screenshots are never saved)
- **Built-in MCP Server:** Connect Claude Code, Cursor, or Codex over stdio (`python -m deskglide --mcp`) or loopback HTTP (`127.0.0.1` + Bearer token + Origin rejection).
- **Smart Skills:**
  - **Chess mode:** `"play chess and win"`, `"play this game"`, `"knight to f3"`, `"castle"` — reads move lists via UIA or vision, enforces 100% legal moves with `python-chess`, uses a fast built-in alpha-beta engine (or **Stockfish** automatically if installed), waits for opponent replies, and verifies every move on screen.
  - **Calculator fast-path:** `"12 percent of 250"`, `"52 plus 96"` — computes and types directly into Calculator in one shot.
  - Pre-click UI element re-verification, replace-on-type, and loop prevention.
- **Offline Demo Mode:** Test the overlay and agent pipeline without any API key.

## Quick Start

1. Double-click `launch_deskglide.bat` (or run `python -m deskglide` inside this folder).
2. Click **Demo** to test immediately without an API key.
3. Open **Settings**, paste a free [Google Gemini key](https://aistudio.google.com/apikey) (or choose **Ollama** for fully offline use), and click **Save**.

## CLI & MCP Usage

```powershell
# Launch the floating HUD app
python -m deskglide

# Run offline demo headlessly
python -m deskglide --demo

# Run a single command from CLI
python -m deskglide --run "calculate 12 percent of 250"

# Start MCP server over stdio (for Claude Code / Cursor / Codex)
python -m deskglide --mcp

# Start MCP server over loopback HTTP (prints Bearer token)
python -m deskglide --mcp-http --port 47821
```

## Run Tests

```powershell
python -m pytest -v
```

## License

MIT — free to use, modify, and share.
