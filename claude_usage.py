#!/usr/bin/env python3
"""Claude Code Usage Monitor — macOS menu bar app.

Fetches usage data from the Anthropic API (same as /usage in Claude Code)
and displays progress bars in the macOS menu bar.
"""

import json
import subprocess
import urllib.request
import urllib.error
from datetime import datetime, timezone
from pathlib import Path

import rumps

KEYCHAIN_SERVICE = "Claude Code-credentials"
API_BASE = "https://api.anthropic.com"
USAGE_ENDPOINT = f"{API_BASE}/api/oauth/usage"
TOKEN_ENDPOINT = "https://platform.claude.com/v1/oauth/token"
CLIENT_ID = "9d1c250a-e61b-44d9-88ed-5944d1962f5e"
BETA_HEADER = "oauth-2025-04-20"

# Progress bar rendering
BAR_WIDTH = 25
BAR_FILL = "█"
BAR_EMPTY = "░"


def get_keychain_account():
    """Get the account name from keychain entry."""
    try:
        result = subprocess.run(
            ["security", "find-generic-password", "-s", KEYCHAIN_SERVICE],
            capture_output=True, text=True,
        )
        for line in result.stdout.splitlines():
            if '"acct"' in line:
                # Extract value between quotes after the =
                parts = line.split('=', 1)
                if len(parts) > 1:
                    return parts[1].strip().strip('"')
    except Exception:
        pass
    return None


def read_credentials():
    """Read OAuth credentials from the macOS keychain."""
    account = get_keychain_account()
    if not account:
        return None
    try:
        result = subprocess.run(
            ["security", "find-generic-password",
             "-s", KEYCHAIN_SERVICE, "-a", account, "-w"],
            capture_output=True, text=True,
        )
        if result.returncode == 0:
            return json.loads(result.stdout.strip())
        return None
    except (json.JSONDecodeError, Exception):
        return None


def refresh_token(creds):
    """Refresh the OAuth access token."""
    oauth = creds.get("claudeAiOauth", {})
    refresh_tok = oauth.get("refreshToken")
    if not refresh_tok:
        return None

    body = json.dumps({
        "grant_type": "refresh_token",
        "refresh_token": refresh_tok,
        "client_id": CLIENT_ID,
    }).encode()

    req = urllib.request.Request(
        TOKEN_ENDPOINT,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read())
            return data.get("access_token")
    except Exception:
        return None


def get_access_token():
    """Get a valid access token, refreshing if needed."""
    creds = read_credentials()
    if not creds:
        return None

    oauth = creds.get("claudeAiOauth", {})
    token = oauth.get("accessToken")
    expires_at = oauth.get("expiresAt", 0)

    # Check if token is still valid (with 60s buffer)
    now_ms = datetime.now(timezone.utc).timestamp() * 1000
    if expires_at > now_ms + 60_000:
        return token

    # Try refreshing
    new_token = refresh_token(creds)
    return new_token or token


def fetch_usage():
    """Fetch usage data from the Anthropic API."""
    token = get_access_token()
    if not token:
        return None

    req = urllib.request.Request(
        USAGE_ENDPOINT,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "anthropic-beta": BETA_HEADER,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError:
        return None
    except Exception:
        return None


def progress_bar(pct, width=BAR_WIDTH):
    """Render a text progress bar."""
    pct = max(0, min(100, pct))
    filled = int(width * pct / 100)
    return BAR_FILL * filled + BAR_EMPTY * (width - filled)


def fmt_reset_time(resets_at, show_time=True):
    """Format reset time for display."""
    if not resets_at:
        return ""
    try:
        reset = datetime.fromisoformat(resets_at)
        local = reset.astimezone()
        tz_name = local.strftime("%Z")
        now = datetime.now(timezone.utc).astimezone()

        if local.date() == now.date():
            if show_time:
                return f"Resets {local.strftime('%-I%p').lower()} ({tz_name})"
            return f"Resets today ({tz_name})"
        elif (local.date() - now.date()).days == 1:
            if show_time:
                return f"Resets tomorrow {local.strftime('%-I%p').lower()} ({tz_name})"
            return f"Resets tomorrow ({tz_name})"
        else:
            if show_time:
                return f"Resets {local.strftime('%b %-d')} at {local.strftime('%-I%p').lower()} ({tz_name})"
            return f"Resets {local.strftime('%b %-d')} ({tz_name})"
    except Exception:
        return ""


def fmt_time_left(resets_at, with_days=False):
    """Countdown to reset, e.g. '2h 15m left (3am)' or '1d 16h left (...)'."""
    if not resets_at:
        return "—"
    try:
        reset = datetime.fromisoformat(resets_at)
        now = datetime.now(timezone.utc)
        secs = int((reset - now).total_seconds())
        clock = reset.astimezone().strftime("%-I:%M%p").lower()
        if secs <= 0:
            return f"now ({clock})"
        h, rem = divmod(secs, 3600)
        m = rem // 60
        if with_days and h >= 24:
            d, h = divmod(h, 24)
            left = f"{d}d {h}h"
        else:
            left = f"{h}h {m}m" if h else f"{m}m"
        return f"{left} left ({clock})"
    except Exception:
        return "—"


def highest_utilization(usage):
    """Get the highest utilization percentage from usage data."""
    if not usage:
        return 0
    vals = []
    for key in ("five_hour", "seven_day", "seven_day_sonnet"):
        limit = usage.get(key)
        if limit and limit.get("utilization") is not None:
            vals.append(limit["utilization"])
    return max(vals) if vals else 0


def compact_bar(pct, width=10):
    """Short progress bar for the menu bar title."""
    pct = max(0, min(100, pct))
    filled = int(width * pct / 100)
    return BAR_FILL * filled + BAR_EMPTY * (width - filled)


class ClaudeUsageApp(rumps.App):
    def __init__(self):
        super().__init__("⌘", quit_button=None)

        # Build menu structure — session + weekly bars, then Quit
        self.menu = [
            rumps.MenuItem("session_bar", callback=None),
            rumps.MenuItem("session_reset", callback=None),
            None,
            rumps.MenuItem("week_bar", callback=None),
            rumps.MenuItem("week_reset", callback=None),
            None,
            rumps.MenuItem("Quit", callback=rumps.quit_application),
        ]

        self._usage = None
        self._last_error = None

        # Adaptive polling: 180s until first success, then 600s steady.
        # The /api/oauth/usage endpoint rate-limits aggressively (shared with
        # Claude Code itself), so poll gently to avoid tripping a sticky 429.
        # Timer must exist before the first refresh() — refresh() reads it.
        self.timer = rumps.Timer(self.refresh, 180)
        self.refresh(None)
        self.timer.start()

        # Local countdown ticker — recomputes "time left" from cached data
        # every 60s with NO API call, so it stays minute-fresh without
        # tripping the usage-endpoint rate limit.
        self.tick = rumps.Timer(lambda _: self.update_display(), 60)
        self.tick.start()

    def manual_refresh(self, sender):
        self.refresh(sender)

    def refresh(self, sender):
        usage = fetch_usage()
        if usage:
            self._usage = usage
            self._last_error = None
            # Got data — settle into slow polling to avoid rate limits
            if self.timer.interval < 600:
                self.timer.stop()
                self.timer.interval = 600
                self.timer.start()
        elif self._usage is None:
            self._last_error = "Could not fetch usage"

        self.update_display()

    def update_display(self):
        usage = self._usage

        if not usage:
            # No successful fetch yet (e.g. rate-limited on startup); keep waiting
            self.title = "⌘ …"
            return

        # Menu bar: current session (5-hour window) usage
        five = usage.get("five_hour")
        if five and five.get("utilization") is not None:
            pct = five["utilization"]
            self.title = f"{compact_bar(pct, 8)} {int(pct)}%"
            self.menu["session_bar"].title = f"Session  {progress_bar(pct)} {int(pct)}%"
            self.menu["session_reset"].title = f"   ↻ {fmt_time_left(five.get('resets_at'))}"
        else:
            self.title = "⌘ ?"
            self.menu["session_bar"].title = "Session  No data"
            self.menu["session_reset"].title = ""

        # Weekly (all models)
        week = usage.get("seven_day")
        if week and week.get("utilization") is not None:
            wpct = week["utilization"]
            self.menu["week_bar"].title = f"Week     {progress_bar(wpct)} {int(wpct)}%"
            self.menu["week_reset"].title = f"   ↻ {fmt_time_left(week.get('resets_at'), with_days=True)}"
        else:
            self.menu["week_bar"].title = "Week     No data"
            self.menu["week_reset"].title = ""


if __name__ == "__main__":
    ClaudeUsageApp().run()
