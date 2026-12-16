# 复核检索条件

专利以 TI/AB/CLM 组合术语，IPC/CPC、PA/AE 和 CTD/CTG 各组内任一匹配，非空组之间需同时满足。PRD/APD/PBD/GRD 分列日期。论文走 TI/AB/KW、SUBJ、AU/AFF、PY/IDAT 和 DOI/PMID/arXiv/reference[]，不对论文施加专利分类限制。字段映射是方言对照，本地布尔表达式使用词、引号、括号、NOT、AND、OR，不直接执行外部数据库语法。

每个匹配查询计一分，加命中的 inclusion_terms 和筛选字段值个数。降序排列，同分保留输入顺序。零命中可另设放宽引证的查询，保留首轮和修改原因。引证只作发现线索，排除项要说明命中词或缺失条件。

以工单 as_of 为基准，默认接受最近 30 天内、事件已生效且版本可核的相应局登记。此窗口为本地筛选规则。过旧、二手、历史公告只作观察，冲突并列待核。字段为 source、source_authority、register_version、retrieval_date、effective_date、legal_status。注册来源需与管辖局对应。未查在线库不得写实时有效。

|等级|可见范围|复核动作|
|---|---|---|
|green|按 allowed_display_fields，星号仅在全部获准时用|核查来源版本和查询日|
|yellow|逐字段列名，含要引用的 claim_text|核对 OCR 和二手滞后|
|red|字段数组为空，不导出正文|记录需登录或付费原因，停止访问|

留存与保密分别写 retention 和 confidentiality。库名应与清单一致。动态纠偏以 --review-overlay 指定 JSON 数组，每项选 record_id、claim_version_id 或 query_id，填 evidence_anchor、evidence_quote 和 rationale。只可引用同一来源授权正文或关联数据行。不可改法律判定。换锚后重跑核验、回滚、对账和签发。
