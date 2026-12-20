"""
core/permission_gate.py — Safety layer. Checks plans before execution.

- Hard-blocks payment / banking / checkout / purchase tasks.
- Flags destructive operations (delete, format, uninstall, ...) so the agent
  asks for an extra explicit confirmation.
- Internet is off by default; the agent must obtain per-task consent before
  any outbound connection (web learning, web research, downloads).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List

PAYMENT_KEYWORDS = [
    "payment", "checkout", "pay now", "bank", "credit card", "debit card",
    "upi", "wallet", "net banking", "purchase", "buy now", "place order",
    "card number", "cvv", "wire transfer", "netbanking", "paypal", "stripe",
]

DESTRUCTIVE_KEYWORDS = [
    "delete", "remove", "uninstall", "format", "wipe", "erase", "shutdown",
    "restart", "factory reset", "overwrite",
]

INTERNET_KEYWORDS = [
    "internet", "web", "online", "search the web", "google", "download",
    "website", "http://", "https://",
]


@dataclass
class GateVerdict:
    allowed: bool = True
    payment_blocked: bool = False
    destructive: bool = False
    needs_internet: bool = False
    reasons: List[str] = field(default_factory=list)

    def __bool__(self) -> bool:  # truthy when allowed
        return self.allowed


class PermissionGate:
    def __init__(self, config: dict):
        self.config = config or {}
        perms = self.config.get("permissions", {}) or {}
        self.block_payment_pages = bool(perms.get("block_payment_pages", True))
        self.require_confirm_before_write = bool(perms.get("require_confirm_before_write", True))
        self.require_confirm_before_delete = bool(perms.get("require_confirm_before_delete", True))
        self.require_confirm_before_install = bool(perms.get("require_confirm_before_install", True))
        self.internet_off_by_default = bool(perms.get("internet_off_by_default", True))

    # ------------------------------------------------------------------
    @staticmethod
    def _kw_pattern(kw: str) -> "re.Pattern[str]":
        """Whole-word matcher that tolerates simple inflections.

        Substring matching was too eager ("eraser" contained "erase",
        "information" contained "format"), so keywords only match as words,
        allowing plain suffixes such as -s / -ed / -ing / -ting.
        """
        variants = {kw, kw + "s", kw + "es", kw + "ed", kw + "d", kw + "ing"}
        if kw.endswith("e"):
            stem = kw[:-1]
            variants |= {stem + "ing", stem + "ed", stem + "es"}
        if len(kw) > 3 and kw[-1].isalpha():
            variants |= {kw + kw[-1] + "ing", kw + kw[-1] + "ed"}
        alts = "|".join(re.escape(v) for v in sorted(variants, key=len, reverse=True))
        return re.compile(r"(?<![a-z0-9])(?:" + alts + r")(?![a-z0-9])")

    @classmethod
    def _find(cls, text_lower: str, keywords: List[str]):
        for kw in keywords:
            if cls._kw_pattern(kw).search(text_lower):
                return kw
        return None

    def evaluate(self, text: str, needs_internet: bool = False) -> GateVerdict:
        """Full structured risk assessment of a plan/request."""
        t = str(text or "").lower()
        v = GateVerdict()
        kw = self._find(t, PAYMENT_KEYWORDS)
        if self.block_payment_pages and kw:
            v.allowed = False
            v.payment_blocked = True
            v.reasons.append(f"payment/banking keyword: '{kw}'")
        dkw = self._find(t, DESTRUCTIVE_KEYWORDS)
        if dkw:
            v.destructive = True
            v.reasons.append(f"destructive keyword: '{dkw}'")
        if needs_internet or self._find(t, INTERNET_KEYWORDS):
            v.needs_internet = True
            v.reasons.append("needs internet")
        return v

    def check_plan(self, plan_text: str) -> bool:
        """
        Returns True if the plan is allowed to execute, False if blocked.
        Prints the reason if blocked.
        """
        verdict = self.evaluate(plan_text)
        if not verdict.allowed:
            print(f"[PermissionGate] BLOCKED: {', '.join(verdict.reasons)}")
            return False
        if verdict.destructive:
            print("[PermissionGate] Destructive action detected in plan — user must confirm explicitly.")
        if verdict.needs_internet and self.internet_off_by_default:
            print("[PermissionGate] Plan mentions internet — user consent is required first.")
        return True

    def requires_internet_permission(self, plan_text: str) -> bool:
        t = str(plan_text or "").lower()
        return any(kw in t for kw in INTERNET_KEYWORDS) or any(
            kw in t for kw in ["download", "website", "google"]
        )

    # Convenience helpers ---------------------------------------------------
    def is_payment_request(self, text: str) -> bool:
        return bool(self.block_payment_pages and self._find(str(text or "").lower(), PAYMENT_KEYWORDS))

    def is_destructive(self, text: str) -> bool:
        return bool(self._find(str(text or "").lower(), DESTRUCTIVE_KEYWORDS))

    def confirm_word_ok(self, text: str) -> bool:
        """For destructive actions: user must clearly confirm."""
        t = str(text or "").strip().lower()
        return bool(re.search(r"\b(confirm|i confirm|yes[, ]+confirm|proceed[, ]+confirm|haan[, ]+confirm)\b", t))
