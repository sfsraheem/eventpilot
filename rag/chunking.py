"""Structure-aware chunking.

Rules:
1. A Markdown heading (#, ##, ###...) always starts a new chunk, so each section (for
   example one speaker's bio) stays together instead of being cut in half.
2. Every chunk starts with its heading path ("# Brief > ## Speakers > ### Amira Haddad"),
   so a chunk still says what it's about when retrieved on its own.
3. A section longer than `max_tokens` is packed paragraph by paragraph into several
   chunks, each repeating the last ~`overlap` tokens of the previous one. A paragraph
   longer than `max_tokens` on its own is cut into token windows.
Plain text without headings is one section.

Tokens are counted with the tokenizer of the embedding model (cl100k_base for
text-embedding-3-small), so "~500 tokens" means what the model sees.
"""

import re
from dataclasses import dataclass
from functools import lru_cache

import tiktoken

HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")


@lru_cache
def _encoding() -> tiktoken.Encoding:
    return tiktoken.get_encoding("cl100k_base")


def count_tokens(text: str) -> int:
    return len(_encoding().encode(text))


@dataclass
class _Section:
    path: list[str]          # heading lines, outermost first
    paragraphs: list[str]


def _sections(text: str) -> list[_Section]:
    sections: list[_Section] = []
    stack: list[tuple[int, str]] = []  # (level, heading line)
    current = _Section(path=[], paragraphs=[])
    paragraph: list[str] = []

    def end_paragraph() -> None:
        if paragraph:
            current.paragraphs.append("\n".join(paragraph).strip())
            paragraph.clear()

    for line in text.splitlines():
        match = HEADING.match(line)
        if match:
            end_paragraph()
            if current.paragraphs:
                sections.append(current)
            level = len(match.group(1))
            stack = [(lvl, h) for lvl, h in stack if lvl < level] + [(level, line.strip())]
            current = _Section(path=[h for _, h in stack], paragraphs=[])
        elif line.strip():
            paragraph.append(line.rstrip())
        else:
            end_paragraph()
    end_paragraph()
    if current.paragraphs:
        sections.append(current)
    return sections


def _windows(text: str, size: int, overlap: int) -> list[str]:
    """Cut one oversized paragraph into token windows."""
    tokens = _encoding().encode(text)
    step = max(size - overlap, 1)
    return [_encoding().decode(tokens[i:i + size]) for i in range(0, len(tokens), step)
            if tokens[i:i + size]]


def _tail(text: str, n_tokens: int) -> str:
    tokens = _encoding().encode(text)
    return _encoding().decode(tokens[-n_tokens:]) if n_tokens > 0 else ""


def chunk_text(text: str, max_tokens: int = 500, overlap: int = 50) -> list[str]:
    """Split `text` into chunks of at most ~max_tokens (heading path included)."""
    if max_tokens <= overlap:
        raise ValueError("max_tokens must be larger than overlap")
    chunks: list[str] = []
    for section in _sections(text):
        header = " > ".join(section.path)
        budget = max_tokens - (count_tokens(header) + 2 if header else 0)
        if budget <= overlap:
            budget = max_tokens  # absurdly long headings: don't let them eat the chunk

        pieces: list[str] = []
        for p in section.paragraphs:
            pieces += _windows(p, budget, overlap) if count_tokens(p) > budget else [p]

        body: list[str] = []
        for piece in pieces:
            candidate = "\n\n".join([*body, piece])
            if body and count_tokens(candidate) > budget:
                done = "\n\n".join(body)
                chunks.append(f"{header}\n\n{done}" if header else done)
                carry = _tail(done, overlap)
                body = [carry, piece] if carry and count_tokens(f"{carry}\n\n{piece}") <= budget else [piece]
            else:
                body.append(piece)
        if body:
            done = "\n\n".join(body)
            chunks.append(f"{header}\n\n{done}" if header else done)
    return chunks
