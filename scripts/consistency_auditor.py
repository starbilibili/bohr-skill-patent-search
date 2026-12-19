"""Rebuild before signing. Never execute an unverified output program."""

from contract_compiler import *


def partial_reasons(v):
    reasons = []
    if v["zero_hit_queries"]:
        reasons.append("zero_hit_queries: " + ", ".join(v["zero_hit_queries"]))
    for x in v["license_and_degradation_disclosures"]:
        if x["license_grade"] != "green":
            reasons.append(f"license_{x['license_grade']}: {x['source']}")
    for x in v["legal_status_assessments"]:
        if x["official_verification_required"]:
            reasons.append("register_unverified: " + x["canonical_work_id"])
    for w in v["topic_search_candidates"]:
        if w["ocr_or_fault_flags"] or not w.get("evidence_anchor"):
            reasons.append("ocr_or_anchor_gap: " + w["canonical_work_id"])
    if v["source_health_and_faults"]:
        reasons.append("source_faults: " + str(len(v["source_health_and_faults"])))
    for w in v["patent_family_summaries"]:
        if not w["claim_versions"]:
            reasons.append("claim_versions_missing: " + w["canonical_work_id"])
    return reasons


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
    expected_full = project_to_contract(case, v, c.get("projection", {}))
    needs_archive = max_status_bytes(expected_full, schema) > RESULT_HARD_MAX_BYTES
    full_path = o / RESULT_FULL_RELPATH
    valid_full_states = [expected_full, with_status(expected_full, schema, success)]

    def check_ref_paired(ref, state):
        require(ref.get("path") == RESULT_FULL_RELPATH, "result_full_ref path")
        require(ref.get("full_bytes") == json_utf8_bytes(state), "result_full_ref bytes")
        require(ref.get("full_sha256") == digest(state), "result_full_ref sha256")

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
        require(
            json_utf8_bytes(proposed) <= RESULT_HARD_MAX_BYTES,
            "result exceeds 72000 bytes",
        )
        ref = proposed.get("result_full_ref")
        current = load(o / "result.json")
        cur_ref = current.get("result_full_ref")
        if needs_archive or (isinstance(ref, dict) and ref.get("path")) or (isinstance(cur_ref, dict) and cur_ref.get("path")):
            require(full_path.is_file(), "missing result_full archive")
            on_disk_full = load(full_path)
            require(
                any(on_disk_full == st for st in valid_full_states),
                "result_full archive drift",
            )
            if needs_archive and not isinstance(ref, dict):
                probe_ref = {
                    "path": RESULT_FULL_RELPATH,
                    "full_bytes": json_utf8_bytes(expected_full),
                    "full_sha256": digest(expected_full),
                }
                require(
                    bool(validate_against_contract({**proposed, "result_full_ref": probe_ref}, schema, list(notes))),
                    "missing required result_full_ref",
                )
            if isinstance(ref, dict):
                check_ref_paired(ref, expected_full)
            if isinstance(cur_ref, dict):
                check_ref_paired(cur_ref, on_disk_full)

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
            and len(b) <= 2400
            and estimate_tokens(b) <= 400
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
        base, _ = bound_result_payload(project_to_contract(case, v, {}), schema, notes)
    final = downgrade(base, schema, errors) if errors else proposed
    archive_target = None
    if not errors and (needs_archive or full_path.is_file()):
        archive_target = with_status(expected_full, schema, success)
        write(full_path, archive_target)
    elif full_path.is_file():
        try:
            cand_full = load(full_path)
            if any(cand_full == st for st in valid_full_states):
                archive_target = cand_full
        except Exception:
            archive_target = None
    if archive_target is not None and isinstance(final.get("result_full_ref"), dict):
        final = {
            **final,
            "result_full_ref": {
                **final["result_full_ref"],
                "full_bytes": json_utf8_bytes(archive_target),
                "full_sha256": digest(archive_target),
            },
        }
    ref_baseline = archive_target if archive_target is not None else (expected_full if needs_archive else None)
    if json_utf8_bytes(final) > RESULT_HARD_MAX_BYTES:
        final, _ = bound_result_payload(final, schema, notes, full_archive=ref_baseline)
    if json_utf8_bytes(final) > RESULT_HARD_MAX_BYTES:
        final = with_status(base, schema, False)
        if ref_baseline is not None and isinstance(final.get("result_full_ref"), dict):
            final = {
                **final,
                "result_full_ref": {
                    **final["result_full_ref"],
                    "full_bytes": json_utf8_bytes(ref_baseline),
                    "full_sha256": digest(ref_baseline),
                },
            }
    if not errors and archive_target is not None:
        require(not validate_against_contract(final, schema, notes), "final schema invalid")
        if isinstance(final.get("result_full_ref"), dict):
            check_ref_paired(final["result_full_ref"], archive_target)
    require(json_utf8_bytes(final) <= RESULT_HARD_MAX_BYTES, "final result exceeds 72000 bytes")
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
    write(
        w / "partial_diagnostics.json",
        dict(
            stage="audit",
            case_id=case.get("case_id"),
            status="complete" if success and not errors else "partial",
            blocking_issues=errors,
            gates=checks,
            partial_required=v["partial_required"],
            partial_reasons=partial_reasons(v) if v["partial_required"] else [],
            advisory_issues=notes,
            timestamp=now(),
        ),
    )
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
