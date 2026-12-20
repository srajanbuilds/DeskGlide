# DeskGlide

**Free, open-source, paywall-free voice-controlled Windows desktop AI agent.**

Built from scratch in Python + Microsoft Edge WebView2 (`pywebview`) + native Win32/COM APIs. No license keys, no subscriptions, no telemetry, and no paywall.

## Features

- **Talk or type:** Hold **Ctrl+Space** to speak (or type directly in the floating HUD) and DeskGlide reads your screen and executes the steps.
- **Native Windows UI Automation + Vision:** Combines real `IUIAutomation` control trees with high-DPI `mss` screenshots so it clicks real buttons instead of guessing.
- **Gliding Click-Through Overlay:** Draws pulsing click rings and annotation boxes on a transparent layer that is **hidden when idle** (no GPU haze) and **excluded from screenshots** (`WDA_EXCLUDEFROMCAPTURE`).
- **Bring Your Own AI (11 presets):**
  - Free **Google Gemini** key (`gemini-2.5-flash`)
  - **OpenAI**, **Anthropic Claude**, **xAI Grok**, **OpenRouter**, **Groq**, **Mistral**, **DeepSeek**
  - Local **Ollama** (`http://127.0.0.1:11434/v1`) and **LM Studio** (`http://127.0.0.1:1234/v1`) — 100% offline with zero data leaving your PC
  - Any custom OpenAI-compatible API
- **Voice & Live Mode:**
  - Push-to-talk via cloud STT (Gemini / OpenAI / Groq) or a local Whisper server (`http://127.0.0.1:8178/v1`)
  - **Gemini Live** bidirectional WebSocket mode (streams mic + screen frames)
  - English, Hindi, and Hinglish support
  - Built-in Windows TTS (`System.Speech`) replies
- **Safety & Privacy Guardrails:**
  - **Esc×2** emergency stop; moving the mouse pauses execution
  - Blocks typing into password fields, credit-card numbers (Luhn-checked), CAPTCHAs, and elevated Admin windows
  - Confirmation modal before risky actions (send, delete, pay, shutdown, etc.)
  - **Share one app only** and **off-limits app blocklist** (blacked out in screenshots)
  - API keys stored in **Windows Credential Manager** (`keyring`), never plaintext files
