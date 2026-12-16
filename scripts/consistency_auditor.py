"""Rebuild before signing. Never execute an unverified output program."""

from contract_compiler import *


def main():
    a = parser("case", "output").parse_args()
    w = a.work
    o = a.output
    inv = inventory(w)
    check_io(a, inv)
    case = load(a.case)
    schema, notes = contract(case)
    v = load(w / "reconciled_patent_search.json")
    c = load(w / "candidate.json")
    log = lines(w / "tool_trace.jsonl")
    errors = []
    checks = {}

    def gate(n, func):
        try:
            func()
            checks[n] = True
        except Exception as exc:
            checks[n] = False
            errors.append("Gate " + str(n) + " " + str(exc)[:180])

    def latest(name):
        return next((r for r in reversed(log) if r["tool"] == name), {})

    def first():
        rollback(w, inv)
        require(
            latest("contract_compile")["output_sha256"] == digest(c), "candidate drift"
        )
        require(
            all(sha(w / k) == c["hashes"][k] for k in TRACKED)
            and digest(case) == c["case_sha256"],
            "stage drift",
        )
        stages = {
            "patent_corpus_inventory": "patent_inventory.json",
            "patent_family_map": "patent_family_map.json",
            "patent_query_audit": "rules_lock.json",
            "patent_verification": "verified_patent_results.json",
            "patent_reconcile": "reconciled_patent_search.json",
        }
        for name, path in stages.items():
            require(
                latest(name)["output_sha256"] == digest(load(w / path)), name + " drift"
            )
        current = load(o / "result.json")
        last = latest("consistency_auditor")
        require(
            current == c["result"]
            or last.get("candidate_sha256") == digest(c)
            and digest(current)
            in [last.get("downgrade_sha256"), last.get("signed_sha256")],
            "result drift",
        )

    def second():
        require(
            snapshot(w, load(w / EXTRAS[0])["overlay"])["records"]
            == load(w / EXTRAS[0])["records"],
            "policy drift",
        )
        current = load(o / "result.json")
        for k in (
            "patent_family_summaries",
            "legal_status_assessments",
            "license_and_degradation_disclosures",
            "topic_search_candidates",
            "claim_version_records",
        ):
            require(current.get(k) == c["result"].get(k), k)
        check_values(current, v["conservation_summary"])

    success = not v["partial_required"]
    proposed = with_status(c["result"], schema, success)

    def third():
        err = validate_against_contract(proposed, schema, notes)
        require(
            not err and (
                proposed.get("case_id") == case["case_id"]
                or ("case_id" not in proposed and "case_id" not in
                    prune_for_schema({"case_id": case["case_id"]}, schema))
            ),
            str(err[:3]) + " case_id",
        )

    def fourth():
        require(
            compile_batch(w, case, c["draft"], c["append"], c["projection"]) == c,
            "rebuild mismatch",
        )
        require(
            latest("patent_verification")["output_sha256"]
            == digest(load(w / "verified_patent_results.json")),
            "verification drift",
        )

    def fifth():
        for k, s in csvs(v):
            require(readable(o / k).read_bytes() == s.encode(), k)
        for k in EXTRAS:
            require(sha(o / k) == sha(w / k), k)
        require((o / EXTRAS[1]).read_text() == portable(), "program drift")
        proc = subprocess.run(
            [sys.executable, "-B", "-I", str(o / EXTRAS[1])],
            capture_output=True,
            timeout=60,
        )
        require(
            proc.returncode == 0
            and proc.stdout.decode().strip()
            == digest(load(w / "verified_patent_results.json")),
            "replay mismatch",
        )

    def sixth():
        s = readable(o / "report.md").read_text()
        require(
            s == c["report"]
            and all(line in s.splitlines() for line in snippet(v).splitlines()),
            "report mismatch",
        )

    def seventh():
        exported = load(o / "tool_trace.json")
        require(
            exported
            and log[: len(exported)] == exported
            and any(r["tool"] == "contract_compile" for r in exported),
            "trace mismatch",
        )
        for name in "patent_corpus_inventory patent_family_map patent_query_audit patent_verification patent_reconcile contract_compile".split():
            require(latest(name), name)
        rb = latest("patent_rollback_verify")
        require(
            rb.get("verified") and rb.get("hash_match_rate") == 1.0, "rollback missing"
        )
        for r in log:
            cmd = r["replay_cmd"]
            require(
                cmd.startswith('python3 -B "$S"/scripts/')
                and '"$W"' in cmd
                and not re.search(r'(?<!")\$[SIWO]\b', cmd)
                and not any(str(base) in cmd for base in (ROOT, w, inv["input"], o)),
                "trace leak",
            )

    def eighth():
        b = readable(o / "final_reply_brief.md").read_text()
        require(
            b.strip()
            and len(b) <= 2500
            and len(b.encode()) <= 1000
            and b in (brief(v), brief(v, True))
            and v["uncertainty"],
            "brief invalid",
        )
        require(
            success
            or load(o / "result.json").get("status") == status_of(schema, False),
            "unsupported completion",
        )

    for n, func in enumerate(
        [first, second, third, fourth, fifth, sixth, seventh, eighth], 1
    ):
        gate(n, func)
    base = c["result"]
    if latest("contract_compile").get("output_sha256") != digest(c):
        base = project_to_contract(case, v, {})
    final = downgrade(base, schema, errors) if errors else proposed
    write(o / "result.json", final)
    if not errors:
        write(o / "final_reply_brief.md", brief(v, success))
    g = dict(
        gates=checks,
        blocking_issues=errors,
        advisory_issues=notes,
        status=final.get("status"),
        candidate_sha256=digest(c),
    )
    g["downgrade_sha256" if errors else "signed_sha256"] = digest(final)
    write(w / "gate_report.json", g)
    trace(
        w,
        "consistency_auditor",
        c,
        final,
        **{k: x for k, x in g.items() if k.endswith("sha256")},
    )
    if checks[7]:
        write(o / "tool_trace.json", lines(w / "tool_trace.jsonl"))
    print(str(errors or g["status"])[:450])
    sys.exit(2 if errors else 0)


if __name__ == "__main__":
    run(main)
