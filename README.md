# 专利与技术文献检索 1.0

Python 3.10+，纯标准库即可离线运行，无安装步骤和联网依赖。默认模式可选用本机已有 PDF 文本工具，指定 --stdlib-only 可禁用。内部规则、字段映射和合成语料随包提供，许可见 LICENSE。使用者须另行确认案例来源和许可。

~~~sh
python3 -B examples/run_minimal_demo.py
python3 -B scripts/self_check.py --stdlib-only
~~~

## 操作

从包根设置 S，指定三个互不重叠的目录。工单提供 case_id、queries、workflow_items、output_contract。只读原件。以下命令分段运行，三个写作步骤参见 SKILL.md 和 examples/minimal_case_replay.json，正式案例需要独立作答。

~~~sh
export S="$PWD" I=/input W=/app/work O=/app/output
cd "$S/scripts"
python3 -B patent_corpus_inventory.py --input "$I" --case "$I/case.json" --work "$W" --output "$O"
python3 -B inspect_patent_corpus.py --work "$W" --licenses
# 根据清单、配置和 schema 在 W 写计划
P="$W/search_and_family_plan.json"
python3 -B patent_and_family_mapper.py --work "$W" --plan "$P"
python3 -B patent_query_and_dialect_auditor.py --work "$W" --plan "$P"
python3 -B legal_status_and_evidence_verifier.py --work "$W"
python3 -B legal_status_and_evidence_verifier.py --work "$W" --rollback-verify
# 根据核验结果写证据与答复
python3 -B patent_reconciler.py --work "$W" --payload "$W/patent_search_payload.json"
# 写 draft.md
python3 -B contract_compiler.py --case "$I/case.json" --work "$W" --output "$O" --draft-report "$W/draft.md" --append-missing-claims
python3 -B consistency_auditor.py --case "$I/case.json" --work "$W" --output "$O"
python3 -B -I "$O/repro_patent_search.py"
~~~

## 交付与复核

|文件|用途|
|---|---|
|result.json|保留 case_id，按契约裁剪，核验前为 partial|
|report.md|筛选理由、版本引句、局限及复核建议|
|patent_family_and_status_matrix.csv|每实体的号码、同族、登记与筛选结果|
|claim_versions_and_evidence_audit.csv|逐版定位、OCR 风险和换锚记录|
|tool_trace.json|按顺序复跑 replay_cmd，先在新 W 备好相同的计划、人工输入和草稿|
|final_reply_brief.md|紧凑终答及路径|
|family_and_license_snapshot.json|授权复算输入，按原许可留存|
|repro_patent_search.py|同目录独立计算核验结果摘要，核对 verified_patent_results.json|

绿源只按许可引用，黄源收窄字段，红源只保留受限标识与降级原因。W 包含内部原件，应隔离并按最短许可期清理，不对外发布。生成文件也须遵守授权。
登记缺口、零命中或受限源会保留 partial。退出 2 时查看 W 下 blocking_issues.json 或 gate_report.json。从受影响的最早阶段修复，外围文件恢复后可重签。
规则仅解析常见格式，扫描件不做 OCR，空密码以外的加密文件须另取合法副本。无实时登记接口，不保证全球覆盖或权利范围等同。优先核对来源字段、单位和原文语义。
