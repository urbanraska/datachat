"""Loading and chunking: real PDF/Word/text files built in memory, no network, no database."""
import pytest
from pypdf import PdfReader, PdfWriter

from app import config
from app.doc_loaders import DocumentRejected, load_file, split

from docfiles import make_docx, make_pdf


def _write(tmp_path, name, data: bytes):
    p = tmp_path / name
    p.write_bytes(data)
    return p


def test_text_and_markdown_load(tmp_path):
    for name in ("notes.txt", "notes.md"):
        docs = load_file(_write(tmp_path, name, b"# Title\n\nBeans ship free over 40 dollars.\n"), name)
        assert len(docs) == 1 and "ship free" in docs[0].page_content and docs[0].metadata["source"] == name


def test_pdf_gives_one_document_per_page_with_page_numbers(tmp_path):
    docs = load_file(_write(tmp_path, "a.pdf", make_pdf(["Returns within thirty days", "Shipping takes three days"])), "a.pdf")
    assert [d.metadata["page"] for d in docs] == [1, 2]
    assert "Returns" in docs[0].page_content and "Shipping" in docs[1].page_content


def test_docx_loads_text(tmp_path):
    docs = load_file(_write(tmp_path, "a.docx", make_docx(["Wholesale needs ten bags.", "Payment is net thirty."])), "a.docx")
    assert len(docs) == 1 and "ten bags" in docs[0].page_content and "net thirty" in docs[0].page_content


def test_chunks_keep_page_overlap_and_size(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DOC_CHUNK_SIZE", 200)
    monkeypatch.setattr(config, "DOC_CHUNK_OVERLAP", 40)
    text = " ".join(f"Sentence number {i} talks about roast level {i % 4}." for i in range(60))
    chunks = split(load_file(_write(tmp_path, "a.pdf", make_pdf([text[:900], text[900:1800]])), "a.pdf"))
    assert len(chunks) > 4
    assert all(len(c.content) <= 200 for c in chunks)
    assert {c.page for c in chunks} == {1, 2}
    assert [c.chunk_no for c in chunks] == list(range(len(chunks)))
    same_page = [c for c in chunks if c.page == 1]
    assert any(set(a.content.split()[-3:]) & set(b.content.split()[:12]) for a, b in zip(same_page, same_page[1:]))   # overlap


@pytest.mark.parametrize("name,data,fragment", [
    ("a.exe", b"MZ....", "not supported"),
    ("noext", b"hello there", "not supported"),
    ("fake.pdf", b"this is plain text", "not a PDF"),
    ("fake.docx", b"this is plain text", "not a Word file"),
    ("bin.txt", b"abc\x00\x01\x02binary", "binary"),
    ("empty.txt", b"   \n\n  ", "No readable text"),
    ("broken.pdf", b"%PDF-1.4\nnot really a pdf at all", "could not be read"),
])
def test_bad_files_are_refused_with_a_plain_message(tmp_path, name, data, fragment):
    with pytest.raises(DocumentRejected) as e:
        load_file(_write(tmp_path, name, data), name)
    assert fragment in str(e.value)


def test_pdf_without_text_is_explained(tmp_path):
    with pytest.raises(DocumentRejected, match="Scanned pages"):
        load_file(_write(tmp_path, "scan.pdf", make_pdf([""])), "scan.pdf")


def test_page_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DOC_MAX_PAGES", 1)
    with pytest.raises(DocumentRejected, match="limit is 1"):
        load_file(_write(tmp_path, "a.pdf", make_pdf(["one page of text here", "and a second page"])), "a.pdf")


def test_password_protected_pdf_is_refused(tmp_path):
    src = tmp_path / "plain.pdf"
    src.write_bytes(make_pdf(["secret words in this file"]))
    w = PdfWriter(clone_from=PdfReader(str(src)))
    w.encrypt("pw123")
    enc = tmp_path / "locked.pdf"
    with enc.open("wb") as f:
        w.write(f)
    with pytest.raises(DocumentRejected, match="password"):
        load_file(enc, "locked.pdf")


def test_text_too_short_is_refused(tmp_path):
    with pytest.raises(DocumentRejected, match="too short"):
        split(load_file(_write(tmp_path, "t.txt", b"hi"), "t.txt"))
