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

        # Build menu structure
        self.menu = [
            rumps.MenuItem("session_header", callback=None),
            rumps.MenuItem("session_bar", callback=None),
            rumps.MenuItem("session_reset", callback=None),
            None,
            rumps.MenuItem("week_header", callback=None),
            rumps.MenuItem("week_bar", callback=None),
            rumps.MenuItem("week_reset", callback=None),
            None,
            rumps.MenuItem("sonnet_header", callback=None),
            rumps.MenuItem("sonnet_bar", callback=None),
            rumps.MenuItem("sonnet_reset", callback=None),
            None,
            rumps.MenuItem("extra_header", callback=None),
            rumps.MenuItem("extra_bar", callback=None),
            rumps.MenuItem("extra_detail", callback=None),
            None,
            rumps.MenuItem("status_line", callback=None),
            None,
            rumps.MenuItem("Refresh", callback=self.manual_refresh),
            rumps.MenuItem("Quit", callback=rumps.quit_application),
        ]

        self._usage = None
        self._last_error = None
        self.refresh(None)

        # Auto-refresh every 60 seconds
        self.timer = rumps.Timer(self.refresh, 60)
        self.timer.start()

    def manual_refresh(self, sender):
        self.refresh(sender)

    def refresh(self, sender):
        usage = fetch_usage()
        if usage:
            self._usage = usage
            self._last_error = None
        elif self._usage is None:
            self._last_error = "Could not fetch usage"

        self.update_display()

    def update_display(self):
        usage = self._usage

        if not usage:
            self.title = "⌘ ?"
            self.menu["status_line"].title = self._last_error or "No data"
            return

        # Menu bar: show highest utilization with compact bar
        top_pct = highest_utilization(usage)
        self.title = f"{compact_bar(top_pct, 8)} {int(top_pct)}%"

        # Current session (5-hour window)
        five = usage.get("five_hour")
        if five and five.get("utilization") is not None:
            pct = five["utilization"]
            self.menu["session_header"].title = f"Current session"
            self.menu["session_bar"].title = f"  {progress_bar(pct)} {int(pct)}%"
            self.menu["session_reset"].title = f"  {fmt_reset_time(five.get('resets_at'))}"
        else:
            self.menu["session_header"].title = "Current session"
            self.menu["session_bar"].title = "  No limit data"
            self.menu["session_reset"].title = ""

        # Current week (all models)
        week = usage.get("seven_day")
        if week and week.get("utilization") is not None:
            pct = week["utilization"]
            self.menu["week_header"].title = f"Current week (all models)"
            self.menu["week_bar"].title = f"  {progress_bar(pct)} {int(pct)}%"
            self.menu["week_reset"].title = f"  {fmt_reset_time(week.get('resets_at'))}"
        else:
            self.menu["week_header"].title = "Current week (all models)"
            self.menu["week_bar"].title = "  No limit data"
            self.menu["week_reset"].title = ""

        # Current week (Sonnet only)
        sonnet = usage.get("seven_day_sonnet")
        if sonnet and sonnet.get("utilization") is not None:
            pct = sonnet["utilization"]
            self.menu["sonnet_header"].title = f"Current week (Sonnet only)"
            self.menu["sonnet_bar"].title = f"  {progress_bar(pct)} {int(pct)}%"
            reset = fmt_reset_time(sonnet.get("resets_at"))
            self.menu["sonnet_reset"].title = f"  {reset}" if reset else ""
        else:
            self.menu["sonnet_header"].title = "Current week (Sonnet only)"
            self.menu["sonnet_bar"].title = "  No limit data"
            self.menu["sonnet_reset"].title = ""

        # Extra usage
        extra = usage.get("extra_usage")
        if extra and extra.get("is_enabled"):
            if extra.get("monthly_limit") is not None and extra.get("utilization") is not None:
                pct = extra["utilization"]
                used = extra.get("used_credits", 0) / 100
                limit = extra["monthly_limit"] / 100
                self.menu["extra_header"].title = "Extra usage"
                self.menu["extra_bar"].title = f"  {progress_bar(pct)} {int(pct)}%"
                # Calculate reset (first of next month)
                now = datetime.now(timezone.utc)
                if now.month == 12:
                    reset_date = now.replace(year=now.year + 1, month=1, day=1)
                else:
                    reset_date = now.replace(month=now.month + 1, day=1)
                reset_str = fmt_reset_time(reset_date.isoformat(), show_time=False)
                self.menu["extra_detail"].title = f"  ${used:.2f} / ${limit:.2f} spent  ·  {reset_str}"
            elif extra.get("monthly_limit") is None:
                self.menu["extra_header"].title = "Extra usage"
                self.menu["extra_bar"].title = "  Unlimited"
                self.menu["extra_detail"].title = ""
            else:
                self.menu["extra_header"].title = "Extra usage"
                self.menu["extra_bar"].title = ""
                self.menu["extra_detail"].title = ""
        else:
            self.menu["extra_header"].title = "Extra usage"
            self.menu["extra_bar"].title = "  Not enabled"
            self.menu["extra_detail"].title = ""

        # Status line
        now = datetime.now()
        self.menu["status_line"].title = f"Updated {now.strftime('%-I:%M%p').lower()}"


if __name__ == "__main__":
    ClaudeUsageApp().run()
