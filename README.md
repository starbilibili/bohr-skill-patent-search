# 专利与技术文献检索 1.0

Python 3.10+，纯标准库即可离线运行，无安装步骤和联网依赖。默认模式可选用本机已有 PDF 文本工具，指定 --stdlib-only 可禁用。内部规则、字段映射和合成语料随包提供，许可见 LICENSE。使用者须另行确认案例来源和许可。

~~~sh
python3 -B examples/run_minimal_demo.py
python3 -B scripts/self_check.py --stdlib-only
~~~

## 操作

从包根设置 S，指定三个互不重叠的目录。工单提供 case_id、queries、workflow_items、output_contract。只读原件。单入口 runner.py 状态机分段运行，进度存于 W/state.json，参见 SKILL.md；正式案例需要独立作答，examples/minimal_case_replay.json 仅作结构参考。

~~~sh
export S="$PWD" I=/input W=/app/work O=/app/output
python3 -B "$S/scripts/runner.py" bootstrap --work "$W" --input "$I" --output "$O"
python3 -B "$S/scripts/runner.py" inventory --work "$W"
python3 -B "$S/scripts/runner.py" inspect --work "$W" --licenses
python3 -B "$S/scripts/runner.py" plan --work "$W" --emit-skeleton
# 按本案核对 W/plan_skeleton.json 后锁定
python3 -B "$S/scripts/runner.py" plan --work "$W" --plan "$W/plan_skeleton.json"
python3 -B "$S/scripts/runner.py" execute --work "$W"
# 按核验结果改写 W/payload_skeleton.json 与 W/draft.md
python3 -B "$S/scripts/runner.py" reconcile --work "$W" --payload "$W/payload_skeleton.json"
python3 -B "$S/scripts/runner.py" compile --work "$W"
python3 -B "$S/scripts/runner.py" audit --work "$W"
python3 -B -I "$O/repro_patent_search.py"
~~~

也可一键运行 `python3 -B "$S/scripts/runner.py" run-auto --work "$W" --input "$I" --output "$O"`，或加 --resume-from 从指定步骤续跑。原分脚本 CLI 保持兼容，可逐步调用。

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
