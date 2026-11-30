# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Safety gate: every command passes here before any executor sees it."""
from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from typing import Callable

from .commands import Command


class Mode(str, Enum):
    DRY_RUN = "dry-run"   # default: plan and log, execute nothing
    GUIDE = "guide"       # point/say/done only, never acts
    DRIVE = "drive"       # real mouse/keyboard (requires --live + confirmation)
    BACKGROUND = "background"  # act inside one app via UI Automation
                               # elements (#N); pointer never moves


_ANNOTATION_VERBS = {"circle", "arrow", "box", "note"}
_GUIDE_ALLOWED = {"point", "say", "done", "wait"} | _ANNOTATION_VERBS
# Background mode may only act through the element table: pixel input would
# move the user's pointer / steal focus, which is drive mode's job.
_BACKGROUND_ALLOWED = {"press_element", "focus_element", "type_element",
                       "point", "say", "done", "wait"} | _ANNOTATION_VERBS
_ELEMENT_VERBS = {"press_element", "focus_element", "type_element"}
_NON_ACTING = {"point", "say", "done", "wait", "move"} | _ANNOTATION_VERBS
_CREDENTIAL_RE = re.compile(
    r"\b(password|passcode|otp|one[- ]time (code|password|pin)|2fa code|"
    r"verification code|cvv|card number)\b", re.IGNORECASE)
_RISKY_RE = re.compile(
    r"\b(send|delete|remove|erase|pay|payment|purchase|buy|checkout|transfer|"
    r"submit|confirm order|place order|empty (the )?trash|uninstall)\b",
    re.IGNORECASE)

# --- Trading profile -------------------------------------------------------
# Order actions are refused outright in the trading profile: the user places
# and closes his own trades; Winfall only guides, reports and controls the
# app stack around the session.
_ORDER_RE = re.compile(
    r"\b(buy|sell|short sell|place (an? |the )?order|order (buy|sell)|"
    r"square ?off|exit (the |my )?trade|close (the |my )?trade|"
    r"close (the |my )?position|exit (the |my )?position|"
    r"arm (the )?executor|disarm|go live|live mode|enable live|"
    r"take (the )?trade|enter (the )?trade|book profit)\b",
    re.IGNORECASE)
# Broker/executor windows: guide-only. No drive input, no screenshots.
DEFAULT_BROKER_PATTERNS = (
    "dhan", "angel", "kite", "zerodha", "upstox", "executor", "broker",
)
# Bridge processes are never closed by stack control.
DEFAULT_BRIDGE_PATTERNS = ("vscode_bridge", "vscode-bridge", "bridge")
_ACTING_VERBS = {"click", "double", "drag", "scroll", "type", "press",
                 "open", "click_at_cursor", "double_at_cursor",
                 "press_element", "focus_element", "type_element"}


def is_risky_text(text: str) -> bool:
    """True if text mentions an irreversible action needing confirmation."""
    return bool(text) and bool(_RISKY_RE.search(text))


def is_credential_text(text: str) -> bool:
    return bool(text) and bool(_CREDENTIAL_RE.search(text))


def is_order_action(text: str) -> bool:
    """True if the text asks to place/modify/close a trade or go live."""
    return bool(text) and bool(_ORDER_RE.search(text))


def is_broker_window(title: str, patterns=DEFAULT_BROKER_PATTERNS) -> bool:
    if not title:
        return False
    low = title.lower()
    return any(p.lower() in low for p in patterns if p)


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str
    simulated: bool = False  # allowed, but nothing will actually happen


class SafetyGate:
    def __init__(self, mode: Mode = Mode.DRY_RUN,
                 confirm: Callable[[str], bool] | None = None,
                 profile: str = "default",
                 broker_patterns=DEFAULT_BROKER_PATTERNS,
                 foreground_title_fn: Callable[[], str] | None = None,
                 target_title: str = "",
                 target_title_fn: Callable[[], str] | None = None,
                 confirm_risky: bool = True) -> None:
        self.mode = Mode(mode)
        self.confirm = confirm
        self.profile = profile
        self.broker_patterns = tuple(broker_patterns)
        self.foreground_title_fn = foreground_title_fn
        # Background mode acts on a target window that may not be in front.
        self.target_title = target_title
        self.target_title_fn = target_title_fn
        # App setting: may skip the risky prompt only. Credential and
        # order refusals above are unconditional.
        self.confirm_risky = confirm_risky

    @property
    def trading(self) -> bool:
        return self.profile == "trading"

    def _foreground_title(self) -> str:
        if self.foreground_title_fn is None:
            return ""
        try:
            return self.foreground_title_fn() or ""
        except Exception:
            return ""

    def _target_title(self) -> str:
        if self.target_title_fn is not None:
            try:
                return self.target_title_fn() or ""
            except Exception:
                return ""
        return self.target_title or ""

    def broker_foreground(self) -> bool:
        return self.trading and is_broker_window(
            self._foreground_title(), self.broker_patterns)

    def broker_target(self) -> bool:
        """Background-mode target (or foreground) is a broker/executor window.

        Applies in every profile: background acting inside a broker app is
        never allowed, trading profile or not.
        """
        title = self._target_title() or self._foreground_title()
        return is_broker_window(title, self.broker_patterns)

    def capture_decision(self) -> Decision:
        """May a screenshot be taken/sent to a model right now?"""
        if self.broker_foreground():
            return Decision(
                False, "capture refused: broker/executor window in front "
                       "(privacy); guide mode point/say only")
        return Decision(True, "ok")

    def check(self, command: Command, task_text: str = "") -> Decision:
        if self.trading and command.verb in _ACTING_VERBS:
            # Orders are refused outright, in every mode, even confirmed.
            if is_order_action(task_text) or is_order_action(command.text or ""):
                return Decision(
                    False, "refused: Winfall never places, modifies or "
                           "closes trades; that is always your own action")
            # Broker/executor windows are guide-only.
            if self.broker_foreground():
                if self.mode in (Mode.DRIVE, Mode.BACKGROUND):
                    return Decision(
                        False, "refused: broker/executor window in front; "
                               "guide mode (point/say) only, never drive input")
                if self.mode is Mode.DRY_RUN:
                    return Decision(
                        True, "dry-run only: this would be refused live "
                              "(broker/executor window)", simulated=True)
        # Background mode: element verbs only, and never inside a
        # broker/executor target window (any profile).
        if self.mode is Mode.BACKGROUND:
            if command.verb not in _BACKGROUND_ALLOWED:
                return Decision(
                    False, f"background mode acts only via elements (#N): "
                           f"{command.verb} blocked (use drive mode for "
                           f"pixel input)")
            if command.verb in _ELEMENT_VERBS and self.broker_target():
                return Decision(
                    False, "refused: broker/executor target window; "
                           "guide mode (point/say) only, never background "
                           "input")
        # Credentials are never typed, in any mode, even with confirmation.
        if command.verb in ("type", "type_element") and (
                _CREDENTIAL_RE.search(command.text or "")
                or _CREDENTIAL_RE.search(task_text)):
            return Decision(False, "refused: typing credentials/OTP is never allowed")

        if self.mode is Mode.GUIDE and command.verb not in _GUIDE_ALLOWED:
            return Decision(False, f"guide mode never acts: {command.verb} blocked")

        risky_text = " ".join(filter(None, [task_text, command.text or ""]))
        if (self.confirm_risky and command.verb not in _NON_ACTING
                and _RISKY_RE.search(risky_text)):
            if self.mode is Mode.DRY_RUN:
                return Decision(True, "risky action (dry-run: would ask first)",
                                simulated=True)
            prompt = (f"Risky action requested: {command}\n"
                      f"Task: {task_text or '(none)'}\nAllow it?")
            if self.confirm is None:
                return Decision(False, "risky action needs confirmation; none available")
            if not self.confirm(prompt):
                return Decision(False, "confirmation denied by user")
            return Decision(True, "risky action confirmed by user")

        if self.mode is Mode.DRY_RUN:
            return Decision(True, "dry-run", simulated=True)
        return Decision(True, "ok")
