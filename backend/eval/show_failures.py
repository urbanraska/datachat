"""Print question, gold SQL and generated SQL for chosen questions in the latest eval result.

Usage: python -m eval.show_failures q30 q32 q45 [--config E]
"""
import glob
import json
import sys

args = sys.argv[1:]
cfg = "E"
if "--config" in args:
    i = args.index("--config")
    cfg = args[i + 1]
    del args[i:i + 2]
ids = set(args)
files = sorted(glob.glob("eval/results/*_gemini.json"))
res = json.load(open(files[-1]))["results"]
gold = {
    json.loads(l)["id"]: json.loads(l) for l in open("eval/golden.jsonl", encoding="utf-8") if l.strip()}
if cfg not in res:
    sys.exit(f"config {cfg} not in {files[-1]} (has: {', '.join(res)})")
for q in res[cfg]["questions"]:
    if q["id"] in ids:
        g = gold[q["id"]]
        print(f"\n=== {q['id']} ({q['difficulty']}) correct={q['correct']} status={q['status']}")
        print("QUESTION:", g["question"])
        print("GOLD    :", g["sql"])
        print("MODEL   :", q["sql"])
