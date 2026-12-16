"""Local Boolean evaluator and source permissions."""

from patent_and_family_mapper import *


# BEGIN PORTABLE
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
            term = normalize(t.strip('"'))
            require(term, "empty term")
            v = term in body
        while i < len(tokens):
            prec = {"OR": 1, "AND": 2}.get(tokens[i].upper(), 0)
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
                terms = [t for t in q["inclusion_terms"] if normalize(t) in body]
                excluded = [t for t in q["exclusion_terms"] if normalize(t) in body]
                filters = {}
                if pat:
                    for k, fields in (
                        ("ipc_cpc_codes", ("ipc", "cpc", "ipc_cpc_codes")),
                        ("assignee_terms", ("assignee", "applicant")),
                    ):
                        hay = (
                            keynum([r.get(f) for r in rs for f in fields])
                            if k == "ipc_cpc_codes"
                            else normalize(txt([r.get(f) for r in rs for f in fields]))
                        )
                        filters[k] = [
                            t
                            for t in q[k]
                            if (keynum(t) if k == "ipc_cpc_codes" else normalize(t))
                            in hay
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
                            keynum(t) == keynum(n["patent_number_norm"])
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


def lock(w, plan):
    inv = inventory(w)
    m = load(w / "patent_family_map.json")
    check_schema(plan, "search_and_family_plan")
    events = lines(w / "tool_trace.jsonl")
    require(
        next(e for e in events if e["tool"] == "patent_corpus_inventory")[
            "output_sha256"
        ]
        == digest(inv),
        "inventory drift",
    )
    require(map_records(inv["records"]) == m, "family drift")
    require(
        plan["dual_track_dialect_mappings"] == RULES["dialects"]
        and plan["family_policy"] == RULES["family_policy"]
        and plan["date_field_isolation"] == RULES["dates"],
        "dialect/family/date policy",
    )
    require(
        all(plan["non_overreach_locks"].get(k) is True for k in RULES["locks"]),
        "missing locks",
    )
    require(
        not any(
            truth(plan.get(k))
            for k in ("allow_scraping", "bypass_paywall", "unauthorized_scraping")
        ),
        "scraping forbidden",
    )
    ids = {q["query_id"] for q in plan["queries"]}
    require(
        all(
            (q.get("query_id") or q.get("id")) in ids
            for q in many(inv["queries"])
            if isinstance(q, dict) and (q.get("query_id") or q.get("id"))
        ),
        "missing query",
    )
    require(
        date_ok(plan["as_of"]) and 0 <= plan.get("max_register_age_days", 30) <= 366,
        "register window",
    )
    sources(inv["records"], plan)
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
    rules = lock(w, plan)
    write(w / "search_and_family_plan.json", plan)
    write(w / "rules_lock.json", rules)
    trace(w, "patent_query_audit", plan, rules)
    print(len(plan["queries"]), "queries")


if __name__ == "__main__":
    run(main)
