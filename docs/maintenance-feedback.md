# 从消费轨迹生成维护提案

`scripts/propose_maintenance.py` 是仓库中的离线审阅工具。它只读取明确传入的 JSON 文件，输出新目录中的 `proposals.json` 和 `proposals.md`，不调用 CLI、模型或网络，不扫描知识包，不同步索引，不改写知识和审核等级。无需安装 Python 第三方依赖；工具尚未加入发行二进制。

```sh
python scripts/propose_maintenance.py path/to/result.json --output target/maintenance-review-001
```

可以传入多个文件；输出目录必须不存在。输入支持评测报告的 `calls[].response`（CLI 2.0 响应）以及单个 Agent `result.json` 的 `trace[].stdout`。Agent 轨迹仅分析 `disclosed: true` 的记录，不读取最终答案、评分、预期答案或评测结果行。不会自动发现文件或收集用户轨迹。报告包含查询文字和引用，保存、分享时应按原轨迹的访问范围处理。

普通 `calls` 可为每条记录声明非空字符串 `episode`，表示同一任务的有序调用；没有该字段时，不根据相邻调用推断查询改写或补读。单个 Agent result 视为一个会话。不同输入文件不合并会话。相同输入文件拒绝重复导入，相同完整响应只计一次。

## 判定边界

| 信号 | 审阅提案 | 限制 |
| --- | --- | --- |
| 扫描、候选、结果、章节、片段、证据或关系受限，取消或截止时间超限 | `coverage_review` | 不推断知识缺口 |
| 正文/候选索引缺失、派生数据损坏或 revision 改变 | `index_review` | 与知识内容过期分开处理 |
| 同任务、同范围和快照，零命中后改写成功 | `query_vocabulary_review` | 仅提供用词候选，时序不证明同义或答案正确 |
| 相同查询切换策略后成功 | `retrieval_strategy_review` | 先检查检索方法 |
| 同范围、快照和策略至少两次完整零命中 | `repeated_empty_review` | 仍需检查词汇、过滤条件、目录摘要和源文件新鲜度 |
| 至少两个独立任务补读同哈希、generation 的未披露区间 | `excerpt_review` | 排除游标续页；补读不证明区间属于必要答案事实 |
| 条目显式过期或 deprecated | `stale_knowledge_review` | 不自动提升信任等级或改变生命周期 |
| 断链、非法目标诊断 | `broken_reference_review` | 不猜测或自动替换目标 |

“完整”要求响应成功、已知总数、无下一页、元数据及全文所需正文覆盖完整，且没有不可用包或相关索引/预算诊断。缓存时间不能证明当前源文件是否变化；零命中不能证明知识不存在。

每项提案保留输入文件 SHA-256、JSON Pointer、规范化响应 SHA-256、可用的包 revision/index generation 和匹配文档引用、哈希及 generation。搜索卡片的规范概念 ID 原样保留；读取记录使用返回的 `concept_id` 或 `path` 确定身份，避免混淆 `note.md` 与 `note.md.md`。这些信息用于定位所提供的记录，不是输入真实性或当前源文件新鲜度的证明。Markdown 只展示固定建议与证据位置；查询原文留在 JSON，不作为待执行指令。

输入上限为单文件 16 MiB、合计 64 MiB、10,000 条已披露事件，超限拒绝；报告最多 100 项提案，每项最多 8 条证据，分别披露省略数。证据中的包快照最多 16 个，匹配文档最多 8 个，查询文字最多 512 字符；完整内容由原记录指针追溯。

## 审阅与验证

1. 依据输入哈希和指针复核记录，明确过滤范围、扫描限制和索引状态。
2. 对照对应版本原文确认用词、目录摘要、缺失条件、来源及断链；需要最新内容时由维护者明确同步后重新检索。
3. 将确认的最小修改放入可审阅变更，保留来源与既有审核等级；本工具没有自动应用入口。
4. 使用独立问题集、同一二进制和检索预算比较修改前后表现，同时检查无答案负例及披露量。评分答案不得进入提案生成输入。

```sh
python scripts/check_maintenance.py
python scripts/evaluate_maintenance.py target/release/okf
python scripts/propose_maintenance.py target/verification/maintenance-discovery.json --output target/maintenance-review-002
```

Windows 二进制名加 `.exe`。评测依赖与仓库其他验收相同的 `jsonschema`。交付检查会执行上述前两个脚本，并归档 `maintenance-evaluation.json` 与独立的 `maintenance-discovery.json`。

合成回归仅在临时知识包中模拟人工确认两条用词提案，修改内容由发现阶段的查询推导；生成器看不到后续测试问题及评分标签。独立测试含四个正例、两个负例，固定扫描及输出预算，校验原文哈希和 snippet 字节。验收要求正例逐题不退化、总体 Recall@5 提升、负例保持零命中。报告同时记录披露字节成本、二进制与夹具哈希、完整调用和修改前后哈希；具体数值以对应运行报告为准。这是机制回归，不是真实业务或模型答案质量评测，也不是对生产知识库的自动维护。
