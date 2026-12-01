"""Data model shared by every extractor and renderer."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterator


@dataclass
class Block:
    """One unit of content. ``text`` is always ready-to-print Markdown: text taken from the
    paper is escaped (``safety.escape_text``), so the only live markup is the converter's own.

    kind: paragraph | equation | figure | table | algorithm | list | code | quote
    data: kind-specific extras (latex, number, label, caption, images, rows, warnings, ...)
    """

    kind: str
    text: str
    data: dict = field(default_factory=dict)

    def warn(self, message: str) -> "Block":
        notes = self.data.setdefault("warnings", [])
        if message not in notes:
            notes.append(message)
        return self

    def markdown(self) -> str:
        """The block's Markdown, preceded by its warnings as "> ⚠ papermd: ..." lines."""
        lines = [warning_line(note) for note in self.data.get("warnings", ())]
        return "\n".join(lines + [self.text]) if self.text else "\n".join(lines)


WARNING_PREFIX = "> ⚠ papermd: "


def warning_line(message: str) -> str:
    return WARNING_PREFIX + message


@dataclass
class Section:
    title: str = ""
    level: int = 1  # 1 = document root, 2 = section, 3 = subsection, ...
    number: str = ""  # "3", "3.1", "Appendix A"
    id: str = ""
    kind: str = "section"  # section | appendix | acknowledgements | footnotes | loose
    blocks: list[Block] = field(default_factory=list)
    subsections: list["Section"] = field(default_factory=list)

    @property
    def heading(self) -> str:
        return f"{self.number} {self.title}".strip()

    def walk(self) -> Iterator["Section"]:
        yield self
        for sub in self.subsections:
            yield from sub.walk()

    def char_count(self) -> int:
        return sum(len(b.text) for s in self.walk() for b in s.blocks)


@dataclass
class Reference:
    id: str = ""
    label: str = ""
    text: str = ""
    doi: str = ""
    arxiv_id: str = ""
    url: str = ""


@dataclass
class Footnote:
    number: int
    text: str


@dataclass
class Document:
    title: str = ""  # Markdown, like Section.title, Reference.text and Footnote.text
    authors: list[str] = field(default_factory=list)  # plain text, like Reference.label and meta
    abstract: str = ""  # Markdown
    body: Section = field(default_factory=Section)
    references: list[Reference] = field(default_factory=list)
    footnotes: list[Footnote] = field(default_factory=list)
    source: str = ""  # arxiv-html | ar5iv | arxiv-pdf | pdf | html
    source_url: str = ""
    arxiv_id: str = ""
    version: str = ""
    meta: dict = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def sections(self) -> Iterator[Section]:
        """Every section below the root, depth first."""
        for sub in self.body.subsections:
            yield from sub.walk()

    def blocks(self, kind: str | None = None) -> Iterator[Block]:
        for sec in self.body.walk():
            for block in sec.blocks:
                if kind is None or block.kind == kind:
                    yield block

    def stats(self) -> dict:
        count = lambda kind: sum(1 for _ in self.blocks(kind))  # noqa: E731
        return {
            "sections": sum(1 for s in self.sections() if s.title),
            "characters": self.body.char_count() + len(self.abstract),
            "equations": count("equation"),
            "figures": count("figure"),
            "tables": count("table"),
            "references": len(self.references),
            "footnotes": len(self.footnotes),
        }

    # Convenience wrappers so `doc.to_markdown()` works from the Python API.
    def to_markdown(self, **options) -> str:
        from .render import RenderOptions, to_markdown

        return to_markdown(self, RenderOptions(**options))

    def to_text(self, **options) -> str:
        from .render import RenderOptions, to_text

        return to_text(self, RenderOptions(**options))

    def to_dict(self, **options) -> dict:
        from .render import RenderOptions, to_dict

        return to_dict(self, RenderOptions(**options))
