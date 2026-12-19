"""Recompute the evidence ledger before accepting narrative claims."""

from legal_status_and_evidence_verifier import *

CATEGORIES = "scope_and_dual_track_queries patent_normalization_and_family_口径 claim_versions_and_ocr_boundaries legal_status_and_lag_verification licensing_red_yellow_green_degradation conservation_and_non_fto_boundaries".split()
LABELS = "原始记录|原始条目 规范实体|实体 合并去重|合并|去重 损坏|不可解析 纳入专利|专利 纳入论文|论文 排除 红库阻断|阻断 简单同族|简单族 扩展同族|扩展族 孤立专利|孤立族 权利要求版本 官方核验|已核验 未知 冲突 数据源 绿源|绿库 黄源|黄库 红源|红库".split()


def verify_patent_numbers(value, counts, quotes=()):
    sorted_quotes = sorted(set(quotes), key=len, reverse=True)
    for s in prose(value):
        for q in sorted_quotes:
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
                r"(?:总计|合计|全批次共|本批次共|共计)" + sep + number + r"\s*(?:件|篇|个|条)?\s*" + label,
                check, s,
            )
            s = re.sub(
                r"(?:共有|共)" + sep + number + r"\s*(?:件|篇|个|条)?\s*" + label + r"(?!\s*(?:未核|未知|状态|待核|已撤|被排|缺|受限|冲突|无))",
                check, s,
            )
            if k in ("included_patents_count", "included_papers_count"):
                en_noun = "patents?" if k == "included_patents_count" else "papers?"
                s = re.sub(
                    r"(?:(?:a|in)\s+)?total(?:\s+of)?\s+(\d+)\s*" + en_noun + r"\b",
                    check, s, flags=re.I,
                )
                s = re.sub(
                    r"\b(\d+)\s*" + en_noun + r"\s+(?:included\s+)?in\s+total\b",
                    check, s, flags=re.I,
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
    content_alnum = re.sub(r"[^a-z0-9]", "", content)
    allowed = {r["raw_record_id"]: r for r in data["records"]}
    num_fields = {"patent_number", "publication_number", "grant_number", "application_number"}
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
            "doi",
            "DOI",
        ):
            if field in public:
                continue
            for v in many(raw.get(field)):
                fragment = normalize(txt(v))
                if len(fragment) >= 5:
                    require(fragment not in content, "restricted field " + field)
                if field in num_fields:
                    ck = re.sub(r"[^a-z0-9]", "", fragment)
                    if len(ck) >= 8:
                        require(ck not in content_alnum, "restricted field " + field)
                elif len(fragment) >= 28:
                    for part in re.split(r"[.;:!?。；！？\n]+", fragment):
                        part = part.strip()
                        if len(part) >= 24:
                            require(part not in content, "restricted field " + field)
                    words = fragment.split()
                    if len(words) >= 5:
                        for wi in range(len(words) - 4):
                            win = " ".join(words[wi : wi + 5])
                            if len(win) >= 24:
                                require(win not in content, "restricted field " + field)
                    elif len(fragment) >= 28:
                        for ci in range(0, len(fragment) - 23, 12):
                            require(fragment[ci : ci + 24] not in content, "restricted field " + field)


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


def build(w, payload, acc=None):
    inv = inventory(w)
    snap = load(w / "family_and_license_snapshot.json")
    data = snapshot(w, snap["overlay"])
    v = verify(strip_private_raw_fields(data))
    require(
        snap == dict(data, expected_sha256=digest(v))
        and v == load(w / "verified_patent_results.json"),
        "verified drift",
    )
    if acc is None:
        check_schema(payload, "patent_search_payload")
    else:
        acc.extend_from_schema_errors(
            validate_against_contract(
                payload, load(ROOT / "schemas/patent_search_payload.schema.json")
            ),
            prefix_code="PAYLOAD_SCHEMA",
        )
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
    sect(
        acc,
        lambda: guard_disclosure([authored, data["overlay"], data["plan"]], inv, data),
        hint="Remove restricted-source field content from authored text.",
    )
    if acc is None:
        check_assertions(authored, v)
    else:
        for k, x in authored.items():
            sect(acc, lambda x=x: check_assertions(x, v), path=f"$.{k}",
                 hint="Assertions must match verified entity fields exactly.")
    claims = payload.get("claims") or []
    answers = payload.get("workflow_responses") or []
    if acc is None:
        require(
            set(x["category"] for x in claims) == set(CATEGORIES)
            and len({x["id"] for x in claims}) == len(claims),
            "claim coverage",
        )
    else:
        missing = sorted(set(CATEGORIES) - {x.get("category") for x in claims})
        acc.check(not missing, "CLAIM_COVERAGE",
                  "claim coverage missing: " + ", ".join(missing), path="$.claims",
                  fix_hint="Add one claim per required category.")
        ids = [x.get("id") for x in claims]
        acc.check(len(set(ids)) == len(ids), "CLAIM_COVERAGE",
                  "duplicate claim ids", path="$.claims",
                  fix_hint="Use unique claim ids C1..C6.")
    for i, x in enumerate(claims + answers):
        field = "claims" if i < len(claims) else "workflow_responses"
        idx = i if i < len(claims) else i - len(claims)

        def check_item(x=x):
            require(x.get("text") and "\n" not in x["text"], "empty or multiline answer")
            bind(x, data, v)

        sect(acc, check_item, path=f"$.{field}[{idx}]",
             hint="Bind each item to a real evidence_anchor and exact evidence_quote from verified records.")
    for q in many(inv["workflow_items"]):
        k = q.get("id", q.get("item_id")) if isinstance(q, dict) else q
        sect(acc, lambda k=k: require(any(x.get("item_id") == k for x in answers),
                                      "workflow gap " + str(k)),
             path="$.workflow_responses",
             hint="Answer every case workflow item with its item_id.")
    for k in (
        "patent_family_summaries",
        "claim_version_records",
        "topic_search_candidates",
        "legal_status_assessments",
        "license_and_degradation_disclosures",
        "source_fault_disclosures",
    ):
        actual = v["source_health_and_faults" if k == "source_fault_disclosures" else k]
        proposed = payload.get(k)
        if proposed == "$verified":
            continue

        def check_array(proposed=proposed, actual=actual, k=k):
            require(
                isinstance(proposed, list) and len(proposed) == len(actual),
                k + " coverage",
            )
            for x, y in zip(proposed, actual):
                require(
                    x and all(t in y and y[t] == b for t, b in x.items()),
                    "inconsistent " + k,
                )

        sect(acc, check_array, path=f"$.{k}",
             hint='Use "$verified" or copy verified rows without redefining fields.')
    sect(acc, lambda: require(payload.get("uncertainty"), "empty uncertainty or overreach"),
         path="$.uncertainty", hint="List honest observation limits in uncertainty.")
    sect(acc, lambda: require(not overclaim_scan(authored), "empty uncertainty or overreach"),
         hint="Remove FTO/infringement/exhaustiveness claims from authored text.")
    counts = v["conservation_summary"]
    quotes = [x.get("evidence_quote") for x in claims + answers]
    if acc is None:
        check_values(payload, counts)
        verify_patent_numbers(authored, counts, quotes)
    else:
        for k, x in payload.items():
            sect(acc, lambda x=x: check_values(x, counts), path=f"$.{k}",
                 hint="Never redefine machine counts; keep conservation values intact.")
        for k, x in authored.items():
            sect(acc, lambda x=x: verify_patent_numbers(x, counts, quotes), path=f"$.{k}",
                 hint="Remove or correct unverified totals/metrics in authored text.")
    for text in prose(authored):
        for m in re.finditer(
            r"\b(CW\d+)\b.{0,15}?(?:现行有效|当前有效|granted_active_verified)",
            text,
            re.I,
        ):
            sect(
                acc,
                lambda m=m: require(
                    any(
                        e["canonical_work_id"] == m[1]
                        and e["legal_status"] == "granted_active_verified"
                        for e in v["legal_status_assessments"]
                    ),
                    "unsupported status " + m[1],
                ),
                hint="Only assert active status for officially verified entities.",
            )
    if v["partial_required"]:
        sect(
            acc,
            lambda: require(
                payload.get("status", "partial") == "partial"
                and payload.get("contract_values", {}).get("status", "partial") == "partial",
                "complete unsupported",
            ),
            hint="Keep status partial while real coverage gaps remain.",
        )
    if acc is not None and acc.has_errors:
        return None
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
    acc = ErrorAccumulator("patent_reconciler")
    v = build(w, p, acc)
    if acc.has_errors:
        fail_accumulated(w, acc)
    write(w / "patent_search_payload.json", p)
    write(w / "reconciled_patent_search.json", v)
    write(w / "verified_patent_snippet.md", snippet(v))
    trace(w, "patent_reconcile", p, v)
    print("verified", len(v["claims"]), "claims")


if __name__ == "__main__":
    run(main)
