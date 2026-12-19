"""Check the document question feature on a sample file, with the real models if a key is set.

    python eval/doc_questions.py              # real: Gemini embeddings and Gemini answers (needs the key in .env)
    python eval/doc_questions.py --offline    # no network: word-based vectors and extractive answers (plumbing check)

Set these first for the real run (PowerShell):
    $env:DATACHAT_EMBEDDER="gemini"; $env:DATACHAT_EMBED_DIM="768"; $env:DATACHAT_PROVIDER="gemini"

Each question in docs/questions.jsonl says whether the answer is in the file. A question passes when:
  * answerable   -> the answer says found=true and contains every expected phrase
  * not in file  -> the answer says found=false (the model must not make something up)
The sample file is invented text. The store is in memory, so nothing touches a database.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import config  # noqa: E402
from app.docqa import DocService, ExtractiveAnswerer, get_answerer  # noqa: E402
from app.docstore import MemoryDocStore  # noqa: E402
from app.llm import get_provider  # noqa: E402
from app.vecsearch import HashEmbedder, get_embedder  # noqa: E402

HERE = Path(__file__).resolve().parent


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--offline", action="store_true", help="no network: hash embeddings and extractive answers")
    ap.add_argument("--file", default=str(HERE / "docs" / "ember-lane-policies.md"))
    ap.add_argument("--questions", default=str(HERE / "docs" / "questions.jsonl"))
    args = ap.parse_args()

    if args.offline:
        embedder, answerer = HashEmbedder(256), ExtractiveAnswerer()
    else:
        provider = get_provider()
        embedder, answerer = get_embedder(), get_answerer(provider)
        if provider.name != "gemini" or embedder.name != "gemini":
            print(f"WARNING: this is not a live run (answers: {answerer.name}, embeddings: {embedder.name}). "
                  "Set DATACHAT_PROVIDER=gemini and DATACHAT_EMBEDDER=gemini, with the key in .env.\n")
    svc = DocService(MemoryDocStore(), embedder, answerer)
    ws = "evalworkspace0001"

    t0 = time.perf_counter()
    info = svc.ingest(ws, Path(args.file), Path(args.file).name)
    print(f"Indexed {info.name}: {info.chunks} passages in {time.perf_counter() - t0:.1f}s  [embeddings: {embedder.name}, answers: {answerer.name}]\n")

    rows, passed = [], 0
    for line in Path(args.questions).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        q = json.loads(line)
        t = time.perf_counter()
        try:
            a = svc.ask(ws, q["question"])
        except Exception as e:                                           # noqa: BLE001 - report and carry on
            print(f"{q['id']}  ERROR   {type(e).__name__}: {str(e)[:120]}")
            rows.append({**q, "error": f"{type(e).__name__}: {e}"[:300], "pass": False})
            continue
        ms = round((time.perf_counter() - t) * 1000)
        low = " ".join(a.answer.lower().split())
        ok = (a.found and all(e.lower() in low for e in q["expect"])) if q["found"] else (a.found is False)
        passed += ok
        print(f"{q['id']}  {'PASS' if ok else 'FAIL'}  {ms:>5} ms  found={a.found!s:<5}  {q['question']}")
        if not ok:
            print(f"      answer: {a.answer[:200]}")
        rows.append({**q, "answer": a.answer, "got_found": a.found, "ms": ms, "pass": ok,
                     "cited": [s.n for s in a.sources if s.cited]})
    total = len(rows)
    print(f"\n{passed}/{total} passed")
    out = HERE / "doc_questions_results.json"
    out.write_text(json.dumps({"embedder": embedder.name, "answerer": answerer.name, "model": config.GEMINI_MODEL,
                               "passed": passed, "total": total, "rows": rows}, indent=2), encoding="utf-8")
    print(f"Results written to {out.name}")
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
