# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Local heuristic decider: typed yes/no questions answered offline.

Transparent keyword rules only — no network, no model. The planner model is
reserved for planning; these bounded judgments stay local and free.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .safety import _CREDENTIAL_RE, _RISKY_RE

_WAKE_RE = re.compile(r"\b(winfall|hey winfall|ok winfall)\b", re.IGNORECASE)
_DONE_RE = re.compile(r"\b(done|finished|complete|success|saved|sent|created)\b",
                      re.IGNORECASE)
_ERROR_RE = re.compile(r"\b(error|failed|not found|denied|invalid|try again)\b",
                       re.IGNORECASE)


@dataclass(frozen=True)
class Answer:
    value: bool
    reason: str


class LocalDecider:
    def is_addressed_to_agent(self, transcript: str) -> Answer:
        if _WAKE_RE.search(transcript):
            return Answer(True, "wake word present")
        return Answer(False, "no wake word; treat as ambient speech")

    def is_risky(self, text: str) -> Answer:
        if _CREDENTIAL_RE.search(text):
            return Answer(True, "mentions credentials/OTP")
        if _RISKY_RE.search(text):
            return Answer(True, "mentions an irreversible action")
        return Answer(False, "no risky keywords")

    def is_done(self, task: str, observation: str) -> Answer:
        if _ERROR_RE.search(observation):
            return Answer(False, "observation shows an error")
        if _DONE_RE.search(observation):
            return Answer(True, "observation reports completion")
        return Answer(False, "no completion signal yet")

    def answer(self, kind: str, text: str, context: str = "") -> Answer:
        if kind == "addressed":
            return self.is_addressed_to_agent(text)
        if kind == "risky":
            return self.is_risky(text)
        if kind == "done":
            return self.is_done(text, context)
        raise ValueError(f"unknown question kind: {kind!r} (addressed|risky|done)")


class ModelDecider:
    """Fast-decider split: a small model answers typed yes/no questions.

    ``spec`` is ``local`` (offline rules, default), ``off`` (always defer:
    risky=True, done=False, addressed=False — the safe answer), or a
    ``vendor:model`` spec resolved through providers.make_provider. Any
    model failure falls back to the local decider, never to "yes" on
    risk. ``provider`` is injectable for tests.
    """

    def __init__(self, spec: str = "local", provider=None, env=None) -> None:
        self.spec = (spec or "local").strip()
        self.local = LocalDecider()
        self.provider = provider
        self._env = env
        if self.spec not in ("local", "off") and self.provider is None:
            from .providers import make_provider
            self.provider = make_provider(self.spec, env=env)

    def answer(self, kind: str, text: str, context: str = "") -> Answer:
        if kind not in ("addressed", "risky", "done"):
            raise ValueError(f"unknown question kind: {kind!r}")
        if self.spec == "off":
            safe = {"risky": True, "done": False, "addressed": False}[kind]
            return Answer(safe, "decider off: safe default")
        if self.provider is None:
            return self.local.answer(kind, text, context)
        # Credential/risky keywords never reach the model as a "no":
        # the local hard rules win first.
        if kind == "risky":
            local = self.local.is_risky(text)
            if local.value:
                return local
        question = {
            "addressed": "Is this speech addressed to the assistant "
                         "Winfall? Answer yes or no only.",
            "risky": "Does this action send, delete, pay, submit or "
                     "otherwise do something hard to undo? "
                     "Answer yes or no only.",
            "done": "Does the observation show the task is finished? "
                    "Answer yes or no only.",
        }[kind]
        prompt = f"{question}\nText: {text}"
        if context:
            prompt += f"\nObservation: {context}"
        try:
            reply = self.provider.complete_text(
                prompt, system="You answer yes or no only.").strip().lower()
        except Exception as exc:
            fallback = self.local.answer(kind, text, context)
            return Answer(fallback.value,
                          f"decider model failed ({exc}); local: "
                          f"{fallback.reason}")
        if reply.startswith("yes"):
            return Answer(True, f"decider model {self.spec}: yes")
        if reply.startswith("no"):
            return Answer(False, f"decider model {self.spec}: no")
        fallback = self.local.answer(kind, text, context)
        return Answer(fallback.value,
                      f"decider model unclear ({reply[:40]!r}); local: "
                      f"{fallback.reason}")

    # Same surface as LocalDecider.
    def is_addressed_to_agent(self, transcript: str) -> Answer:
        return self.answer("addressed", transcript)

    def is_risky(self, text: str) -> Answer:
        return self.answer("risky", text)

    def is_done(self, task: str, observation: str) -> Answer:
        return self.answer("done", task, observation)


def make_decider(spec: str | None = None, env=None):
    """--decider local|off|vendor:model (default local)."""
    return ModelDecider(spec or "local", env=env)
