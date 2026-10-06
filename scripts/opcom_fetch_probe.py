#!/usr/bin/env python3
# =============================================================================
# Copyright (c) 2026 Serghei Plamadeala. All rights reserved. Contact: +40 757 294 327
# =============================================================================
# OPCOM Fetch Probe
# =============================================================================
# Independently probes the OPCOM PZU 15-minute price feed and classifies the
# result into one of six statuses. Runs alongside the existing curl-based
# sensor (opcom_raw.yaml); does NOT replace it. Purely for observability.
#
# Smart-poll behaviour:
#   The probe reads a small gate file (.opcom_have_tomorrow) that HA writes
#   whenever tomorrow_prices become available. When the gate says we already
#   have tomorrow's data, the probe SKIPS the network call and returns
#   SKIPPED_HAVE_TOMORROW <date>. The gate is auto-cleared after midnight,
#   so polling naturally resumes for the new "tomorrow".
#
# Bypass with --force (manual "Fetch Now" button always ignores the gate).
#
# Statuses (printed to stdout AND written to log files):
#   NEW_DAY <YYYY-MM-DD>       Fetch OK, data date changed vs last probe
#   SAME_DATA <YYYY-MM-DD>     Fetch OK, data date unchanged
#   SKIPPED_HAVE_TOMORROW <d>  No fetch: HA already latched tomorrow's data
#   NETWORK_DOWN               TCP connect failed to www.opcom.ro:443
#   OPCOM_UNREACHABLE <code>   HTTP request returned non-2xx
#   PARSE_ERROR                HTTP 200 but body missing Data: or < 96 prices
#
# Log files (both under ./opcom_log_cache/):
#   opcom_actions_YYYY-MM-DD.log  -- existing action log (unchanged)
#   opcom_fetch_YYYY-MM-DD.log    -- NEW: dedicated fetch pipeline trace
#
# The fetch log has adaptive verbosity:
#   SUCCESS  -> minimal one-liner:
#     HH:MM:SS OK <STATUS> (<bytes>b, <duration>s)
#   SKIPPED  -> minimal one-liner:
#     HH:MM:SS SKIPPED_HAVE_TOMORROW <date>
#   ERROR    -> verbose block with DNS/TCP checks, timings, last-success time:
#     HH:MM:SS ERROR <STATUS>
#       trigger:      probe (or forced)
#       dns_check:    OK (resolved to X.X.X.X, took Ns)
#       tcp_check:    FAILED (connect timeout after Ns)
#       http_code:    -
#       bytes:        0
#       duration:     Ns
#       parse_date:   -
#       parse_count:  0
#       last_success: YYYY-MM-DD HH:MM:SS (Nh ago)
#       raw_snippet:  <first 200 chars of body or "">
#
# Retention: files older than 30 days are auto-deleted at startup.
#
# Exit codes:
#   0  fetch succeeded (NEW_DAY / SAME_DATA / SKIPPED_HAVE_TOMORROW)
#   1  fetch failed    (NETWORK_DOWN, OPCOM_UNREACHABLE, PARSE_ERROR)
#
# Usage:
#   python3 opcom_fetch_probe.py            # respects the gate
#   python3 opcom_fetch_probe.py --force    # ignores the gate (manual fetch)
# =============================================================================

from __future__ import annotations

import datetime as _dt
import re
import socket
import ssl
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

# -----------------------------------------------------------------------------
# Constants
# -----------------------------------------------------------------------------
OPCOM_HOST = "www.opcom.ro"
OPCOM_PORT = 443
OPCOM_URL = f"https://{OPCOM_HOST}/PricePT15M"
USER_AGENT = "HomeAssistant-OPCOM-Probe/1.0"
CONNECT_TIMEOUT_S = 5
HTTP_TIMEOUT_S = 15
EXPECTED_PRICE_COUNT = 96
LOG_RETENTION_DAYS = 30

SCRIPT_DIR = Path(__file__).resolve().parent
LOG_DIR = SCRIPT_DIR / "opcom_log_cache"
STATE_FILE = LOG_DIR / ".last_seen_date"
LAST_SUCCESS_FILE = LOG_DIR / ".last_success_ts"
# Gate file: written by HA automation whenever sensor.opcom_prices latches
# tomorrow_prices. Contains the tomorrow date (YYYY-MM-DD).
GATE_FILE = LOG_DIR / ".opcom_have_tomorrow"

# Data extraction patterns
RE_DATE = re.compile(r"Data:\s*([0-9]{4}-[0-9]{2}-[0-9]{2})")
RE_PRICE = re.compile(r"lei/MWh\]:\s*([0-9]+\.?[0-9]*)")


# -----------------------------------------------------------------------------
# Log helpers
# -----------------------------------------------------------------------------
def _now_iso() -> str:
    return _dt.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def _now_hms() -> str:
    return _dt.datetime.now().strftime("%H:%M:%S")


def _today_stamp() -> str:
    return _dt.datetime.now().strftime("%Y-%m-%d")


def _actions_log() -> Path:
    return LOG_DIR / f"opcom_actions_{_today_stamp()}.log"


def _fetch_log() -> Path:
    return LOG_DIR / f"opcom_fetch_{_today_stamp()}.log"


def _ensure_log_dir() -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)


def log_action(text: str) -> None:
    """Legacy: append to opcom_actions_YYYY-MM-DD.log with full ISO timestamp."""
    _ensure_log_dir()
    line = f"{_now_iso()} {text}\n"
    try:
        with _actions_log().open("a", encoding="utf-8") as fh:
            fh.write(line)
    except OSError as exc:
        print(f"[WARN] failed to write action log: {exc}", file=sys.stderr)


def log_fetch(text: str) -> None:
    """Append a line (or multi-line block) to opcom_fetch_YYYY-MM-DD.log."""
    _ensure_log_dir()
    try:
        with _fetch_log().open("a", encoding="utf-8") as fh:
            fh.write(text.rstrip() + "\n")
    except OSError as exc:
        print(f"[WARN] failed to write fetch log: {exc}", file=sys.stderr)


# Keep the old name as alias so existing callers (opcom_debug.yaml
# shell_command.opcom_log_event) continue to work.
def log_line(text: str) -> None:
    log_action(text)


def rotate_old_logs() -> None:
    """Delete log files older than LOG_RETENTION_DAYS."""
    if not LOG_DIR.exists():
        return
    cutoff = _dt.datetime.now() - _dt.timedelta(days=LOG_RETENTION_DAYS)
    for pattern in ("opcom_actions_*.log", "opcom_fetch_*.log"):
        for path in LOG_DIR.glob(pattern):
            stem = path.stem  # opcom_actions_YYYY-MM-DD / opcom_fetch_YYYY-MM-DD
            try:
                file_date = _dt.datetime.strptime(stem[-10:], "%Y-%m-%d")
            except ValueError:
                continue
            if file_date < cutoff:
                try:
                    path.unlink()
                except OSError:
                    pass


# -----------------------------------------------------------------------------
# State files
# -----------------------------------------------------------------------------
def read_last_seen_date() -> str | None:
    try:
        return STATE_FILE.read_text(encoding="utf-8").strip() or None
    except (OSError, FileNotFoundError):
        return None


def write_last_seen_date(date_str: str) -> None:
    try:
        STATE_FILE.write_text(date_str, encoding="utf-8")
    except OSError as exc:
        print(f"[WARN] failed to write state file: {exc}", file=sys.stderr)


def read_last_success_ts() -> _dt.datetime | None:
    """Return timestamp of the last successful fetch, or None if never."""
    try:
        text = LAST_SUCCESS_FILE.read_text(encoding="utf-8").strip()
        return _dt.datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
    except (OSError, ValueError, FileNotFoundError):
        return None


def write_last_success_ts() -> None:
    try:
        LAST_SUCCESS_FILE.write_text(
            _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), encoding="utf-8"
        )
    except OSError as exc:
        print(f"[WARN] failed to write last_success file: {exc}", file=sys.stderr)


def _humanize_ago(ts: _dt.datetime) -> str:
    delta = _dt.datetime.now() - ts
    total_sec = int(delta.total_seconds())
    if total_sec < 60:
        return f"{total_sec}s ago"
    if total_sec < 3600:
        return f"{total_sec // 60}m ago"
    if total_sec < 86400:
        h = total_sec // 3600
        m = (total_sec % 3600) // 60
        return f"{h}h{m}m ago"
    d = total_sec // 86400
    h = (total_sec % 86400) // 3600
    return f"{d}d{h}h ago"


# -----------------------------------------------------------------------------
# Gate file
# -----------------------------------------------------------------------------
def read_gate_have_tomorrow() -> str | None:
    try:
        return GATE_FILE.read_text(encoding="utf-8").strip() or None
    except (OSError, FileNotFoundError):
        return None


def should_skip_fetch() -> tuple[bool, str | None]:
    gate_date = read_gate_have_tomorrow()
    if not gate_date:
        return False, None
    try:
        gate_dt = _dt.datetime.strptime(gate_date, "%Y-%m-%d").date()
    except ValueError:
        return False, gate_date
    tomorrow = (_dt.datetime.now() + _dt.timedelta(days=1)).date()
    return gate_dt >= tomorrow, gate_date


# -----------------------------------------------------------------------------
# Diagnostic checks (only used on error path)
# -----------------------------------------------------------------------------
def diag_dns() -> tuple[str, float]:
    """Resolve OPCOM_HOST. Return (result_string, duration_seconds)."""
    t0 = time.monotonic()
    try:
        ip = socket.gethostbyname(OPCOM_HOST)
        dt = time.monotonic() - t0
        return f"OK (resolved to {ip}, {dt:.2f}s)", dt
    except socket.gaierror as exc:
        dt = time.monotonic() - t0
        return f"FAILED ({exc}, {dt:.2f}s)", dt


def diag_tcp() -> tuple[str, float]:
    """TCP connect to OPCOM_HOST:OPCOM_PORT. Return (result_string, duration_seconds)."""
    t0 = time.monotonic()
    try:
        with socket.create_connection(
            (OPCOM_HOST, OPCOM_PORT), timeout=CONNECT_TIMEOUT_S
        ):
            dt = time.monotonic() - t0
            return f"OK (connected in {dt:.2f}s)", dt
    except (OSError, socket.timeout) as exc:
        dt = time.monotonic() - t0
        return f"FAILED ({exc}, {dt:.2f}s)", dt


# -----------------------------------------------------------------------------
# Network probe
# -----------------------------------------------------------------------------
def check_tcp_reachable() -> bool:
    try:
        with socket.create_connection(
            (OPCOM_HOST, OPCOM_PORT), timeout=CONNECT_TIMEOUT_S
        ):
            return True
    except (OSError, socket.timeout):
        return False


def http_get() -> tuple[int | None, str, str | None, float]:
    """
    Perform GET on OPCOM_URL.

    Returns:
        (http_status, body_text, error_string, duration_seconds)
    """
    req = urllib.request.Request(OPCOM_URL, headers={"User-Agent": USER_AGENT})
    ctx = ssl.create_default_context()
    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_S, context=ctx) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            return resp.status, body, None, time.monotonic() - t0
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
        return exc.code, body, None, time.monotonic() - t0
    except (urllib.error.URLError, socket.timeout, TimeoutError, OSError) as exc:
        return None, "", str(exc), time.monotonic() - t0


def parse_body(body: str) -> tuple[str | None, int]:
    normalized = body.replace("<br>", "\n")
    date_match = RE_DATE.search(normalized)
    date_str = date_match.group(1) if date_match else None
    price_count = len(RE_PRICE.findall(normalized))
    return date_str, price_count


# -----------------------------------------------------------------------------
# Error log emitter (verbose)
# -----------------------------------------------------------------------------
def emit_error_log(
    status: str,
    trigger: str,
    http_code: int | None,
    body: str,
    duration: float,
    parse_date: str | None,
    parse_count: int,
) -> None:
    """Write a verbose multi-line block to the fetch log on failure paths."""
    dns_result, _ = diag_dns()
    tcp_result, _ = diag_tcp()

    last_ok = read_last_success_ts()
    if last_ok:
        last_ok_str = f"{last_ok.strftime('%Y-%m-%d %H:%M:%S')} ({_humanize_ago(last_ok)})"
    else:
        last_ok_str = "never"

    snippet = body[:200].replace("\n", " ").replace("\r", " ") if body else ""

    block = (
        f"{_now_hms()} ERROR {status}\n"
        f"  trigger:      {trigger}\n"
        f"  dns_check:    {dns_result}\n"
        f"  tcp_check:    {tcp_result}\n"
        f"  http_code:    {http_code if http_code is not None else '-'}\n"
        f"  bytes:        {len(body)}\n"
        f"  duration:     {duration:.2f}s\n"
        f"  parse_date:   {parse_date if parse_date else '-'}\n"
        f"  parse_count:  {parse_count}\n"
        f"  last_success: {last_ok_str}\n"
        f"  raw_snippet:  {snippet}"
    )
    log_fetch(block)


# -----------------------------------------------------------------------------
# Main probe workflow
# -----------------------------------------------------------------------------
def probe(force: bool = False) -> int:
    rotate_old_logs()

    trigger = "forced" if force else "probe"

    # Step 0: gate check
    if not force:
        skip, gate_date = should_skip_fetch()
        if skip:
            status = f"SKIPPED_HAVE_TOMORROW {gate_date}"
            log_action(f"OPCOM FETCH_SKIPPED {status}")
            log_fetch(f"{_now_hms()} SKIPPED_HAVE_TOMORROW {gate_date}")
            print(status)
            return 0

    log_action("OPCOM FETCH_ATTEMPT" + (" (forced)" if force else ""))
    t_start = time.monotonic()

    # Step 1: TCP reachability check
    if not check_tcp_reachable():
        status = "NETWORK_DOWN"
        duration = time.monotonic() - t_start
        log_action(f"OPCOM FETCH_RESULT {status}")
        emit_error_log(status, trigger, None, "", duration, None, 0)
        print(status)
        return 1

    # Step 2: Full HTTP GET
    http_code, body, err, http_duration = http_get()
    duration = time.monotonic() - t_start

    if http_code is None:
        status = "NETWORK_DOWN"
        log_action(f"OPCOM FETCH_RESULT {status} ({err})")
        emit_error_log(f"{status} ({err})", trigger, None, body, duration, None, 0)
        print(f"{status} ({err})")
        return 1

    if http_code >= 400 or http_code != 200:
        status = f"OPCOM_UNREACHABLE {http_code}"
        log_action(f"OPCOM FETCH_RESULT {status}")
        emit_error_log(status, trigger, http_code, body, duration, None, 0)
        print(status)
        return 1

    # Step 3: Parse body
    date_str, price_count = parse_body(body)
    if date_str is None or price_count < EXPECTED_PRICE_COUNT:
        status = f"PARSE_ERROR date={date_str} prices={price_count}"
        log_action(f"OPCOM FETCH_RESULT {status}")
        emit_error_log(
            status, trigger, http_code, body, duration, date_str, price_count
        )
        print(status)
        return 1

    # Step 4: Compare vs last-seen date
    last_seen = read_last_seen_date()
    if last_seen != date_str:
        status = f"NEW_DAY {date_str}"
        write_last_seen_date(date_str)
    else:
        status = f"SAME_DATA {date_str}"

    log_action(f"OPCOM FETCH_RESULT {status}")
    log_fetch(
        f"{_now_hms()} OK {status} ({len(body)}b, {price_count} prices, {duration:.2f}s)"
    )
    write_last_success_ts()
    print(status)
    return 0


if __name__ == "__main__":
    forced = "--force" in sys.argv[1:]
    sys.exit(probe(force=forced))
