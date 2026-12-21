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
    "patent_normalization_and_family_口径": "号码按辖区与种类代码归一，简单族与扩展族仅按观测链接归并，仅据观测链接。",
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
    plan = load(w / "plan_locked.json") if (w / "plan_locked.json").is_file() else {}
    works = [
        x for x in v["topic_search_candidates"]
        if x.get("evidence_anchor") and x.get("evidence_quote") and x.get("license_grade") != "red"
    ]
    w_by_id = {x["canonical_work_id"]: x for x in works}
    fams = [x for x in v.get("patent_family_summaries", []) if x["canonical_work_id"] in w_by_id]
    cvs = [x for x in v.get("claim_version_records", []) if x.get("license_grade") != "red" and x.get("evidence_anchor") and x.get("evidence_quote")]
    legals = v.get("legal_status_assessments", [])
    lics = v.get("license_and_degradation_disclosures", [])
    cs = v["conservation_summary"]
    default_anchor = works[0] if works else None

    def pick_anchor(cat):
        if cat == "scope_and_dual_track_queries":
            return next((x for x in works if x.get("matched_query_ids")), default_anchor)
        if cat == "patent_normalization_and_family_口径":
            return next((w_by_id[x["canonical_work_id"]] for x in fams if x.get("priority_numbers")), w_by_id[fams[0]["canonical_work_id"]] if fams else default_anchor)
        if cat == "claim_versions_and_ocr_boundaries":
            cv = next((c for c in cvs if c.get("ocr_boundary_retained")), cvs[0] if cvs else None)
            if cv:
                return dict(canonical_work_id=cv["canonical_work_id"], evidence_anchor=cv["evidence_anchor"], evidence_quote=cv["evidence_quote"])
            return default_anchor
        if cat == "legal_status_and_lag_verification":
            off = next((l for l in legals if l.get("official_events") and l["canonical_work_id"] in w_by_id), None)
            if off and off["official_events"][0].get("evidence_anchor") and off["official_events"][0].get("evidence_quote"):
                ev0 = off["official_events"][0]
                return dict(canonical_work_id=off["canonical_work_id"], evidence_anchor=ev0["evidence_anchor"], evidence_quote=ev0["evidence_quote"])
            cand = next((w_by_id[l["canonical_work_id"]] for l in legals if l["canonical_work_id"] in w_by_id), None)
            return cand or default_anchor
        if cat == "licensing_red_yellow_green_degradation":
            return next((x for x in works if x.get("license_grade") == "green"), default_anchor)
        return default_anchor

    def bind_to(item, src_anchor):
        if src_anchor:
            item.update(
                canonical_work_id=src_anchor["canonical_work_id"],
                evidence_anchor=src_anchor["evidence_anchor"],
                evidence_quote=src_anchor["evidence_quote"],
            )
        return item

    q_ids = [q.get("query_id", "") for q in plan.get("queries", []) if q.get("query_id")]
    z_hits = v.get("zero_hit_queries") or []
    fam_sample = ", ".join(f"{x['canonical_work_id']}:{x.get('patent_number_norm','')}({'simple' if x.get('family_type')=='simple_family' else ('ext' if x.get('family_type')=='extended_only_family' else 'solo')})" for x in fams[:3]) or "无纳入专利"
    cv_sample = ", ".join(f"{c['claim_version_id']}@{c['canonical_work_id']}" + ("[OCR边界]" if c.get("ocr_boundary_retained") else "") for c in cvs[:3]) or "无权利要求版本"
    off_ids = [l["canonical_work_id"] for l in legals if not l.get("official_verification_required")]
    unk_ids = [l["canonical_work_id"] for l in legals if l.get("official_verification_required")]
    green_srcs = [l["source"] for l in lics if l.get("license_grade") == "green"]
    yellow_srcs = [l["source"] for l in lics if l.get("license_grade") == "yellow"]
    red_srcs = [l["source"] for l in lics if l.get("license_grade") == "red"]

    def single_line(s):
        return " ".join(str(s).split())[:160]

    cat_texts = {
        "scope_and_dual_track_queries": single_line(
            f"执行查询 {','.join(q_ids) or 'Q01'}，纳入专利 {cs['included_patents_count']}、论文 {cs['included_papers_count']}、排除 {cs['excluded_out_of_scope_count']}、阻断 {cs['red_blocked_unscreenable_count']}；零命中：{','.join(z_hits) or '无'}。"
        ),
        "patent_normalization_and_family_口径": single_line(
            f"按辖区与种类代码归一并依观测优先权聚类：{fam_sample}；简单族 {cs['simple_family_assigned_count']}、扩展族 {cs['extended_only_family_count']}、孤立 {cs['singleton_patent_count']}，仅据观测链接。"
        ),
        "claim_versions_and_ocr_boundaries": single_line(
            f"提取 {cv_sample}；各成员及阶段权利要求范围互相独立，保留跨页断行与 WO 合并 OCR 边界待核。"
        ),
        "legal_status_and_lag_verification": single_line(
            f"截至 {plan.get('as_of') or '检索日'}，官方核验 {','.join(off_ids) or '无'}；待核/冲突 {','.join(unk_ids) or '无'}，二手转载仅作历史线索，不推断后续效力。"
        ),
        "licensing_red_yellow_green_degradation": single_line(
            f"绿源({','.join(green_srcs[:3]) or '无'})按授权展示，黄源({','.join(yellow_srcs[:3]) or '无'})限白名单字段，红源({','.join(red_srcs[:3]) or '无'})全文抑制并阻断筛选。"
        ),
        "conservation_and_non_fto_boundaries": single_line(
            f"四组守恒校验通过(原始 {cs['total_raw_records']}/实体 {cs['total_canonical_entities']}/专利 {cs['included_patents_count']}/登记 {len(legals)})；本检索不构成 FTO 结论或侵权判定。"
        ),
    }

    claims = [
        bind_to(dict(id=f"C{i}", category=cat, text=cat_texts.get(cat, CATEGORY_TEXT[cat])), pick_anchor(cat))
        for i, cat in enumerate(CATEGORIES, 1)
    ]

    answers = []
    for q in many(inv["workflow_items"]):
        k = q.get("id", q.get("item_id")) if isinstance(q, dict) else q
        qtext = (q.get("question", "") if isinstance(q, dict) else "").lower()
        if any(tok in qtext for tok in ("claim", "范围", "保护", "ocr")):
            a_src = pick_anchor("claim_versions_and_ocr_boundaries")
            ans_txt = cat_texts["claim_versions_and_ocr_boundaries"]
        elif any(tok in qtext for tok in ("license", "许可", "授权", "权限", "红", "黄")):
            a_src = pick_anchor("licensing_red_yellow_green_degradation")
            ans_txt = cat_texts["licensing_red_yellow_green_degradation"]
        elif any(tok in qtext for tok in ("topic", "主题", "检索", "文献", "论文")):
            a_src = pick_anchor("scope_and_dual_track_queries")
            ans_txt = cat_texts["scope_and_dual_track_queries"]
        elif any(tok in qtext for tok in ("family", "同族", "优先权")):
            a_src = pick_anchor("patent_normalization_and_family_口径")
            ans_txt = cat_texts["patent_normalization_and_family_口径"]
        else:
            a_src = pick_anchor("legal_status_and_lag_verification")
            ans_txt = single_line(
                f"已核 {','.join(off_ids) or '无'}、待核 {','.join(unk_ids) or '无'}；同族({fam_sample})及版本({cv_sample})均以观测快照为限，不推断现行效力。"
            )
        answers.append(bind_to(dict(item_id=str(k), text=ans_txt), a_src))

    review = [
        f"核验 {x['canonical_work_id']} 官方登记实时状态（当前 {x['legal_status']}）"
        for x in legals
        if x["official_verification_required"]
    ]
    if any(c.get("ocr_boundary_retained") for c in cvs):
        review.append("人工核对保留 WOmergedOCRboundary / 跨页断词的权利要求原文边界")
    if cs.get("red_blocked_unscreenable_count"):
        review.append(f"补齐红源({','.join(red_srcs[:3])})授权后重新执行主题筛选")
    if not review:
        review.append("复查同族扩展链与检索日后登记事件变更")

    unc = [
        f"检索止于 {plan.get('as_of') or '快照检索日'}，登记待核/冲突({','.join(unk_ids) or '无'})及检索日后事件未核实。",
        f"同族归并({fam_sample})仅据已观测链接，所见范围受限于观测链接，成员间权利要求各自独立。",
        f"红源全文抑制({len(red_srcs)}源/{cs['red_blocked_unscreenable_count']}条阻断)及黄源限字段({len(yellow_srcs)}源)导致部分文本未全量入筛。",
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
        "human_review_items": review[:6],
        "uncertainty": unc,
        "contract_values": {},
    }


def write_draft_scaffold(ctx):
    w = ctx.work_dir
    v = load(w / "verified_patent_results.json") if (w / "verified_patent_results.json").is_file() else {}
    plan = load(w / "plan_locked.json") if (w / "plan_locked.json").is_file() else {}
    rec_path = w / "reconciled_patent_search.json"
    if rec_path.is_file():
        body = snippet(load(rec_path)).rstrip("\n")
    else:
        skel = load(w / "payload_skeleton.json")
        body = "\n".join(f"[{c['id']}] {c['text']}" for c in skel["claims"])
    qs = plan.get("queries") or []
    q_lines = [
        f"- {q.get('query_id')}: 检索式 `{q.get('expression')}`；分类号={','.join(q.get('ipc_cpc_codes') or []) or '无'}；"
        f"申请人={','.join(q.get('assignee_terms') or []) or '无'}；引证={','.join(q.get('citation_seeds') or []) or '无'}"
        for q in qs
    ] or ["- 按输入查询完成双轨检索与去重筛选。"]
    fams = v.get("patent_family_summaries") or []
    f_lines = [
        f"- {x['canonical_work_id']} ({x.get('patent_number_norm','')}, {x.get('family_id')}/{x.get('family_type')}): "
        f"阶段 {x.get('stage_progression') or x.get('kind_code','')}，优先权 {','.join(x.get('priority_numbers') or []) or '无'}，"
        f"申请日 {x.get('filing_date') or '缺失'} / 授权日 {x.get('grant_date') or '未授权'}，状态 {x.get('legal_status')} [C2][C4]"
        for x in fams[:6]
    ] or ["- 本案无纳入专利同族。 [C2]"]
    cvs = v.get("claim_version_records") or []
    c_lines = [
        f"- {c['claim_version_id']}@{c['canonical_work_id']} ({c.get('patent_number_norm','')}, {c.get('kind_code','')}): "
        f"OCR边界={'保留' if c.get('ocr_boundary_retained') else '未见'}，锚点 {c['evidence_anchor']} [C3]"
        for c in cvs[:6]
    ] or ["- 本案未提取到来源定位的权利要求版本。 [C3]"]
    z_hits = v.get("zero_hit_queries") or []
    text = "\n".join([
        "### 检索与核验综合分析",
        "",
        "## 双轨检索式与筛选排序依据",
        *q_lines,
        f"- 零命中查询：{','.join(z_hits) or '无'}；专利与技术文献按查询命中、排除词、撤稿标记及授权级别分别筛除并排序。 [C1]",
        "",
        "## 号码规范化、优先权链与权利要求边界",
        *f_lines,
        *c_lines,
        "",
        "## 核心核验结论",
        body,
        "",
        "## 登记滞后、授权降级与非 FTO 边界",
        f"- 核验基准日 {plan.get('as_of') or '未知'}；二手聚合源仅作历史线索，不推断官方现行有效性；红源全文抑制且黄源限字段引用；本分析不构成 FTO 结论或侵权判定。 [C4][C5][C6]",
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
