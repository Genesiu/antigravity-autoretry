#!/usr/bin/env python3
"""
Antigravity auto-Retry watcher, pure Accessibility-API implementation.

Walks the AX tree of every Antigravity window every few seconds, locates any
AXButton whose title is "Retry", and invokes AXPress on it. No screenshots,
no mouse movement, no focus stealing, works even when the window is occluded
or on another Space. Handles multiple Antigravity windows (multi-project).

Requires:
    - macOS Accessibility permission for your terminal
      (System Settings -> Privacy & Security -> Accessibility).

Usage:
    python3 antigravity_retry.py                   # watch forever
    python3 antigravity_retry.py --once            # one pass and exit
    python3 antigravity_retry.py --dry-run         # detect only, never press
    python3 antigravity_retry.py --interval 3      # seconds between passes
    python3 antigravity_retry.py --max-idle-min 30 # auto-exit after 30 min idle
"""
from __future__ import annotations

import argparse
import collections
import logging
import logging.handlers
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional, Tuple

from ApplicationServices import (
    AXIsProcessTrusted,
    AXIsProcessTrustedWithOptions,
    AXUIElementCopyAttributeValue,
    AXUIElementCreateApplication,
    AXUIElementPerformAction,
    AXUIElementSetAttributeValue,
    kAXErrorSuccess,
    kAXTrustedCheckOptionPrompt,
)

APP_NAME = "Antigravity"
TARGET_TITLE = "retry"          # case-insensitive exact match
TARGET_ROLE = "AXButton"
MAX_WALK_DEPTH = 40             # AG tree can be deep; 40 is safe

# Adaptive backoff tiers: list of (presses_in_last_minute_threshold, cooldown_sec)
# First tier whose threshold is matched (>=) from the BOTTOM of the list wins.
BACKOFF_TIERS = [
    (0,  4.0),     # default: few presses -> fast retry
    (3,  30.0),    # getting frequent -> slow down
    (6,  120.0),   # bursty -> 2 minute gap
    (11, 300.0),   # storm -> 5 minutes
]
BACKOFF_WINDOW_SEC = 60.0       # rolling window for the above thresholds

LOG_DIR = Path(__file__).resolve().parent / "logs"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("ag-retry-ax")


# ---------------------------------------------------------------------------
# AX helpers
# ---------------------------------------------------------------------------

def _attr(el, name: str) -> Optional[Any]:
    err, val = AXUIElementCopyAttributeValue(el, name, None)
    return val if err == kAXErrorSuccess else None


def _enable_chromium_ax(app) -> None:
    """Chromium/Electron enables its AX tree lazily; poke it."""
    for k in ("AXManualAccessibility", "AXEnhancedUserInterface"):
        AXUIElementSetAttributeValue(app, k, True)


def find_antigravity_pid() -> Optional[int]:
    try:
        out = subprocess.check_output(
            ["pgrep", "-f", f"/Applications/{APP_NAME}.app/Contents/MacOS/Electron"],
            text=True,
        )
    except subprocess.CalledProcessError:
        return None
    pids = [int(p) for p in out.split() if p.strip()]
    return min(pids) if pids else None   # oldest/root Electron PID


def _walk_find_retry(el, depth: int, parent_chain: List[Any],
                     out: List[Tuple[Any, str, List[Any]]]) -> None:
    if depth > MAX_WALK_DEPTH:
        return
    role = _attr(el, "AXRole") or ""
    if role == TARGET_ROLE:
        title = _attr(el, "AXTitle") or ""
        if isinstance(title, str) and title.strip().lower() == TARGET_TITLE:
            # snapshot the chain so callers can inspect ancestors
            out.append((el, title, list(parent_chain)))
    parent_chain.append(el)
    children = _attr(el, "AXChildren") or []
    for c in children:
        _walk_find_retry(c, depth + 1, parent_chain, out)
    parent_chain.pop()


def _collect_text(el, depth: int, acc: List[str], limit: int) -> None:
    if depth > MAX_WALK_DEPTH or len(acc) >= limit:
        return
    role = _attr(el, "AXRole") or ""
    # Prefer visible user-facing strings.
    for attr in ("AXValue", "AXTitle", "AXDescription"):
        v = _attr(el, attr)
        if isinstance(v, str):
            s = v.strip()
            if s and s not in acc:
                acc.append(s)
                break   # one label per node is enough
    _ = role  # reserved if we later want to filter by role
    for c in _attr(el, "AXChildren") or []:
        _collect_text(c, depth + 1, acc, limit)


def extract_error_text(chain: List[Any], max_items: int = 12) -> str:
    """Given the ancestor chain of a Retry button, walk up ~3 levels and
    collect nearby text so we capture the full error banner."""
    if not chain:
        return ""
    # Pick an ancestor a few levels up (the dialog container).
    ancestor = chain[max(0, len(chain) - 4)]
    acc: List[str] = []
    _collect_text(ancestor, 0, acc, limit=max_items)
    # Drop the word "Retry" itself from the joined string for readability.
    acc = [s for s in acc if s.lower() != "retry"]
    return " | ".join(acc)


def find_retry_buttons(app) -> List[Tuple[Any, str, str, str]]:
    """Return list of (element, button_title, window_title, error_text) for
    every Retry button visible in any Antigravity window."""
    hits: List[Tuple[Any, str, str, str]] = []
    windows = _attr(app, "AXWindows") or []
    for w in windows:
        wtitle = _attr(w, "AXTitle") or "<untitled>"
        tmp: List[Tuple[Any, str, List[Any]]] = []
        _walk_find_retry(w, 0, [w], tmp)
        for el, btitle, chain in tmp:
            err_text = extract_error_text(chain)
            hits.append((el, btitle, wtitle, err_text))
    return hits


# ---------------------------------------------------------------------------
# Adaptive backoff
# ---------------------------------------------------------------------------

class BackoffTracker:
    """Per-window sliding-window press history -> adaptive cooldown."""

    def __init__(self, window_sec: float = BACKOFF_WINDOW_SEC):
        self.window_sec = window_sec
        self.history: Dict[str, Deque[float]] = collections.defaultdict(
            collections.deque
        )

    def _prune(self, key: str, now: float) -> None:
        dq = self.history[key]
        cutoff = now - self.window_sec
        while dq and dq[0] < cutoff:
            dq.popleft()

    def record(self, key: str, now: Optional[float] = None) -> None:
        now = now if now is not None else time.time()
        self._prune(key, now)
        self.history[key].append(now)

    def recent_count(self, key: str, now: Optional[float] = None) -> int:
        now = now if now is not None else time.time()
        self._prune(key, now)
        return len(self.history[key])

    def cooldown_sec(self, key: str, now: Optional[float] = None) -> float:
        n = self.recent_count(key, now)
        chosen = BACKOFF_TIERS[0][1]
        for threshold, cd in BACKOFF_TIERS:
            if n >= threshold:
                chosen = cd
        return chosen

    def time_since_last(self, key: str, now: Optional[float] = None) -> float:
        now = now if now is not None else time.time()
        dq = self.history.get(key)
        if not dq:
            return float("inf")
        return now - dq[-1]


# ---------------------------------------------------------------------------
# Main loop
# ---------------------------------------------------------------------------

def setup_event_logger() -> logging.Logger:
    """Create a separate rotating logger that records every Retry event
    (timestamp, window, error text) to logs/retries.log in JSONL-ish format."""
    LOG_DIR.mkdir(exist_ok=True)
    evlog = logging.getLogger("ag-retry-events")
    evlog.setLevel(logging.INFO)
    evlog.propagate = False
    if not evlog.handlers:
        h = logging.handlers.RotatingFileHandler(
            LOG_DIR / "retries.log",
            maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8",
        )
        h.setFormatter(logging.Formatter("%(asctime)s\t%(message)s"))
        evlog.addHandler(h)
    return evlog


def run_once(app, dry_run: bool, backoff: BackoffTracker,
             event_log: logging.Logger) -> int:
    """One detection pass. Returns number of Retry buttons pressed."""
    hits = find_retry_buttons(app)
    if not hits:
        return 0

    pressed = 0
    now = time.time()
    for el, btitle, wtitle, err_text in hits:
        recent = backoff.recent_count(wtitle, now)
        required_cd = backoff.cooldown_sec(wtitle, now)
        since = backoff.time_since_last(wtitle, now)

        if since < required_cd:
            log.info(
                "[%s] Retry visible — backoff: %d in last %.0fs, "
                "next press in %.0fs (err: %s)",
                wtitle, recent, BACKOFF_WINDOW_SEC,
                required_cd - since,
                err_text[:120] if err_text else "—",
            )
            continue

        log.info("[%s] Retry detected (recent=%d/min) — %s",
                 wtitle, recent, err_text[:200] if err_text else "no-text")
        if dry_run:
            # record as if pressed so backoff still reflects reality
            backoff.record(wtitle, now)
            event_log.info("DRYRUN\t%s\t%s", wtitle, err_text)
            pressed += 1
            continue

        err = AXUIElementPerformAction(el, "AXPress")
        if err == kAXErrorSuccess:
            log.info("[%s] AXPress OK", wtitle)
            backoff.record(wtitle, now)
            event_log.info("PRESS\t%s\t%s", wtitle, err_text)
            pressed += 1
        else:
            log.warning("[%s] AXPress FAILED err=%s", wtitle, err)
            event_log.info("FAIL\terr=%s\t%s\t%s", err, wtitle, err_text)
    return pressed


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true",
                    help="run a single pass then exit")
    ap.add_argument("--dry-run", action="store_true",
                    help="detect but never press")
    ap.add_argument("--interval", type=float, default=2.0,
                    help="seconds between scans (default: %(default)s)")
    ap.add_argument("--max-idle-min", type=float, default=0,
                    help="exit after this many minutes without seeing Retry "
                         "(0 = never, default)")
    args = ap.parse_args()

    if not AXIsProcessTrusted():
        # Trigger the native macOS dialog ONCE (adds this binary to the
        # Accessibility list with the toggle off, so the user only has to flip
        # the switch).
        AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: True})
        log.error(
            "Accessibility permission missing.\n"
            "  1) A macOS dialog should have just appeared — click 'Open "
            "System Settings'.\n"
            "  2) Enable the toggle next to your terminal app (Terminal / "
            "iTerm / Warp / ...).\n"
            "  3) QUIT the terminal completely (Cmd+Q) and reopen it, then "
            "re-run this script.\n"
            "  Interpreter in use: %s",
            sys.executable,
        )
        return 2

    pid = find_antigravity_pid()
    if pid is None:
        log.error("Antigravity process not found")
        return 1
    log.info("attaching to Antigravity PID=%d", pid)
    app = AXUIElementCreateApplication(pid)
    _enable_chromium_ax(app)

    backoff = BackoffTracker()
    event_log = setup_event_logger()

    if args.once:
        n = run_once(app, args.dry_run, backoff, event_log)
        log.info("done, pressed=%d", n)
        return 0

    log.info(
        "watching (interval=%.1fs%s) — backoff tiers: %s over %.0fs window",
        args.interval, " [DRY-RUN]" if args.dry_run else "",
        ", ".join(f"≥{t}→{int(cd)}s" for t, cd in BACKOFF_TIERS),
        BACKOFF_WINDOW_SEC,
    )
    last_activity = time.time()
    idle_limit_sec = args.max_idle_min * 60.0 if args.max_idle_min > 0 else None

    try:
        while True:
            current_pid = find_antigravity_pid()
            if current_pid is None:
                log.warning("Antigravity not running; sleeping")
            elif current_pid != pid:
                log.info("Antigravity PID changed %d -> %d; re-attaching",
                         pid, current_pid)
                pid = current_pid
                app = AXUIElementCreateApplication(pid)
                _enable_chromium_ax(app)

            if current_pid is not None:
                n = run_once(app, args.dry_run, backoff, event_log)
                if n > 0:
                    last_activity = time.time()

            if idle_limit_sec is not None:
                idle = time.time() - last_activity
                if idle >= idle_limit_sec:
                    log.info("idle for %.1f min, exiting", idle / 60.0)
                    return 0

            time.sleep(args.interval)
    except KeyboardInterrupt:
        log.info("interrupted")
        return 130


if __name__ == "__main__":
    sys.exit(main())
