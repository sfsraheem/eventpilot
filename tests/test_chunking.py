from rag.chunking import chunk_text, count_tokens

BRIEF = "# Brief\n\nIntro.\n\n## Speakers\n\n### Amira\n\nBio A.\n\n### Daniel\n\nBio D."


def test_headings_start_chunks_and_carry_their_path() -> None:
    assert chunk_text(BRIEF) == [
        "# Brief\n\nIntro.",
        "# Brief > ## Speakers > ### Amira\n\nBio A.",
        "# Brief > ## Speakers > ### Daniel\n\nBio D.",
    ]


def test_heading_with_no_text_produces_no_chunk() -> None:
    assert chunk_text("# Title\n\n## Empty\n\n## Full\n\nText.") == ["# Title > ## Full\n\nText."]


def test_sibling_heading_replaces_previous_one_in_path() -> None:
    chunks = chunk_text("## A\n\nx\n\n### A1\n\ny\n\n## B\n\nz")
    assert chunks[-1] == "## B\n\nz"
    assert chunks[1] == "## A > ### A1\n\ny"


def test_plain_text_without_headings_is_one_section() -> None:
    assert chunk_text("one\n\ntwo\n\nthree") == ["one\n\ntwo\n\nthree"]


def test_empty_input() -> None:
    assert chunk_text("") == [] and chunk_text("\n\n  \n") == []


def test_long_section_is_split_within_the_limit_with_overlap() -> None:
    paragraphs = [f"Paragraph {i}: " + " ".join(f"word{i}x{j}" for j in range(40)) for i in range(30)]
    text = "## Long\n\n" + "\n\n".join(paragraphs)
    chunks = chunk_text(text, max_tokens=200, overlap=30)
    assert len(chunks) > 3
    assert all(count_tokens(c) <= 200 for c in chunks)
    assert all(c.startswith("## Long\n\n") for c in chunks)  # path repeated on every piece
    # Each chunk after the first starts with the tail of the previous one (overlap).
    for prev, nxt in zip(chunks, chunks[1:]):
        prev_body = prev.removeprefix("## Long\n\n")
        first_line = nxt.removeprefix("## Long\n\n").split("\n\n")[0]
        assert first_line.strip() and first_line.strip() in prev_body


def test_one_huge_paragraph_is_cut_into_windows() -> None:
    text = " ".join(f"w{i}" for i in range(2000))  # no blank lines at all
    chunks = chunk_text(text, max_tokens=100, overlap=10)
    assert len(chunks) > 5 and all(count_tokens(c) <= 100 for c in chunks)


def test_sample_brief_keeps_each_speaker_in_one_chunk() -> None:
    with open("samples/devsummit_brief.md") as f:
        chunks = chunk_text(f.read())
    for name in ("Amira Haddad", "Daniel Okafor", "Priya Raman", "Lucas Moreau", "Mei Tanaka"):
        holding = [c for c in chunks if f"### {name}" in c]
        assert len(holding) == 1 and "Proposed talk" in holding[0]
