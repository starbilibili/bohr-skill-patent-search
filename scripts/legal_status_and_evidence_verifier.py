"""Verify the finite corpus, export an independently executable computation."""

from patent_query_and_dialect_auditor import *

# BEGIN PORTABLE
UNKNOWN = "unknown_current_register_unavailable"
CONFLICT = "conflicting_status_sources"


def legal(rs, work, plan):
    observed = []
    verified = []
    states = set()
    all_obs = []
    neg_rx = re.compile(
        r"(?i)\b(?:not|no|never)\s+(?:invalidated|expired|lapsed|rejected|withdrawn|abandoned|revoked|cancelled|lapse)\b|未失效|未被驳回|未届满|未撤回|尚未放弃"
    )
    status_map = {
        "patented case": "granted_active_verified",
        "granted - active": "granted_active_verified",
        "granted - in force": "granted_active_verified",
        "active - reinstated": "granted_active_verified",
        "有效": "granted_active_verified",
        "revoked": "rejected_or_invalidated",
        "annulled": "rejected_or_invalidated",
        "ceased": "granted_lapsed_or_expired",
        "expired - fee related": "granted_lapsed_or_expired",
        "lapsed - fee unpaid": "granted_lapsed_or_expired",
        "active": "granted_active_verified",
        "granted": "granted_active_verified",
        "expired": "granted_lapsed_or_expired",
        "lapsed": "granted_lapsed_or_expired",
        "pending": "application_pending",
        "published application": "application_pending",
        "under examination": "application_pending",
        "withdrawn": "withdrawn_or_abandoned",
        "deemed withdrawn": "withdrawn_or_abandoned",
        "abandoned": "withdrawn_or_abandoned",
        "rejected": "rejected_or_invalidated",
        "invalidated": "rejected_or_invalidated",
    }
    valid_statuses = {
        "granted_active_verified",
        "granted_lapsed_or_expired",
        "application_pending",
        "withdrawn_or_abandoned",
        "rejected_or_invalidated",
    }
    for r in rs:
        raw_state = txt(r.get("legal_status") or r.get("current_status")).strip()
        state = raw_state.lower()
        if not state:
            continue
        if neg_rx.search(state):
            observed.append(
                dict(
                    source=r["source"],
                    status="negated event only",
                    note=raw_state,
                    retrieval_date=r.get("retrieval_date"),
                )
            )
            state = re.sub(r"^[,;\s]+|[,;\s]+$", "", neg_rx.sub("", state)).strip()
            if not state:
                continue
        dates = [date_ok(r.get(k)) for k in ("effective_date", "retrieval_date")]
        ref = date_ok(plan.get("as_of"))
        register = RULES["registers"].get(work["jurisdiction"])
        status = status_map.get(state, state)
        if status not in valid_statuses:
            observed.append(
                dict(
                    source=r["source"],
                    raw_record_id=r["raw_record_id"],
                    status="unmapped_status",
                    note=raw_state,
                    retrieval_date=r.get("retrieval_date"),
                    effective_date=r.get("effective_date"),
                )
            )
            continue
        states.add(status)
        observation = dict(
            source=r["source"],
            raw_record_id=r["raw_record_id"],
            status=status,
            source_authority=r.get("source_authority", "historical"),
            retrieval_date=r.get("retrieval_date"),
            effective_date=r.get("effective_date"),
            register_version=r.get("register_version"),
        )
        aliases = RULES["register_aliases"].get(work["jurisdiction"], [])
        names = [register, register + " OPS", register + " REGISTER", *aliases] if register else []
        if (
            register
            and r.get("source_authority") == "official_register"
            and normalize(r["source"]) in {normalize(name) for name in names}
            and r.get("register_version")
            and all(dates)
            and dates[0] <= dates[1]
            and ref
            and 0 <= (ref - dates[1]).days <= plan.get("max_register_age_days", 30)
            and not truth(r.get("stale"))
            and (
                status != "granted_active_verified"
                or work.get("patent_stage") == "grant"
            )
        ):
            verified.append({**observation, **locate(r, raw_state)})
            all_obs.append((True, observation))
        else:
            observed.append(observation)
            all_obs.append((False, observation))
    verified.sort(
        key=lambda o: (
            o.get("effective_date") or "",
            o.get("retrieval_date") or "",
            str(o.get("register_version") or ""),
        )
    )
    if verified:
        latest = verified[-1]
        latest_eff = latest.get("effective_date") or ""
        same_day_conflict = any(
            o["effective_date"] == latest_eff and o["status"] != latest["status"]
            for o in verified
        ) or len({
            o["status"] for o in verified
            if o["effective_date"] == max(x["effective_date"] for x in verified)
        }) > 1
        by_eff = defaultdict(set)
        for o in verified:
            by_eff[o["effective_date"]].add(o["status"])
        if any(len(v) > 1 for v in by_eff.values()):
            same_day_conflict = True
        unreconciled = any(
            (not is_ver)
            and o["status"] != latest["status"]
            and ((o.get("effective_date") or o.get("retrieval_date") or "9999-99-99") >= latest_eff)
            for is_ver, o in all_obs
        )
        status = CONFLICT if (same_day_conflict or unreconciled) else latest["status"]
    else:
        status = CONFLICT if len(states) > 1 else UNKNOWN
    ok = status not in (CONFLICT, UNKNOWN)
    return dict(
        canonical_work_id=work["canonical_work_id"],
        legal_status=status,
        current_status=status,
        status_authority="official_register" if ok else "unverified",
        official_verification_required=not ok,
        official_events=verified,
        observed_secondary_or_historical_note=observed,
        retrieval_date=verified[-1]["retrieval_date"] if ok else None,
        effective_date=verified[-1]["effective_date"] if ok else None,
        lag_disclosure=(
            (
                f"as of register retrieval {verified[-1]['retrieval_date']} "
                f"(lag {(ref - date_ok(verified[-1]['retrieval_date'])).days}d to as_of {plan.get('as_of')}), later events unknown"
                if (ref and date_ok(verified[-1].get("retrieval_date")))
                else "as of register retrieval, later events unknown"
            )
            if ok
            else (
                f"historical or conflicting sources cannot establish current status (latest observed {max((o.get('retrieval_date') or '' for o in observed), default='')})"
                if any(o.get("retrieval_date") for o in observed)
                else "historical or conflicting sources cannot establish current status"
            )
        ),
    )


def numeric_check(s):
    ns = unicodedata.normalize("NFKC", s)
    p_rx = re.compile(r"(?i)(?:\bp(?:\s*[- ]?value|\s*值)?|(?<![A-Za-z])p)(?:\s*值)?\s*([=<>≤≥]|<=|>=)\s*(\d*\.?\d+)")
    all_ps = list(p_rx.finditer(ns))
    for m in re.finditer(r"(?i)\bsignificant\b|显著", ns):
        if re.search(TAX["negation"], ns[max(0, m.start() - 32) : m.start()], re.I):
            continue
        win_start = max(0, m.start() - 40)
        win_end = min(len(ns), m.end() + 80)
        local_ps = [pm for pm in all_ps if win_start <= pm.start() <= win_end]
        p = min(local_ps, key=lambda pm: abs(pm.start() - m.start())) if local_ps else (all_ps[0] if len(all_ps) == 1 else None)
        if p:
            op, val = p[1], Decimal(p[2])
            if op in ("<", "<=", "≤"):
                require(val <= Decimal("0.05"), "significance conflict")
            else:
                require(val < Decimal("0.05"), "significance conflict")
    return "verified" if re.search(r"\d", ns) else "not_applicable"


def recount(rows, works, events, licenses):
    included = [w for w in works if w["screening_decision"] == "INCLUDED_PATENT"]
    c = Counter(w["screening_decision"] for w in works)
    f = Counter(w["family_type"] for w in included)
    l = Counter(x["license_grade"] for x in licenses)
    z = Counter(e["legal_status"] for e in events)
    bad = sum(bool(r.get("corrupt")) for r in rows)
    d = dict(
        total_raw_records=len(rows),
        total_canonical_entities=len(works),
        within_batch_dedup_merged_count=sum(
            len(w["raw_record_ids"]) - 1 for w in works
        ),
        corrupt_or_unparseable_count=bad,
        included_patents_count=c["INCLUDED_PATENT"],
        included_papers_count=c["INCLUDED_PAPER"],
        excluded_out_of_scope_count=c["EXCLUDED_OUT_OF_SCOPE"],
        red_blocked_unscreenable_count=c["RED_BLOCKED_UNSCREENABLE"],
        simple_family_assigned_count=f["simple_family"],
        extended_only_family_count=f["extended_only_family"],
        singleton_patent_count=f["singleton_patent"],
        total_source_located_claim_versions=sum(
            len(w["claim_versions"]) for w in included
        ),
        official_verified_status_count=len(events) - z[UNKNOWN] - z[CONFLICT],
        unknown_or_unverified_status_count=z[UNKNOWN],
        conflicting_status_count=z[CONFLICT],
        total_data_sources=len(licenses),
        green_sources_count=l["green"],
        yellow_sources_count=l["yellow"],
        red_sources_count=l["red"],
    )
    v = list(d.values())
    require(
        v[0] == sum(v[1:4])
        and v[1] == sum(v[4:8])
        and v[4] == sum(v[8:11]) == sum(v[12:15])
        and v[15] == sum(v[16:]),
        "conservation",
    )
    return d


def verify(data):
    data = strip_private_raw_fields(data)
    rows = data["records"]
    plan = data["plan"]
    index = {r["raw_record_id"]: r for r in rows}
    src = sources(rows, plan)
    licenses = [
        dict(
            x,
            displayed_fulltext_suppressed=x["license_grade"] != "green",
            degraded_mode=RULES["license_actions"][x["license_grade"]],
            secondary_verification_required=x["license_grade"] == "yellow",
        )
        for x in src.values()
    ]
    m = map_records(rows)
    works = m["entities"]
    screening = screen(m, rows, plan)
    for w, s in zip(works, screening):
        w.update(s)
        w["sources"] = [
            dict(
                source=index[k]["source"],
                source_asset_id=index[k]["source_asset_id"],
                raw_record_id=k,
                license_grade=index[k]["license_grade"],
            )
            for k in w["raw_record_ids"]
        ]
        if w["license_grade"] == "red":
            continue
        for rid in w["raw_record_ids"]:
            r = index[rid]
            for k in (
                "title",
                "articleTitle",
                "patent_number",
                "publication_number",
                "grant_number",
                "application_number",
                "doi",
                "DOI",
            ):
                q = txt(r.get(k))
                if not q:
                    continue
                try:
                    w.update(
                        locate(r, q),
                        raw_record_id=rid,
                        source_asset_id=r["source_asset_id"],
                    )
                    break
                except ValueError:
                    continue
            if w.get("evidence_anchor"):
                break
        for cv in w["claim_versions"]:
            cv["numeric_check_status"] = numeric_check(cv["evidence_quote"])
    metrics = []
    for r in rows:
        for line in r.get("metrics", []):
            for field, value in line["values"].items():
                if field not in ("p", "claims_count") or not value:
                    continue
                locate(r, value, line["anchor"])
                val_clean = re.sub(r"^(?:<=|>=|[<>≤≥])\s*", "", str(value).strip())
                try:
                    number = Decimal(val_clean)
                except ArithmeticError as exc:
                    raise ValueError("invalid numeric metric " + str(value)) from exc
                require(number.is_finite(), "non-finite metric")
                if field == "p":
                    require(Decimal(0) <= number <= 1, "invalid p")
                    abstract = txt(r.get("abstract"))
                    pv = re.search(r"\bp\s*=\s*(\d*\.?\d+)", abstract, re.I)
                    if pv:
                        require(Decimal(pv[1]) == number, "p mismatch")
                    numeric_check(abstract)
                else:
                    require(
                        number >= 0 and number == int(number), "invalid claims count"
                    )
                metrics.append(
                    dict(
                        raw_record_id=r["raw_record_id"],
                        field=field,
                        value=value,
                        evidence_anchor=line["anchor"],
                        numeric_check_status="verified",
                    )
                )
    reviews = []
    for edit in data.get("overlay", []):
        require(
            set(edit)
            <= set(
                "claim_version_id record_id canonical_work_id query_id evidence_quote evidence_anchor rationale".split()
            ),
            "overlay fields",
        )
        rid = edit.get("record_id") or edit.get("canonical_work_id")
        cv = edit.get("claim_version_id")
        qid = edit.get("query_id")
        require(rid or cv or qid, "missing review target")
        choices = []
        for w in works:
            if (
                w["license_grade"] == "red"
                or (qid and qid not in w["query_hits"])
                or (rid and rid not in [w["canonical_work_id"], *w["raw_record_ids"]])
            ):
                continue
            for obj in w["claim_versions"] if cv else [w]:
                if cv and obj["claim_version_id"] != cv:
                    continue
                if (
                    not edit.get("evidence_anchor")
                    and not edit.get("evidence_quote")
                    and edit.get("rationale")
                ):
                    choices.append((obj, {}))
                    continue
                require(
                    edit.get("evidence_anchor") and edit.get("evidence_quote"),
                    "review needs anchor and quote",
                )
                for k in [obj["raw_record_id"]] if cv else w["raw_record_ids"]:
                    if rid in index and rid != k:
                        continue
                    try:
                        ev = locate(
                            index[k], edit["evidence_quote"], edit["evidence_anchor"]
                        )
                    except ValueError:
                        continue
                    choices.append(
                        (
                            obj,
                            dict(
                                **ev,
                                raw_record_id=k,
                                source_asset_id=ev["evidence_anchor"][1:].split(":")[0],
                                numeric_check_status=numeric_check(
                                    ev["evidence_quote"]
                                ),
                            ),
                        )
                    )
        require(len(choices) == 1, "ambiguous or unauthorized overlay")
        obj, ev = choices[0]
        reviews.append(dict(edit=edit, previous_anchor=obj.get("evidence_anchor")))
        obj.update(
            ev,
            overlaid_by_review=True,
            rationale=edit.get("rationale", "manual review"),
        )
    included = [w for w in works if w["screening_decision"] == "INCLUDED_PATENT"]
    events = [legal([index[k] for k in w["raw_record_ids"]], w, plan) for w in included]
    for w, e in zip(included, events):
        w.update(e)
    counts = recount(rows, works, events, licenses)
    gaps = [
        q["query_id"]
        for q in plan["queries"]
        if not any(q["query_id"] in w["query_hits"] for w in works)
    ]
    partial = bool(
        gaps
        or not works
        or data["faults"]
        or any(x["license_grade"] != "green" for x in licenses)
        or any(x["official_verification_required"] for x in events)
        or any(w["ocr_or_fault_flags"] or not w.get("evidence_anchor") for w in works)
        or any(not w["claim_versions"] for w in included)
    )
    return dict(
        metric_checks=metrics,
        conservation_summary=counts,
        topic_search_candidates=works,
        patent_family_summaries=included,
        legal_status_assessments=events,
        claim_version_records=[cv for w in included for cv in w["claim_versions"]],
        license_and_degradation_disclosures=licenses,
        review_disagreements_and_calibrations=reviews,
        source_health_and_faults=data["faults"],
        zero_hit_queries=gaps,
        partial_required=partial,
    )


# END PORTABLE


def portable():
    import inspect, common

    code = "import datetime,hashlib,json,re,unicodedata\nfrom collections import Counter,defaultdict\nfrom decimal import Decimal\nfrom pathlib import Path\n"
    code += "RULES=" + repr(RULES) + "\nTAX=" + repr(TAX) + "\n"
    for func in (as_str, dump, digest, require, normalize, quote_in_text):
        code += inspect.getsource(func) + "\n"
    for name in (
        "common",
        "patent_and_family_mapper",
        "patent_query_and_dialect_auditor",
        "legal_status_and_evidence_verifier",
    ):
        s = (ROOT / "scripts" / (name + ".py")).read_text()
        code += (
            "# BEGIN PORTABLE\n"
            + s.split("# BEGIN PORTABLE\n", 1)[1].split("# END PORTABLE", 1)[0]
            + "\n"
        )
    return (
        code
        + """
data=json.loads(Path(__file__).with_name("family_and_license_snapshot.json").read_text("utf8"))
actual=digest(verify(strip_private_raw_fields(data)))
require(actual==data["expected_sha256"],"replay mismatch")
print(actual)
"""
    )


def rollback(w, inv):
    manifest = load(w / "snapshot_manifest.json")
    require(
        manifest
        == [
            {
                k: e[k]
                for k in (
                    "asset_id",
                    "relpath",
                    "mode",
                    "snapshot",
                    "sha256",
                    "size_bytes",
                )
            }
            for e in inv["assets"]
            if "snapshot" in e
        ],
        "manifest mismatch",
    )
    from patent_corpus_inventory import walk

    current = {
        str(f.relative_to(inv["input"])): (problem, stat.S_IMODE(f.lstat().st_mode))
        for f, problem in walk(Path(inv["input"]))
    }
    require(set(current) == {e["relpath"] for e in inv["assets"]}, "input list drift")
    for e in inv["assets"]:
        problem, mode = current[e["relpath"]]
        require(
            mode == e["mode"] and (not problem or problem in e["faults"]),
            "input permission drift",
        )
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp).resolve()
        for item in manifest:
            p = Path(inv["input"]) / safe(item["relpath"])
            require(stat.S_IMODE(p.stat().st_mode) == item["mode"], "mode drift")
            q = base / safe(item["relpath"])
            mkdir(q.parent)
            shutil.copyfile(readable(w / safe(item["snapshot"])), q)
            require(sha(q) == item["sha256"] == sha(p), "snapshot drift")
    return dict(verified=True, hash_match_rate=1.0, files=len(manifest))


def display_evidence(record, base, text):
    result = {}
    for key, value in record.items():
        if key in base:
            continue
        if isinstance(value, list):
            matches = [v for v in value if isinstance(v, str) and quote_in_text(v, text)]
            if matches:
                result[key] = matches
        elif txt(value) and quote_in_text(txt(value), text):
            result[key] = value
    return dump(result)


def snapshot(w, overlay):
    inv = inventory(w)
    plan = load(w / "search_and_family_plan.json")
    require(lock(w, plan) == load(w / "rules_lock.json"), "lock drift")
    src = sources(inv["records"], plan)
    rows = []
    for r in strip_private_raw_fields(inv["records"]):
        if r.get("corrupt"):
            rows.append(
                {k: r[k] for k in ("corrupt", "raw_record_id", "source_asset_id")}
            )
            continue
        d = src[r["source"]]
        grade = d["license_grade"]
        base = {
            "source",
            "source_asset_id",
            "raw_record_id",
            "license_grade",
            "ocr_boundary_retained",
        }
        if grade == "red":
            # Anonymous identity token, no export of restricted bibliographic fields.
            is_pat = any(r.get(k) for k in ("patent_number", "publication_number", "grant_number", "application_number"))
            rows.append(
                {
                    **{k: r[k] for k in base if k in r},
                    "restricted_track": "patent" if is_pat else "paper",
                }
            )
            continue
        if grade == "yellow" or "*" not in d["allowed_display_fields"]:
            fields = base | set(d["allowed_display_fields"])
            clean = {k: v for k, v in r.items() if k in fields}
            clean["evidence"] = {
                a: display_evidence(clean, base, text)
                for a, text in r.get("evidence", {}).items()
            }
            r = clean
        rows.append(r)
    red_ids = set()
    public_ids = set()
    for orig in inv["records"]:
        if orig.get("corrupt"):
            continue
        is_red = src.get(orig.get("source"), {}).get("license_grade") == "red"
        tgt = red_ids if is_red else public_ids
        for fk in ("patent_number", "publication_number", "grant_number", "application_number", "doi", "DOI"):
            for val in many(orig.get(fk)):
                ck = canonical_key(val, strip_kind=True) if "doi" not in fk.lower() else txt(val).strip().lower()
                if ck:
                    tgt.add(ck)
    red_only = red_ids - public_ids
    if red_only:
        for row in rows:
            for ckey in ("citations", "references", "reference"):
                if ckey in row and isinstance(row[ckey], list):
                    row[ckey] = [
                        c for c in row[ckey]
                        if canonical_key(c, strip_kind=True) not in red_only
                        and txt(c).strip().lower() not in red_only
                    ]
    return strip_private_raw_fields(
        dict(
            records=rows,
            plan=plan,
            overlay=overlay,
            faults=inv["source_health_and_faults"],
        )
    )


def main():
    p = parser("review-overlay")
    p.add_argument("--rollback-verify", action="store_true")
    p.add_argument("--skip-rollback", action="store_true")
    a = p.parse_args()
    w = a.work
    inv = inventory(w)
    acc = ErrorAccumulator("legal_status_and_evidence_verifier")
    if a.rollback_verify or not a.skip_rollback:
        rb = sect(acc, lambda: rollback(w, inv),
                  hint="Inputs drifted; restore the snapshot inputs or re-run inventory.")
    if a.rollback_verify:
        if acc.has_errors:
            fail_accumulated(w, acc)
        trace(w, "patent_rollback_verify", inv, rb, **rb)
        print(dump(rb))
        return
    overlay = load(a.review_overlay) if a.review_overlay else []
    if isinstance(overlay, dict):
        overlay = overlay.get("reviews", overlay.get("overrides", [overlay]))
    sect(acc, lambda: require(not overclaim_scan(overlay), "review overreach"),
         path="$.overlay", hint="Remove overreaching conclusions from review rationales.")
    data = sect(acc, lambda: snapshot(w, overlay),
                hint="Fix plan/lock drift before verification.")
    if data is None:
        fail_accumulated(w, acc)
    v = sect(acc, lambda: verify(data),
             hint="Fix all flagged overlay edits and metric bindings.")
    if acc.has_errors and overlay:
        acc_ov = ErrorAccumulator("legal_status_and_evidence_verifier")
        for i, edit in enumerate(overlay):
            sect(
                acc_ov,
                lambda e=edit: verify(dict(data, overlay=[e])),
                path=f"$.overlay[{i}]",
                hint="Each review needs one authorized target with matching evidence_anchor and evidence_quote.",
                code="OVERLAY_VALIDATION",
            )
        if acc_ov.has_errors:
            fail_accumulated(w, acc_ov)
    if acc.has_errors:
        fail_accumulated(w, acc)
    data["expected_sha256"] = digest(v)
    write(w / "verified_patent_results.json", v)
    write(w / "family_and_license_snapshot.json", data)
    write(w / "repro_patent_search.py", portable())
    trace(w, "patent_verification", data, v)
    print(digest(v))


if __name__ == "__main__":
    run(main)
