import os
import sys
import tempfile
from pathlib import Path

_tmp = tempfile.mkdtemp(prefix="datachat_test_")
os.environ["DATACHAT_DATA_DIR"] = _tmp
os.environ["DATACHAT_PROVIDER"] = "mock"
os.environ["DATACHAT_RATE_LIMIT_PER_MIN"] = "0"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

from app import config, seed  # noqa: E402
from app.adapter import SQLiteAdapter  # noqa: E402
from app.llm import MockProvider  # noqa: E402
from app.pipeline import Pipeline, SessionCtx  # noqa: E402
from app.schema import introspect  # noqa: E402
from app.store import Store  # noqa: E402


@pytest.fixture(scope="session")
def demo_db() -> Path:
    return seed.build(Path(_tmp) / "demo_fixture.db")


@pytest.fixture()
def schema(demo_db):
    return introspect(demo_db)


@pytest.fixture()
def adapter():
    return SQLiteAdapter()


@pytest.fixture()
def store(tmp_path):
    return Store(tmp_path / "app.db")


@pytest.fixture()
def ctx(demo_db, store, schema):
    sid = store.create_session("demo", demo_db, "demo")
    store.set_glossary(sid, seed.DEMO_GLOSSARY)
    return SessionCtx(sid, "demo", demo_db, schema, store)


@pytest.fixture()
def pipeline():
    return Pipeline(MockProvider())
