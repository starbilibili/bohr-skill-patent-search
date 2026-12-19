"""Single-entry stateless Card A runner for the patent & technical literature search skill.

Subcommands: bootstrap inventory inspect plan execute reconcile compile audit status run-auto.
Domain scripts keep their original CLIs; this adapter orchestrates them with $W/state.json,
ErrorAccumulator aggregation, bounded (<=3200 char) output and --resume-from recovery.
"""

from common import *
from patent_reconciler import CATEGORIES, snippet
from contract_compiler import ARTIFACTS, EXTRAS
from harness_core import bootstrap_outputs, emit_skeletons
from harness_core.skill_runner import (
    PipelineAdapter,
    PipelineContext,
    StateManager,
    STEPS,
    normalize_step_name,
)

SCRIPTS = ROOT / "scripts"
EXEC_STEPS = ("mapper", "query_audit", "verify", "rollback_verify")
PLAN_KEYS = (
    "query_id type expression inclusion_terms exclusion_terms "
    "ipc_cpc_codes assignee_terms citation_seeds"
).split()
YELLOW_FIELDS = (
    "patent_number publication_number grant_number application_number title abstract "
    "keywords priority_number priority_date publication_date filing_date grant_date "
    "ipc assignee citations claim_text legal_status source_authority retrieval_date "
    "effective_date register_version doi"
).split()
CATEGORY_TEXT = {
    "scope_and_dual_track_queries": "先按号码与同族查询，再按主题与引证双轨筛选；零命中查询已如实披露。",
    "patent_normalization_and_family_口径": "号码按辖区与种类代码归一，简单族与扩展族仅按观测链接归并，不主张穷尽。",
    "claim_versions_and_ocr_boundaries": "权利要求版本逐条绑定原锚点与原句，OCR 与跨页边界保留待核。",
    "legal_status_and_lag_verification": "法律状态仅据官方登记快照，滞后与未知如实弃权，不推断现行效力。",
    "licensing_red_yellow_green_degradation": "红源全文抑制，黄源限字段引用，绿源按授权展示。",
    "conservation_and_non_fto_boundaries": "四组守恒计数由机器复算，本检索不构成 FTO 结论或侵权判定。",
}


def entry_cmd(ctx):
    return f'python3 -B "$S"/scripts/runner.py'


def next_hint(ctx, subcmd, extra=""):
    return f'{entry_cmd(ctx)} {subcmd} --work "$W"' + (f" {extra}" if extra else "")


def call(script, w, *args, stdlib=False):
    (w / "blocking_issues.json").unlink(missing_ok=True)
    cmd = [
        sys.executable, "-B", str(SCRIPTS / (script + ".py")), "--work", str(w),
        *map(str, args),
    ]
    if stdlib:
        cmd.append("--stdlib-only")
    return subprocess.run(cmd, capture_output=True, text=True)


def stage_errors(w, script, proc, acc):
    if proc.returncode == 0:
        return
    p = w / "blocking_issues.json"
    bi = load(p) if p.is_file() else {}
    if bi.get("stage") == script and bi.get("error_details"):
        for d in bi["error_details"]:
            acc.add(d.get("code", "BLOCKED"), d.get("message", ""),
                    path=d.get("path", "$"), fix_hint=d.get("fix_hint", ""))
    elif bi.get("stage") == script and bi.get("blocking_issues"):
        for msg in bi["blocking_issues"]:
            acc.add("BLOCKED", str(msg)[:300], path="$",
                    fix_hint="See $W/blocking_issues.json and fix every flagged field.")
    else:
        acc.add("BLOCKED", ((proc.stderr or "") + (proc.stdout or ""))[-300:], path="$",
                fix_hint=f"Re-run {script} after fixing the flagged inputs.")


def bounded_print(obj):
    print(truncate_text_bounded(dump(obj) if not isinstance(obj, str) else obj))


def inventory_view(ctx):
    inv = load(ctx.work_dir / "patent_inventory.json")
    tables = load(ctx.work_dir / "tables_index.json")
    case = ctx.load_case()
    return dict(
        case_id=case.get("case_id"),
        assets=[
            {k: a.get(k) for k in ("asset_id", "relpath", "role", "faults", "sha256")}
            for a in inv["assets"]
        ],
        tables=[
            dict(
                table_id=f"{t['asset_id']}:{t.get('name', 'table')}",
                path=next((a["relpath"] for a in inv["assets"] if a["asset_id"] == t["asset_id"]), ""),
                n_rows=len(t["rows"]),
                columns=t.get("columns", []),
                faults=[],
            )
            for t in tables
        ],
        faults=inv["source_health_and_faults"],
        records=len(inv["records"]),
        queries=len(inv["queries"]),
        workflow_items=len(inv["workflow_items"]),
    )


def domain_inventory(ctx, acc, stdlib=False):
    proc = call(
        "patent_corpus_inventory", ctx.work_dir,
        "--input", ctx.input_dir, "--case", ctx.case_path, "--output", ctx.output_dir,
        stdlib=stdlib,
    )
    stage_errors(ctx.work_dir, "patent_corpus_inventory", proc, acc)
    if acc.has_errors:
        return None
    view = inventory_view(ctx)
    write(ctx.work_dir / "data_inventory.json", view)
    schema, _ = contract(ctx.load_case())
    bootstrap_outputs(
        ctx.work_dir, ctx.output_dir, view, schema,
        current_step="inventory", next_cmd=next_hint(ctx, "plan", "--emit-skeleton"),
    )
    return view


def domain_plan_prefill(ctx):
    case = ctx.load_case()
    inv = load(ctx.work_dir / "patent_inventory.json")
    records = [r for r in inv["records"] if not r.get("corrupt")]
    queries = []
    for q in case.get("queries", []):
        if isinstance(q, dict):
            item = {k: q.get(k, []) for k in PLAN_KEYS}
            item["query_id"] = q.get("query_id") or q.get("id") or f"Q{len(queries) + 1:02d}"
            item["type"] = q.get("type", "topic_and_citation_dual_track")
            item["expression"] = q.get("expression") or " ".join(item["inclusion_terms"] or [item["query_id"]])
            queries.append(item)
        else:
            queries.append(dict(
                query_id=str(q), type="topic_and_citation_dual_track", expression=str(q),
                inclusion_terms=[str(q)], exclusion_terms=[], ipc_cpc_codes=[],
                assignee_terms=[], citation_seeds=[],
            ))
    dates = [d for d in (date_ok(r.get("retrieval_date")) for r in records) if d]
    as_of = case.get("as_of") or (max(dates).isoformat() if dates else now()[:10])
    rank = {"red": 0, "yellow": 1, "green": 2}
    grades = {}
    for r in records:
        source = r["source"]
        grade = r.get("license_grade", "yellow")
        fields = r.get("allowed_display_fields")
        if fields is None:
            fields = [] if grade == "red" else (["*"] if grade == "green" else list(YELLOW_FIELDS))
        entry = grades.get(source)
        if entry is None:
            grades[source] = dict(
                source=source,
                source_version=r.get("source_version") or "unknown",
                retrieval_date=r.get("retrieval_date") or as_of,
                license_grade=grade,
                allowed_display_fields=list(fields),
                retention=r.get("retention") or "batch only",
                confidentiality=r.get("confidentiality") or "internal",
            )
        else:
            if rank[grade] < rank[entry["license_grade"]]:
                entry["license_grade"] = grade
            if entry["license_grade"] == "red":
                entry["allowed_display_fields"] = []
            elif "*" not in entry["allowed_display_fields"]:
                entry["allowed_display_fields"] = (
                    [f for f in entry["allowed_display_fields"] if f in fields]
                    if "*" not in fields else entry["allowed_display_fields"]
                )
    return dict(
        queries=queries,
        as_of=as_of,
        dual_track_dialect_mappings=RULES["dialects"],
        family_policy=RULES["family_policy"],
        date_field_isolation=RULES["dates"],
        source_license_grades=list(grades.values()),
        non_overreach_locks={k: True for k in RULES["locks"]},
    )


def domain_plan_validate(ctx, plan, acc):
    w = ctx.work_dir
    acc.extend_from_schema_errors(
        validate_against_contract(plan, load(ROOT / "schemas/search_and_family_plan.schema.json")),
        prefix_code="PLAN_SCHEMA",
    )
    plan_path = w / "plan.json"
    write(plan_path, plan)
    proc = call("patent_and_family_mapper", w, "--plan", plan_path)
    stage_errors(w, "patent_and_family_mapper", proc, acc)
    if (w / "patent_family_map.json").is_file():
        proc = call("patent_query_and_dialect_auditor", w, "--plan", plan_path)
        stage_errors(w, "patent_query_and_dialect_auditor", proc, acc)
    if acc.has_errors:
        return None
    write(w / "plan_locked.json", plan)
    return dict(plan_valid=True, queries=len(plan.get("queries", [])))


def payload_prefill(ctx):
    w = ctx.work_dir
    v = load(w / "verified_patent_results.json")
    inv = load(w / "patent_inventory.json")
    works = [
        x for x in v["topic_search_candidates"]
        if x.get("evidence_anchor") and x.get("evidence_quote") and x["license_grade"] != "red"
    ]
    anchor = works[0] if works else None

    def bind_pair(item):
        if anchor:
            item.update(
                canonical_work_id=anchor["canonical_work_id"],
                evidence_anchor=anchor["evidence_anchor"],
                evidence_quote=anchor["evidence_quote"],
            )
        return item

    claims = [
        bind_pair(dict(id=f"C{i}", category=cat, text=CATEGORY_TEXT[cat]))
        for i, cat in enumerate(CATEGORIES, 1)
    ]
    answers = []
    for q in many(inv["workflow_items"]):
        k = q.get("id", q.get("item_id")) if isinstance(q, dict) else q
        answers.append(bind_pair(dict(
            item_id=str(k),
            text="登记与版本的局限以官方快照为限，滞后与未知项如实待核。",
        )))
    review = [
        x["canonical_work_id"]
        for x in v["legal_status_assessments"]
        if x["official_verification_required"]
    ]
    return {
        "patent_family_summaries": "$verified",
        "claim_version_records": "$verified",
        "topic_search_candidates": "$verified",
        "legal_status_assessments": "$verified",
        "license_and_degradation_disclosures": "$verified",
        "source_fault_disclosures": "$verified",
        "claims": claims,
        "workflow_responses": answers,
        "human_review_items": review + ["复查合并边界与官方登记"],
        "uncertainty": ["观察范围有限，未覆盖实时登记与受限内容。"],
        "contract_values": {},
    }


def write_draft_scaffold(ctx):
    w = ctx.work_dir
    rec_path = w / "reconciled_patent_search.json"
    if rec_path.is_file():
        body = snippet(load(rec_path)).rstrip("\n")
    else:
        skel = load(w / "payload_skeleton.json")
        body = "\n".join(f"[{c['id']}] {c['text']}" for c in skel["claims"])
    text = "\n".join([
        "# 专利与技术文献检索草稿",
        "",
        "## 筛选与排序理由",
        "补充各查询的筛选理由、排序依据与遗漏说明，逐条回指 [Cid]。",
        "",
        "## 结论要点",
        body,
        "",
        "## 局限与待核",
        "补充登记滞后、许可降级与 OCR 边界说明；不主张穷尽，不构成法律意见。",
        "",
    ])
    require(not has_placeholder_guard(text), "scaffold placeholder")
    write(w / "draft_scaffold.md", text)
    if not (w / "draft.md").is_file():
        write(w / "draft.md", text)
    return dict(scaffold_written=True, draft_initialized=True)


def domain_execute(ctx, plan, acc, resume_from=None, stdlib_only=False, review_overlay=None):
    w = ctx.work_dir
    plan_path = w / "plan_locked.json"
    if not plan_path.is_file():
        write(plan_path, plan)
    start = EXEC_STEPS.index(resume_from) if resume_from in EXEC_STEPS else 0
    steps = [
        ("mapper", lambda: call("patent_and_family_mapper", w, "--plan", plan_path)),
        ("query_audit", lambda: call("patent_query_and_dialect_auditor", w, "--plan", plan_path)),
        ("verify", lambda: call(
            "legal_status_and_evidence_verifier", w,
            "--skip-rollback",
            *(["--review-overlay", review_overlay] if review_overlay else []),
            stdlib=stdlib_only,
        )),
        ("rollback_verify", lambda: call("legal_status_and_evidence_verifier", w, "--rollback-verify")),
    ]
    done = []
    for i, (name, fn) in enumerate(steps):
        if i < start:
            continue
        script = "legal_status_and_evidence_verifier" if name in ("verify", "rollback_verify") else (
            "patent_and_family_mapper" if name == "mapper" else "patent_query_and_dialect_auditor"
        )
        proc = fn()
        stage_errors(w, script, proc, acc)
        if acc.has_errors:
            return None
        done.append(name)
    skel = payload_prefill(ctx)
    write(w / "payload_skeleton.json", skel)
    hints = load(w / "skeleton_hints.json") if (w / "skeleton_hints.json").is_file() else {}
    hints.update(
        claim_categories=list(CATEGORIES),
        claim_item_template={
            "id": "C1", "category": CATEGORIES[0], "text": "<结论句>",
            "canonical_work_id": "<CWxxx>", "evidence_anchor": "<原锚点>", "evidence_quote": "<原句>",
        },
        workflow_items=load(w / "patent_inventory.json")["workflow_items"],
        machine_arrays="$verified",
    )
    write(w / "skeleton_hints.json", hints)
    write_draft_scaffold(ctx)
    return dict(executed=done, payload_skeleton="payload_skeleton.json", draft_scaffold="draft_scaffold.md")


def domain_reconcile(ctx, payload_path, acc):
    proc = call("patent_reconciler", ctx.work_dir, "--payload", payload_path)
    stage_errors(ctx.work_dir, "patent_reconciler", proc, acc)
    if acc.has_errors:
        return None
    write_draft_scaffold(ctx)
    return dict(reconciled="reconciled_patent_search.json")


def domain_compile(ctx, acc, draft_report=None, projection=None):
    w = ctx.work_dir
    draft = draft_report or (w / "draft.md" if (w / "draft.md").is_file() else w / "draft_scaffold.md")
    args = ["--case", ctx.case_path, "--output", ctx.output_dir, "--append-missing-claims"]
    if draft and Path(draft).is_file():
        args += ["--draft-report", draft]
    if projection:
        args += ["--projection", projection]
    proc = call("contract_compiler", w, *args)
    stage_errors(w, "contract_compiler", proc, acc)
    if acc.has_errors:
        return None
    return dict(compiled="candidate.json", artifacts=len(ARTIFACTS + EXTRAS))


def domain_audit(ctx, acc):
    proc = call("consistency_auditor", ctx.work_dir, "--case", ctx.case_path, "--output", ctx.output_dir)
    stage_errors(ctx.work_dir, "consistency_auditor", proc, acc)
    if acc.has_errors:
        return None
    g = load(ctx.work_dir / "gate_report.json")
    return dict(gates=g["gates"], status=g["status"])


ADAPTER = PipelineAdapter(
    name="patent_and_tech_literature_search",
    skill_dir=ROOT,
    entry_script="scripts/runner.py",
    inventory_fn=domain_inventory,
    plan_schema_fn=lambda ctx: load(ROOT / "schemas/search_and_family_plan.schema.json"),
    payload_schema_fn=lambda ctx: load(ROOT / "schemas/patent_search_payload.schema.json"),
    plan_prefill_fn=domain_plan_prefill,
    plan_validate_fn=domain_plan_validate,
    execute_fn=domain_execute,
    reconcile_fn=domain_reconcile,
    compile_fn=domain_compile,
    audit_fn=domain_audit,
)


def build_cli():
    p = BatchParser()
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp, need_io=False, case_path=True):
        sp.add_argument("--work", type=Path, required=True)
        sp.add_argument("--input", type=Path, required=need_io)
        sp.add_argument("--output", type=Path, required=need_io)
        if case_path:
            sp.add_argument("--case", type=Path)
        sp.add_argument("--stdlib-only", action="store_true")

    common(sub.add_parser("bootstrap"), need_io=True)
    common(sub.add_parser("inventory"))
    ins = sub.add_parser("inspect")
    common(ins, case_path=False)
    for k in (
        "summary list families claims tables legal licenses ref-graph faults queries "
        "include-references contract state task case digest brief"
    ).split():
        ins.add_argument("--" + k, action="store_true")
    for k in ("doc", "record", "search", "regex", "cursor"):
        ins.add_argument("--" + k)
    for k, d in [("limit", 20), ("offset", 0), ("max-chars", 3200)]:
        ins.add_argument("--" + k, type=int, default=d)
    pl = sub.add_parser("plan")
    common(pl)
    pl.add_argument("--emit-skeleton", action="store_true")
    pl.add_argument("--plan", type=Path)
    pl.add_argument("--reuse-plan", type=Path)
    ex = sub.add_parser("execute")
    common(ex)
    ex.add_argument("--plan", type=Path)
    ex.add_argument("--review-overlay", type=Path)
    ex.add_argument("--resume-from")
    ex.add_argument("--rollback-to")
    ex.add_argument("--rollback-verify", action="store_true")
    rc = sub.add_parser("reconcile")
    common(rc)
    rc.add_argument("--payload", type=Path)
    rc.add_argument("--scaffold-draft", action="store_true")
    cm = sub.add_parser("compile")
    common(cm)
    cm.add_argument("--draft-report", type=Path)
    cm.add_argument("--projection")
    common(sub.add_parser("audit"))
    common(sub.add_parser("status"))
    ra = sub.add_parser("run-auto")
    common(ra)
    ra.add_argument("--resume-from")
    ra.add_argument("--plan", type=Path)
    ra.add_argument("--payload", type=Path)
    return p


def resolve_ctx(args):
    w = absolute(args.work)
    mgr = StateManager(w)
    saved = mgr.load() if mgr.exists() else {}
    paths = saved.get("paths") or {}
    in_raw = getattr(args, "input", None) or paths.get("input")
    out_raw = getattr(args, "output", None) or paths.get("output")
    require(in_raw and out_raw, "--input/--output required before state.json exists")
    i, o = absolute(in_raw), absolute(out_raw)
    separate(i, w, o)
    case_arg = getattr(args, "case", None)
    case_path = absolute(case_arg) if isinstance(case_arg, (str, Path)) else i / "case.json"
    ctx = PipelineContext(
        skill_dir=ROOT, input_dir=i, work_dir=w, output_dir=o,
        case_path=case_path,
        task_path=i / "task.md" if (i / "task.md").is_file() else None,
        state_mgr=mgr, entry_cmd=str(SCRIPTS / "runner.py"),
    )
    mgr.init_or_load(skill_dir=ROOT, input_dir=i, output_dir=o)
    return ctx


def fail_step(ctx, step, acc):
    write(ctx.work_dir / f"{step}_errors.json", acc.to_dict())
    ctx.state_mgr.record_step_fail(step, acc, next_cmd=next_hint(ctx, step))
    print(acc.to_bounded_text(3200))
    return 2


def do_inspect(ctx, args):
    cap = min(3200, max(256, args.max_chars))
    if args.state:
        st = ctx.state_mgr.load() if ctx.state_mgr.exists() else {"status": "uninitialized"}
        bounded_print(st)
        return 0
    if args.contract:
        schema, notes = contract(ctx.load_case())
        bounded_print({"output_contract": schema, "notes": notes})
        return 0
    if args.brief:
        bp = ctx.output_dir / "final_reply_brief.md"
        if not bp.is_file():
            bounded_print({"brief_present": False, "note": "final_reply_brief.md not yet generated in $O."})
            return 0
        page = paginate_items(
            readable(bp).read_text().splitlines(), offset=args.offset, limit=args.limit, max_chars=cap,
            cursor=args.cursor, search=args.search, regex=bool(args.regex),
            cmd_prefix=f'{entry_cmd(ctx)} inspect --work "$W" --brief',
        )
        print(page["rendered"])
        return 0
    if args.digest:
        dp = ctx.work_dir / "patent_digest.md"
        if not dp.is_file():
            bounded_print({"digest_present": False, "note": "patent_digest.md not yet generated; run inventory first."})
            if not args.doc:
                return 0
        else:
            page = paginate_items(
                readable(dp).read_text().splitlines(), offset=args.offset, limit=args.limit, max_chars=cap,
                cursor=args.cursor, search=args.search, regex=bool(args.regex),
                cmd_prefix=f'{entry_cmd(ctx)} inspect --work "$W" --digest',
            )
            print(page["rendered"])
            if not args.doc:
                return 0
    if args.task or args.case:
        path = ctx.task_path if args.task else ctx.case_path
        if args.task and (not path or not path.is_file()):
            bounded_print({"task_present": False, "note": "task.md not found in $I; inspect --case instead."})
            return 0
        require(path and path.is_file(), "case.json not found")
        text = readable(path).read_text()
        page = paginate_items(
            text.splitlines(), offset=args.offset, limit=args.limit, max_chars=cap,
            cursor=args.cursor, search=args.search, regex=bool(args.regex),
            cmd_prefix=f'{entry_cmd(ctx)} inspect --work "$W" --{"task" if args.task else "case"}',
        )
        print(page["rendered"])
        return 0
    if args.doc and not any((
        args.summary, args.list, args.families, args.claims, args.tables, args.legal,
        args.licenses, args.ref_graph, args.faults, args.queries, args.record
    )):
        inv_path = ctx.work_dir / "patent_inventory.json"
        assets = load(inv_path).get("assets", []) if inv_path.is_file() else []
        asset_ids = {a["asset_id"] for a in assets}
        if args.doc not in asset_ids:
            by_rel = [a for a in assets if a.get("relpath") == args.doc or Path(a.get("relpath", "")).name == args.doc]
            if by_rel:
                if any(a.get("restricted") for a in by_rel):
                    bounded_print({"doc": args.doc, "restricted": True, "items": [], "reason": "red_restricted_asset"})
                    return 0
                args.doc = by_rel[0]["asset_id"]
            else:
                doc_rel = Path(args.doc)
                cand = None
                if doc_rel.is_absolute():
                    res_p = doc_rel.resolve()
                    if (res_p.is_relative_to(ctx.work_dir.resolve()) or res_p.is_relative_to(ctx.output_dir.resolve())) and not doc_rel.is_symlink() and res_p.is_file():
                        cand = res_p
                else:
                    for base_dir in (ctx.work_dir, ctx.output_dir):
                        p_try = (base_dir / doc_rel).resolve()
                        if p_try.is_relative_to(base_dir.resolve()) and not p_try.is_symlink() and p_try.is_file():
                            cand = p_try
                            break
                if cand is not None:
                    doc_lim = max(args.limit, 120) if args.limit == 20 else args.limit
                    page = paginate_items(
                        readable(cand).read_text().splitlines(), offset=args.offset, limit=doc_lim, max_chars=cap,
                        cursor=args.cursor, search=args.search, regex=bool(args.regex),
                        cmd_prefix=f'{entry_cmd(ctx)} inspect --work "$W" --doc {args.doc}',
                    )
                    print(page["rendered"])
                    return 0
    if args.summary:
        inv = load(ctx.work_dir / "patent_inventory.json")
        items = [
            {"records": len(inv["records"]), "assets": len(inv["assets"]),
             "faults": inv["source_health_and_faults"],
             "queries": len(inv["queries"]), "workflow_items": len(inv["workflow_items"])},
            *[
                {k: a.get(k) for k in ("asset_id", "role", "relpath", "faults")}
                for a in inv["assets"]
            ],
        ]
        page = paginate_items(
            items, offset=args.offset, limit=args.limit, max_chars=cap,
            cursor=args.cursor, search=args.search, regex=bool(args.regex),
            cmd_prefix=f'{entry_cmd(ctx)} inspect --work "$W" --summary',
        )
        print(page["rendered"])
        return 0
    flags = []
    for k in (
        "list families claims tables legal licenses ref-graph faults queries include-references"
    ).split():
        if getattr(args, k.replace("-", "_")):
            flags.append("--" + k)
    for k in ("doc", "record", "search", "regex", "cursor"):
        v = getattr(args, k)
        if v:
            flags += ["--" + k, v]
    flags += ["--offset", str(args.offset), "--limit", str(args.limit), "--max-chars", str(cap)]
    proc = call("inspect_patent_corpus", ctx.work_dir, *flags)
    if proc.returncode:
        sys.stderr.write(proc.stderr[-400:])
        return proc.returncode
    sys.stdout.write(proc.stdout[:3200])
    return 0


def dispatch(ctx, args):
    cmd = args.cmd
    w, mgr = ctx.work_dir, ctx.state_mgr
    acc = ErrorAccumulator(cmd)
    if cmd == "bootstrap":
        case = ctx.load_case()
        schema, _ = contract(case)
        stub = dict(case_id=case.get("case_id"), assets=[], tables=[])
        res = bootstrap_outputs(
            w, ctx.output_dir, stub, schema,
            current_step="bootstrap", next_cmd=next_hint(ctx, "inventory"),
        )
        mgr.record_step_ok("bootstrap", artifacts={"result": "result.json"},
                           next_cmd=next_hint(ctx, "inventory"), status="bootstrapped",
                           case_id=case.get("case_id"))
        bounded_print({"step": "bootstrap", **res, "next_cmd": next_hint(ctx, "inventory")})
        return 0
    if cmd == "inventory":
        view = domain_inventory(ctx, acc, stdlib=args.stdlib_only)
        if acc.has_errors:
            return fail_step(ctx, "inventory", acc)
        mgr.record_step_ok("inventory", artifacts={"inventory": "patent_inventory.json"},
                           next_cmd=next_hint(ctx, "plan", "--emit-skeleton"),
                           case_id=view.get("case_id"))
        bounded_print({"step": "inventory", **view, "next_cmd": next_hint(ctx, "plan", "--emit-skeleton")})
        return 0
    if cmd == "inspect":
        return do_inspect(ctx, args)
    if cmd == "plan":
        if args.emit_skeleton:
            prefill = domain_plan_prefill(ctx)
            schema, _ = contract(ctx.load_case())
            view = load(w / "data_inventory.json") if (w / "data_inventory.json").is_file() else inventory_view(ctx)
            res = emit_skeletons(
                w, view, schema,
                plan_schema=ADAPTER.plan_schema_fn(ctx),
                payload_schema=ADAPTER.payload_schema_fn(ctx),
                plan_prefill=prefill,
            )
            hints = load(w / "skeleton_hints.json")
            hints.update(claim_categories=list(CATEGORIES),
                         workflow_items=load(w / "patent_inventory.json")["workflow_items"])
            write(w / "skeleton_hints.json", hints)
            bounded_print({"step": "plan_emit_skeleton", **res,
                           "next_cmd": next_hint(ctx, "plan", '--plan "$W/plan_skeleton.json"')})
            return 0
        plan_path = args.reuse_plan or args.plan or w / "plan_skeleton.json"
        if not plan_path.is_file():
            acc.add("PLAN_FILE_MISSING", f"Plan file not found: {plan_path}", path="$",
                    fix_hint="Run plan --emit-skeleton, review $W/plan_skeleton.json, then re-run.")
            return fail_step(ctx, "plan", acc)
        res = domain_plan_validate(ctx, load(plan_path), acc)
        if acc.has_errors:
            return fail_step(ctx, "plan", acc)
        mgr.record_step_ok("plan", artifacts={"plan": "plan_locked.json"},
                           next_cmd=next_hint(ctx, "execute"))
        bounded_print({"step": "plan", **res, "next_cmd": next_hint(ctx, "execute")})
        return 0
    if cmd == "execute":
        if args.rollback_to:
            target = normalize_step_name(args.rollback_to)
            st = mgr.rollback_to(target)
            bounded_print({"rolled_back_to": target, "completed_steps": st["completed_steps"]})
            return 0
        if args.rollback_verify:
            proc = call("legal_status_and_evidence_verifier", w, "--rollback-verify")
            stage_errors(w, "legal_status_and_evidence_verifier", proc, acc)
            if acc.has_errors:
                return fail_step(ctx, "execute", acc)
            bounded_print({"step": "rollback_verify", "verified": True, "hash_match_rate": 1.0})
            return 0
        plan_path = args.plan or w / "plan_locked.json"
        if not plan_path.is_file():
            plan_path = w / "plan.json"
        if not plan_path.is_file():
            acc.add("PLAN_MISSING", "No locked or draft plan found", path="$",
                    fix_hint="Run plan --plan first.")
            return fail_step(ctx, "execute", acc)
        resume = args.resume_from
        if resume and resume not in EXEC_STEPS:
            resume = "mapper" if normalize_step_name(resume) == "execute" else resume
        res = domain_execute(
            ctx, load(plan_path), acc, resume_from=resume,
            stdlib_only=args.stdlib_only, review_overlay=args.review_overlay,
        )
        if acc.has_errors:
            return fail_step(ctx, "execute", acc)
        mgr.record_step_ok("execute", artifacts={"verified": "verified_patent_results.json"},
                           next_cmd=next_hint(ctx, "reconcile", "--scaffold-draft"))
        bounded_print({"step": "execute", **res,
                       "next_cmd": next_hint(ctx, "reconcile", "--scaffold-draft")})
        return 0
    if cmd == "reconcile":
        if args.scaffold_draft:
            res = write_draft_scaffold(ctx)
            bounded_print({"step": "reconcile_scaffold", **res,
                           "next_cmd": next_hint(ctx, "reconcile", '--payload "$W/payload_skeleton.json"')})
            return 0
        payload_path = args.payload or w / "payload_skeleton.json"
        if not payload_path.is_file():
            acc.add("PAYLOAD_MISSING", f"Payload file missing: {payload_path}", path="$",
                    fix_hint="Run execute to emit payload_skeleton.json, review it, then re-run.")
            return fail_step(ctx, "reconcile", acc)
        res = domain_reconcile(ctx, payload_path, acc)
        if acc.has_errors:
            return fail_step(ctx, "reconcile", acc)
        mgr.record_step_ok("reconcile", artifacts={"reconciled": "reconciled_patent_search.json"},
                           next_cmd=next_hint(ctx, "compile"))
        bounded_print({"step": "reconcile", **res, "next_cmd": next_hint(ctx, "compile")})
        return 0
    if cmd == "compile":
        res = domain_compile(ctx, acc, draft_report=args.draft_report, projection=args.projection)
        if acc.has_errors:
            return fail_step(ctx, "compile", acc)
        mgr.record_step_ok("compile", artifacts={"candidate": "candidate.json"},
                           next_cmd=next_hint(ctx, "audit"))
        bounded_print({"step": "compile", **res, "next_cmd": next_hint(ctx, "audit")})
        return 0
    if cmd == "audit":
        res = domain_audit(ctx, acc)
        if acc.has_errors:
            return fail_step(ctx, "audit", acc)
        mgr.record_step_ok("audit", artifacts={"gate_report": "gate_report.json"},
                           next_cmd="", status="complete")
        bounded_print({"step": "audit", **res})
        return 0
    if cmd == "status":
        st = mgr.load()
        diag = load(w / "partial_diagnostics.json") if (w / "partial_diagnostics.json").is_file() else {}
        gate = load(w / "gate_report.json") if (w / "gate_report.json").is_file() else {}
        bounded_print({
            "case_id": st.get("case_id"), "status": st.get("status"),
            "current_step": st.get("current_step"),
            "completed_steps": st.get("completed_steps"),
            "failed_step": st.get("failed_step"),
            "blocking_issues": st.get("blocking_issues", [])[:10],
            "resume_from_hint": st.get("resume_from_hint"),
            "next_cmd": st.get("next_cmd"),
            "gate_status": gate.get("status"),
            "diagnostics_status": diag.get("status"),
            "partial_reasons": diag.get("partial_reasons", []),
        })
        return 0
    if cmd == "run-auto":
        st = mgr.load()
        start = normalize_step_name(args.resume_from) if args.resume_from else None
        if start is None:
            done = set(st.get("completed_steps") or [])
            start = next((s for s in STEPS if s not in done), "audit")
        start_idx = STEPS.index(start)
        plan_path = args.plan or w / "plan_skeleton.json"
        payload_path = args.payload or w / "payload_skeleton.json"
        stdlib = ["--stdlib-only"] if args.stdlib_only else []
        seq = [
            ("bootstrap", ["bootstrap", "--work", w, "--input", ctx.input_dir, "--output", ctx.output_dir]),
            ("inventory", ["inventory", "--work", w, *stdlib]),
            ("plan", ["plan", "--work", w, "--emit-skeleton"]),
            ("plan", ["plan", "--work", w, "--plan", plan_path]),
            ("execute", ["execute", "--work", w, *stdlib]),
            ("reconcile", ["reconcile", "--work", w, "--payload", payload_path]),
            ("compile", ["compile", "--work", w]),
            ("audit", ["audit", "--work", w]),
        ]
        for name, sub_argv in seq:
            if STEPS.index(name) < start_idx:
                continue
            proc = subprocess.run(
                [sys.executable, "-B", str(SCRIPTS / "runner.py"), *map(str, sub_argv)],
                capture_output=True, text=True,
            )
            if proc.returncode:
                sys.stdout.write(truncate_text_bounded(proc.stdout or proc.stderr))
                return proc.returncode
        st = mgr.load()
        bounded_print({
            "step": "run-auto", "status": st.get("status"),
            "completed_steps": st.get("completed_steps"),
            "next_cmd": st.get("next_cmd"),
        })
        return 0
    acc.add("UNKNOWN_CMD", cmd, path="$", fix_hint="Use a supported subcommand.")
    return fail_step(ctx, cmd, acc)


def main():
    args = build_cli().parse_args()
    ctx = resolve_ctx(args)
    try:
        sys.exit(dispatch(ctx, args))
    except SystemExit:
        raise
    except Exception as exc:
        acc = ErrorAccumulator(args.cmd)
        acc.add("RUNTIME_ERROR", f"{type(exc).__name__}: {str(exc)[:300]}", path="$",
                fix_hint="Inspect $W/state.json and partial_diagnostics.json.")
        sys.exit(fail_step(ctx, args.cmd, acc))


if __name__ == "__main__":
    main()
