"""Application identity and observed priority links are separate graphs."""

from common import *


# BEGIN PORTABLE
def keynum(s):
    return re.sub(r"[^A-Z0-9]", "", txt(s).upper())


def canonical_key(raw, strip_kind=False):
    v = re.sub(r"\s+", "", txt(raw).strip().upper())
    if not v:
        return ""
    v = re.sub(r"(?<=\d)\.[0-9X](?=[A-Z]*$)", "", v)
    if v.startswith("PCT/"):
        v = v[4:]
    elif v.startswith("PCT") and len(v) > 5 and v[3:5].isalpha():
        v = v[3:]
    al = re.sub(r"[^A-Z0-9]", "", v)
    if strip_kind:
        al = re.sub(r"^([A-Z]{2}\d+?)([ABCEUYSDTP]\d?)$", r"\1", al)
    m = re.fullmatch(r"([A-Z]{2})0*(\d+)([A-Z]\d?)?", al)
    if m:
        return m[1] + m[2] + (m[3] or "")
    return al


def priority_aliases(raw):
    v = re.sub(r"\s+", "", txt(raw).strip().upper())
    if not v:
        return []
    out = []
    if v.startswith("PCT/"):
        out.append("PCT" + re.sub(r"[^A-Z0-9]", "", v[4:]))
        v = v[4:]
    ck = canonical_key(v, strip_kind=False)
    if ck:
        out.append(ck)
    return list(dict.fromkeys(out))


def normalize_patent_number(raw, role=None):
    v = txt(raw).strip().upper()
    if re.match(r"^PCT\s*/", v):
        clean_pct = re.sub(r"\s+", "", v).replace("/", "")
        return dict(
            patent_number_norm=clean_pct,
            jurisdiction="WO",
            kind_code="",
            number_role=role or "application_number",
            patent_stage="application",
        )
    sp = re.fullmatch(r"US[ \t-]*(RE|PP|AI|H)[ \t-]*(\d+(?:[ ,./-]?\d)*)[ \t]*([ABCEUYSDTP]\d?)?", v)
    if sp:
        prefix, num, kind = sp.groups()
        kind = kind or ""
        stage = RULES["kind_codes"].get(kind, "grant" if prefix in ("RE", "PP", "H") else "unclassified")
        require(not kind or kind in RULES["kind_codes"], "unknown kind code")
        actual = role or ("grant_number" if stage == "grant" else "publication_number")
        if stage == "grant" and role not in ("priority_number", "application_number"):
            actual = "grant_number"
        require(not (role == "grant_number" and stage == "publication"), "publication cannot be a grant")
        return dict(
            patent_number_norm="US" + prefix + re.sub(r"[\s,/-]", "", num) + kind,
            jurisdiction="US",
            kind_code=kind,
            number_role=actual,
            patent_stage=stage,
        )
    m = re.fullmatch(RULES["number"], v)
    require(m, "invalid patent number " + v)
    j, num, kind = m.groups()
    require(j in RULES["registers"], "unknown jurisdiction " + j)
    kind = kind or ""
    stage = RULES["kind_codes"].get(kind, "unclassified")
    require(not kind or kind in RULES["kind_codes"], "unknown kind code")
    actual = role or "publication_number"
    if stage == "grant" and role not in ("priority_number", "application_number"):
        actual = "grant_number"
    require(
        not (role == "grant_number" and stage == "publication"),
        "publication cannot be a grant",
    )
    return dict(
        patent_number_norm=j + re.sub(r"[\s,/-]", "", num) + kind,
        jurisdiction=j,
        kind_code=kind,
        number_role=actual,
        patent_stage=stage,
    )


def citations(text):
    return [
        m[0]
        for m in re.finditer(TAX["author_year"], text)
        if m[1].casefold() not in TAX["AUTHOR_YEAR_STOPWORDS"]
    ]


def paper_fields(r):
    authors = many(r.get("author") or r.get("authors") or r.get("authorString"))
    names = [
        (
            a.get("family", "")
            if isinstance(a, dict)
            else txt(a).split(",")[0].split(" ")[-1]
        ).casefold()
        for a in authors
    ]
    year = re.search(
        r"(?:19|20)\d{2}",
        txt(r.get("year") or r.get("issued") or r.get("pubYear") or r.get("published")),
    )
    doi = re.search(r"10\.\d{4,9}/\S+", txt(r.get("doi") or r.get("DOI")).lower())
    return dict(
        doi_norm=doi[0].rstrip(".,") if doi else "",
        arxiv_base_id=re.sub(r"v\d+$", "", txt(r.get("arxiv") or r.get("eprint"))),
        pmid_norm=txt(r.get("pmid")),
        pmcid_norm=txt(r.get("pmcid")),
        surnames=names,
        year=year[0] if year else "",
        title_norm=normalize(txt(r.get("title") or r.get("articleTitle"))),
    )


def components(groups):
    parent = list(range(len(groups)))
    seen = {}

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, keys in enumerate(groups):
        for k in keys:
            j = seen.setdefault(k, i)
            parent[find(j)] = find(i)
    result = defaultdict(list)
    for i in range(len(groups)):
        result[find(i)].append(i)
    return list(result.values())


def locate(r, q, anchor=None):
    for k, v in r.get("evidence", {}).items():
        if (not anchor or k == anchor) and quote_in_text(q, v):
            return dict(evidence_anchor=k, evidence_quote=q)
    raise ValueError("unbound evidence " + r["raw_record_id"])


def map_records(rows):
    records = strip_private_raw_fields(rows)
    valid = []
    keys = []
    papers = {}
    titles = defaultdict(set)
    for r in records:
        if r.get("corrupt"):
            continue
        nums = []
        for k in (
            "patent_number",
            "publication_number",
            "grant_number",
            "publicationNumber",
            "document_number",
            "patent_id",
            "publication_no",
            "application_number",
            "priority_number",
        ):
            for v in many(r.get(k)):
                nums.append(
                    normalize_patent_number(
                        v,
                        k
                        if k
                        in (
                            "publication_number",
                            "grant_number",
                            "application_number",
                            "priority_number",
                        )
                        else None,
                    )
                )
        r["numbers"] = nums
        if nums:
            ids = [
                (n["number_role"], canonical_key(n["patent_number_norm"], strip_kind=False))
                for n in nums
                if n["number_role"] != "priority_number"
            ]
        else:
            p = paper_fields(r)
            papers[r["raw_record_id"]] = p
            ids = [
                (k, p[k])
                for k in ("doi_norm", "arxiv_base_id", "pmid_norm", "pmcid_norm")
                if p[k]
            ]
            if p["title_norm"] and p["surnames"] and p["year"]:
                f = ("title", p["title_norm"], tuple(p["surnames"]), p["year"])
                titles[f].update((k, v) for k, v in ids)
                ids.append(f)
        valid.append(r)
        keys.append(ids)
    groups = components(
        [[k for k in ks if k[0] != "title" or len(titles[k]) < 2] for ks in keys]
    )
    works = []
    links = []
    versions = []
    owners = {}
    refs = []
    for i, group in enumerate(groups, 1):
        cw = f"CW{i:03d}"
        rs = [valid[j] for j in group]
        r = rs[0]
        allnums = [n for x in rs for n in x["numbers"]]
        grade = max(
            (x["license_grade"] for x in rs), key=["green", "yellow", "red"].index
        )
        w = dict(
            canonical_work_id=cw,
            raw_record_ids=[x["raw_record_id"] for x in rs],
            track=r.get("restricted_track") or ("patent" if allnums else "paper"),
            license_grade=grade,
            title=txt(r.get("title") or r.get("articleTitle")),
            claim_versions=[],
            numbers=allnums,
            citations=[],
            ocr_or_fault_flags=[],
        )
        works.append(w)
        links.append([])
        for x in rs:
            w["citations"] += many(
                x.get("citations") or x.get("references") or x.get("reference")
            ) + citations(txt(x.get("abstract")))
            if x.get("ocr_boundary_retained"):
                w["ocr_or_fault_flags"].append("WOmergedOCRboundary")
        if not allnums:
            w.update(papers[r["raw_record_id"]])
            continue
        best = max(
            (n for n in allnums if n["number_role"] != "priority_number"),
            default=allnums[0],
            key=lambda n: {"grant": 3, "publication": 2}.get(n["patent_stage"], 1),
        )
        w.update(best)
        for n in allnums:
            if n["number_role"] in ("grant_number", "publication_number"):
                w.setdefault(n["number_role"], n["patent_number_norm"])
        w["stage_progression"] = " -> ".join(
            sorted(set(n["kind_code"] for n in allnums if n["kind_code"] and n["number_role"] != "priority_number"))
        )
        for k in RULES["dates"] + ["application_number"]:
            vals = list(dict.fromkeys(txt(x.get(k)) for x in rs if x.get(k)))
            w[k] = vals[0] if vals else ""
            if len(vals) > 1 or (k in RULES["dates"] and vals and not date_ok(vals[0])):
                w["ocr_or_fault_flags"].append("review_" + k)
        dvals = [(k, date_ok(w[k])) for k in RULES["dates"] if date_ok(w[k])]
        if any(dvals[idx][1] > dvals[idx + 1][1] for idx in range(len(dvals) - 1)) or (
            date_ok(w.get("grant_date")) and not any(n["patent_stage"] == "grant" for n in allnums)
        ):
            w["ocr_or_fault_flags"].append("review_date_order")
        pri_raw = [
            v
            for x in rs
            for v in many(x.get("priority_numbers") or x.get("priority_number"))
            if keynum(v)
        ]
        pri = sorted({keynum(v) for v in pri_raw if keynum(v)})
        pri_canon = sorted({canonical_key(a, strip_kind=True) for v in pri_raw for a in priority_aliases(v) if a})
        w["priority_numbers"] = pri
        w["_pri_canon"] = pri_canon
        w["source_locators"] = [
            dict(
                raw_record_id=r["raw_record_id"],
                source_asset_id=r["source_asset_id"],
                source=r["source"],
                numbers=r["numbers"],
                dates={k: r[k] for k in RULES["dates"] if k in r},
            )
            for r in rs
        ]
        links[-1].extend("priority:" + v for v in pri_canon)
        for n in allnums:
            if n["number_role"] != "priority_number":
                owners[keynum(n["patent_number_norm"])] = i - 1
                owners[canonical_key(n["patent_number_norm"], strip_kind=False)] = i - 1
                owners[canonical_key(n["patent_number_norm"], strip_kind=True)] = i - 1
        for x in rs:
            for field in (
                "continuation_of",
                "divisional_of",
                "parent_application",
                "continuation_in_part_of",
            ):
                for v in many(x.get(field)):
                    ck = canonical_key(v, strip_kind=True) or keynum(v)
                    if ck:
                        refs.append((i - 1, ck))
            if grade == "red":
                continue
            for q in many(
                x.get("claim_text") or x.get("claims") or x.get("claim_versions")
            ):
                if isinstance(q, dict):
                    q = q.get("text") or q.get("claim_text")
                if not q:
                    continue
                try:
                    anchor = locate(x, q)
                except ValueError:
                    w["ocr_or_fault_flags"].append("claim_anchor_missing")
                    continue
                raw_ev = txt(x.get("evidence", {}).get(anchor["evidence_anchor"], ""))
                q_key = keynum(q)
                cands = [n for n in x["numbers"] if n["number_role"] != "priority_number"] or x["numbers"]
                chosen_num = next((n for n in cands if keynum(n["patent_number_norm"]) in q_key), None)
                if chosen_num is None:
                    ev_key = keynum(raw_ev)
                    q_pos = ev_key.rfind(q_key[:24]) if q_key else -1
                    best_dist = None
                    for n in cands:
                        nk = keynum(n["patent_number_norm"])
                        pos = ev_key.rfind(nk, 0, q_pos) if q_pos > 0 else ev_key.find(nk)
                        if pos < 0:
                            pos = ev_key.find(nk)
                        if pos >= 0:
                            dist = abs((q_pos if q_pos >= 0 else 0) - pos)
                            if best_dist is None or dist < best_dist:
                                best_dist = dist
                                chosen_num = n
                if chosen_num is None:
                    chosen_num = cands[0]
                cv = dict(
                    **chosen_num,
                    **anchor,
                    canonical_work_id=cw,
                    claim_version_id=f"CV{len(versions) + 1:02d}",
                    raw_record_id=x["raw_record_id"],
                    source_asset_id=x["source_asset_id"],
                    license_grade=x["license_grade"],
                    claim_scope_non_equivalent=True,
                    displayed_fulltext_suppressed=False,
                    ocr_boundary_retained=x.get("ocr_boundary_retained", False),
                    overlaid_by_review=False,
                    rationale="source version only",
                    uncertainty_flags=w["ocr_or_fault_flags"],
                )
                versions.append(cv)
                w["claim_versions"].append(cv)
    for i, k in refs:
        if k in owners:
            for j in (i, owners[k]):
                links[j].append("link:" + k)
    for part in components(links):
        for j in part:
            w = works[j]
            if not w["numbers"]:
                continue
            simple = [
                works[t]["canonical_work_id"]
                for t in part
                if w.get("_pri_canon")
                and works[t].get("_pri_canon") == w.get("_pri_canon")
            ]
            w.update(
                family_id="F" + str(part[0] + 1).zfill(3),
                family_type="simple_family"
                if len(simple) > 1
                else "extended_only_family"
                if len(part) > 1
                else "singleton_patent",
                simple_members=simple,
                observed_links=[works[t]["canonical_work_id"] for t in part if t != j],
                family_scope_basis="observed_local_links_only",
                observed_links_not_exhaustive=True,
                is_exhaustive_family=False,
                equal_claim_scope_across_family=False,
                claim_scope_non_equivalent=True,
            )
    for w in works:
        w.pop("_pri_canon", None)
    return dict(
        entities=works,
        source_located_claim_versions=versions,
        title_collision_distinct_works=[k[1] for k, v in titles.items() if len(v) > 1],
        within_batch_dedup_merged_count=len(valid) - len(works),
    )


# END PORTABLE


def main():
    a = parser("plan").parse_args()
    w = a.work
    inv = inventory(w)
    acc = ErrorAccumulator("patent_and_family_mapper")
    result = sect(acc, lambda: map_records(inv["records"]),
                  hint="Fix every flagged record, then re-run the mapper.")
    if acc.has_errors:
        acc_detail = ErrorAccumulator("patent_and_family_mapper")
        for i, r in enumerate(strip_private_raw_fields(inv["records"])):
            if r.get("corrupt"):
                continue
            sect(
                acc_detail,
                lambda r=r: map_records([r]),
                path=f"$.records[{i}]",
                hint="Fix the patent number/kind code or claim evidence binding for this record.",
                code="RECORD_VALIDATION",
            )
        if acc_detail.has_errors:
            fail_accumulated(w, acc_detail)
        fail_accumulated(w, acc)
    write(w / "patent_family_map.json", result)
    trace(w, "patent_family_map", inv, result)
    print(len(result["entities"]), "canonical")


if __name__ == "__main__":
    run(main)
