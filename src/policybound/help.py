"""Search a business's help pages, for questions no tool covers (shipping charges, COD, warranty, shades...).

Each page is a markdown file: `# Title`, then `## Section` headings. Every section is one searchable passage, and
results carry the page and section they came from, so answers can say where they came from.

Ranking is BM25 (the usual keyword-search formula: rare words count more, repeated words count less and less,
long sections don't win just for being long), with a small stemmer and stop-word list. No embeddings: a help centre
has a few dozen sections, and exact words like "COD", "warranty" or "shade" carry most of the meaning.

When nothing scores above a low floor, `search` returns no results instead of the least-bad match, and the tool
tells the agent to hand the question to a person rather than guess. Above the floor, deciding whether a passage
actually answers the question is left to the model: on a few dozen sections, a keyword score can't tell "do you
ship to Nepal" (answered: India only) from "do you deliver on Sundays" (not answered).
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

STOP = set("""a an and are as at be been but by can could did do does for from had has have how i if in into is it
its me my no not of on or our please so that the their them then there these they this to too us was we were what
when where which who why will with would you your yours i'm i've it's don't can't hi hello thanks thank hey get got
want like need know tell much many also just any some all more ok yes there here one""".split())
WORD = re.compile(r"[a-z0-9₹]+")
K1, B = 1.2, 0.75
MIN_SCORE = 1.2  # below this a match is a coincidence of common words (tuned on the questions in tests/test_help.py)
SYNONYMS = {"cod": "cash delivery", "emi": "instalments emi", "gstin": "gstin gst invoice"}


def _stem(word: str) -> str:
    """A light stemmer: shipping, shipped, ships -> ship; deliveries, delivery, delivered -> deliver."""
    for suffix, keep in (("ies", "y"), ("ing", ""), ("ed", ""), ("es", ""), ("s", "")):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3 and not word.endswith("ss"):
            word = word[: -len(suffix)] + keep
            if suffix in ("ing", "ed") and len(word) > 3 and word[-1] == word[-2] and word[-1] not in "aeiouls":
                word = word[:-1]  # shipp -> ship
            break
    if word.endswith("ery") and len(word) > 5:
        word = word[:-1]  # delivery -> deliver
    if word.endswith("er") and len(word) > 6:
        word = word[:-2] if word[:-2].endswith("iv") else word  # deliver -> deliv, so 'delivering' meets 'delivery'
    return word


def tokens(text: str) -> list[str]:
    words = WORD.findall(text.lower().replace("-", " "))
    expanded = []
    for w in words:
        expanded += SYNONYMS.get(w, w).split()
    return [_stem(w) for w in expanded if w not in STOP]


@dataclass
class Section:
    page: str  # the page's title
    slug: str  # the file name, without .md
    heading: str
    text: str

    @property
    def source(self) -> str:
        return f"{self.page} › {self.heading}"


def parse_page(path: Path) -> list[Section]:
    lines = path.read_text().splitlines()
    title = next((ln[2:].strip() for ln in lines if ln.startswith("# ")), path.stem.replace("-", " ").title())
    sections: list[Section] = []
    heading, body = None, []
    for line in lines + ["## "]:
        if line.startswith("## "):
            if heading is not None and " ".join(body).strip():
                sections.append(Section(title, path.stem, heading, " ".join(b.strip() for b in body).strip()))
            heading, body = line[3:].strip(), []
        elif not line.startswith("# ") and heading is not None:
            body.append(line)
    return sections


class HelpIndex:
    def __init__(self, sections: list[Section]):
        self.sections = sections
        # the heading counts twice: it says what the section is about
        self.docs = [tokens(f"{s.heading} {s.heading} {s.text}") for s in sections]
        self.tf = [Counter(d) for d in self.docs]
        self.avgdl = sum(map(len, self.docs)) / len(self.docs) if self.docs else 0
        df = Counter(t for d in self.docs for t in set(d))
        n = len(self.docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    @classmethod
    def from_dir(cls, directory: Path) -> HelpIndex:
        pages = sorted(directory.glob("*.md")) if directory.is_dir() else []
        return cls([s for p in pages for s in parse_page(p)])

    def __len__(self) -> int:
        return len(self.sections)

    @property
    def pages(self) -> list[str]:
        return list(dict.fromkeys(s.page for s in self.sections))

    def score(self, query: str) -> list[tuple[float, int]]:
        q = set(tokens(query))
        scored = []
        for i, tf in enumerate(self.tf):
            dl = len(self.docs[i])
            s = sum(self.idf[t] * tf[t] * (K1 + 1) / (tf[t] + K1 * (1 - B + B * dl / self.avgdl))
                    for t in q if t in tf)
            if s:
                scored.append((s, i))
        return sorted(scored, reverse=True)

    def search(self, query: str, k: int = 3, min_score: float = MIN_SCORE) -> list[dict]:
        """The best sections for a question: at most k, none under the floor, none under half the best score."""
        scored = self.score(query)
        if not scored or scored[0][0] < min_score:
            return []
        floor = max(min_score, scored[0][0] / 2)
        return [{"source": self.sections[i].source, "page": self.sections[i].page,
                 "section": self.sections[i].heading, "text": self.sections[i].text, "score": round(s, 2)}
                for s, i in scored[:k] if s >= floor]
