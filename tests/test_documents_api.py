"""Documents API: upload -> chunk -> embed -> store, and semantic search.
The embedder is the HashEmbedder fake (conftest), so no OpenAI calls."""

from fastapi.testclient import TestClient

from tests.conftest import make_event

BRIEF = open("samples/devsummit_brief.md", "rb").read()


def upload(client: TestClient, name: str = "brief.md", data: bytes = BRIEF, event_id: str | None = None):
    form = {"event_id": event_id} if event_id else {}
    return client.post("/documents", files={"file": (name, data, "text/markdown")}, data=form)


def minimal_pdf(text: str) -> bytes:
    """A one-page PDF with `text` in a standard font (xref offsets computed)."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for i, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF" % (len(objects) + 1, xref)
    return out


def test_upload_markdown_chunks_and_lists(client: TestClient) -> None:
    r = upload(client)
    assert r.status_code == 201
    assert r.json()["chunks"] == 8 and r.json()["event_id"] is None
    listed = client.get("/documents").json()
    assert [(d["filename"], d["chunks"]) for d in listed] == [("brief.md", 8)]


def test_upload_pdf(client: TestClient) -> None:
    r = client.post("/documents", files={"file": ("bio.pdf", minimal_pdf("Mei Tanaka teaches serverless"), "application/pdf")})
    assert r.status_code == 201 and r.json()["chunks"] == 1
    hits = client.post("/documents/search", json={"query": "serverless"}).json()
    assert "Mei Tanaka teaches serverless" in hits[0]["content"]


def test_rejects_unsupported_type_and_empty_files(client: TestClient) -> None:
    assert upload(client, "slides.pptx", b"x").json()["error"] == "unsupported_file_type"
    assert upload(client, "empty.md", b"\n\n  \n").json()["error"] == "empty_document"
    assert upload(client, "broken.pdf", b"not a pdf").json()["error"] == "unsupported_file_type"
    assert client.get("/documents").json() == []  # nothing half-stored


def test_rejects_large_files(client: TestClient) -> None:
    r = upload(client, data=b"a" * (5 * 1024 * 1024 + 1))
    assert r.status_code == 413 and r.json()["error"] == "file_too_large"


def test_upload_for_unknown_event_is_404(client: TestClient) -> None:
    assert upload(client, event_id="00000000-0000-0000-0000-000000000000").status_code == 404


def test_search_ranks_the_matching_speaker_first(client: TestClient) -> None:
    upload(client)
    hits = client.post("/documents/search", json={"query": "Kubernetes developer platform golden paths"}).json()
    assert len(hits) == 5  # top-k default
    assert "### Daniel Okafor" in hits[0]["content"]
    assert hits[0]["score"] > hits[1]["score"]
    assert hits[0]["filename"] == "brief.md"


def test_search_k_and_event_filter(client: TestClient) -> None:
    event = make_event(client)
    upload(client, "global.md", b"# Global\n\nKafka streaming notes.")
    upload(client, "event.md", b"# Event\n\nKafka streaming for this event.", event_id=event["id"])
    assert len(client.post("/documents/search", json={"query": "kafka", "k": 1}).json()) == 1
    scoped = client.post("/documents/search", json={"query": "kafka", "event_id": event["id"]}).json()
    assert [h["filename"] for h in scoped] == ["event.md"]


def test_search_validation(client: TestClient) -> None:
    assert client.post("/documents/search", json={"query": ""}).status_code == 422
    assert client.post("/documents/search", json={"query": "x", "k": 50}).status_code == 422


# ---------------------------------------------------------------- small-to-big expansion
SPEC_REQUEST = "Set up a 2-day tech conference called DevSummit on 10-11 March. 6 sessions, 4 speakers from the attached brief, and 10 sponsor booths."
SPEAKERS = ("Amira Haddad", "Daniel Okafor", "Priya Raman", "Lucas Moreau", "Mei Tanaka")


def test_small_document_comes_back_whole_and_in_order(client: TestClient) -> None:
    upload(client)
    hits = client.post("/documents/search", json={"query": SPEC_REQUEST, "expand_budget_tokens": 3000}).json()
    assert [h["chunk_index"] for h in hits] == list(range(8))  # all 8 chunks, document order
    assert all(h["expanded"] for h in hits)
    text = "\n".join(h["content"] for h in hits)
    assert all(f"### {name}" in text for name in SPEAKERS)       # every speaker is visible


def test_document_over_budget_falls_back_to_top_k(client: TestClient) -> None:
    upload(client)
    hits = client.post("/documents/search", json={"query": SPEC_REQUEST, "k": 5, "expand_budget_tokens": 100}).json()
    assert len(hits) == 5 and not any(h["expanded"] for h in hits)


def test_expansion_keeps_other_documents_hits(client: TestClient) -> None:
    upload(client)
    upload(client, "venue.md", b"# Venue\n\nDevSummit conference sponsor booths are in the main foyer.")
    hits = client.post("/documents/search", json={"query": "DevSummit conference sponsor booths",
                                                  "expand_budget_tokens": 3000}).json()
    files = [h["filename"] for h in hits]
    top = files[0]
    assert all(h["expanded"] for h in hits if h["filename"] == top)       # top doc whole...
    assert any(f != top for f in files)                                   # ...plus the other doc's hit
    assert files == sorted(files, key=lambda f: f != top)                 # expanded doc comes first


def test_no_expansion_unless_asked(client: TestClient) -> None:
    upload(client)
    hits = client.post("/documents/search", json={"query": SPEC_REQUEST}).json()
    assert len(hits) == 5 and not any(h["expanded"] for h in hits)
