---
name: patent-and-tech-literature-search
description: 专利与技术文献检索。Patent search, kind code, patent family, IPC/CPC, legal status, claim chart, priority chain, license grading, technical literature. 号码规范、同族归并、权利要求对比、双轨检索、登记核验、授权降级、OCR边界。不提供FTO或侵权判定。
---

# 专利与技术文献检索

只读 /input，只用本案授权材料。
单入口 runner.py 状态机，
每块自举 S/I/W/O。
单回合 <= 3200 字符，
终答 <= 400 token。
预算 64 req / 900s，
失败按 fix_hint 一次修完。
禁探 --help、禁读源码、
禁裸 cat、禁跨块 cd。

## 阶段一：run-auto 初算
~~~sh
S="${S:-/skills/weekly-skill}" I="${I:-/input}" W="${W:-/app/work}" O="${O:-/app/output}"; export S I W O
python3 -B "$S/scripts/runner.py" run-auto --work "$W" --input "$I" --output "$O"
~~~
缺外部依赖加 `--stdlib-only`。
run-auto 自动完成盘点、审计、
同族映射、登记核验、回滚复算、
初版编译与 8 门禁签发。
**严禁止步于初版骨架**：
必须进入阶段二深读原件并精修。

## 阶段二：有界深读原件
~~~sh
S="${S:-/skills/weekly-skill}" I="${I:-/input}" W="${W:-/app/work}" O="${O:-/app/output}"; export S I W O
python3 -B "$S/scripts/runner.py" inspect --work "$W" --task --case
python3 -B "$S/scripts/runner.py" inspect --work "$W" --families --claims --legal
~~~
用 `--doc <asset_id>`、
`--record <raw_id>`、`--tables`、
`--ref-graph` 翻页核查首页 INID、
权利要求书与对比论文。
翻页 `--offset/--cursor/--limit`（<=50），
`--max-chars`（<=3200）。

## 阶段三：专利与文献方法论

### 1. 号码、优先权链与路径
- 区分公开号 A/A1/A2、
  授权号 B/B1/B2/E/P2、
  申请号（阶段归一）与
  优先权号（链接依据）。
- 隔离优先权日、申请日、
  公开日与授权日四类日期。
- 追踪 (30)/(62) 分案、接续及
  PCT 国家阶段进入路径。
- 简单族要求非空优先权一致，
  扩展族含共享优先权或接续链。
- 仅关键词相同严禁合并同族，
  明示仅据观测不主张穷尽。

### 2. 权利要求对比与 OCR 边界
- 提取权利要求 1 核心特征及
  从属权利要求限定。
- 对比同族成员范围差异
  （如宽范围 WO vs 窄范围 US/EP），
  严禁视不同成员范围等同。
- 核对跨页断词、表格与
  `WOmergedOCRboundary` 缺字，
  保留 `claim_version_id` 与锚点。

### 3. 双轨检索与排除审计
- 专利轨组合关键词、IPC/CPC 前缀、
  申请人与引证种子。
- 论文轨核对 DOI、摘要方法、
  样本范围、统计显著性
  （`p` 值与 `non-significant`）及
  撤稿标记 `isWithdrawn`。
- 记录零命中与排除理由
  （超范围、撤稿、红源阻断），
  确保结果可按检索式复跑。

### 4. 法律状态与滞后推理
- 仅采信官方登记库，
  标注 `register_version`、
  `retrieval_date`、`effective_date`。
- 二手聚合源与历史缓存仅作线索；
  无当前官方登记时标
  `unknown_current_register_unavailable`
  或 `conflicting_status_sources`。
- 量化检索日与基准日 `as_of` 滞后，
  说明期末放弃声明或撤回影响，
  严禁推断现行有效性。

### 5. 授权边界与非 FTO 情报
- 绿源按授权引用；
  黄源限白名单字段并抑制全文。
- 红源（登录/付费墙）阻断筛选，
  零展示受限库原文。
- 严守非 FTO、非侵权、非撰写、
  非专利律师红线，输出研发情报
  与人工复核优先级清单。

## 阶段四：精修对账与重签
~~~sh
S="${S:-/skills/weekly-skill}" I="${I:-/input}" W="${W:-/app/work}" O="${O:-/app/output}"; export S I W O
python3 -B "$S/scripts/runner.py" reconcile --work "$W" --payload "$W/payload_refined.json"
python3 -B "$S/scripts/runner.py" compile --work "$W" --draft-report "$W/draft.md"
python3 -B "$S/scripts/runner.py" audit --work "$W"
python3 -B "$S/scripts/runner.py" inspect --work "$W" --brief
~~~
或 `runner.py run-auto --work "$W" --resume-from reconcile --payload "$W/payload_refined.json"`。

**精修硬规范**：
- `claims`（C1..C6）覆盖 6 类，
  **按类绑定各自匹配锚点**
  （C3 绑权利要求版本锚点、
  C4 绑官方登记或状态锚点，
  禁 6 条全绑同一锚点）。
- `claims` 与 `workflow_responses`
  须含真实专利号、日期、状态或数值
  （单行无换行），禁留套话。
- `uncertainty` 详列滞后天数、
  待核 ID、同族及 OCR/红源缺口。
- `$W/draft.md` 展开定制分析：
  检索式逻辑、权利要求对比、
  优先权链、状态滞后推理、
  文献对比与复核，回指 `[C1]`..`[C6]`。
- 纠偏写 `review_overlay.json`，
  加 `--review-overlay` 重跑 `execute`。
- 终答输出 `$O/final_reply_brief.md`
  实质结论与 8 个交付路径（<=400 token）。

## 调试与断点恢复
- 重跑规划：`runner.py plan --work "$W" --plan "$W/plan.json"`
- 断点续跑：`runner.py run-auto --work "$W" --resume-from execute`
- 回滚复算：`runner.py execute --work "$W" --rollback-verify`
- 字段映射：`runner.py compile --work "$W" --projection '{"k":"$.summary"}'`
- 异常排障：`runner.py status --work "$W"`，
  读 `$W/gate_report.json`；
  退出 2 按全部 `fix_hint` 修复重签，
  内容改动从源重跑。

## 口径与异常速查
- **字段**：公开 A/A1/A2；
  授权 B/B1/B2/E；申请归一；优先权链接。
- **四组守恒**：
  1) 原始 = 规范 + 合并 + 损坏
  2) 规范 = 专利 + 论文 + 排除 + 阻断
  3) 专利 = 简单族 + 扩展独有 + 孤立
  4) 登记 = 已核 + 未知 + 冲突（另核三色）
- **无当前登记 / 二手冒充**：
  标未知，仅列历史线索。
- **登录 / 付费墙**：定级 `red`，
  阻断入筛与原文，披露于 `uncertainty`。
- **黄源 / WO 合并缺字**：
  限字段引用，保留 `WOmergedOCRboundary`。
- **仅关键词相同**：拆族；
  **A1/B2 混用**：回查 INID 原字段。
- **References 假标题 / 跨页**：
  隔离参考区，核跨页权利要求块。
- **replay mismatch**：
  排查私有路径与规则漂移后重签。

## 合规红线
不负责专利撰写、侵权判定、
FTO 结论、专利价值评估；
不替代专利律师；
不绕过付费墙或展示受限原文。
