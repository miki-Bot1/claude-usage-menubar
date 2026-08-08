#!/usr/bin/env python3
"""Claude Code Usage Monitor — macOS menu bar app.

Fetches usage data from the Anthropic API (same as /usage in Claude Code)
and displays progress bars in the macOS menu bar.
"""

import calendar
import json
import os
import subprocess
import tempfile
import urllib.request
import urllib.error
from datetime import datetime, timezone

import rumps

KEYCHAIN_SERVICE = "Claude Code-credentials"
API_BASE = "https://api.anthropic.com"
USAGE_ENDPOINT = f"{API_BASE}/api/oauth/usage"
PROFILE_ENDPOINT = f"{API_BASE}/api/oauth/profile"
TOKEN_ENDPOINT = "https://platform.claude.com/v1/oauth/token"
CLIENT_ID = "9d1c250a-e61b-44d9-88ed-5944d1962f5e"
BETA_HEADER = "oauth-2025-04-20"

# Progress bar rendering
BAR_WIDTH = 25
BAR_FILL = "█"
BAR_EMPTY = "░"

# Shared quota cache. /api/oauth/usage 429s easily and is shared with Claude Code
# itself, so every local tool that wants the numbers reads THIS file first and
# only calls the API when it is stale (hq-quota.mjs is the other consumer).
CACHE_PATH = os.environ.get(
    "CLAUDE_USAGE_CACHE", os.path.expanduser("~/.cache/claude-usage.json")
)
CACHE_TTL_SEC = 570  # just under the 600 s poll interval of both consumers
# Data older than this is called out in the menu bar instead of being drawn as if fresh.
STALE_AFTER_SEC = 1200

# Plan / billing data lives on a different endpoint and changes at most monthly,
# so it gets its own file and a much longer TTL — no reason to spend requests on it.
PROFILE_CACHE_PATH = os.environ.get(
    "CLAUDE_PROFILE_CACHE", os.path.expanduser("~/.cache/claude-profile.json")
)
PROFILE_CACHE_TTL_SEC = 6 * 3600

RU_MONTHS = ["янв", "фев", "мар", "апр", "мая", "июн",
             "июл", "авг", "сен", "окт", "ноя", "дек"]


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


def keychain_accounts():
    """Every account holding an item of KEYCHAIN_SERVICE, most likely first.

    There can be more than one: an MCP OAuth writer created a second item
    (acct "unknown") on 2026-07-25 that shadowed the real Claude Code item
    (acct = login user) in find-generic-password, and the app silently went
    blind. So collect candidates and let read_credentials pick the right one.
    """
    accounts = []

    def add(a):
        if a and a not in accounts:
            accounts.append(a)

    add(get_keychain_account())
    try:
        add(os.getlogin())
    except Exception:
        add(os.environ.get("USER"))
    # Attribute-only dump: no password prompt, lists every matching item.
    try:
        out = subprocess.run(["security", "dump-keychain"], capture_output=True, text=True).stdout
        last_acct = None
        for line in out.splitlines():
            if '"acct"' in line:
                last_acct = line.split("=", 1)[-1].strip().strip('"')
            elif '"svce"' in line and KEYCHAIN_SERVICE in line:
                add(last_acct)
    except Exception:
        pass
    return accounts


def read_credentials():
    """Read Claude Code OAuth credentials from the macOS keychain."""
    for account in keychain_accounts():
        try:
            result = subprocess.run(
                ["security", "find-generic-password",
                 "-s", KEYCHAIN_SERVICE, "-a", account, "-w"],
                capture_output=True, text=True,
            )
            if result.returncode != 0:
                continue
            data = json.loads(result.stdout.strip())
        except Exception:
            continue
        # Only the item that actually carries the subscription token is useful.
        if isinstance(data, dict) and data.get("claudeAiOauth", {}).get("accessToken"):
            return data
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


def read_cache(path=CACHE_PATH, key="usage"):
    """(payload, fetched_at) from a shared cache file, or (None, None)."""
    try:
        with open(path) as f:
            data = json.load(f)
        payload = data.get(key)
        fetched_at = datetime.fromisoformat(data["fetchedAt"])
        if fetched_at.tzinfo is None:
            fetched_at = fetched_at.replace(tzinfo=timezone.utc)
        if payload:
            return payload, fetched_at
    except Exception:
        pass
    return None, None


def write_cache(payload, path=CACHE_PATH, key="usage"):
    """Publish a fresh reading for every other quota consumer on this Mac."""
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        body = {
            "version": 1,
            "fetchedAt": datetime.now(timezone.utc).isoformat(),
            "source": "claude-usage-menubar",
            key: payload,
        }
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".claude-usage-")
        with os.fdopen(fd, "w") as f:
            json.dump(body, f)
        os.replace(tmp, path)
    except Exception:
        pass  # cache is an optimisation, never a reason to fail a refresh


def api_get(url):
    """(data, error) from an OAuth-authenticated GET. error is a short reason."""
    token = get_access_token()
    if not token:
        return None, "нет токена (Keychain)"

    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "anthropic-beta": BETA_HEADER,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read()), None
    except urllib.error.HTTPError as e:
        return None, f"HTTP {e.code}"
    except Exception as e:
        return None, f"{type(e).__name__}"


def fetch_usage(allow_cache=True):
    """Return (usage, fetched_at, error).

    error is None on success; on failure usage is None and error is a short
    human-readable reason, so the UI can say WHY the number stopped moving.
    """
    if allow_cache:
        usage, fetched_at = read_cache()
        if usage and (datetime.now(timezone.utc) - fetched_at).total_seconds() < CACHE_TTL_SEC:
            return usage, fetched_at, None

    usage, error = api_get(USAGE_ENDPOINT)
    if error:
        # Serve the stale cache anyway — the UI stamps its age and flags the
        # error, and old numbers beat a blank panel after a 429 on startup.
        stale, fetched_at = read_cache()
        return stale, fetched_at, error
    write_cache(usage)
    return usage, datetime.now(timezone.utc), None


def fetch_profile(allow_cache=True):
    """Return (profile, error) for the plan/subscription block."""
    if allow_cache:
        profile, fetched_at = read_cache(PROFILE_CACHE_PATH, "profile")
        age = (datetime.now(timezone.utc) - fetched_at).total_seconds() if profile else None
        if profile and age < PROFILE_CACHE_TTL_SEC:
            return profile, None

    profile, error = api_get(PROFILE_ENDPOINT)
    if error:
        return None, error
    write_cache(profile, PROFILE_CACHE_PATH, "profile")
    return profile, None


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


def parse_ts(value):
    """Parse an API timestamp into an aware UTC datetime, or None."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except Exception:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt


def add_months(dt, n):
    """dt shifted n months, clamped to the last day of shorter months."""
    month_index = dt.month - 1 + n
    year, month = dt.year + month_index // 12, month_index % 12 + 1
    return dt.replace(year=year, month=month, day=min(dt.day, calendar.monthrange(year, month)[1]))


def next_renewal(started_at, now=None):
    """Next monthly billing anniversary strictly after `now` (user is on monthly).

    Every candidate is computed from the ORIGINAL start date, so a 31st anchor
    that gets clamped to Feb 28 still bills on the 31st in March — same as Stripe.
    """
    start = parse_ts(started_at)
    if not start:
        return None
    now = now or datetime.now(timezone.utc)
    for n in range(1200):  # 100 years of monthly cycles is a safe ceiling
        candidate = add_months(start, n)
        if candidate > now:
            return candidate
    return None


def fmt_date_ru(dt):
    """'19 авг', with the year appended when it isn't the current one."""
    local = dt.astimezone()
    text = f"{local.day} {RU_MONTHS[local.month - 1]}"
    return text if local.year == datetime.now().year else f"{text} {local.year}"


def fmt_days_left(dt):
    """'сегодня' / 'завтра' / '11 дн' — whole local days until dt."""
    days = (dt.astimezone().date() - datetime.now().date()).days
    if days <= 0:
        return "сегодня"
    if days == 1:
        return "завтра"
    return f"{days} дн"


def plan_label(profile):
    """Human plan name, e.g. 'Max 20x'."""
    org = (profile or {}).get("organization") or {}
    account = (profile or {}).get("account") or {}
    tier = org.get("rate_limit_tier") or ""
    for needle, label in (("max_20x", "Max 20x"), ("max_5x", "Max 5x"),
                          ("team", "Team"), ("enterprise", "Enterprise"),
                          ("pro", "Pro"), ("free", "Free")):
        if needle in tier:
            return label
    if account.get("has_claude_max"):
        return "Max"
    if account.get("has_claude_pro"):
        return "Pro"
    return (org.get("organization_type") or "Claude").replace("claude_", "").title()


def subscription_line(profile):
    """(text, warn) for the subscription row, or (None, False) with no profile.

    The API exposes no explicit end date — only when the subscription started —
    so the renewal date is the monthly anniversary of that. A trial DOES carry a
    real end date, and that one wins because it is the date that actually bites.
    """
    if not profile:
        return None, False
    org = profile.get("organization") or {}
    plan = plan_label(profile)

    trial_end = parse_ts(org.get("claude_code_trial_ends_at"))
    if trial_end:
        left = fmt_days_left(trial_end)
        return f"{plan} · триал до {fmt_date_ru(trial_end)} ({left})", left in ("сегодня", "завтра")

    status = org.get("subscription_status")
    renewal = next_renewal(org.get("subscription_created_at"))
    if status and status != "active":
        tail = f" · до {fmt_date_ru(renewal)} ({fmt_days_left(renewal)})" if renewal else ""
        return f"{plan} · {status}{tail}", True
    if not renewal:
        return plan, False
    return f"{plan} · продление {fmt_date_ru(renewal)} ({fmt_days_left(renewal)})", False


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


def scoped_weekly(usage):
    """Return the model-scoped weekly limit (e.g. Fable) from the limits array.

    The premium-model weekly cap isn't in the top-level seven_day_* keys
    (those are null); it lives in `limits` as kind == "weekly_scoped" with
    scope.model.display_name naming the model.
    """
    if not usage:
        return None
    for lim in usage.get("limits") or []:
        if lim.get("kind") == "weekly_scoped" and lim.get("scope"):
            model = lim["scope"].get("model") or {}
            name = model.get("display_name")
            if name:
                return {
                    "name": name,
                    "utilization": lim.get("percent"),
                    "resets_at": lim.get("resets_at"),
                }
    return None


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
            rumps.MenuItem("status", callback=None),
            None,
            rumps.MenuItem("session_bar", callback=None),
            rumps.MenuItem("session_reset", callback=None),
            None,
            rumps.MenuItem("week_bar", callback=None),
            rumps.MenuItem("week_reset", callback=None),
            None,
            rumps.MenuItem("fable_bar", callback=None),
            rumps.MenuItem("fable_reset", callback=None),
            None,
            rumps.MenuItem("subscription", callback=None),
            None,
            rumps.MenuItem("Обновить сейчас", callback=self.manual_refresh),
            rumps.MenuItem("Quit", callback=rumps.quit_application),
        ]

        self._usage = None
        self._profile = None
        self._last_error = None
        self._fetched_at = None  # when the displayed numbers were actually read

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
        self.refresh(sender, allow_cache=False)

    def refresh(self, sender, allow_cache=True):
        usage, fetched_at, error = fetch_usage(allow_cache=allow_cache)
        if usage:
            self._usage = usage
            self._fetched_at = fetched_at
        # Keep the old numbers on screen, but remember that they are old and
        # why — silently redrawing a stale percent is the failure this app
        # exists to prevent. A stale-cache fallback returns BOTH usage and an
        # error, so the error is recorded independently of the numbers.
        self._last_error = error if (error or usage) else "не удалось получить данные"
        if usage and not error and self.timer.interval < 600:
            # Fresh data — settle into slow polling to avoid rate limits
            self.timer.stop()
            self.timer.interval = 600
            self.timer.start()

        # Plan data is cached for hours, so this is nearly always a no-op read.
        # A failure here must not touch the usage status line — the subscription
        # row speaks for itself when it has nothing to show.
        profile, _ = fetch_profile(allow_cache=allow_cache)
        if profile:
            self._profile = profile

        self.update_display()

    def _age_sec(self):
        if not self._fetched_at:
            return None
        return (datetime.now(timezone.utc) - self._fetched_at).total_seconds()

    @staticmethod
    def _fmt_age(secs):
        if secs is None:
            return "?"
        mins = int(secs // 60)
        if mins < 60:
            return f"{mins}м"
        return f"{mins // 60}ч {mins % 60}м"

    def update_display(self):
        usage = self._usage
        age = self._age_sec()
        stale = age is not None and age > STALE_AFTER_SEC

        # One status line that always tells the truth about the data on screen.
        if not usage:
            self.menu["status"].title = f"⚠ нет данных — {self._last_error or 'ожидание'}"
        elif self._last_error:
            self.menu["status"].title = (
                f"⚠ {self._last_error} · данные {self._fmt_age(age)} назад"
            )
        elif stale:
            self.menu["status"].title = f"⚠ данные {self._fmt_age(age)} назад"
        else:
            self.menu["status"].title = f"Обновлено {self._fmt_age(age)} назад"

        # Subscription row — independent of the usage payload, so it is drawn
        # before the no-data bail-out below.
        sub_text, sub_warn = subscription_line(self._profile)
        self.menu["subscription"].title = (
            f"{'⚠ ' if sub_warn else ''}{sub_text}" if sub_text else "Подписка — нет данных"
        )

        if not usage:
            # No successful fetch yet (e.g. rate-limited on startup)
            self.title = "⌘ ⚠" if self._last_error else "⌘ …"
            return

        # A stale or failing reading must LOOK different, not just sit there.
        warn = "⚠ " if (stale or self._last_error) else ""
        suffix = f" ({self._fmt_age(age)})" if (stale or self._last_error) else ""

        # Menu bar: current session (5-hour window) usage
        five = usage.get("five_hour")
        if five and five.get("utilization") is not None:
            pct = five["utilization"]
            self.title = f"{warn}{compact_bar(pct, 8)} {int(pct)}%{suffix}"
            self.menu["session_bar"].title = f"Session  {progress_bar(pct)} {int(pct)}%"
            self.menu["session_reset"].title = f"   ↻ {fmt_time_left(five.get('resets_at'))}"
        else:
            self.title = f"{warn}⌘ ?"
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

        # Model-scoped weekly cap (e.g. Fable premium limit)
        scoped = scoped_weekly(usage)
        if scoped and scoped.get("utilization") is not None:
            spct = scoped["utilization"]
            label = scoped["name"]
            self.menu["fable_bar"].title = f"{label:<9}{progress_bar(spct)} {int(spct)}%"
            self.menu["fable_reset"].title = f"   ↻ {fmt_time_left(scoped.get('resets_at'), with_days=True)}"
        else:
            self.menu["fable_bar"].title = "Fable    No data"
            self.menu["fable_reset"].title = ""


if __name__ == "__main__":
    ClaudeUsageApp().run()
