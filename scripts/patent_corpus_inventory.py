"""Read-only batch inventory. Evidence links belong to records, never just filenames."""

from common import *

CTRL, DOC, FEED, PAPER, STATE, TABLE, NOISE = (
    "control_meta patent_document_or_facsimile patent_registry_or_legal_feed scientific_literature_batch_or_paper source_license_or_import_state companion_metrics_table noise_asset".split()
)
IDENT = {
    "title",
    "articleTitle",
    "doi",
    "DOI",
    "pmid",
    "patent_number",
    "application_number",
    "publication_number",
    "grant_number",
    "publicationNumber",
    "patent_id",
    "document_number",
    "publication_no",
    "patentNumber",
    "applicationNumber",
    "grantNumber",
}


def walk(root):
    stack = [root]
    while stack:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                children = sorted(it, key=lambda e: e.name)
        except OSError:
            yield d, "directory_unreadable"
            continue
        for e in children:
            p = Path(e.path)
            m = e.stat(follow_symlinks=False).st_mode
            if e.is_symlink():
                yield p, "skipped_symlink"
            elif stat.S_ISDIR(m):
                if m & 0o444 and m & 0o111:
                    stack.append(p)
                else:
                    yield p, "directory_unreadable"
            else:
                yield p, "" if stat.S_ISREG(m) and m & 0o444 else "file_unreadable"


def md_tables(blocks):
    for b in blocks:
        if b["code"] or b["in_references"] or b.get("cross_page") or b.get("same_page"):
            continue
        rows = [
            [v.strip() for v in x.strip().strip("|").split("|")]
            for x in b["text"].splitlines()
        ]
        if (
            len(rows) > 1
            and len(rows[0]) > 1
            and all(re.fullmatch(":?-+:?", v) for v in rows[1])
        ):
            yield b["anchor"], [rows[0]] + rows[2:]


def records(x):
    if isinstance(x, list):
        for v in x:
            yield from records(v)
    elif isinstance(x, dict):
        nested = [
            v
            for k, v in x.items()
            if k
            in "records patents candidates papers articles items entries message resultList result results works data documents publications".split()
            and isinstance(v, (dict, list))
        ]
        if nested:
            for n in nested:
                for r in records(n):
                    yield {
                        **{
                            k: x[k]
                            for k in (
                                "source",
                                "license_grade",
                                "retrieval_date",
                                "source_version",
                            )
                            if k in x
                        },
                        **r,
                    }
        elif IDENT.intersection(x):
            yield x


NUMBER_FIELD = re.compile(r"(?i)^(?:patent_number|publication_number|grant_number)\s*:")
FRONT = re.compile(
    r"(?i)^(?:\(\s*19\s*\)|(?:\(\s*12\s*\)\s*)?"
    r"(?:United States Patent|European Patent|International Publication)\b)"
)
NUMBER_LABEL = re.compile(
    r"(?i)(?:\(\s*(?:10|11)\s*\)\s*)?(?:patent|pub(?:lication)?\.?)\s*"
    r"(?:number|no\s*\.?)\s*[:：]?\s*"
)
DOC_NUMBER = re.compile(RULES["number"])
CLAIM_ONE = re.compile(
    r"(?im)^[ \t]*(?:(?:what is claimed is|the invention claimed is|we claim|"
    r"claims|权利要求书?)\s*[:：]?\s*(?:1\s*[.、:：)]\s*)?"
    r"|claim\s*1\s*[:：.]\s*|1\s*[.、)]\s+(?=(?:an?|the)\s))"
)


def header_number(line):
    # A country code inside ordinary prose is not a bibliographic field.
    label = NUMBER_LABEL.search(line)
    inid = bool(re.match(r"^\s*\(\s*(?:10|11|21|45|86|87)\s*\)", line))
    candidate = line[label.end():] if label else re.sub(r"^\s*\(\s*(?:10|11|19|21|45|86|87)\s*\)\s*", "", line)
    m = DOC_NUMBER.match(candidate)
    if (m and m[1] in RULES["registers"]
            and (m[3] in RULES["kind_codes"] or (not m[3] and (label or inid)))
            and (label or not candidate[m.end():].strip() or FRONT.match(line) or inid)):
        return m


def document_groups(blocks):
    group = []
    identity = None
    content = False
    previous = ""
    for block in blocks:
        if block["code"] or block["in_references"] or block.get("cross_page") or block.get("same_page"):
            continue
        lines = block["text"].split("\n")
        start = 0

        def part(end):
            if start == 0 and end == len(lines):
                return block
            first = block.get("line_start", 1) + start
            last = first + end - start - 1
            return {**block, "text": "\n".join(lines[start:end]),
                    "line_start": first, "line_end": last,
                    "anchor": block["anchor"][:-1] + f":part:l{first}-l{last}]"}

        for i, raw in enumerate(lines):
            line = raw.strip()
            field = NUMBER_FIELD.match(line)
            m = header_number(line)
            if re.search(r"(?i)prior publication data|references cited", previous):
                m = None
            key = None
            if m:
                key = (m[1], re.sub(r"\D", "", m[2]).lstrip("0"), m[3])
            if identity and (field or (content and FRONT.match(line))
                             or (key and key != identity and content)):
                if i > start:
                    group.append(part(i))
                yield group
                group, start, identity, content = [], i, None, False
            if field:
                identity = line[field.end():].strip()
            elif key:
                identity = key
            elif line and not FRONT.match(line):
                content = True
            if line:
                previous = line
        group.append(part(len(lines)))
    if group:
        yield group


def document_rows(blocks):
    bridges = [b for b in blocks if b.get("members")]
    for group in document_groups(blocks):
        body = "\n".join(b["text"] for b in group)
        row = {
            k.lower(): v.strip()
            for k, v in re.findall(r"(?m)^([a-zA-Z_]+):[ \t]*(.+)$", body)
        }
        if not {"patent_number", "publication_number", "grant_number"}.intersection(row):
            numbers = [(bool(NUMBER_LABEL.search(line)), m)
                       for line in body.splitlines() if (m := header_number(line.strip()))]
            if numbers and not re.search(r"\bdoi\b|10\.\d{4,}/", body[:300], re.I):
                patent = max(numbers, key=lambda x: x[0])[1]
                row["patent_number"] = patent[0].strip()
                application = re.search(
                    r"(?i)(?:appl\s*\.\s*no\s*\.?|application number)\s*:?\s*(\d{2}\s*/\s*[\d,]+)",
                    body,
                )
                if application:
                    row["application_number"] = patent[1] + re.sub(r"\s+", "", application[1])
                title = re.search(
                    r"(?is)\(\s*54\s*\)\s*(?:title\s*[:：]\s*)?(.+?)"
                    r"(?=\s*\(\s*(?:\d{2}|\*)\s*\)|\n(?:abstract|claims|[a-z_]+:)|$)", body,
                )
                if title:
                    row["title"] = " ".join(title[1].split())
                row.setdefault("title", body.splitlines()[0][:200])
            elif not IDENT.intersection(row):
                if not (re.search(r"(?i)\babstract\b|摘要|10\.\d{4,}/", body)
                        or any(b.get("section", "").lower() == "abstract" for b in group)):
                    continue
                row.update(title=body.splitlines()[0], abstract=body[:2400])
        anchors = {b["anchor"] for b in group}
        evidence = group + [b for b in bridges if set(b["members"]) <= anchors]
        if {"patent_number", "publication_number", "grant_number"}.intersection(row):
            abstract = re.search(
                r"(?ims)^(?:\(\s*57\s*\)\s*)?abstract\b\s*[:：]?\s*(?:\(\s*57\s*\)\s*)?(.+?)"
                r"(?=\n\s*(?:\d+ claims\b|\(\s*\d\d\s*\)|claims?\b|what is claimed|"
                r"the invention claimed|description\b|background\b|[a-z_]+:|US\s*\d)|\Z)", body,
            )
            if abstract:
                row["abstract"] = " ".join(abstract[1].split())
            elif not row.get("abstract"):
                section = "\n".join(
                    b["text"] for b in group if b.get("section", "").lower() == "abstract"
                )
                if section:
                    row["abstract"] = CLAIM_ONE.split(section, maxsplit=1)[0].strip()
            matches = list(CLAIM_ONE.finditer(body))
            if matches and not row.get("claim_text"):
                # Prefer an explicit claim heading over numbered description lists.
                m = next((x for x in matches if not x[0].strip().startswith("1")), matches[-1])
                claim = re.split(
                    r"(?im)\n[ \t]*(?:(?:claim\s*)?2\s*[.、:：)]|[a-z_]+:|"
                    r"description\b|摘要|说明书)", body[m.end():], maxsplit=1,
                )[0].strip()
                if claim:
                    row["claim_text"] = claim
                    if not any(quote_in_text(claim, b["text"]) for b in evidence):
                        offset = 0
                        parts = []
                        for b in group:
                            end = offset + len(b["text"])
                            if end > m.end() and offset < m.end() + len(claim):
                                parts.append(b)
                            offset = end + 1
                        if (parts and len({b["section"] for b in parts}) == 1
                                and all(b["para"] == a["para"] + 1 for a, b in zip(parts, parts[1:]))):
                            x, y = parts[0], parts[-1]
                            if y["page"] - x["page"] <= 1:
                                joined = "\f".join(
                                    "\n".join(b["text"] for b in parts if b["page"] == page)
                                    for page in range(x["page"], y["page"] + 1)
                                )
                                evidence.append({
                                    **x, "text": joined, "line_end": y["line_end"],
                                    "cross_page": x["page"] != y["page"],
                                    "anchor": f"[{x['asset_id']}:{x['section']}:p{x['page']}-p{y['page']}:claim1:l{x['line_start']}-l{y['line_end']}]",
                                })
        yield row, evidence


def parse(p, a, blocks, tables, stdlib, controls=False):
    ext = p.suffix.lower()
    aid = a["asset_id"]
    issues = a["faults"]
    data = []
    s = ""
    if controls:
        return []
    if ext == ".pdf":
        pdf = extract_pdf(p, stdlib)
        pages = pdf["pages"]
        a["extractor"] = pdf["extractor"]
        issues.extend(pdf["issues"])
        if pdf["status"] != "ok":
            issues.append(pdf["status"])
    elif ext in (".xlsx", ".sqlite", ".sqlite3", ".db"):
        data = list(xlsx(p) if ext == ".xlsx" else sqltables(p))
        pages = []
    else:
        s, a["encoding"] = decode(p.read_bytes())
        pages = [(i, x.splitlines()) for i, x in enumerate(s.split("\f"), 1)]
    if ext in (".json", ".yaml", ".yml"):
        bs = [
            dict(
                asset_id=aid,
                page=1,
                section="document",
                anchor=f"[{aid}:document:p1:l1-l{1 + s.count(chr(10))}]",
                text=s,
                in_references=False,
                code=False,
            )
        ]
    else:
        bs = list(chunks(a, pages))
        bs += list(cross_page_chunks(bs))
    blocks.extend(bs)
    if any("WOmergedOCRboundary" in b["text"] for b in bs):
        a["boundary_flags"].append("WOmergedOCRboundary")
        issues.append("WOmergedOCRboundary")
    rows = []
    if ext in (".csv", ".tsv"):
        data = [
            (
                "sheet",
                list(
                    csv.reader(io.StringIO(s), delimiter="\t" if ext == ".tsv" else ",")
                ),
            )
        ]
    if ext in (".md", ".markdown"):
        data = list(md_tables(bs))
    for name, grid in data:
        if not grid:
            issues.append("empty_table")
            continue
        table = dict(asset_id=aid, name=name, columns=grid[0], rows=[])
        tables.append(table)
        for i, values_ in enumerate(grid[1:], 2):
            row = dict(zip(grid[0], values_))
            anchor = f"[{aid}:table{len(tables)}:l{i}-l{i}]"
            table["rows"].append(dict(anchor=anchor, values=row))
            b = dict(
                asset_id=aid,
                page=1,
                anchor=anchor,
                text=dump(row),
                in_references=False,
                code=False,
                section="table",
            )
            blocks.append(b)
            if IDENT.intersection(row) and "canonical_work_id" not in row:
                rows.append((row, [b]))
    if data and ext not in (".md", ".markdown"):
        a["role"] = FEED if rows else TABLE
    elif ext in (".json", ".yaml", ".yml", ".jsonl", ".ndjson"):
        for line in [s] if ext not in (".jsonl", ".ndjson") else s.splitlines():
            if not line.strip():
                continue
            try:
                x = json.loads(line)
            except ValueError:
                if ext in (".yaml", ".yml"):
                    rows.extend(document_rows(bs))
                else:
                    issues.append("corrupt_or_unparseable")
                    rows.append(({"corrupt": True}, []))
                continue
            rows.extend((r, bs) for r in records(x))
            if not rows:
                a["role"] = STATE
    elif ext in (".bib", ".ris"):
        for r in bibliography(s, ext, issues):
            if ext == ".ris":
                fields = r.pop("fields")
                for note in fields.get("N1", []):
                    k, _, v = note.partition(":")
                    r[k.strip()] = v.strip()
                if fields.get("PN"):
                    r["patent_number"] = fields["PN"][0]
                if not fields.get("TY") or not (
                    r.get("patent_number") or r.get("title") or r.get("doi")
                ):
                    issues.append("malformed_record")
                    continue
            r.pop("raw", None)
            rows.append((r, bs))
        rows.extend(
            ({"corrupt": True}, []) for f in issues if f.startswith("malformed")
        )
        if not rows:
            rows.append(({"corrupt": True}, []))
            issues.append("corrupt_or_unparseable")
    elif ext == ".xml":
        tree = ET.fromstring(s)
        for node in tree.iter():
            if node.tag.split("}")[-1].lower() in (
                "record",
                "patent",
                "article",
                "patent-document",
            ):
                row = {
                    x.tag.split("}")[-1].replace("-", "_"): x.text
                    for x in node.iter()
                    if x.text and x.text.strip()
                }
                if IDENT.intersection(row):
                    rows.append((row, bs))
    else:
        rows.extend(document_rows(bs))
    if not rows and ext in (".log", ".txt", ".json", ".yaml", ".yml"):
        for m in FAULTS.finditer(s):
            a["role"] = STATE
            issues.append("rate_limited" if m[0] == "429" else m[0])
    if not rows and not data and not issues and a["role"] != STATE:
        issues.append("no_identifiable_record")
    out = []
    indexed = {b["anchor"] for b in bs}
    for raw, subset in rows:
        for b in subset:
            if b["anchor"] not in indexed:
                blocks.append(b)
                indexed.add(b["anchor"])
        r = strip_private_raw_fields(raw)
        for key, alias in (
            ("abstractText", "abstract"),
            ("articleTitle", "title"),
            ("authorString", "author"),
            ("publicationNumber", "publication_number"),
            ("applicationNumber", "application_number"),
            ("patentNumber", "patent_number"),
            ("priorityNumbers", "priority_numbers"),
            ("grantNumber", "grant_number"),
            ("legalStatus", "legal_status"),
            ("licenseGrade", "license_grade"),
            ("assignee_name", "assignee"),
        ):
            if key in r:
                r.setdefault(alias, r.pop(key))
        r.pop("raw", None)
        r["source"] = txt(r.get("source") or r.get("database") or p.name)
        r["source_asset_id"] = aid
        r["license_grade"] = txt(r.get("license_grade") or "yellow").lower()
        if any(truth(r.get(k)) for k in ("paywall", "login_required", "restricted")):
            r["license_grade"] = "red"
        if r["license_grade"] not in RULES["license_actions"]:
            r["license_grade"] = "red"
        if r["license_grade"] == "red":
            issues.append("red")
            a["restricted"] = True
        for k in ("status", "import_state", "note", "error", "log"):
            for m in FAULTS.finditer(txt(r.get(k))):
                issues.append("rate_limited" if m[0] == "429" else m[0])
        if any(truth(r.get(k)) for k in ("isWithdrawn", "isRetracted", "retracted")):
            issues.append("withdrawn_paper")
            r["withdrawn"] = True
        if any(
            k in r
            for k in (
                "patent_number",
                "publication_number",
                "grant_number",
                "application_number",
                "publicationNumber",
                "patent_id",
                "document_number",
                "publication_no",
            )
        ):
            a["role"] = DOC if ext in (".pdf", ".md", ".txt") else FEED
        own = [b for b in subset if not b["in_references"] and not b["code"]]
        if ext in (".json", ".jsonl", ".ndjson", ".bib", ".ris", ".xml") and own:
            # Narrow a batch anchor to the fields of this record.
            own = [
                dict(
                    anchor=next(
                        (b["anchor"] for b in own if txt(r.get("title")) in b["text"]),
                        own[0]["anchor"],
                    ),
                    text=dump(
                        strip_private_raw_fields(
                            {
                                k: v
                                for k, v in raw.items()
                                if k
                                not in (
                                    "references",
                                    "reference",
                                    "bibliography",
                                    "citations",
                                    "raw",
                                )
                            }
                        )
                    ),
                )
            ]
        r["evidence"] = {b["anchor"]: b["text"] for b in own}
        if ext in (".md", ".txt", ".pdf", ".markdown"):
            r["evidence"] = {
                a: re.sub(
                    r"(?im)^(?:file|path|local_path|attachment|abs_path|local_uri):.*$",
                    "",
                    t,
                )
                for a, t in r["evidence"].items()
            }
        r["ocr_boundary_retained"] = any(
            "WOmergedOCRboundary" in x for x in r["evidence"].values()
        )
        out.append(r)
    return out


def main():
    p = parser("input", "case", "output", "task")
    p.add_argument("--exclude", nargs="*", default=[])
    a = p.parse_args()
    w = a.work
    i = a.input
    o = a.output
    separate(i, w, o)
    case = a.case or i / "case.json"
    require(case.is_relative_to(i), "case outside input")
    spec = load(case)
    mkdir(w)
    mkdir(o)
    write(
        o / "result.json",
        dict(
            case_id=spec.get("case_id"),
            status="partial",
            sources=[],
            uncertainty=["Inventory pending"],
            change_records=[],
        ),
    )
    assets = []
    blocks = []
    tables = []
    rows = []
    manifest = []
    for f, problem in walk(i):
        rel = str(f.relative_to(i))
        aid = f"A{len(assets) + 1:03d}"
        ctrl = f.name in ("case.json", "task.md") or f in (case, a.task)
        noise = f.name in (".DS_Store", "Thumbs.db") or rel in a.exclude
        entry = dict(
            asset_id=aid,
            relpath=rel,
            role=CTRL if ctrl else NOISE if noise else PAPER,
            faults=[],
            boundary_flags=[],
            mode=stat.S_IMODE(f.lstat().st_mode),
        )
        assets.append(entry)
        if problem:
            entry["faults"].append(problem)
            continue
        if noise:
            entry["advisory"] = "ignored"
            continue
        try:
            dest = "snapshots/raw/" + aid + "__" + re.sub(r"[^\w.-]", "_", f.name)[:100]
            with (
                atomic(w / dest) as t,
                readable(f).open("rb") as src,
                t.open("wb") as target,
            ):
                shutil.copyfileobj(src, target, 1 << 20)
            entry.update(sha256=sha(f), size_bytes=f.stat().st_size, snapshot=dest)
            manifest.append(
                {
                    k: entry[k]
                    for k in (
                        "asset_id",
                        "relpath",
                        "mode",
                        "snapshot",
                        "sha256",
                        "size_bytes",
                    )
                }
            )
            rows.extend(parse(f, entry, blocks, tables, a.stdlib_only, ctrl))
        except Exception as exc:
            entry["faults"].append("corrupt_or_unparseable")
            entry["error_type"] = type(exc).__name__
            rows.append(dict(corrupt=True, source_asset_id=aid))
    if not any(not x.get("corrupt") for x in rows):
        for k in "patents candidates papers records articles items entries".split():
            for r in records(strip_private_raw_fields(spec.get(k))):
                aid = next(
                    e["asset_id"]
                    for e in assets
                    if e["relpath"] == str(case.relative_to(i))
                )
                rows.append(
                    dict(
                        r,
                        source_asset_id=aid,
                        source=r.get("source", "embedded"),
                        license_grade="red"
                        if truth(r.get("paywall"))
                        else r.get("license_grade", "yellow"),
                        evidence={f"[{aid}:{k}:l1-l1]": dump(r)},
                    )
                )
    order = {e["asset_id"]: e["role"] for e in assets}
    rows.sort(
        key=lambda r: (
            r.get("license_grade") == "red",
            [DOC, FEED, PAPER, STATE, TABLE].index(order[r["source_asset_id"]])
            if order[r["source_asset_id"]] in [DOC, FEED, PAPER, STATE, TABLE]
            else 5,
            Path(assets[int(r["source_asset_id"][1:]) - 1]["relpath"]).suffix
            in (".bib", ".ris"),
        )
    )
    for j, r in enumerate(rows, 1):
        r["raw_record_id"] = f"R{j:02d}"
        for table in tables:
            for line in table["rows"]:
                if line["values"].get("raw_record_id") == r[
                    "raw_record_id"
                ] and not r.get("corrupt"):
                    r["evidence"][line["anchor"]] = dump(line["values"])
                    r.setdefault("metrics", []).append(line)
    faults = [
        dict(asset_id=e["asset_id"], issue=f)
        for e in assets
        for f in sorted(set(e["faults"]))
    ]
    inv = dict(
        input=str(i),
        work=str(w),
        case=str(case),
        output=str(o),
        assets=assets,
        records=rows,
        source_health_and_faults=faults,
        queries=spec.get("queries", []),
        workflow_items=spec.get("workflow_items", []),
    )
    write(w / "snapshot_manifest.json", manifest)
    write_lines(w / "corpus_chunks.jsonl", blocks)
    write(w / "tables_index.json", tables)
    write(w / "patent_inventory.json", inv)
    write(
        w / "patent_digest.md",
        f"# {len(rows)} records / {len(assets)} assets\n"
        + "\n".join(
            f"{e['asset_id']} {e['role']} {e['relpath']} {e['faults']}" for e in assets
        )[:1500],
    )
    write_lines(w / "tool_trace.jsonl", [])
    trace(w, "patent_corpus_inventory", manifest, inv)
    write(
        o / "result.json",
        dict(
            case_id=spec.get("case_id"),
            status="partial",
            sources=manifest and [m["asset_id"] for m in manifest],
            uncertainty=["Screening pending"],
            change_records=["inventory"],
        ),
    )
    print(len(rows), "raw records", len(faults), "faults")


if __name__ == "__main__":
    run(main)
