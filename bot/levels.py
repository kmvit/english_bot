"""Правила сложности английской речи. Длина — ориентир приложения."""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Level:
    speed: float
    words: str
    maximum: int | None
    language: str
    follow_up: str
    beginner: bool = False

    def fits(self, text: str) -> bool:
        if not text.strip():
            return False
        if self.maximum is None:
            return True
        parts = [re.findall(r"[\w]+(?:['’]\w+)*", s) for s in re.split(r"[.!?…]+", text)]
        if sum(map(len, parts)) > self.maximum:
            return False
        if self.beginner:
            return (max(map(len, parts)) <= 6 and text.count("?") <= 1
                    and not re.search(r"\b(although|unless|whether|whereas|despite|nevertheless|"
                                      r"whatsoever|in order to|old enough to|would have)\b", text, re.I))
        return True


LEVELS = {
    "A1": Level(.78, "4-10", 10,
        "Absolute beginner. Use very common concrete words and simple present or simple past. "
        "No dependent clauses, idioms, figurative language, elaborate jokes or abstract questions. "
        "At most 6 words per sentence.", "Ask ONE question answerable in one word.", beginner=True),
    "A2": Level(.85, "10-18", 18,
        "Use simple everyday phrases about routines, past events or plans. Link ideas with and, "
        "but or because. Avoid idioms and nested clauses.", "Ask one concrete question."),
    "B1": Level(.92, "15-30", 30,
        "Use familiar conversational English, common phrasal verbs and simple reasons. "
        "Avoid obscure slang.", "Ask for a short story or opinion."),
    "B2": Level(.97, "25-45", 45,
        "Use varied clauses and natural collocations. An idiom is fine when clear in context.",
        "Invite the student to explain a trade-off, compare options or defend an opinion."),
    "C1": Level(1.0, "no fixed limit", None,
        "Speak naturally, with nuance, implicit meaning and precise vocabulary. Vary sentence "
        "structure and register to match the conversation. Be concise when appropriate.", "Ask a natural follow-up."),
}


def rules(level: str | None) -> Level:
    return LEVELS.get(level or "", LEVELS["A2"])


def guidance(level: str | None, *, dialogue: bool = True) -> str:
    key = level if level in LEVELS else "A2"
    spec = LEVELS[key]
    text = f"English level {key}. {spec.language}"
    if dialogue:
        length = (f"Aim for {spec.words} words TOTAL in the English reply. Never exceed "
                  f"{spec.maximum} words. Count before returning." if spec.maximum else
                  "No fixed word limit.")
        text += " " + spec.follow_up + " " + length
        if key in ("A1", "A2"):
            text += (" Level takes priority over the persona, previous replies and vocabulary lists. "
                     "Keep the chosen attitude through directness and short reactions. "
                     "In a sweary style a short swear is fine. Never insult the student. "
                     "Keep teaching comments outside the spoken reply. Explain errors in Russian.")
    return text
