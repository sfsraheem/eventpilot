"""Turn an uploaded file into plain text."""

import io
from pathlib import PurePath

from pypdf import PdfReader

SUPPORTED = {".txt", ".md", ".pdf"}


class UnsupportedFile(ValueError):
    pass


def extract_text(filename: str, data: bytes) -> str:
    suffix = PurePath(filename).suffix.lower()
    if suffix not in SUPPORTED:
        raise UnsupportedFile(f"'{suffix or filename}' is not supported; upload .txt, .md or .pdf")
    if suffix == ".pdf":
        try:
            reader = PdfReader(io.BytesIO(data))
            return "\n\n".join((page.extract_text() or "").strip() for page in reader.pages)
        except Exception as exc:  # malformed PDFs raise many different errors
            raise UnsupportedFile(f"could not read PDF: {exc}") from exc
    return data.decode("utf-8", errors="replace")
