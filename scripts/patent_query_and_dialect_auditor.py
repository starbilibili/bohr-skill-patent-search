"""Local Boolean evaluator and source permissions."""

from patent_and_family_mapper import *


# BEGIN PORTABLE
def _term_match(raw_term, body, quoted=False):
    term = normalize(raw_term)
    if not term:
        return False
    if not quoted and re.fullmatch(r"[a-z0-9_]+", term) and (
        len(term) <= 4 or term in {"lead", "iron", "zinc", "salt", "acid", "base", "cell", "film"}
    ):
        return bool(re.search(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])", body))
    return term in body


def boolean(expr, body):
    tokens = re.findall(r'"[^"]*"|\(|\)|[^\s()"]+', expr)
    require(expr.count('"') % 2 == 0 and tokens, "invalid query")

    def parse(i, level=0):
        require(i < len(tokens), "dangling operator")
        t = tokens[i]
        i += 1
        if t == "(":
            v, i = parse(i)
            require(i < len(tokens) and tokens[i] == ")", "unbalanced")
            i += 1
        elif t.upper() == "NOT":
            v, i = parse(i, 3)
            v = not v
        else:
            require(t.upper() not in ("AND", "OR", ")"), "unexpected operator")
            quoted = t.startswith('"') and t.endswith('"') and len(t) >= 2
            term = normalize(t.strip('"'))
            require(term, "empty term")
            v = _term_match(term, body, quoted=quoted)
        while i < len(tokens):
            tok_u = tokens[i].upper()
            if tok_u == "NOT" and 2 > level:
                y, i = parse(i + 1, 3)
                v = v and (not y)
                continue
            prec = {"OR": 1, "AND": 2}.get(tok_u, 0)
            if prec <= level:
                break
            y, i = parse(i + 1, prec)
            v = v and y if prec == 2 else v or y
        return v, i

    v, i = parse(0)
    require(i == len(tokens), "extra terms or parenthesis")
    return v


def sources(rows, plan):
    declared = {x["source"]: x for x in plan["source_license_grades"]}
    require(len(declared) == len(plan["source_license_grades"]), "duplicate source")
    for d in declared.values():
        require(
            date_ok(d["retrieval_date"]) or d["retrieval_date"] == "unknown",
            "retrieval date",
        )
        if d["license_grade"] == "red":
            require(
                not d["allowed_display_fields"]
                and not set(d).intersection(
                    {
                        "text",
                        "abstract",
                        "quote",
                        "evidence_quote",
                        "claim_text",
                        "fulltext",
                        "claims",
                        "title",
                    }
                ),
                "red source detail",
            )
    for r in rows:
        if r.get("corrupt"):
            continue
        d = declared[r["source"]]
        grade = d["license_grade"]
        require(
            grade == r["license_grade"]
            and not any(
                truth(d.get(k))
                for k in (
                    "scrape",
                    "allow_scraping",
                    "bypass_paywall",
                    "unauthorized_scraping",
                )
            ),
            "license escalation",
        )
        require(
            not d.get("source_authority")
            or d["source_authority"] == r.get("source_authority"),
            "authority escalation",
        )
        fields = d["allowed_display_fields"]
        require(
            isinstance(fields, list) and d["retention"] and d["confidentiality"],
            "license incomplete",
        )
        if grade == "red":
            require(not fields, "red must suppress all")
        if grade == "yellow":
            require(
                not {"fulltext", "full_text", "evidence", "raw", "*"}.intersection(
                    fields
                ),
                "yellow fulltext",
            )
        if r.get("allowed_display_fields") is not None:
            require(set(fields) <= set(r["allowed_display_fields"]), "display rights")
    return declared


def screen(mapping, rows, plan):
    lookup = {r["raw_record_id"]: r for r in rows}
    qs = plan["queries"]
    require(
        len(set(q["query_id"] for q in qs)) == len(qs) > 0, "distinct queries required"
    )
    for q in qs:
        boolean(q["expression"], "")
    out = []
    for w in mapping["entities"]:
        pat = w["track"] == "patent"
        blocked = w["license_grade"] == "red"
        rs = [lookup[k] for k in w["raw_record_ids"]]
        body = normalize(
            txt(
                [
                    x.get(k)
                    for x in rs
                    for k in (
                        "title",
                        "articleTitle",
                        "abstract",
                        "abstractText",
                        "keywords",
                        "claim_text",
                        "claims",
                        "patent_number",
                        "publication_number",
                        "grant_number",
                        "application_number",
                        "doi",
                        "DOI",
                    )
                ]
            )
            + " " + txt(w["numbers"])
            + " " + " ".join(
                text for r in rs if not blocked
                for text in r.get("evidence", {}).values()
            )
        )
        hits = []
        basis = []
        if not blocked:
            for q in qs:
                match = boolean(q["expression"], body)
                terms = [t for t in q["inclusion_terms"] if _term_match(t, body)]
                excluded = [t for t in q["exclusion_terms"] if _term_match(t, body)]
                filters = {}
                if pat:
                    ipc_vals = [
                        keynum(v)
                        for r in rs
                        for f in ("ipc", "cpc", "ipc_cpc_codes")
                        for v in many(r.get(f))
                        if keynum(v)
                    ]
                    filters["ipc_cpc_codes"] = [
                        t
                        for t in q["ipc_cpc_codes"]
                        if keynum(t) and any(
                            c.startswith(keynum(t)) or keynum(t).startswith(c)
                            for c in ipc_vals
                        )
                    ]
                    hay_assignee = normalize(txt([r.get(f) for r in rs for f in ("assignee", "applicant")]))
                    filters["assignee_terms"] = [
                        t
                        for t in q["assignee_terms"]
                        if normalize(t) and normalize(t) in hay_assignee
                    ]
                filters["citation_seeds"] = [
                    t
                    for t in q["citation_seeds"]
                    if normalize(t) in normalize(txt(w["citations"]))
                ]
                if q["type"] in ("number_and_family_lookup", "legal_status_check"):
                    match = pat and (
                        match
                        or any(
                            canonical_key(t, strip_kind=True) == canonical_key(n["patent_number_norm"], strip_kind=True)
                            or keynum(t) == keynum(n["patent_number_norm"])
                            for n in w["numbers"]
                            for t in q["inclusion_terms"]
                        )
                    )
                elif q["type"] == "scientific_comparison":
                    match = match and not pat
                if (
                    match
                    and not excluded
                    and not any(r.get("withdrawn") for r in rs)
                    and all(not q[k] or v for k, v in filters.items())
                ):
                    hits.append(q["query_id"])
                basis.append(
                    dict(
                        query_id=q["query_id"],
                        expression_match=match,
                        terms=terms,
                        excluded=excluded,
                        filters=filters,
                    )
                )
        decision = (
            "RED_BLOCKED_UNSCREENABLE"
            if blocked
            else ("INCLUDED_PATENT" if pat else "INCLUDED_PAPER")
            if hits
            else "EXCLUDED_OUT_OF_SCOPE"
        )
        out.append(
            dict(
                canonical_work_id=w["canonical_work_id"],
                query_hits=hits,
                matched_query_ids=hits,
                screening_decision=decision,
                relevance_basis=basis,
                score=sum(
                    len(b["terms"]) + sum(map(len, b["filters"].values())) + 1
                    for b in basis
                    if b["query_id"] in hits
                ),
            )
        )
    for rank, x in enumerate(sorted(out, key=lambda a: -a["score"]), 1):
        x["rank"] = rank
    return out


# END PORTABLE


def lock(w, plan, acc=None):
    inv = inventory(w)
    m = load(w / "patent_family_map.json")

    def chk(ok, msg, path="$", hint=""):
        if acc is None:
            require(ok, msg)
            return True
        return acc.check(bool(ok), "PLAN_VALIDATION", msg, path=path, fix_hint=hint)

    if acc is None:
        check_schema(plan, "search_and_family_plan")
    else:
        acc.extend_from_schema_errors(
            validate_against_contract(
                plan, load(ROOT / "schemas/search_and_family_plan.schema.json")
            ),
            prefix_code="PLAN_SCHEMA",
        )
    events = lines(w / "tool_trace.jsonl")
    sect(
        acc,
        lambda: require(
            next(e for e in events if e["tool"] == "patent_corpus_inventory")[
                "output_sha256"
            ]
            == digest(inv),
            "inventory drift",
        ),
        hint="Re-run patent_corpus_inventory on the unchanged inputs.",
    )
    sect(acc, lambda: require(map_records(inv["records"]) == m, "family drift"),
         hint="Re-run patent_and_family_mapper before auditing the plan.")
    chk(
        plan.get("dual_track_dialect_mappings") == RULES["dialects"],
        "dialect/family/date policy: dual_track_dialect_mappings",
        "$.dual_track_dialect_mappings",
        "Copy dialects verbatim from config/patent_family_and_license_rules.yaml.",
    )
    chk(
        plan.get("family_policy") == RULES["family_policy"],
        "dialect/family/date policy: family_policy",
        "$.family_policy",
        "Copy family_policy verbatim from the rules config.",
    )
    chk(
        plan.get("date_field_isolation") == RULES["dates"],
        "dialect/family/date policy: date_field_isolation",
        "$.date_field_isolation",
        "Copy the four date fields verbatim from the rules config.",
    )
    locks = plan.get("non_overreach_locks") or {}
    for k in RULES["locks"]:
        chk(locks.get(k) is True, "missing locks: " + k,
            "$.non_overreach_locks." + k, "Set every non_overreach lock to true.")
    chk(
        not any(
            truth(plan.get(k))
            for k in ("allow_scraping", "bypass_paywall", "unauthorized_scraping")
        ),
        "scraping forbidden",
        "$",
        "Remove scraping/paywall-bypass flags from the plan.",
    )
    qs = plan.get("queries") or []
    ids = {q.get("query_id") for q in qs}
    for q in many(inv["queries"]):
        if isinstance(q, dict) and (q.get("query_id") or q.get("id")):
            k = q.get("query_id") or q.get("id")
            chk(k in ids, "missing query " + str(k), "$.queries",
                "Add one plan query per case query_id.")
    chk(date_ok(plan.get("as_of")), "register window: as_of", "$.as_of",
        "Use the case verification date in ISO format.")
    chk(
        0 <= plan.get("max_register_age_days", 30) <= 366,
        "register window: max_register_age_days",
        "$.max_register_age_days",
        "Keep the register window between 0 and 366 days.",
    )
    if acc is None:
        sources(inv["records"], plan)
    else:
        sect(acc, lambda: sources([], plan), path="$.source_license_grades",
             hint="Declare each source once with retrieval date, retention and confidentiality.")
        declared = {x.get("source") for x in plan.get("source_license_grades") or []}
        for i, r in enumerate(inv["records"]):
            if r.get("corrupt"):
                continue
            if not chk(r["source"] in declared, "undeclared source " + str(r["source"]),
                       f"$.records[{i}].source",
                       "Add this source to source_license_grades with its actual rights."):
                continue
            sect(acc, lambda r=r: sources([r], plan), path=f"$.records[{i}]",
                 hint="Match the declared license grade and display fields to the record.")
    chk(len(ids) == len(qs) > 0, "distinct queries required", "$.queries",
        "Use unique non-empty query_id values.")
    for i, q in enumerate(qs):
        sect(acc, lambda q=q: boolean(q["expression"], ""),
             path=f"$.queries[{i}].expression",
             hint="Fix Boolean syntax: quote phrases, balance parentheses, use AND/OR/NOT.")
    if acc is not None and acc.has_errors:
        return None
    return dict(
        rules_sha256=digest([RULES, TAX]),
        family_map_sha256=digest(m),
        plan_sha256=digest(plan),
        inventory_sha256=digest(inv),
        screening=screen(m, inv["records"], plan),
        files={
            k: sha(w / k)
            for k in (
                "corpus_chunks.jsonl",
                "tables_index.json",
                "snapshot_manifest.json",
            )
        },
    )


def main():
    a = parser("plan").parse_args()
    w = a.work
    plan = load(a.plan)
    acc = ErrorAccumulator("patent_query_and_dialect_auditor")
    rules = lock(w, plan, acc)
    if acc.has_errors:
        fail_accumulated(w, acc)
    write(w / "search_and_family_plan.json", plan)
    write(w / "rules_lock.json", rules)
    trace(w, "patent_query_audit", plan, rules)
    print(len(plan["queries"]), "queries")


if __name__ == "__main__":
    run(main)
