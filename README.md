# DeskGlide

**Free, open-source, paywall-free voice-controlled Windows desktop AI agent.**

Built from scratch in Python + Microsoft Edge WebView2 (`pywebview`) + native Win32/COM APIs. No license keys, no subscriptions, no telemetry, and no paywall.

## Features

- **Talk or type:** Hold **Ctrl+Space** to speak (or type directly in the floating HUD) and DeskGlide reads your screen and executes the steps.
- **Native Windows UI Automation + Vision:** Combines real `IUIAutomation` control trees with high-DPI `mss` screenshots so it clicks real buttons instead of guessing.
- **Gliding Click-Through Overlay:** Draws pulsing click rings and annotation boxes on a transparent layer that is **hidden when idle** (no GPU haze) and **excluded from screenshots** (`WDA_EXCLUDEFROMCAPTURE`).
- **Bring Your Own AI (11 presets):**
  - Free **Google Gemini** key (`gemini-2.5-flash`)
