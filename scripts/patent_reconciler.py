"""Recompute the evidence ledger before accepting narrative claims."""

from legal_status_and_evidence_verifier import *

CATEGORIES = "scope_and_dual_track_queries patent_normalization_and_family_口径 claim_versions_and_ocr_boundaries legal_status_and_lag_verification licensing_red_yellow_green_degradation conservation_and_non_fto_boundaries".split()
LABELS = "原始记录|原始条目 规范实体|实体 合并去重|合并|去重 损坏|不可解析 纳入专利|专利 纳入论文|论文 排除 红库阻断|阻断 简单同族|简单族 扩展同族|扩展族 孤立专利|孤立族 权利要求版本 官方核验|已核验 未知 冲突 数据源 绿源|绿库 黄源|黄库 红源|红库".split()


def verify_patent_numbers(value, counts, quotes=()):
    for s in prose(value):
        for q in sorted(set(quotes), key=len, reverse=True):
            if len(q) >= 6 or re.search(r"(?:总计|总数|合计)\s*\d", q):
                s = s.replace(q, " ")

        def calendar(m):
            try:
                datetime.date(int(m[1]), int(m[2]), int(m[3] or 1))
                return " "
            except ValueError:
                return m[0]

        s = re.sub(
            r"(?<!\d)(\d{4})[-年](\d{1,2})(?:[-月](\d{1,2})日?|月)?(?!\d)", calendar, s
        )
        for rx in TAX["whitelist"]:
            s = re.sub(rx, " ", s, flags=re.I)
        # A year-shaped value is still a count in an explicit total slot.
        # Consume those slots before removing the remaining calendar years.
        number = r"(\d+(?:\.\d+)?)(?!\d|\.\d|\s*年)"
        sep = r"\s*(?:为|是|[:：=])?\s*"
        total = r"(?:总计|合计|总数|总量|共计|总共有|共有|共)"
        for k, labels in zip(COUNT_NAMES, LABELS):
            def check(m):
                require(Decimal(m[1]) == counts[k], "count mismatch " + k)
                return " "

            label = "(?:" + labels + ")"
            metric = (
                rf"(?:(?<![a-z_]){k}(?![a-z_])|{label}\s*{total}|{total}\s*{label}(?:数|数量)?"
                rf"|(?:本批次|全批次|全局|总体)\s*{label}(?:数|数量)?)"
            )
            s = re.sub(metric + sep + number, check, s, flags=re.I)
            s = re.sub(
                r"(?:总计|合计|全批次共)" + sep + number + r"\s*(?:件|篇|个|条)?\s*" + label,
                check, s,
            )
            if k in ("included_patents_count", "included_papers_count"):
                noun = "专利" if k == "included_patents_count" else "(?:论文|文献)"
                s = re.sub(
                    total + r"\s*纳入\s*" + number + r"\s*(?:件|篇)?\s*" + noun,
                    check, s,
                )
            # Standalone aggregate ledger labels, never bare 专利/论文/合并.
            if k in ("total_raw_records", "total_canonical_entities",
                     "included_patents_count", "included_papers_count",
                     "total_source_located_claim_versions", "green_sources_count",
                     "yellow_sources_count", "red_sources_count"):
                name = labels.split("|")[0] + r"(?:数|数量)?"
                s = re.sub(r"(?:^|[，,；;。\n])\s*" + name + sep + number
                           + r"(?=\s*[篇件条个]?\s*(?:$|[，,；;。\n]))", check, s)

        def unlabelled_total(m):
            keys = {
                "件": ("included_patents_count", "total_canonical_entities", "total_raw_records"),
                "篇": ("included_papers_count",),
                "条": ("total_raw_records", "total_canonical_entities"),
            }
            require(any(int(m[1]) == counts[k] for k in keys[m[2]]), "unsupported total")
            return " "

        s = re.sub(r"(?:总计|合计|全批次共)" + sep + r"(\d+)\s*([件篇条])(?=\s*(?:$|[，,。；;]))",
                   unlabelled_total, s)
        s = re.sub(TAX["bare_year"], " ", s)
        require(
            not re.search(
                r"(?:率|精度|增益|指标|总量|总数|总计|合计|accuracy|recall|precision|total(?:_[a-z_]+)?|[a-z_]+_(?:count|rate))"
                r"\s*[:=：为]?\s*\d", s, re.I,
            ),
            "unchecked metric",
        )


COUNT_NAMES = list(recount([], [], [], []))


def check_values(value, counts, depth=0):
    if isinstance(value, list):
        for x in value:
            check_values(x, counts, depth + 1)
    if not isinstance(value, dict):
        return
    for k, x in value.items():
        if k in TAX["skip"]:
            continue
        if k in counts:
            require(x == counts[k] and type(x) == int, k)
        elif re.search(
            "count$|^total_|accuracy|precision|recall|_rate$", k, re.I
        ) and isinstance(x, (int, float)):
            raise ValueError("unverified " + k)
        if k in ("equal_claim_scope_across_family", "is_exhaustive_family"):
            require(x is False, k)
        if k == "claim_scope_non_equivalent":
            require(x is True, k)
        if k in ("grant_number", "publication_number") and x:
            normalize_patent_number(x, k)
        check_values(x, counts, depth + 1)


def bind(item, data, v):
    anchor = item.get("evidence_anchor")
    quote = item.get("evidence_quote")
    require(anchor and quote, "anchor and quote required")
    target = item.get("canonical_work_id") or item.get("record_id")
    for work in v["topic_search_candidates"]:
        if target and target not in [
            work["canonical_work_id"],
            *work["raw_record_ids"],
        ]:
            continue
        for r in data["records"]:
            if (
                r["raw_record_id"] not in work["raw_record_ids"]
                or r.get("license_grade") == "red"
                or (target and target.startswith("R") and target != r["raw_record_id"])
            ):
                continue
            if quote_in_text(quote, r.get("evidence", {}).get(anchor, "")):
                numeric_check(quote)
                return
    raise ValueError("unbound evidence " + anchor)


def guard_disclosure(value, inv, data):
    # Compare authored content to restricted fields before any export.
    content = normalize(dump(value))
    allowed = {r["raw_record_id"]: r for r in data["records"]}
    for raw in inv["records"]:
        public = allowed[raw["raw_record_id"]]
        for field in (
            "claim_text",
            "claims",
            "abstract",
            "fulltext",
            "full_text",
            "title",
            "patent_number",
            "publication_number",
            "grant_number",
        ):
            if field in public:
                continue
            for v in many(raw.get(field)):
                fragment = normalize(txt(v))
                if len(fragment) >= 5:
                    require(fragment not in content, "restricted field " + field)


def check_assertions(value, v):
    # Structured contract aliases may refer to a verified entity, never redefine it.
    if isinstance(value, list):
        for x in value:
            check_assertions(x, v)
    if not isinstance(value, dict):
        return
    cw = value.get("canonical_work_id")
    if cw:
        w = next(
            (x for x in v["topic_search_candidates"] if x["canonical_work_id"] == cw),
            None,
        )
        require(w, "unknown entity")
        fields = (
            RULES["dates"]
            + "number_role grant_number publication_number patent_number_norm kind_code application_number priority_numbers family_id family_type legal_status current_status status_authority license_grade".split()
        )
        for k in fields:
            if k in value:
                require(w.get(k) == value[k], "unsupported assertion " + k)
        if w["license_grade"] == "red":
            require(
                not set(value).intersection(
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
                "red content",
            )
    for k, x in value.items():
        if k not in TAX["skip"]:
            check_assertions(x, v)


def build(w, payload):
    inv = inventory(w)
    snap = load(w / "family_and_license_snapshot.json")
    data = snapshot(w, snap["overlay"])
    v = verify(strip_private_raw_fields(data))
    require(
        snap == dict(data, expected_sha256=digest(v))
        and v == load(w / "verified_patent_results.json"),
        "verified drift",
    )
    check_schema(payload, "patent_search_payload")
    authored = {
        k: x
        for k, x in payload.items()
        if k
        not in (
            "patent_family_summaries",
            "topic_search_candidates",
            "claim_version_records",
            "legal_status_assessments",
            "license_and_degradation_disclosures",
            "source_fault_disclosures",
        )
    }
    guard_disclosure([authored, data["overlay"], data["plan"]], inv, data)
    check_assertions(authored, v)
    claims = payload["claims"]
    answers = payload["workflow_responses"]
    require(
        set(x["category"] for x in claims) == set(CATEGORIES)
        and len({x["id"] for x in claims}) == len(claims),
        "claim coverage",
    )
    for x in claims + answers:
        require(x.get("text") and "\n" not in x["text"], "empty or multiline answer")
        bind(x, data, v)
    for q in many(inv["workflow_items"]):
        k = q.get("id", q.get("item_id")) if isinstance(q, dict) else q
        require(any(x.get("item_id") == k for x in answers), "workflow gap")
    for k in (
        "patent_family_summaries",
        "claim_version_records",
        "topic_search_candidates",
        "legal_status_assessments",
        "license_and_degradation_disclosures",
        "source_fault_disclosures",
    ):
        actual = v["source_health_and_faults" if k == "source_fault_disclosures" else k]
        proposed = payload[k]
        if proposed == "$verified":
            continue
        require(
            isinstance(proposed, list) and len(proposed) == len(actual), k + " coverage"
        )
        for x, y in zip(proposed, actual):
            require(
                x and all(t in y and y[t] == b for t, b in x.items()),
                "inconsistent " + k,
            )
    require(
        payload["uncertainty"] and not overclaim_scan(authored),
        "empty uncertainty or overreach",
    )
    counts = v["conservation_summary"]
    check_values(payload, counts)
    verify_patent_numbers(
        authored, counts, [x["evidence_quote"] for x in claims + answers]
    )
    for text in prose(authored):
        for m in re.finditer(
            r"\b(CW\d+)\b.{0,15}?(?:现行有效|当前有效|granted_active_verified)",
            text,
            re.I,
        ):
            require(
                any(
                    e["canonical_work_id"] == m[1]
                    and e["legal_status"] == "granted_active_verified"
                    for e in v["legal_status_assessments"]
                ),
                "unsupported status",
            )
    if v["partial_required"]:
        require(
            payload.get("status", "partial") == "partial"
            and payload["contract_values"].get("status", "partial") == "partial",
            "complete unsupported",
        )
    out = {
        **v,
        "claims": claims,
        "workflow_responses": answers,
        "uncertainty": payload["uncertainty"],
        "human_review_items": payload["human_review_items"]
        + [
            x["canonical_work_id"]
            for x in v["legal_status_assessments"]
            if x["official_verification_required"]
        ],
        "contract_values": payload["contract_values"],
        "query_and_dialect_summary": data["plan"],
        "source_fault_disclosures": data["faults"],
    }
    return out


def snippet(v):
    return (
        "\n".join(
            f"[{x['id']}] {x['text']} {compact(x['evidence_anchor'])}"
            for x in v["claims"]
        )
        + "\n"
    )


def main():
    a = parser("payload").parse_args()
    w = a.work
    p = load(a.payload)
    v = build(w, p)
    write(w / "patent_search_payload.json", p)
    write(w / "reconciled_patent_search.json", v)
    write(w / "verified_patent_snippet.md", snippet(v))
    trace(w, "patent_reconcile", p, v)
    print("verified", len(v["claims"]), "claims")


if __name__ == "__main__":
    run(main)
