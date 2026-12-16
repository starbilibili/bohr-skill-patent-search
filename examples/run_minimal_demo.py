"""Synthetic example. Never use these inputs as evidence for another case."""

import sys, subprocess, tempfile, json, shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def demo(base, stdlib=False, adapt=None, alias=None):
    base = Path(base).resolve()
    i = base / "case dir"
    w = base / "work dir"
    o = base / "out dir"
    shutil.copytree(ROOT / "examples/minimal_case", i)
    w.mkdir()
    config = json.loads((ROOT / "examples/minimal_case_replay.json").read_text())
    if adapt:
        adapt(i, config)
    if alias:
        i, w, o = [alias / x.name for x in (i, w, o)]

    def step(name, *args):
        p = subprocess.run(
            [
                sys.executable,
                "-B",
                ROOT / "scripts" / (name + ".py"),
                "--work",
                w,
                *args,
                *(["--stdlib-only"] if stdlib else []),
            ],
            capture_output=True,
            text=True,
        )
        if p.returncode:
            raise RuntimeError(name + " " + p.stdout + p.stderr)

    def save(name):
        p = w / (name + ".json")
        p.write_text(json.dumps(config[name], ensure_ascii=False))
        return p

    common = ["--case", i / "case.json", "--output", o]
    step("patent_corpus_inventory", "--input", i, *common)
    plan = save("search_and_family_plan")
    step("patent_and_family_mapper", "--plan", plan)
    step("patent_query_and_dialect_auditor", "--plan", plan)
    step(
        "legal_status_and_evidence_verifier", "--review-overlay", save("review_overlay")
    )
    step("legal_status_and_evidence_verifier", "--rollback-verify")
    step("patent_reconciler", "--payload", save("patent_search_payload"))
    (w / "draft.md").write_text(config["draft"])
    step(
        "contract_compiler",
        *common,
        "--draft-report",
        w / "draft.md",
        "--append-missing-claims",
    )
    step("consistency_auditor", *common)
    fp = subprocess.check_output(
        [sys.executable, "-B", "-I", o / "repro_patent_search.py"], text=True
    ).strip()
    return i, w, o, fp


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        i, w, o, fp = demo(tmp, "--stdlib-only" in sys.argv)
        print(json.loads((o / "result.json").read_text())["status"], fp, "rollback 1.0")
