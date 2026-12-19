"""The chunk stores. The memory store always runs; the Postgres (pgvector) store runs with DATACHAT_PG_TEST=1."""
import os

import pytest

from app.doc_loaders import Chunk
from app.docstore import MemoryDocStore, PgDocStore

PG = os.getenv("DATACHAT_PG_TEST") == "1"
DIM = 4


@pytest.fixture(params=["memory", pytest.param("pg", marks=pytest.mark.skipif(not PG, reason="needs Postgres (set DATACHAT_PG_TEST=1)"))])
def st(request):
    if request.param == "memory":
        yield MemoryDocStore()
        return
    s = PgDocStore(DIM)
    s.ping()
    s.purge_older_than(-1)                                  # start clean
    yield s
    s.purge_older_than(-1)


def _chunks(texts, page=1):
    return [Chunk(i, page, t) for i, t in enumerate(texts)]


A = [1.0, 0.0, 0.0, 0.0]
B = [0.0, 1.0, 0.0, 0.0]
C = [0.7, 0.7, 0.0, 0.0]


def test_add_list_and_count(st):
    info = st.add("ws1", "a.pdf", 2, _chunks(["alpha", "beta"]), [A, B])
    assert info.chunks == 2 and info.pages == 2
    assert [d.name for d in st.list("ws1")] == ["a.pdf"]
    assert st.chunk_count("ws1") == 2 and st.chunk_count("other") == 0


def test_search_orders_by_similarity(st):
    st.add("ws1", "a.pdf", 1, _chunks(["about A", "about B", "about both"], page=3), [A, B, C])
    hits = st.search("ws1", [1.0, 0.1, 0.0, 0.0], 3)
    assert [h.content for h in hits] == ["about A", "about both", "about B"]
    assert hits[0].similarity > hits[1].similarity > hits[2].similarity
    assert hits[0].page == 3 and hits[0].name == "a.pdf"
    assert len(st.search("ws1", A, 1)) == 1


def test_workspaces_are_separate(st):
    st.add("ws1", "a.pdf", 1, _chunks(["mine"]), [A])
    st.add("ws2", "b.pdf", 1, _chunks(["theirs"]), [A])
    assert [h.content for h in st.search("ws1", A, 5)] == ["mine"]
    assert [h.content for h in st.search("ws2", A, 5)] == ["theirs"]
    assert st.search("nobody", A, 5) == []


def test_delete_removes_chunks_and_only_in_own_workspace(st):
    info = st.add("ws1", "a.pdf", 1, _chunks(["x", "y"]), [A, B])
    assert st.delete("ws2", info.id) is False               # someone else's workspace cannot delete it
    assert st.search("ws1", A, 5)
    assert st.delete("ws1", info.id) is True
    assert st.list("ws1") == [] and st.search("ws1", A, 5) == [] and st.chunk_count("ws1") == 0
    assert st.delete("ws1", info.id) is False


def test_purge_removes_old_uploads(st):
    st.add("ws1", "a.pdf", 1, _chunks(["x"]), [A])
    assert st.purge_older_than(24) == 0                      # nothing is a day old yet
    assert st.purge_older_than(-1) == 1                      # a negative age means "everything"
    assert st.list("ws1") == []
