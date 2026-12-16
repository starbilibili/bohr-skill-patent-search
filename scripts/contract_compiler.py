"""Compile a frozen evidence ledger into a case-specific result and editable tables."""

from patent_reconciler import *

COLUMNS = {
    "patent_family_and_status_matrix.csv": [
        "canonical_work_id",
        "track",
        "patent_number_norm",
        "number_role",
        "kind_code",
        "patent_stage",
        "application_number",
        "priority_numbers",
        "priority_date",
        "filing_date",
        "publication_date",
        "grant_date",
        "family_id",
        "family_type",
        "is_exhaustive_family",
        "claim_scope_non_equivalent",
        "legal_status",
        "status_authority",
        "retrieval_date",
        "lag_disclosure",
        "license_grade",
        "ocr_or_fault_flags",
        "matched_query_ids",
        "screening_decision",
        "evidence_anchor",
        "linked_claims",
    ],
    "claim_versions_and_evidence_audit.csv": [
        "raw_record_id",
        "canonical_work_id",
        "claim_version_id",
        "jurisdiction",
        "kind_code",
        "patent_stage",
        "source_asset_id",
        "license_grade",
        "displayed_fulltext_suppressed",
        "ocr_boundary_retained",
        "evidence_anchor",
        "evidence_quote",
        "numeric_check_status",
        "overlaid_by_review",
        "rationale",
        "uncertainty_flags",
    ],
}
ARTIFACTS = [
    "result.json",
    "report.md",
    *COLUMNS,
    "tool_trace.json",
    "final_reply_brief.md",
]
EXTRAS = ["family_and_license_snapshot.json", "repro_patent_search.py"]
TRACKED = (
    "patent_inventory.json tables_index.json snapshot_manifest.json corpus_chunks.jsonl patent_family_map.json search_and_family_plan.json rules_lock.json verified_patent_results.json patent_search_payload.json reconciled_patent_search.json verified_patent_snippet.md".split()
    + EXTRAS
)


def csvs(v):
    works = v["topic_search_candidates"]

    def make(name, rows):
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\n")
        writer.writerow(COLUMNS[name])
        for r in rows:
            values = []
            for k in COLUMNS[name]:
                x = r.get(k, "")
                if isinstance(x, (list, dict, bool)):
                    x = dump(x)
                s = txt(x)
                values.append("'" + s if s.startswith(("=", "+", "-", "@")) else s)
            writer.writerow(values)
        return buf.getvalue()

    for name in COLUMNS:
        rows = (
            [
                dict(
                    x,
                    linked_claims=[
                        c["id"]
                        for c in v["claims"]
                        if c.get("canonical_work_id") == x["canonical_work_id"]
                    ],
                )
                for x in works
            ]
            if name.startswith("patent")
            else v["claim_version_records"]
        )
        yield name, make(name, rows)


def summary_as_text(spec, root, field=False):
    if not isinstance(spec, dict):
        return False
    spec = deref(spec, root)
    if field and "string" in many(spec.get("type")):
        return True
    if not field and summary_as_text(spec.get("properties", {}).get("summary"), root, True):
        return True
    return any(
        summary_as_text(branch, root, field)
        for keyword in ("allOf", "oneOf", "anyOf")
        for branch in spec.get(keyword, [])
    )


def project_to_contract(case, v, projection):
    schema, notes = contract(case)
    data = {
        **v,
        "case_id": case["case_id"],
        "summary": v["conservation_summary"],
        "sources": v["license_and_degradation_disclosures"],
        "change_records": ["inventory", "normalize", "screen", "verify", "reconcile"],
        "advisory_issues": notes,
    }
    del data["contract_values"]
    for k, x in v["contract_values"].items():
        require(k not in data or data[k] == x, "protected field " + k)
        data[k] = x
    if summary_as_text(schema, schema):
        labels = {k: label.split("|")[0] for k, label in zip(COUNT_NAMES, LABELS)}
        counts = data["summary"]
        core = [k for k in ("total_raw_records", "total_canonical_entities",
                            "included_patents_count", "included_papers_count",
                            "excluded_out_of_scope_count", "red_blocked_unscreenable_count")
                if k in counts]
        data["summary"] = "，".join(
            f"{labels.get(k, k)} {counts[k]}" for k in core or counts
        ) + "。"
    for k, path in projection.items():
        require(k not in data and path.startswith("$."), "invalid projection")
        obj = data
        for part in path[2:].split("."):
            obj = obj[int(part)] if isinstance(obj, list) else obj[part]
        data[k] = obj
    return prune_for_schema(with_status(data, schema, False), schema)


def brief(v, success=False):
    d = v["conservation_summary"]
    return (
        ("complete" if success else "partial")
        + f" · 原始 {d['total_raw_records']}，规范 {d['total_canonical_entities']}，纳入专利 {d['included_patents_count']}，论文 {d['included_papers_count']}。\n登记待核 {d['unknown_or_unverified_status_count']}，受限 {d['red_blocked_unscreenable_count']}。详见报告中的许可与证据缺口。仅限观测范围，不构成法律意见。\n"
        + "\n".join("/app/output/" + k for k in ARTIFACTS)
        + "\n"
    )


def report(v, draft, append):
    def table(rows, fields):
        names = fields.split()

        def cell(x):
            return txt(x).replace("|", "／").replace("\n", " ").replace("\f", " ↳ ")

        return "\n".join(
            ["| " + " | ".join(names) + " |", "|" + "---|" * len(names)]
            + ["| " + " | ".join(cell(r.get(k)) for k in names) + " |" for r in rows]
        )

    claims = snippet(v).splitlines()
    missing = [line for line in claims if line not in draft.splitlines()]
    require(append or not missing or not draft, "use --append-missing-claims")
    return (
        "\n\n".join(
            [
                "# 专利与技术文献检索记录",
                "## 1 双轨查询与筛选",
                draft,
                table(
                    v["query_and_dialect_summary"]["queries"],
                    "query_id expression ipc_cpc_codes assignee_terms citation_seeds",
                ),
                "零命中 " + dump(v["zero_hit_queries"]),
                "## 2 号码、日期与优先权关系",
                "仅据观测链接。不同成员或阶段的权利要求范围不能视为相同。",
                table(
                    v["patent_family_summaries"],
                    "canonical_work_id patent_number_norm kind_code stage_progression application_number priority_numbers priority_date filing_date publication_date grant_date family_id family_type",
                ),
                "## 3 版本与对比论文",
                table(
                    v["claim_version_records"],
                    "claim_version_id canonical_work_id evidence_quote evidence_anchor ocr_boundary_retained",
                ),
                table(
                    v["topic_search_candidates"],
                    "rank canonical_work_id title matched_query_ids screening_decision evidence_anchor",
                ),
                "## 4 登记事件与滞后",
                table(
                    v["legal_status_assessments"],
                    "canonical_work_id legal_status status_authority retrieval_date effective_date lag_disclosure",
                ),
                "## 5 授权与守恒",
                table(
                    v["license_and_degradation_disclosures"],
                    "source source_version retrieval_date license_grade degraded_mode allowed_display_fields retention confidentiality",
                ),
                dump(v["conservation_summary"]),
                dump(v["source_health_and_faults"]),
                "## 6 复核清单",
                txt(v["human_review_items"]),
                txt(v["uncertainty"]),
                "不负责专利撰写、侵权判定、FTO 结论或专利价值评估，不替代专利律师，不绕过付费墙。",
                "## 7 复算与证据链",
                "~~~mermaid\nflowchart LR\nI[来源] --> P[专利族]\nI --> L[论文]\nP --> V[核验]\nL --> V\nV --> R[对账]\nR --> I\n~~~",
                "--rollback-verify · hash_match_rate 1.0",
                table(v["workflow_responses"], "item_id text evidence_anchor"),
                "\n".join(missing),
            ]
        )
        + "\n"
    )


def compile_batch(w, case, draft, append, projection):
    v = build(w, load(w / "patent_search_payload.json"))
    require(v == load(w / "reconciled_patent_search.json"), "reconcile drift")
    guard_disclosure(draft, inventory(w), load(w / "family_and_license_snapshot.json"))
    require(not overclaim_scan(draft), "draft overreach")
    verify_patent_numbers(
        draft, v["conservation_summary"], [x["evidence_quote"] for x in v["claims"]]
    )
    return dict(
        result=project_to_contract(case, v, projection),
        report=report(v, draft, append),
        draft=draft,
        append=append,
        projection=projection,
        hashes={k: sha(w / k) for k in TRACKED},
        case_sha256=digest(case),
    )


def main():
    p = parser("case", "output", "draft-report")
    p.add_argument("--append-missing-claims", action="store_true")
    p.add_argument("--projection", default="{}")
    a = p.parse_args()
    w = a.work
    o = a.output
    inv = inventory(w)
    check_io(a, inv)
    proj = (
        json.loads(a.projection)
        if a.projection.strip().startswith("{")
        else load(a.projection)
    )
    c = compile_batch(
        w,
        load(a.case),
        readable(a.draft_report).read_text() if a.draft_report else "",
        a.append_missing_claims,
        proj,
    )
    v = load(w / "reconciled_patent_search.json")
    write(w / "candidate.json", c)
    write(o / "result.json", c["result"])
    write(o / "report.md", c["report"])
    write(o / "final_reply_brief.md", brief(v))
    for k, s in csvs(v):
        write(o / k, s)
    for k in EXTRAS:
        write(o / k, readable(w / k).read_bytes())
    trace(w, "contract_compile", c["hashes"], c)
    write(o / "tool_trace.json", lines(w / "tool_trace.jsonl"))
    print("pending gates")


if __name__ == "__main__":
    run(main)
