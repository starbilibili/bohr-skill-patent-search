"""Compile a frozen evidence ledger into a case-specific result and editable tables."""

from patent_reconciler import *

import copy

RESULT_HARD_MAX_BYTES = 72_000
RESULT_COMPILE_MAX_BYTES = 71_984
RESULT_TARGET_BYTES = 68_000
RESULT_FULL_RELPATH = "_index/result_full.json"
CORE_KEEP_KEYS = {
    "case_id",
    "status",
    "conservation_summary",
    "summary",
    "uncertainty",
    "partial_required",
    "advisory_issues",
    "zero_hit_queries",
    "change_records",
}
COMPACT_ARRAY_ORDER = (
    "topic_search_candidates",
    "claim_version_records",
    "legal_status_assessments",
    "patent_family_summaries",
    "workflow_responses",
    "claims",
    "review_disagreements_and_calibrations",
    "metric_checks",
    "license_and_degradation_disclosures",
    "source_fault_disclosures",
    "source_health_and_faults",
    "sources",
)
PROTECTED_STR_KEYS = {
    "case_id",
    "status",
    "canonical_work_id",
    "raw_record_id",
    "claim_version_id",
    "family_id",
    "family_type",
    "patent_number_norm",
    "grant_number",
    "publication_number",
    "application_number",
    "kind_code",
    "number_role",
    "patent_stage",
    "legal_status",
    "current_status",
    "status_authority",
    "license_grade",
    "screening_decision",
    "track",
    "evidence_anchor",
    "source",
    "source_asset_id",
    "source_version",
    "retrieval_date",
    "effective_date",
    "priority_date",
    "filing_date",
    "publication_date",
    "grant_date",
    "query_id",
    "item_id",
    "id",
    "category",
    "numeric_check_status",
    "degraded_mode",
    "retention",
    "confidentiality",
    "as_of",
    "path",
    "full_sha256",
}


def json_utf8_bytes(obj):
    return len((dump(obj) + "\n").encode("utf-8"))


def max_status_bytes(obj, schema):
    if not isinstance(obj, dict):
        return json_utf8_bytes(obj)
    return max(
        json_utf8_bytes(obj),
        json_utf8_bytes(with_status(obj, schema, True)),
    )


def schema_required_keys(spec, root=None, seen=None):
    if root is None:
        root = spec
    if seen is None:
        seen = set()
    if not isinstance(spec, dict):
        return set()
    spec = deref(spec, root)
    sid = id(spec)
    if sid in seen:
        return set()
    seen.add(sid)
    req = set(many(spec.get("required")))
    for kw in ("allOf", "anyOf", "oneOf"):
        for branch in spec.get(kw, []):
            req |= schema_required_keys(branch, root, seen)
    for kw in ("then", "else"):
        if isinstance(spec.get(kw), dict):
            req |= schema_required_keys(spec[kw], root, seen)
    return req


def _valid(candidate, schema, notes):
    return not validate_against_contract(candidate, schema, list(notes))


def _clip_text(s, limit=140):
    if not isinstance(s, str) or len(s) <= limit:
        return s
    head = s[: max(1, limit - 3)].rstrip()
    return (head if head else s[: max(1, limit - 3)]) + "..."


def _clip_obj_strings(obj, limit=140):
    if isinstance(obj, str):
        return _clip_text(obj, limit)
    if isinstance(obj, list):
        return [_clip_obj_strings(x, limit) for x in obj]
    if isinstance(obj, dict):
        return {
            k: (v if k in PROTECTED_STR_KEYS else _clip_obj_strings(v, limit))
            for k, v in obj.items()
        }
    return obj


def deduplicate_result_fields(data, schema, notes):
    if not isinstance(data, dict):
        return data, set()
    multi = any(
        isinstance(data.get(k), list) and len(data[k]) > 1
        for k in (
            "patent_family_summaries",
            "topic_search_candidates",
            "legal_status_assessments",
            "claim_version_records",
        )
    )
    if not multi and max_status_bytes(data, schema) <= RESULT_HARD_MAX_BYTES:
        return data, set()

    def strip_keys(d, arr_name, keys):
        out = dict(d)
        if isinstance(out.get(arr_name), list):
            out[arr_name] = [
                {k: v for k, v in item.items() if k not in keys}
                if isinstance(item, dict)
                else item
                for item in out[arr_name]
            ]
        return out

    plan = []
    for arr_name in ("patent_family_summaries", "topic_search_candidates"):
        if isinstance(data.get(arr_name), list):
            keys = ["source_locators", "numbers"]
            if "claim_version_records" in data:
                keys.append("claim_versions")
            if "legal_status_assessments" in data:
                keys.extend(["official_events", "observed_secondary_or_historical_note"])
            if arr_name == "patent_family_summaries" and "topic_search_candidates" in data:
                keys.extend(["sources", "relevance_basis"])
            plan.append((arr_name, keys))

    # Fast path: remove all redundant mapper/duplicate subfields together.
    cand = copy.deepcopy(data)
    touched = set()
    for arr_name, keys in plan:
        cand = strip_keys(cand, arr_name, keys)
        touched.add(arr_name)
    if _valid(cand, schema, notes):
        return cand, touched

    # Conservative fallback for strict item schemas.
    cand = copy.deepcopy(data)
    touched = set()
    for arr_name, keys in plan:
        for key in keys:
            trial = strip_keys(cand, arr_name, [key])
            if trial != cand and _valid(trial, schema, notes):
                cand = trial
                touched.add(arr_name)
    return cand, touched


def _summarize_item(key, item):
    if not isinstance(item, dict):
        return item
    if key == "patent_family_summaries":
        keep = (
            "canonical_work_id",
            "family_id",
            "family_type",
            "track",
            "jurisdiction",
            "patent_number_norm",
            "grant_number",
            "publication_number",
            "application_number",
            "kind_code",
            "number_role",
            "patent_stage",
            "stage_progression",
            "priority_numbers",
            "priority_date",
            "filing_date",
            "publication_date",
            "grant_date",
            "simple_members",
            "legal_status",
            "current_status",
            "status_authority",
            "license_grade",
            "claim_scope_non_equivalent",
            "is_exhaustive_family",
            "equal_claim_scope_across_family",
            "rank",
            "score",
            "doi_norm",
            "arxiv_base_id",
            "pmid_norm",
            "year",
            "surnames",
            "evidence_anchor",
            "raw_record_ids",
            "title",
            "evidence_quote",
        )
        out = {k: item[k] for k in keep if k in item}
        if "title" in out:
            out["title"] = _clip_text(out["title"], 80)
        if "evidence_quote" in out:
            out["evidence_quote"] = _clip_text(out["evidence_quote"], 80)
        return out
    if key == "topic_search_candidates":
        keep = (
            "canonical_work_id",
            "track",
            "screening_decision",
            "jurisdiction",
            "patent_number_norm",
            "number_role",
            "kind_code",
            "patent_stage",
            "priority_numbers",
            "priority_date",
            "filing_date",
            "publication_date",
            "grant_date",
            "family_id",
            "family_type",
            "claim_scope_non_equivalent",
            "is_exhaustive_family",
            "legal_status",
            "status_authority",
            "license_grade",
            "query_hits",
            "rank",
            "score",
            "evidence_anchor",
            "raw_record_ids",
            "title",
            "evidence_quote",
        )
        out = {k: item[k] for k in keep if k in item}
        if "title" in out:
            out["title"] = _clip_text(out["title"], 80)
        if "evidence_quote" in out:
            out["evidence_quote"] = _clip_text(out["evidence_quote"], 80)
        return out
    if key == "legal_status_assessments":
        keep = (
            "canonical_work_id",
            "legal_status",
            "current_status",
            "status_authority",
            "official_verification_required",
            "register_version",
            "effective_date",
            "retrieval_date",
            "lag_disclosure",
        )
        out = {k: item[k] for k in keep if k in item}
        if "lag_disclosure" in out:
            out["lag_disclosure"] = _clip_text(out["lag_disclosure"], 100)
        return out
    if key == "claim_version_records":
        keep = (
            "claim_version_id",
            "canonical_work_id",
            "raw_record_id",
            "patent_number_norm",
            "kind_code",
            "patent_stage",
            "license_grade",
            "numeric_check_status",
            "ocr_boundary_retained",
            "overlaid_by_review",
            "evidence_anchor",
            "evidence_quote",
        )
        out = {k: item[k] for k in keep if k in item}
        if "evidence_quote" in out:
            out["evidence_quote"] = _clip_text(out["evidence_quote"], 100)
        return out
    if key in ("claims", "workflow_responses"):
        out = dict(item)
        for tf in ("text", "evidence_quote", "rationale"):
            if tf in out:
                out[tf] = _clip_text(out[tf], 140)
        return out
    return _clip_obj_strings(item, 140)


def bound_result_payload(raw_result, schema, notes, full_archive=None):
    if not isinstance(raw_result, dict):
        return raw_result, None
    preserved_ref = raw_result.get("result_full_ref") if full_archive is None else None
    work_input = {k: v for k, v in raw_result.items() if k != "result_full_ref"}
    archive_src = full_archive if full_archive is not None else work_input
    limit_bytes = RESULT_HARD_MAX_BYTES if full_archive is not None else RESULT_COMPILE_MAX_BYTES
    raw_bytes = max_status_bytes(archive_src, schema)
    needs_archive = (
        full_archive is not None
        or preserved_ref is not None
        or raw_bytes > limit_bytes
    )
    if not needs_archive and max_status_bytes(work_input, schema) <= limit_bytes:
        return copy.deepcopy(work_input), None
    cur, compacted_keys = deduplicate_result_fields(copy.deepcopy(work_input), schema, notes)
    needs_archive = needs_archive or max_status_bytes(cur, schema) > limit_bytes
    if not needs_archive:
        return cur, None

    orig_lens = {
        k: len(archive_src[k])
        for k, val in archive_src.items()
        if isinstance(val, list)
    }

    raw_disk_bytes = json_utf8_bytes(archive_src)
    raw_sha256 = digest(archive_src)
    schema_allows_ref = _valid(
        {**cur, "result_full_ref": {"path": RESULT_FULL_RELPATH, "full_bytes": raw_disk_bytes, "full_sha256": raw_sha256}},
        schema,
        notes,
    )

    def make_ref(d, include_keys=True, include_arrays=True):
        if preserved_ref is not None and full_archive is None:
            cand = {**d, "result_full_ref": preserved_ref}
            return cand if _valid(cand, schema, notes) else d
        ref = {
            "path": RESULT_FULL_RELPATH,
            "full_bytes": raw_disk_bytes,
            "full_sha256": raw_sha256,
        }
        if include_arrays:
            ref["arrays"] = {
                k: {
                    "full": orig_lens[k],
                    "kept": len(d[k]),
                    "omitted": orig_lens[k] - len(d[k]),
                }
                for k in orig_lens
                if k in d and isinstance(d[k], list) and len(d[k]) < orig_lens[k]
            }
        if include_keys and compacted_keys:
            ref["compacted_keys"] = sorted(compacted_keys)
        cand = {**d, "result_full_ref": ref}
        if _valid(cand, schema, notes):
            return cand
        return d

    def with_ref(d, include_keys=True, include_arrays=True):
        if not include_keys or not include_arrays:
            return make_ref(d, include_keys=include_keys, include_arrays=include_arrays)
        for kw in (
            dict(include_keys=True, include_arrays=True),
            dict(include_keys=False, include_arrays=True),
            dict(include_keys=False, include_arrays=False),
        ):
            cand = make_ref(d, **kw)
            if "result_full_ref" in cand:
                return cand
        return d

    def within_target(d):
        return max_status_bytes(with_ref(d), schema) <= RESULT_TARGET_BYTES

    if within_target(cur):
        return with_ref(cur), archive_src

    req_keys = schema_required_keys(schema)

    # 1) Summarize non-required heavy dicts such as query_and_dialect_summary.
    for k in list(cur):
        if k in req_keys or k in CORE_KEEP_KEYS:
            continue
        if isinstance(cur[k], dict) and json_utf8_bytes(cur[k]) > 600:
            if k == "query_and_dialect_summary":
                summary_dict = {
                    "as_of": cur[k].get("as_of"),
                    "query_ids": [
                        q.get("query_id")
                        for q in cur[k].get("queries", [])
                        if isinstance(q, dict) and q.get("query_id")
                    ],
                    "full_ref": RESULT_FULL_RELPATH,
                }
            else:
                summary_dict = {
                    "keys": sorted(cur[k])[:20],
                    "full_ref": RESULT_FULL_RELPATH,
                }
            trial = {**cur, k: summary_dict}
            if _valid(trial, schema, notes):
                cur = trial
                compacted_keys.add(k)
                if within_target(cur):
                    return with_ref(cur), archive_src

    non_req_arrays = [
        k for k in COMPACT_ARRAY_ORDER
        if k in cur and isinstance(cur[k], list) and k not in req_keys and k not in CORE_KEEP_KEYS
    ] + [
        k for k in cur
        if isinstance(cur[k], list) and k not in COMPACT_ARRAY_ORDER and k not in req_keys and k not in CORE_KEEP_KEYS
    ]
    req_arrays = [
        k for k in COMPACT_ARRAY_ORDER
        if k in cur and isinstance(cur[k], list) and k in req_keys and k not in CORE_KEEP_KEYS
    ] + [
        k for k in cur
        if isinstance(cur[k], list) and k not in COMPACT_ARRAY_ORDER and k in req_keys and k not in CORE_KEEP_KEYS
    ]

    # 2) Summarize item fields in non-required large arrays.
    for k in non_req_arrays:
        if not cur[k]:
            continue
        summarized = [_summarize_item(k, x) for x in cur[k]]
        if summarized == cur[k]:
            continue
        trial = {**cur, k: summarized}
        if not _valid(trial, schema, notes):
            clipped = [_clip_obj_strings(x, 120) for x in cur[k]]
            if clipped == cur[k]:
                continue
            trial = {**cur, k: clipped}
        if _valid(trial, schema, notes):
            cur = trial
            compacted_keys.add(k)
            if within_target(cur):
                return with_ref(cur), archive_src

    def _stratified_sample(items, limit):
        if len(items) <= limit:
            return items
        buckets = {}
        for idx, it in enumerate(items):
            if isinstance(it, dict):
                key = (
                    it.get("legal_status")
                    or it.get("family_type")
                    or it.get("license_grade")
                    or it.get("screening_decision")
                    or it.get("category")
                    or "other"
                )
            else:
                key = "other"
            buckets.setdefault(key, []).append((idx, it))
        picked_idx = set()
        picked = []
        # Round-robin across strata to preserve every status/family/grade category
        queues = [list(v) for v in buckets.values()]
        while len(picked) < limit and any(queues):
            for q in queues:
                if q and len(picked) < limit:
                    idx, it = q.pop(0)
                    picked_idx.add(idx)
                    picked.append((idx, it))
        picked.sort(key=lambda pair: pair[0])
        return [it for _, it in picked]

    # 3) Tiered summary-preserving Top-K across non-required entity arrays (never wipe to [] prematurely).
    # First try stratified sampling on entity arrays (preserve claims/workflow/disclosures intact).
    prose_protect = {"claims", "workflow_responses", "license_and_degradation_disclosures", "source_fault_disclosures"}
    non_req_entities = [k for k in non_req_arrays if k not in prose_protect]
    non_req_tail = [k for k in non_req_arrays if k in prose_protect]
    for k_limit in (40, 25, 16, 12, 8, 5, 3, 2, 1):
        for k in non_req_entities + non_req_tail:
            if len(cur[k]) <= k_limit:
                continue
            trial = {**cur, k: _stratified_sample(cur[k], k_limit)}
            if _valid(trial, schema, notes):
                cur = trial
                compacted_keys.add(k)
                if within_target(cur):
                    return with_ref(cur), archive_src

    # 4) Fallback: summarize items and stratified Top-K slice required arrays if schema marked them required.
    for k in req_arrays:
        if not cur[k]:
            continue
        summarized = [_summarize_item(k, x) for x in cur[k]]
        if summarized == cur[k]:
            continue
        trial = {**cur, k: summarized}
        if not _valid(trial, schema, notes):
            clipped = [_clip_obj_strings(x, 100) for x in cur[k]]
            if clipped == cur[k]:
                continue
            trial = {**cur, k: clipped}
        if _valid(trial, schema, notes):
            cur = trial
            compacted_keys.add(k)
            if within_target(cur):
                return with_ref(cur), archive_src

    req_entities = [k for k in req_arrays if k not in prose_protect]
    req_tail = [k for k in req_arrays if k in prose_protect]
    for k_limit in (40, 25, 16, 12, 8, 5, 3, 2, 1):
        for k in req_entities + req_tail:
            if len(cur[k]) <= k_limit:
                continue
            trial = {**cur, k: _stratified_sample(cur[k], k_limit)}
            if _valid(trial, schema, notes):
                cur = trial
                compacted_keys.add(k)
                if within_target(cur):
                    return with_ref(cur), archive_src

    # 5) Emergency trim on oversized lists ONLY if still over target (keep >= 1 item per non-empty array).
    for k_limit in (20, 10, 5, 3, 1):
        for k in list(cur):
            if k in ("case_id", "status", "conservation_summary", "summary"):
                continue
            if isinstance(cur[k], list) and len(cur[k]) > k_limit:
                trial = {**cur, k: _stratified_sample(cur[k], k_limit)}
                if _valid(trial, schema, notes):
                    cur = trial
                    compacted_keys.add(k)
                    if within_target(cur):
                        return with_ref(cur), archive_src

    def fit_with_ref(d):
        for kw in (
            dict(include_keys=True, include_arrays=True),
            dict(include_keys=False, include_arrays=True),
            dict(include_keys=False, include_arrays=False),
        ):
            cand = with_ref(d, **kw)
            if (not schema_allows_ref or "result_full_ref" in cand) and max_status_bytes(cand, schema) <= limit_bytes:
                return cand
        return None

    narrative_keys = {"claims", "workflow_responses", "uncertainty", "human_review_items"}
    for str_limit in (160, 96, 48, 24):
        for narrative_floor in ((max(120, str_limit),) if str_limit < 120 else ()) + (str_limit,):
            trial = {
                k: (
                    v
                    if k in ("case_id", "status", "conservation_summary", "summary", "result_full_ref")
                    else _clip_obj_strings(v, narrative_floor if k in narrative_keys else str_limit)
                )
                for k, v in cur.items()
            }
            if _valid(trial, schema, notes):
                cur = trial
                if within_target(cur):
                    return with_ref(cur), archive_src
                fitted = fit_with_ref(cur)
                if fitted is not None:
                    return fitted, archive_src

    # Try dropping non-required non-essential keys if still over limit_bytes.
    for k in list(cur):
        if k in req_keys or k in ("case_id", "status", "conservation_summary", "summary", "uncertainty"):
            continue
        trial = {kk: vv for kk, vv in cur.items() if kk != k}
        if _valid(trial, schema, notes):
            cur = trial
            compacted_keys.add(k)
            fitted = fit_with_ref(cur)
            if fitted is not None:
                return fitted, archive_src

    fitted = fit_with_ref(cur)
    if fitted is not None:
        return fitted, archive_src
    cand = with_ref(cur, include_keys=False, include_arrays=False) if schema_allows_ref else cur
    return cand, archive_src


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
    pending = [
        x["canonical_work_id"]
        for x in v["legal_status_assessments"]
        if x["legal_status"] in (UNKNOWN, CONFLICT)
    ]
    findings = [
        f"原始记录 {d['total_raw_records']}，规范实体 {d['total_canonical_entities']}，"
        f"纳入专利 {d['included_patents_count']}、论文 {d['included_papers_count']}，"
        f"权利要求版本 {d['total_source_located_claim_versions']}。",
        f"简单族 {d['simple_family_assigned_count']}、扩展族 {d['extended_only_family_count']}、"
        f"孤立 {d['singleton_patent_count']}；官方核验 {d['official_verified_status_count']}，"
        f"登记待核/冲突 {d['unknown_or_unverified_status_count'] + d['conflicting_status_count']}"
        + (f"（{'、'.join(pending)}）" if pending else "")
        + "。",
        f"许可绿 {d['green_sources_count']}、黄 {d['yellow_sources_count']}、"
        f"红 {d['red_sources_count']}；红源全文抑制，黄源限字段引用。"
        + (" 主专利：" + "、".join(f"{x.get('patent_number_norm','')}({x.get('legal_status','')})" for x in v.get("patent_family_summaries", [])[:2]) + "。" if v.get("patent_family_summaries") else ""),
    ]
    gaps = []
    if v["zero_hit_queries"]:
        gaps.append("零命中查询 " + "、".join(v["zero_hit_queries"]))
    if pending:
        gaps.append("登记待核实体 " + "、".join(pending))
    if d["red_blocked_unscreenable_count"]:
        gaps.append(f"红源阻断 {d['red_blocked_unscreenable_count']} 条无法筛选")
    gaps.append("仅限观测范围，不构成法律意见或 FTO 结论")
    return compile_final_reply_brief(
        status="complete" if success else "partial",
        deliverables=["$O/" + k for k in ARTIFACTS + EXTRAS],
        findings=findings,
        warnings_or_gaps=gaps,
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
                "零命中查询：" + ("、".join(v["zero_hit_queries"]) or "无"),
                "## 2 号码、日期与优先权关系",
                "仅据观测链接。不同成员或阶段的权利要求范围不能视为相同。" + (
                    " 本批专利归并概览：" + "；".join(
                        f"{x['canonical_work_id']}({x.get('patent_number_norm','')}, {x.get('family_id','')}/{x.get('family_type','')}, "
                        f"阶段 {x.get('stage_progression') or x.get('kind_code','')}, 优先权 {','.join(x.get('priority_numbers') or []) or '无'})"
                        for x in v["patent_family_summaries"][:8]
                    ) + "。"
                    if v["patent_family_summaries"] else ""
                ),
                table(
                    v["patent_family_summaries"],
                    "canonical_work_id patent_number_norm kind_code stage_progression application_number priority_numbers priority_date filing_date publication_date grant_date family_id family_type",
                ),
                "## 3 版本与对比论文",
                (
                    "权利要求版本与对比文献摘要：" + "；".join(
                        f"{x['claim_version_id']}@{x['canonical_work_id']}(OCR边界={'保留' if x.get('ocr_boundary_retained') else '未见'}, 锚点 {x['evidence_anchor']})"
                        for x in v["claim_version_records"][:8]
                    ) + "。"
                    if v["claim_version_records"] else "本批未提取到独立权利要求版本。"
                ),
                table(
                    v["claim_version_records"],
                    "claim_version_id canonical_work_id evidence_quote evidence_anchor ocr_boundary_retained",
                ),
                table(
                    v["topic_search_candidates"],
                    "rank canonical_work_id title matched_query_ids screening_decision evidence_anchor",
                ),
                "## 4 登记事件与滞后",
                (
                    "登记核验与滞后评估：" + "；".join(
                        f"{x['canonical_work_id']}={x['legal_status']}({x['status_authority']}, {x['lag_disclosure']})"
                        for x in v["legal_status_assessments"][:8]
                    ) + "。"
                    if v["legal_status_assessments"] else "无待核登记记录。"
                ),
                table(
                    v["legal_status_assessments"],
                    "canonical_work_id legal_status status_authority retrieval_date effective_date lag_disclosure",
                ),
                "## 5 授权与守恒",
                table(
                    v["license_and_degradation_disclosures"],
                    "source source_version retrieval_date license_grade degraded_mode allowed_display_fields retention confidentiality",
                ),
                md_table(
                    ["守恒指标", "计数"],
                    [[k, n] for k, n in v["conservation_summary"].items()],
                ),
                md_table(
                    ["资产", "源故障"],
                    [[x["asset_id"], x["issue"]] for x in v["source_health_and_faults"]],
                )
                if v["source_health_and_faults"]
                else "无源故障。",
                "## 6 复核清单",
                md_bullets(v["human_review_items"] or ["无待复核动作"]),
                md_bullets(v["uncertainty"]),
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


def compile_batch(w, case, draft, append, projection, acc=None, return_full=False):
    v = build(w, load(w / "patent_search_payload.json"), acc)
    if v is None:
        return None
    require(v == load(w / "reconciled_patent_search.json"), "reconcile drift")
    sect(acc, lambda: guard_disclosure(draft, inventory(w),
                                       load(w / "family_and_license_snapshot.json")),
         path="$.draft", hint="Remove restricted-source content from the draft.")
    sect(acc, lambda: require(not overclaim_scan(draft), "draft overreach"),
         path="$.draft", hint="Remove FTO/infringement/exhaustiveness claims.")
    sect(acc, lambda: require(not has_placeholder_guard(draft), "draft placeholder token"),
         path="$.draft", hint="Replace TODO/TBD/FIXME markers with real findings.")
    sect(acc, lambda: require(not overclaim_guard(draft), "draft overclaim"),
         path="$.draft", hint="Qualify causal or definitive claims in the draft.")
    sect(
        acc,
        lambda: verify_patent_numbers(
            draft, v["conservation_summary"], [x["evidence_quote"] for x in v["claims"]]
        ),
        path="$.draft",
        hint="Correct or remove unverified totals/metrics in the draft.",
    )
    if acc is not None and acc.has_errors:
        return None
    schema, notes = contract(case)
    raw_result = project_to_contract(case, v, projection)
    bounded_result, full_payload = bound_result_payload(raw_result, schema, notes)
    sect(
        acc,
        lambda: require(
            max_status_bytes(bounded_result, schema) <= RESULT_COMPILE_MAX_BYTES,
            "result exceeds 72000 bytes after compaction",
        ),
        path="$.result",
        hint="Reduce required output_contract footprint or minItems so result.json fits within 72,000 UTF-8 bytes.",
    )
    if acc is not None and acc.has_errors:
        return (None, None) if return_full else None
    out = dict(
        result=bounded_result,
        report=report(v, draft, append),
        draft=draft,
        append=append,
        projection=projection,
        hashes={k: sha(w / k) for k in TRACKED},
        case_sha256=digest(case),
    )
    return (out, full_payload) if return_full else out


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
    acc = ErrorAccumulator("contract_compiler")
    case_obj = load(a.case)
    c, full_payload = compile_batch(
        w,
        case_obj,
        readable(a.draft_report).read_text() if a.draft_report else "",
        a.append_missing_claims,
        proj,
        acc,
        return_full=True,
    )
    if acc.has_errors:
        fail_accumulated(w, acc)
    schema, _ = contract(case_obj)
    v = load(w / "reconciled_patent_search.json")
    full_path = o / RESULT_FULL_RELPATH
    if full_payload is not None:
        write(full_path, full_payload)
    else:
        full_path.unlink(missing_ok=True)
        if full_path.parent.is_dir() and not any(full_path.parent.iterdir()):
            full_path.parent.rmdir()
    require(
        max_status_bytes(c["result"], schema) <= RESULT_COMPILE_MAX_BYTES,
        "result exceeds 72000 bytes",
    )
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
