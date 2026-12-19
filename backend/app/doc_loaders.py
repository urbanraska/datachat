"""Document loading and chunking for the "Ask your documents" feature (Phase 3b), built on LangChain.

Two LangChain pieces are used:
* `BaseLoader` + `Document` (langchain-core): every file type gets a small loader that yields Documents, one per page
  (PDF) or one per file (text, Word). A Document is just `page_content` text plus a `metadata` dict.
* `RecursiveCharacterTextSplitter` (langchain-text-splitters): cuts each Document into overlapping chunks, preferring to
  break at paragraphs, then lines, then sentences, then words. Metadata (file, page) is copied onto every chunk.

Why our own loaders and not langchain-community's PyPDFLoader: that package is being retired by the LangChain team, and
a loader is only ~15 lines on top of pypdf. The interface is the same (`lazy_load()` yields Documents), so swapping in
another loader later changes one line. See docs/adr/0004-document-qa.md.

Everything here is offline: no network, no database, no model.
"""
from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from langchain_core.document_loaders import BaseLoader
from langchain_core.documents import Document
from langchain_text_splitters import RecursiveCharacterTextSplitter

from . import config

ALLOWED_EXTENSIONS = (".pdf", ".docx", ".txt", ".md")
MIN_CHUNK_CHARS = 15


class DocumentRejected(ValueError):
    """The file cannot be used. The message is written for the person who uploaded it, so the API shows it as is."""


@dataclass
class Chunk:
    chunk_no: int
    page: int | None
    content: str


def _clean(text: str) -> str:
    text = text.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t\f\v]+", " ", text)
    text = re.sub(r" ?\n ?", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


class PdfLoader(BaseLoader):
    """One Document per page, with metadata {source, page}. Page numbers start at 1."""

    def __init__(self, path: Path, name: str):
        self.path, self.name = Path(path), name

    def lazy_load(self) -> Iterator[Document]:
        from pypdf import PdfReader
        try:
            reader = PdfReader(str(self.path))
            if reader.is_encrypted and not reader.decrypt(""):
                raise DocumentRejected("This PDF is password protected. Remove the password and upload it again.")
            pages = list(reader.pages)
        except DocumentRejected:
            raise
        except Exception:
            raise DocumentRejected("This PDF could not be read. It may be damaged.") from None
        if len(pages) > config.DOC_MAX_PAGES:
            raise DocumentRejected(f"This PDF has {len(pages)} pages. The limit is {config.DOC_MAX_PAGES}.")
        for i, page in enumerate(pages):
            try:
                text = page.extract_text() or ""
            except Exception:
                text = ""
            yield Document(page_content=_clean(text), metadata={"source": self.name, "page": i + 1})


class DocxLoader(BaseLoader):
    """One Document for the whole Word file (Word has no fixed pages), so no page number."""

    def __init__(self, path: Path, name: str):
        self.path, self.name = Path(path), name

    def lazy_load(self) -> Iterator[Document]:
        import docx2txt
        try:
            text = docx2txt.process(str(self.path))
        except Exception:
            raise DocumentRejected("This Word file could not be read. It may be damaged.") from None
        yield Document(page_content=_clean(text), metadata={"source": self.name})


class TextLoader(BaseLoader):
    """Plain text and Markdown."""

    def __init__(self, path: Path, name: str):
        self.path, self.name = Path(path), name

    def lazy_load(self) -> Iterator[Document]:
        raw = Path(self.path).read_bytes()
        if b"\x00" in raw[:4096]:
            raise DocumentRejected("This file looks like a binary file, not text.")
        yield Document(page_content=_clean(raw.decode("utf-8", errors="replace")), metadata={"source": self.name})


def load_file(path: Path, filename: str) -> list[Document]:
    """Pick the loader by extension, check the file really is that type, and return Documents that have text."""
    ext = Path(filename).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise DocumentRejected(f"Files of type {ext or 'without an extension'} are not supported. Use PDF, Word (.docx), .txt or .md.")
    path = Path(path)
    head = path.read_bytes()[:8]
    if ext == ".pdf" and not head.startswith(b"%PDF"):
        raise DocumentRejected("This file is named .pdf but is not a PDF.")
    if ext == ".docx" and not zipfile.is_zipfile(path):
        raise DocumentRejected("This file is named .docx but is not a Word file.")
    loader = {".pdf": PdfLoader, ".docx": DocxLoader, ".txt": TextLoader, ".md": TextLoader}[ext](path, filename)
    docs = [d for d in loader.lazy_load() if d.page_content.strip()]
    if not docs:
        raise DocumentRejected("No readable text was found. Scanned pages are images, and this app does not read images.")
    return docs


def make_splitter() -> RecursiveCharacterTextSplitter:
    return RecursiveCharacterTextSplitter(chunk_size=config.DOC_CHUNK_SIZE, chunk_overlap=config.DOC_CHUNK_OVERLAP,
                                          add_start_index=True)


def split(docs: list[Document]) -> list[Chunk]:
    """Cut the Documents into chunks. Chunks keep their page number; tiny leftovers are dropped."""
    out: list[Chunk] = []
    for piece in make_splitter().split_documents(docs):
        text = piece.page_content.strip()
        if len(text) >= MIN_CHUNK_CHARS:
            out.append(Chunk(len(out), piece.metadata.get("page"), text))
    if not out:
        raise DocumentRejected("The text in this file is too short to use.")
    return out
