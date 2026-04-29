#!/usr/bin/env python3
"""
Accessibility-API probe for Antigravity.

Goal: see if the macOS Accessibility tree exposes the "Retry" button of the
Antigravity error dialog. If yes, we can click it WITHOUT screenshots / mouse.

Usage:
    python3 ax_probe.py                 # list ALL buttons in all AG windows
    python3 ax_probe.py --retry         # list only Retry-matching elements
    python3 ax_probe.py --press         # find Retry and AXPress it (the click)

Requirements:
    - System Settings -> Privacy & Security -> Accessibility:
      enable for your terminal (Terminal.app / iTerm).
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from typing import Any, List, Optional, Tuple

from ApplicationServices import (
    AXIsProcessTrusted,
    AXUIElementCopyAttributeNames,
    AXUIElementCopyAttributeValue,
    AXUIElementCreateApplication,
    AXUIElementPerformAction,
    AXUIElementSetAttributeValue,
    AXValueGetValue,
    kAXErrorSuccess,
    kAXValueCGPointType,
    kAXValueCGSizeType,
)

APP_NAME = "Antigravity"
MAX_DEPTH = 40


def get_attr(el, name: str) -> Optional[Any]:
    err, val = AXUIElementCopyAttributeValue(el, name, None)
    if err != kAXErrorSuccess:
        return None
    return val


def set_attr(el, name: str, value) -> bool:
    return AXUIElementSetAttributeValue(el, name, value) == kAXErrorSuccess


def get_point(el, name: str) -> Optional[Tuple[float, float]]:
    v = get_attr(el, name)
    if v is None:
        return None
    ok, pt = AXValueGetValue(v, kAXValueCGPointType, None)
    if ok:
        return float(pt.x), float(pt.y)
    ok, sz = AXValueGetValue(v, kAXValueCGSizeType, None)
    if ok:
        return float(sz.width), float(sz.height)
    return None


def find_antigravity_pid() -> Optional[int]:
    try:
        out = subprocess.check_output(
            ["pgrep", "-f", f"/Applications/{APP_NAME}.app/Contents/MacOS/Electron"],
            text=True,
        )
    except subprocess.CalledProcessError:
        return None
    pids = [int(p) for p in out.split() if p.strip()]
    if not pids:
        return None
    # Parent Electron process is usually the lowest PID (oldest).
    return min(pids)


def describe(el) -> str:
    role = get_attr(el, "AXRole") or ""
    sub = get_attr(el, "AXSubrole") or ""
    title = get_attr(el, "AXTitle") or ""
    desc = get_attr(el, "AXDescription") or ""
    val = get_attr(el, "AXValue")
    val_str = ""
    if isinstance(val, str) and val:
        val_str = val[:40]
    labels = [s for s in (title, desc, val_str) if s]
    label = " | ".join(labels)
    return f"[{role}{('/' + sub) if sub else ''}] {label!r}"


def walk(el, predicate, depth=0, path=(), out: Optional[List] = None) -> List:
    if out is None:
        out = []
    if depth > MAX_DEPTH:
        return out
    try:
        if predicate(el):
            out.append((el, depth, path))
    except Exception:
        pass
    children = get_attr(el, "AXChildren") or []
    for i, child in enumerate(children):
        walk(child, predicate, depth + 1, path + (i,), out)
    return out


def match_retry(el) -> bool:
    role = get_attr(el, "AXRole") or ""
    if role not in ("AXButton", "AXLink", "AXStaticText", "AXGroup"):
        return False
    for attr in ("AXTitle", "AXDescription", "AXValue"):
        v = get_attr(el, attr)
        if isinstance(v, str) and "retry" in v.lower():
            return True
    return False


def match_button(el) -> bool:
    return (get_attr(el, "AXRole") or "") == "AXButton"


def enable_chromium_ax(app) -> None:
    """Chromium lazy-enables the AX tree; poke it."""
    # Standard attribute Chromium watches; safe to set even if ignored.
    set_attr(app, "AXManualAccessibility", True)
    set_attr(app, "AXEnhancedUserInterface", True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--retry", action="store_true",
                    help="only print elements whose label contains 'retry'")
    ap.add_argument("--press", action="store_true",
                    help="find Retry button and invoke its AXPress action")
    ap.add_argument("--all-buttons", action="store_true",
                    help="print all AXButton elements")
    args = ap.parse_args()

    if not AXIsProcessTrusted():
        print("ERROR: this process is NOT trusted for Accessibility.")
        print("Grant access in: System Settings -> Privacy & Security -> "
              "Accessibility, then restart the terminal.")
        return 2

    pid = find_antigravity_pid()
    if pid is None:
        print("Antigravity process not found (pgrep).")
        return 1
    print(f"Antigravity PID: {pid}")

    app = AXUIElementCreateApplication(pid)
    enable_chromium_ax(app)

    # Enumerate top-level windows for reference.
    wins = get_attr(app, "AXWindows") or []
    print(f"AXWindows: {len(wins)}")
    for i, w in enumerate(wins):
        title = get_attr(w, "AXTitle") or ""
        print(f"  win[{i}] title={title!r}")

    predicate = match_retry if (args.retry or args.press) else match_button
    if not (args.retry or args.press or args.all_buttons):
        predicate = match_retry  # default: retry-only

    hits: List = []
    for w in wins:
        walk(w, predicate, out=hits)

    print(f"\nMatching elements: {len(hits)}")
    for el, depth, path in hits:
        pos = get_point(el, "AXPosition")
        size = get_point(el, "AXSize")
        print(f"  depth={depth} path={path} {describe(el)} pos={pos} size={size}")

    if args.press:
        # Prefer an AXButton whose label is literally "Retry".
        def rank(item):
            el, _, _ = item
            t = (get_attr(el, "AXTitle") or "").strip().lower()
            role = get_attr(el, "AXRole") or ""
            return (
                0 if t == "retry" else 1,          # exact title first
                0 if role == "AXButton" else 1,    # buttons before others
            )
        hits.sort(key=rank)
        button_hits = [h for h in hits if (get_attr(h[0], "AXRole") or "") == "AXButton"]
        if not button_hits:
            print("\nNo AXButton matched 'retry'. AXPress skipped.")
            return 1
        el = button_hits[0][0]
        err = AXUIElementPerformAction(el, "AXPress")
        print(f"\nAXPress on {describe(el)} -> err={err}")
        return 0 if err == kAXErrorSuccess else 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
