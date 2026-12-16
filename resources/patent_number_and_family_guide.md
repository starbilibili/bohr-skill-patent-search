# 从文献到申请

先区分管辖局代码、号段和 Kind Code。将号码放入原始记录对应字段，保留原始资产。B2 是历史阶段信息，不能单独说明检索时点仍有效。A、A1、A2 表示本规则中的公开阶段，B、B1、B2、C、E 归授权阶段，U、U1、Y 和 S、D 分别标记实用新型与外观设计。实际含义须逐局复核。

|原始键|核对依据|
|---|---|
|publication_number / publication_date|公开文本与公开日|
|grant_number / grant_date|授权文本与授权日|
|application_number / filing_date|同局申请与提交日|
|priority_numbers / priority_date|主张的优先权集合及其日期|

记录缺失保持空值。一个申请的不同版本先按申请号连通，重复公告再按同阶段编号合并。简单同族要求非空且相同的优先权集合。若甲、乙都主张 P，丙主张 P 和 Q，则三者同属扩展连通分量，甲乙计入简单族，丙计入扩展独有。无边者为孤立申请。接续或分案用 continuation_of 或 divisional_of 指向原申请号。相同关键词没有连边效力。

对每版核对管辖局、具体号码、阶段、权利要求措辞和原文位置。跨页摘录必须覆盖两页，参考区不得作正文。保留 WOmergedOCRboundary，不将相邻拼接文字补入权利要求。observed_links_not_exhaustive 表示仅有本批次观察，claim_scope_non_equivalent 禁止跨版本套用范围。
