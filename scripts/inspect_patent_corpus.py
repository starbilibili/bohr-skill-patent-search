"""Bounded views. Use authorized record evidence for mixed-source assets."""

from patent_query_and_dialect_auditor import *


def main():
    p = parser()
    for k in "list families claims tables legal licenses ref-graph faults queries include-references".split():
        p.add_argument("--" + k, action="store_true")
    for k in ("doc", "record", "search", "regex"):
        p.add_argument("--" + k)
    for k, d in [("limit", 20), ("offset", 0), ("max-chars", 3200)]:
        p.add_argument("--" + k, type=int, default=d)
    p.add_argument("--cursor")
    a = p.parse_args()
    w = a.work
    inv = inventory(w)
    blocks = lines(w / "corpus_chunks.jsonl")
    assets = inv["assets"]
    red = {x["asset_id"] for x in assets if x.get("restricted")}
    refs = sum(bool(b["in_references"]) for b in blocks)
    rows = [r for r in inv["records"] if r.get("license_grade") != "red"]
    if a.list:
        items = [
            {k: x[k] for k in ("asset_id", "role", "relpath", "faults")} for x in assets
        ]
    elif a.faults:
        items = inv["source_health_and_faults"]
    elif a.tables:
        items = [
            line
            for t in load(w / "tables_index.json")
            if t["asset_id"] not in red
            for line in t["rows"]
        ]
    elif a.queries:
        items = inv["queries"]
    elif a.licenses:
        items = [
            {k: r.get(k) for k in ("raw_record_id", "source", "license_grade")}
            for r in inv["records"]
        ]
    elif a.record:
        items = [r for r in rows if r["raw_record_id"] == a.record]
    elif a.legal:
        items = [r for r in rows if "legal_status" in r]
    elif a.families or a.claims or a.ref_graph:
        m = map_records(rows)
        items = m["source_located_claim_versions" if a.claims else "entities"]
        if a.ref_graph:
            items = [
                dict(id=x["canonical_work_id"], citations=x["citations"]) for x in items
            ]
    else:
        items = [
            b
            for b in blocks
            if b["asset_id"] not in red
            and (not a.doc or a.doc == b["asset_id"])
            and (a.include_references or not b["in_references"])
        ]
    if a.search or a.regex:
        items = [
            x for x in items if re.search(a.regex or re.escape(a.search), dump(x), re.I)
        ]
    cursor_offset = decode_cursor(a.cursor) if a.cursor else None
    offset = max(0, cursor_offset if cursor_offset is not None else a.offset)
    limit = max(1, min(50, a.limit))
    cap = min(3200, max(256, a.max_chars))
    page_info = paginate_items(items, offset=offset, limit=limit, max_chars=cap)
    page = items[page_info["offset"] : page_info["offset"] + page_info["shown"]]
    result = dict(
        retrieval_scope=dict(
            searched_assets=len(assets) - len(red),
            skipped_unreadable=sum("file_unreadable" in x["faults"] for x in assets),
            excluded_references_chunks=0 if a.include_references else refs,
            red_restricted_assets=len(red),
        ),
        items=page,
        total=len(items),
        capped=a.limit > 50 or a.max_chars > 3200 or page_info["truncated"],
        retrieval_diagnostics="matches" if items else "no accessible match",
        suggested_relaxations=[] if items else ["remove field filters", "try aliases"],
    )
    while True:
        n = offset + len(page)
        result["next_offset"] = n if n < len(items) else None
        result["capped"] |= n < len(items)
        if len(dump(result)) < cap:
            break
        result["capped"] = True
        if len(page) > 1:
            page.pop()
        elif page:
            s = dump(page[0])
            page.clear()
            room = (cap - len(dump(result)) - 50) // 2
            if room > 2:
                page.append({"excerpt": s[:room]})
        else:
            result = {}
            break
    trace(w, "patent_corpus_inspect", a.search, result)
    sys.stdout.write(dump(result))


if __name__ == "__main__":
    run(main)
