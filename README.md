# Claude Code Usage Monitor

A macOS menu bar app that shows your Claude Code usage limits — the same data you see when you type `/usage` in Claude Code.

![Menu bar shows a compact progress bar with your highest utilization percentage. Click to see the full breakdown.](https://img.shields.io/badge/macOS-menu_bar-blue)

## What it shows

**Menu bar**: A compact progress bar with your highest utilization percentage (e.g. `█░░░░░░░ 14%`)

**Click to expand**:
- **Current session** — 5-hour rolling window utilization + reset time
- **Current week (all models)** — 7-day utilization + reset date
- **Current week (model-scoped)** — the premium-model weekly cap (e.g. `Fable`), read from the `weekly_scoped` entry of the API's `limits` array
- **Subscription** — plan name plus the next renewal date and days left (e.g. `Max 20x · продление 19 авг (11 дн)`), from `/api/oauth/profile`. The API exposes no end date, only `subscription_created_at`, so the renewal is the monthly anniversary of that date (Stripe-style: a 31st anchor clamps to Feb 28 but returns to the 31st in March). During a Claude Code trial the real `claude_code_trial_ends_at` is shown instead, and a non-`active` subscription status is flagged with `⚠`.

Auto-refreshes usage every ~3–10 minutes (the endpoint rate-limits); the reset countdown ticks locally every 60 seconds.

## Requirements

- macOS
- Python 3.10+
- [Claude Code](https://claude.ai/code) with an active subscription (Pro or Max)
- Must be logged in to Claude Code (credentials stored in macOS Keychain)

## Install

```bash
git clone https://github.com/jonoroboto/claude-usage-menubar.git
cd claude-usage-menubar

python3 -m venv .venv
.venv/bin/pip install rumps
```

## Run

```bash
.venv/bin/python claude_usage.py
```

## Run on login (launchd)

Create `~/Library/LaunchAgents/com.claude-usage.plist`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.claude-usage</string>
    <key>ProgramArguments</key>
    <array>
        <string>/full/path/to/claude-usage-menubar/.venv/bin/python</string>
        <string>/full/path/to/claude-usage-menubar/claude_usage.py</string>
    </array>
    <key>RunAtLoad</key>
    <true/>
    <key>StandardOutPath</key>
    <string>/tmp/claude-usage.log</string>
    <key>StandardErrorPath</key>
    <string>/tmp/claude-usage.err</string>
</dict>
</plist>
```

Then:

```bash
launchctl load ~/Library/LaunchAgents/com.claude-usage.plist
```

## How it works

1. Reads your Claude Code OAuth token from the macOS Keychain (the same credentials Claude Code stores when you log in)
2. Calls the Anthropic usage API (`/api/oauth/usage`) — the same endpoint that powers `/usage` in Claude Code — and `/api/oauth/profile` for the plan and subscription dates (cached 6 h, since that data changes at most monthly)
3. Displays the utilization percentages and reset times in the menu bar
4. Keeps showing the last known numbers when a call fails (the endpoint 429s easily), stamped with their age and the error, instead of blanking the panel

No API keys or secrets are stored in the code. Authentication piggybacks on your existing Claude Code login.

## License

MIT
