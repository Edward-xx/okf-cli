# 验证与评测

本文供测试与维护者执行回归、复现兼容性和性能评测，了解验收边界。功能边界见 [实现状态](architecture.md#实现状态)，参数和错误语义见 [CLI 参考](cli-contract.md)。配置了工作流不等于当前改动已通过远端验收。

- [回归入口](#验证入口)与[验收边界](#自动化与验收边界)
- [上游兼容检查](#上游兼容检查)
- [性能基线](#性能基线与兼容语料)
- [检索任务评测](#检索任务评测)与[维护反馈回归](#维护反馈回归)
- [Agent 答案质量协议](#agent-cli-消费评测协议)

## 验证入口

v0.3 兼容实现对照的上游规范固定于 `527e81aff55992be21507e97004286789126f88c`。`cargo test -p okf-core --test compatibility` 覆盖分类、版本矩阵、回退边界、日期、Actor 和计算章节；`cargo test -p okf-cli --test cli v03_` 使用固定计算语料检查实时验证、索引、离线关系、非概念遮蔽和替代循环。原有 v0.2 固定语料保留，空值和纯日期的预期结果按 v0.3 消费规则更新。

进一步实际测试使用 `python scripts/check_v03.py target/release/okf.exe --report target/verification/v03-cli.json`（已纳入交付入口）。它在隔离项目中创建文件系统和真实 Git 知识包，核对原文／哈希、版本矩阵、实时与索引结果、离线图、目录库存变化与损坏、来源描述、普通 Markdown 锚点、计算标题和路径大小写。报告保留每次 CLI 的参数、退出码、完整 JSON 响应及二进制 SHA-256，可复查实际执行结果。

格式与路径规则统一见 [兼容矩阵](cli-contract.md#版本兼容矩阵)。

在仓库根目录执行基础检查：

```sh
cargo fmt --all -- --check
cargo test --workspace --all-targets --locked
cargo test --workspace --all-targets --release --locked
cargo clippy --workspace --all-targets --locked -- -D warnings
```

交付检查使用实际构建的二进制；Windows 将路径改为 `target/release/okf.exe`：

```sh
python -m pip install -r scripts/requirements-test.txt
cargo build --release --locked -p okf-cli
python scripts/check_release_assembly.py
python scripts/check_official_corpus_runner.py
python scripts/check_delivery.py target/release/okf
python scripts/evaluate_candidates.py target/verification/candidates.json
```

Git 测试需要 Git 和 Git LFS；HTTPS 脚本使用本地 TLS 服务。交付验收不访问公网，Python 仅为开发依赖。打包与解压验证会生成 `target/dist` 和 `target/verification` 产物。发行 tag 检查见 [本地发行验收](releases.md#本地发行验收)。

搜索模式变更应同时验证默认与显式 auto 等价、metadata 无索引可用、缺少包范围、参数互斥、离线读取和跨模式游标。上述 CLI 集成测试与 `check_topic.py` 覆盖这些边界；元数据评测必须显式传入 `--strategy metadata`，避免默认值变化污染对照。自建测试场景应同时隔离 `OKF_HOME` 和项目配置发现边界，不能只设置运行目录后在现有项目中新增测试绑定。

HTTPS 失败场景的子进程等待上限为 45 秒，覆盖 CLI 默认 30 秒请求期限及进程清理；显式 500 毫秒期限仍独立断言在 10 秒内完成。单次超时需保留日志并复核，不能直接判为检索回归或仅通过重试忽略。

| 维度 | 验证入口 | 可以证明的范围 |
| --- | --- | --- |
| 核心与 CLI 行为 | Rust workspace 测试 | 解析、诊断、预算、排序、分页及故障回归 |
| 审核时序 | `cargo test -p okf-core --test verification`、`cargo test -p okf-cli --test cli current_verification` | 时间边界、无效字段、混合事件，以及实时、索引、候选和离线筛选的一致性 |
| 响应契约 | `scripts/check_schema.py`（包含 `check_search_schema.py`） | 元数据搜索、全文搜索与正文上下文的卡片、来源、索引版本和片段结构；覆盖空结果、部分结果、候选策略及多包，另核对实际片段的原文字节、哈希与 generation；包含隔离的合成反例，不代表每个业务字段均有完整 Schema |
| 索引与目录范围 | `scripts/check_index.py`、`scripts/check_scope.py` | 正文及候选/词法派生完整性、部分覆盖、修复、离线读取与目录范围隔离 |
| 词法检索与片段 | `scripts/check_lexical_workflow.py`、`evaluate_lexical.py`、`evaluate_lexical_index.py`、`check_excerpt_evaluation.py`、`evaluate_excerpts.py` | 检索恢复、扫描/派生路径一致性、必要事实与补充来源、原文字节及披露成本 |
| 统一主题入口 | `scripts/check_topic.py`、`check_topic_adversarial.py`、`evaluate_topic.py` | 参数互斥、可并存的恢复状态、版本分页、证据预算、独立 Agent 权限和盲测准备；离线派生回退、跨后端分页及大小写分词边界；相同预算下与固定词法基线比较，不能代表模型答案效果 |
| 关系与生态 | `scripts/check_relations.py`、`check_ecosystem.py` | 出向一跳、共享预算、固定上游样例和扩展消费边界 |
| 维护反馈 | `scripts/check_maintenance.py`、`evaluate_maintenance.py` | 诊断分类、文档身份、轨迹隔离及独立合成前后回归 |
| 候选检索 | `scripts/evaluate_index_candidates.py`、`evaluate_budget_strategies.py` | 完整结果一致性、有限预算召回与来源覆盖、损坏、兼容和重同步 |
| Git 传输与缓存 | `scripts/check_git_https.py`、`scripts/check_git_integrity.py` | 本地真实 HTTPS 传输、凭据隔离、失败恢复、子模块和 LFS 完整性 |
| 检索与消费 | `scripts/evaluate.py`、`evaluate_multi_bundle.py`、`evaluate_budgets.py`、`evaluate_consumption.py` | 固定任务证据、覆盖和调用轨迹；不测量模型答案质量 |
| Agent 评测准备 | `scripts/check_agent_preparation.py` | 隔离项目、盲测任务和拒绝覆盖；不调用模型 |
| Agent 评测宿主 | `scripts/check_agent_evaluation.py` | 真实 CLI 与模拟适配器检查策略、证据、预算、评分及归档；不调用模型 |
| 指引配对比较 | `scripts/check_topic_comparison.py` | 配置与执行文件一致性、评分哈希、事实与引用门槛；逐对退步不能由其他任务的改善抵消 |
| Codex 适配器 | `scripts/check_codex_adapter.py` | 当前请求与历史上下文分离、工具内伪造角色隔离、动作 Schema、证据与预算；不调用 Codex |
| 进程隔离 | `scripts/check_agent_process.py` | 共享截止时间、子进程及后代终止；使用短时限，检查失败时保留运行负载和复验结果 |
| 上游与发行 | `scripts/check_upstream.py`、`check_upstream_tests.py`、`check_package.py`、`verify_package.py` | 固定语料、监测与下载回归、打包拒绝条件、解压包独立运行及语料验收 |

表中 Python 入口由 [交付脚本](../scripts/check_delivery.py) 组织。性能与大规模检索是另行执行的测量，见 [性能基线](#性能基线与兼容语料) 和 [检索评测](#检索任务评测)；在线上游差异检查见 [兼容检查](#上游兼容检查)，不属于默认离线验收。

## 自动化与验收边界

[CI](../.github/workflows/ci.yml) 和 [打包工作流](../.github/workflows/package.yml) 定义跨平台检查及产物上传。当前工作区是否通过，以对应提交的实际运行结果为准。升级回退由 `scripts/check_upgrade.py` 对指定的前后两个二进制单独验证；不能用一次旧版本对照证明任意版本兼容。

真实 SSH 服务、最低系统版本、真实 Agent 答案评分均需要独立环境或执行协议；现有本地 HTTPS、runner 测试和任务准备不能替代这些验收。

报告应记录源码提交及工作区状态、平台、构建类型、命令、结果与未覆盖范围；未提交改动附文件哈希清单。修复后保留初次失败和复测记录，实际测试及打包报告应对应最终二进制 SHA-256。日志、报告、评分、轨迹和归档统一输出到 `target/verification/`，使用后清理，不写入文档目录或提交到 Git。需要共享的证据随对应 CI 运行或 Release 附件保存，并注明保留期限；长期文档只保留方法、契约和必要的兼容说明。

发布前还需确认对应提交的三平台 CI、上游监测托管触发和产物上传。模型质量结论需要固定模型与构建来源、独立人工复核及可复核的归档。

## 上游兼容检查

生态回归使用 `python scripts/check_ecosystem.py target/release/okf.exe`，覆盖两个固定提交的上游样例与独立的合成边界样例；不安装 kcmd、Compiler 或访问云服务。消费能力、许可、样例身份和产品版本差异见 [生态兼容矩阵](ecosystem-compatibility.md)。报告为 `target/verification/ecosystem.json`，已接入交付检查。更新固定语料时，`fetch-fixtures.py` 同时保留清单中的 `references` 和许可证；下载内容须通过 Git blob 身份检查，普通验证不自动改写基线。

### 官方完整语料验收

`scripts/check_official_corpus.py` 使用现有 CLI 二进制和官方仓库 checkout，隔离验证校验、浏览、原文字节与哈希、分页、搜索、同步及离线索引读取，不调用模型。需要 Python 3.11+ 和 Git；Git 不在 PATH 时可设置 `OKF_GIT`。目前支持 `ga4`、`stackoverflow`、`crypto_bitcoin` 和 `acme_retail`，未知目录会明确失败，可用 `--bundles` 选择支持的目录。空选择、拼错名称和没有 Markdown 文档均不会算作通过。

先将官方仓库 checkout 到要验证的固定提交，再运行（输出目录必须尚不存在）：

```sh
git -C /path/to/open-knowledge-format checkout --detach <commit-sha>
python scripts/check_official_corpus.py target/release/okf /path/to/open-knowledge-format target/verification/official-fs --as-of 2026-10-28T00:00:00Z
python scripts/check_official_corpus.py target/release/okf /path/to/open-knowledge-format target/verification/official-git --git-url https://github.com/open-knowledge-format/open-knowledge-format.git --ref <commit-sha> --bundles ga4
```

Windows 使用 `target/release/okf.exe`。本地目录模式复制语料到临时工作区；Git 模式会访问指定远端，要求解析后的提交与 checkout HEAD 一致，并模拟刷新失败和 Git 不可用。只在临时副本中操作，结束时核对源语料哈希。

`--as-of` 默认固定为 `2026-10-28T00:00:00Z`，用于可复现的时效性判定；`--timeout-ms` 指定普通 CLI 调用预算，Git 注册、刷新和故障模拟使用各自的固定预算。报告记录二进制哈希、语料哈希和上游提交。输出目录创建后，执行异常也会写入 `report.json` 并返回非零状态；`trace.jsonl` 保存已尝试的 CLI 调用、原始输出和解析结果，超时保留可获取的部分输出。参数解析或输出目录创建失败发生在报告初始化前，不生成报告。

Git 模式从指定提交的 Git blob 读取预期 Markdown 字节，不使用 checkout 经 `core.autocrlf` 等过滤后的文件字节；各包的 `expected_document_hashes` 记录实际用于比对的哈希。文件系统模式仍以工作区文件原字节为准。两种模式都检查源 checkout 未被测试修改。

完整语料验收手动执行，不依赖公网的失败处理回归通过 `python scripts/check_official_corpus_runner.py` 运行，并纳入 CI。

### 固定基线与上游差异

`fixtures/upstream/manifest.json` 是下载与检查共用的来源配置，记录仓库、不可变提交、规范路径、样例目录、许可证和文件 SHA-256。`google` 保留旧提交作为历史回归快照（`track: false`），不再检查旧仓库 HEAD。`official` 跟踪新官方仓库，初始固定提交与 [兼容矩阵](cli-contract.md#版本兼容矩阵) 一致：`527e81aff55992be21507e97004286789126f88c`，保存 v0.3 `SPEC.md`、Acme Retail 的 17 份 Markdown 和许可证。`skills`、`ruby` 继续监测，并保存各自固定版本的规范。常规交付仅验证本地哈希；在线监测不会修改基线。

```sh
python scripts/check_upstream.py target/verification/upstream-local.json
python scripts/check_upstream.py target/verification/upstream.json --online
```

| 状态 | 含义 | 退出码 |
| --- | --- | --- |
| `local_verified` | 本地快照哈希正确，未检查远端 | 0 |
| `unchanged` | 所配置范围内没有变化，不是兼容性认证 | 0 |
| `review_required` | 规范、样例或预期布局变化，等待人工审查 | 2 |
| `check_failed` | 网络、树截断、数据或本地完整性错误，检查未完整完成 | 1 |

每个来源独立报告；汇总优先级为检查失败、待审查、无变化、本地验证。历史快照的跳过不会覆盖其他来源的检查状态。报告包含 JSON 与同名 Markdown，列出固定提交、解析一次后的 HEAD、比较链接、规范变化、样例增删改及变化前后的 Git blob 哈希。完整 tree 中缺失规范或整个样例目录属于布局待审查；树截断不能据此判断布局或无变化，属于检查失败。网络失败保留其他来源已完成的结果。

输出路径必须使用 `.json` 扩展名，避免摘要覆盖 JSON。活跃来源的本地 manifest 必须同时列出规范及代表性样例；缺项、重复源路径、异常 tree 结构或 HTTP 响应中断均明确报告失败。

监测范围是配置中的规范文件及一个代表性样例目录下的 Markdown；不宣称覆盖所有上游样例、非 Markdown 资产或自动证明格式兼容。目录内部文件移动表现为新增与删除。下载器另行保存许可证，监测不执行上游代码。

GitHub 的 `Upstream compatibility report` 每周一 03:23 UTC 定时执行，也可手动触发。待审查和检查失败均令独立监测任务失败，以工作流失败状态告警；摘要及 JSON/Markdown 差异产物在失败时仍尝试上传。该联网任务不是普通 PR 的离线兼容门槛。API 支持 `GH_TOKEN`，工作流只授予 `contents: read`。

发现差异后，按以下顺序处理：

1. 查看报告的比较链接、规范变化、样例变化及布局缺失；网络或截断错误先恢复完整检查。区分格式要求、样例内容与工具策略，记录接受或保留差异的理由。
2. 将影响消费行为的有效、无效及未知扩展案例加入回归；运行相关 CLI 兼容测试。无语义影响的变化也需要明确审查记录。
3. 人工确认完整提交后执行 `python scripts/fetch-fixtures.py --source official --commit <40位提交SHA>`。下载器不解析 HEAD；省略 `--commit` 只重新下载该来源当前固定提交。它校验 Git blob 哈希，全部下载成功后才写入文件和 manifest。旧 `google` 快照禁止推进提交。
4. 检查 PR 中的 manifest、规范及样例差异，并人工删除新 manifest 已不引用的过时文件。同步更新 [版本兼容矩阵](cli-contract.md#版本兼容矩阵)、架构规范链接和变更记录；执行相关回归及交付验收后再合入。下载基线本身不表示兼容审查完成。

`python scripts/check_upstream_tests.py` 集中覆盖迁移、规范与样例变化、布局缺失、树截断、网络失败、部分结果保留、本地损坏、退出码和报告生成；该离线入口也纳入交付检查。

## 性能基线与兼容语料

固定语料及其来源、提交和哈希见 [manifest](../fixtures/upstream/manifest.json)。原始许可证与 NOTICE 随语料保留，`.gitattributes` 禁止 Git 改写其换行；这些文件是回归输入，不是运行产物。

```sh
cargo run --release --locked -p okf-adapters --example baseline -- fixtures/upstream
```

分别测量空观测缓存、预热观测缓存和已同步正文索引。`file_reads`、`read_bytes` 只统计知识包适配器 I/O，索引查询仍访问 SQLite。记录构建、平台、语料和缓存条件；查询语义与召回不同的耗时不能直接作为加速比，CI 不使用机器相关的时间阈值。

### 索引读取对照

`scripts/compare_index.py BEFORE AFTER OUTPUT.json` 对比两个已构建的二进制，在同一个含 1000 份文档、32026000 字节原文的索引上各执行三轮，校验统计、原文、generation 和命中片段一致。限量检索只评估 10 份概念，用于检查无关正文的加载成本。

## 检索任务评测

`fixtures/evaluation/tasks.json` 固定八份文档与十个任务，覆盖中文、英文、代码符号、Unicode 大小写展开、跨文档证据、代码块、章节边界及无答案查询。每个正例给出预期文件和证据文本；脚本校验返回片段的原文字节范围与文件哈希。

```sh
python -m pip install -r scripts/requirements-test.txt
python scripts/evaluate.py target/release/okf target/verification/retrieval.json
python scripts/evaluate.py target/release/okf target/verification/retrieval-1000.json --scale 1000
```

Windows 使用 `target/release/okf.exe`。`--scale` 可加入 0–10000 份约 1 KiB 的无关文档，不修改任务文件。生成语料、绑定和索引都位于独立临时目录。

三种消费方式使用相同查询、前五项结果、16 KiB 条目预算与 100000 扫描预算：元数据搜索后逐文件读取、全文片段、正文上下文。统计指标为：

- 正例任务的 Recall@5 与实际披露文本中的证据召回率；无答案任务单独统计正确率。
- 每任务 CLI 调用次数与披露字节。元数据流程计入后续读取，索引流程直接使用片段；披露字节沿用条目预算口径，包含卡片和定位字段。
- 总调用延迟，包含进程启动；CLI RSS 每 2 ms 采样，记录各调用中的最大值。短暂内存峰值可能被漏采，不将采样值视为严格内存上限。

当前任务集要求全文与上下文模式完整命中预期证据，并验证全部返回引用。CI 检查这些确定性条件，不以机器相关的延迟和内存阈值判定通过。

规模测试使用 `--modes full_text context`；默认运行仍包含元数据检索。报告的 `preparation` 保存同步、索引统计与单文档读取的耗时和 RSS。每个 CLI 调用均新建进程，操作系统文件缓存未清空，数据不代表冷磁盘性能。

```sh
python scripts/evaluate.py target/release/okf target/verification/retrieval-10000.json --scale 10000 --modes full_text context
```

这些任务由人工定义证据，不调用模型，也不评判自然语言答案。它们验证固定任务上的检索与引用机制；真实模型结果另见 [答案质量评测](#agent-cli-消费评测协议)。

### 片段必要事实基线

`fixtures/evaluation/excerpts.json` 固定 11 份合成文档和 9 个任务，覆盖开头泛化命中、末尾关键事实、跨章节例外、仅元数据命中、长中文、窗口外脚注、frontmatter 来源、BOM/CRLF/Unicode 与标识符、多文档事实以及当前和废弃知识。每个必要事实同时标注文本、原文件路径和 UTF-8 字节范围；初始覆盖基线对应 `021f541` 的首次命中窗口策略。

```sh
python scripts/check_excerpt_evaluation.py
python scripts/evaluate_excerpts.py target/release/okf target/verification/excerpts.json --require-no-regression
python scripts/evaluate_excerpts.py target/release/okf target/verification/evidence.json --evidence --require-no-regression
```

Windows 使用 `target/release/okf.exe`。上述检查已接入交付入口，CI 保存 `excerpts.json` 与 `evidence.json`。每个任务分别执行词法 search 和 context，使用相同的前五项、16 KiB 条目预算和 1000 概念扫描上限；同步后移走源目录，验证离线原文、哈希、generation 和 JSON Schema。完整文档召回与必要事实覆盖分别报告，后者只计披露的原文范围，不把卡片元数据或查询词出现视为事实已披露。片段有间隙时不跨间隙拼接事实，连续读取分页可共同覆盖一个事实。

报告保留逐任务已覆盖和缺失事实、片段文本字节、实际条目预算用量及完整 CLI 调用轨迹，并记录二进制、数据集哈希、构建信息、平台和预算。`--require-no-regression` 要求文档召回完整且不丢失初始基线已经覆盖的事实，允许改善；未覆盖事实始终保留在报告中，不能通过降低基线掩盖退化。该门槛不表示所有任务证据已完整。

对仍缺少事实的文档，评测器按路径排序，从文件开头用每次 4096 字节的 `read --indexed --generation` 一直读取到 EOF，记录实际补读调用数和文本字节，并检查所有事实可恢复。该流程利用参考标注选择补读文档，是固定恢复成本对照，不代表 Agent 能自主发现缺口，也不是最佳补读策略。来源和生命周期原文也计入标注；缺少这些原文不意味着响应卡片未提供对应元数据。

可选 `--evidence` 对照在相同查询、语料和 16 KiB 输出预算下计入补充片段。报告分别记录主 snippet 字节与全部披露文本字节，逐片段校验哈希、generation、原文字节、无重叠和文档文本预算；完整序列化条目成本仍计入输出预算。两份报告及逐任务缺失事实都保留，不能仅比较补读次数而忽略首次披露成本。新增 CLI 回归覆盖小预算恢复、策略切换拒绝、多包 generation、快照变化、未解析脚注与来源超限；Schema 拒绝缺失定位或虚报来源完整，Agent 引用审计保持片段独立并拒绝跨间隙引用。

此基线不调用模型，不访问来源 URL，不设置机器相关性能门槛。单次调用耗时仅用于诊断；BM25 的 P50/P95、内存、索引空间及同步成本应通过独立的重复性能测量报告，不能从这些小任务推断生产性能。

### 一跳关系上下文

验收：`python scripts/check_relations.py target/release/okf`（Windows 使用 `.exe`）。28 次 CLI 调用覆盖严格正文与词法模式、单包及多包、目录外定义、依据与替代概念、共享字节预算和离线查询；逐项核对根结果不变、原文范围、关系来源哈希、独立 generation，以及不解释 `x-kc-*`、不跟随第二跳。报告为 `target/verification/relations.json`，已接入交付检查。另由 Rust 回归验证自引用和循环去重、断链、引用上限、分页指纹、直接结果优先、库存预算在加载前生效及扩展期间 generation 变化。这里只验证确定性上下文披露，不宣称模型回答质量提高。

### 持久化 BM25

与默认扫描的一致性检查：

```sh
python scripts/evaluate_lexical_index.py target/release/okf target/verification/lexical-index.json
```

该检查已接入交付验收：固定评估时间，在同一快照上对照搜索与 context、中文和标识符、无命中、多包、目录、筛选、扫描预算及 `--evidence`，逐项比较分数、顺序、原文证据、诊断和字节预算。另检查极小预算恢复、完整分页、离线查询、不同包混用回退与派生路径，以及同 generation 重建后的游标连续性。Rust 存储测试补充原文与派生数据的事务回滚、未知版本、超限、触发器失效和重新分词校验。

性能测量独立于 CI 正确性门槛，Windows 使用 `.exe`：

```sh
python scripts/evaluate_lexical_index.py target/release/okf target/verification/lexical-index-performance.json --benchmark --baseline path/to/pre-index-okf --repeats 7
```

性能语料为 1000 和 5000 篇合成概念，分别测量约 1% 命中、全命中和无命中查询。每组交替运行扫描与派生路径 7 次，报告包含进程启动的 P50/P95、采样 RSS 和原始样本；预热的一致性对照不计入样本。同步成本是每个语料上旧二进制首次同步、新二进制重建各一次，磁盘统计包含 SQLite 及其 sidecar，不能解释为稳定分位数。报告记录二进制哈希与平台；未传 `--baseline` 时两次同步都用当前二进制，不能据此声称新增同步成本。真实语料的命中率、正文长度与分词数量不同，应在目标工作负载复测。

### 跨知识包对比

`fixtures/evaluation/multi-bundle.json` 固定四个知识包、五个任务，覆盖同名概念的冲突证据、不同包的相同正文、已过期内容、审核层级和缺失索引。固定评估时间，正文同步后移走源目录，验证离线片段、哈希、字节范围及每个包独立的 generation。

```sh
python scripts/evaluate_multi_bundle.py target/release/okf target/verification/multi-bundle.json
```

每个任务分别运行逐包调用和一次多包查询，全文与正文上下文各五个任务，共 20 个任务/模式/策略组合。校验两种策略返回相同证据、来源、哈希、字节范围与 generation；缺失索引单独记录，零命中不代表全库没有答案。报告包括调用数、披露字节、延迟与采样 RSS。逐包策略每次调用的预算独立，多包策略整次请求共享预算，报告明确标注这一差异；该小语料比较不证明紧预算下两者召回相同。

### 有限预算与不均衡知识包

`scripts/evaluate_budgets.py BINARY OUTPUT.json` 生成 60、8、3 份文档的三个包并在同步后移走源目录。四个任务覆盖路径末尾证据、筛选后的稀疏证据、重复正文的来源竞争和无答案查询。两种检索模式组合扫描预算 1/3/10/100、结果上限 1/5、字节预算 512/4096，共 128 个场景，并逐一反转包选择顺序检查确定性。

完整扫描基线必须找到全部预期证据。有限预算只要求预算、版本、哈希、原文字节和覆盖声明正确，召回损失作为测量结果记录；未完成扫描的零命中不能认定无答案。报告包括证据召回、来源覆盖、披露量、扫描量、耗时和采样 RSS，CI 保存为 `budgets.json`。

### 目录范围与候选索引实验

生产 CLI 的 `--dir` 先缩小目录范围，再分配索引扫描份额。`check_scope.py` 验证四种查询模式、目录边界、Unicode 与字面通配符、多包份额、离线读取及范围外损坏隔离。范围内零命中不能证明包内其他目录没有证据。

```sh
python scripts/evaluate_candidates.py target/verification/candidates.json --scale 1000
```

候选实验使用独立临时 SQLite 数据库，保存原文、哈希、归一化文本、标签列与字符三元组倒排表，不修改生产 `content.sqlite`。24 个案例覆盖末尾证据、子串、代码符号、版本号、中文、Unicode 小写展开、短词和无命中；完整检查必须与直接子串扫描一致。标签索引验证元数据先行选择，短于三个字符的查询回退有界路径扫描。

对比在新进程中打开持久数据库，报告包含进程启动的查询耗时、构建耗时、数据库体积、正文检查数与倒排条目读取数。倒排读取有独立上限，达到上限时保守报告不完整；路径扫描额外读取一条路径记录来判断覆盖是否完整，相同正文预算不代表相同总工作量。查询拒绝空白词和负数预算，允许零预算，并由 `check_support.py` 验证这些边界。

该脚本保留为独立算法实验；实际 CLI 的候选实现及完整性、兼容和修复行为由下述生产对照验证。

### 有限预算策略对照

有限预算策略的统一对照入口：

```sh
python scripts/evaluate_budget_strategies.py target/release/okf target/verification/budget-strategies.json
# 可选：在完全相同的语料、查询和预算上运行修改前的二进制
python scripts/evaluate_budget_strategies.py target/release/okf target/verification/budget-strategies.json --baseline-binary /path/to/previous/okf
```

该评测使用 3、8、60 份文档的离线知识包，对 `search` 和 `context` 比较路径扫描与候选扫描。九个任务覆盖末尾证据、稀疏标签、重复来源、中文长词、两字短词、自然语言、跨语言、密集候选及无答案；另有跨包剩余额度回收案例。自然语言任务的相关证据由语料人工标注，不能把字面匹配的零结果当作语义召回成功。报告固定语料、评测脚本和二进制的 SHA-256，记录每个构建的同步耗时、数据库体积和表行数，以及逐查询的正文数、候选行数、召回、来源覆盖、覆盖状态、耗时与采样 RSS。原文哈希、片段字节、generation、预算及反向包选择顺序均有断言。

质量门槛：正文预算 10、候选行预算 256 时找齐末尾和中文长词证据；正文预算 3、候选行预算 24 时密集查询保留三个独立来源；充足预算下所有字面任务找齐预期证据；额度回收案例在正文预算 2 下找到大包的两份证据。自然语言、短词和其他紧预算案例记录退化，不伪装为全召回保证。CI 通过 `check_delivery.py` 运行并保存 `budget-strategies.json`，没有机器相关的耗时门槛。

默认仍保留路径扫描：短词回退、单向额度回收和字面匹配的局限尚不足以支持无条件启用候选策略。预算分配、计量及覆盖规则见 [候选检索](cli-contract.md#候选检索)。稀有三元组排序仍属于候选策略实验；已实现的词法排序与查询改写恢复使用独立协议验证。

### 生产候选检索对照

```sh
python scripts/evaluate_index_candidates.py target/release/okf target/verification/index-candidates.json
python scripts/evaluate_index_candidates.py target/release/okf target/verification/index-candidates-1000.json --scale 1000
```

脚本使用实际 CLI 比较路径扫描与 `--candidate-budget`，默认生成 100 份干扰文档及一份末尾证据。两种正文模式各 16 个查询，核对完整条目、总数、原文哈希及字节范围，包含元数据与正文混合、多词 Unicode、短长词组合以及部分词无命中；另测目录、类型、标签、审核与有效期筛选、共享多包预算、零预算、派生数据损坏、同 generation 修复和旧索引读取。报告同步耗时、数据库体积、倒排条目数以及两种策略的正文扫描、候选行读取和查询耗时。

默认验收集加入交付入口，规模结果用于测量，不设置机器相关的耗时门槛。候选维护增加同步、数据库存储与清单检查成本，正文与候选预算必须一并报告。

### CLI 消费任务回放

```sh
python scripts/evaluate_consumption.py target/release/okf target/verification/consumption.json
```

12 个固定任务覆盖发现目录后读取、元数据候选后读取、正文证据、冲突来源、过期与审核筛选、离线片段、目录预算、部分零命中、完整零命中、缺失索引隔离以及旧 generation 拒绝。每项保存命令参数、退出码、完整响应、引用、调用数与披露量，便于复现。所有返回证据核对原文哈希与片段字节。

该协议不调用模型：`answer_correctness` 与 `unsupported_claim_rate` 明确为 null。任务通过只表示 CLI 证据与覆盖条件满足；自然语言答案质量的任务准备、运行约束和评分方法见 [Agent 消费评测协议](#agent-cli-消费评测协议)。

### 词法检索工作流验收

原有检索集也纳入词法回归：评测脚本追加 `--dataset fixtures/evaluation/tasks.json --require-no-regression`，逐题检查召回和无匹配负例不劣于严格全文基线，报告为 `target/verification/lexical-existing.json`。这包含 Unicode 小写展开、代码标识符和多来源证据，避免仅优化新增样例。

词法召回对照：`python scripts/evaluate_lexical.py target/release/okf.exe target/verification/lexical.json`（Unix 去掉 `.exe`）。在相同离线快照、扫描及输出预算下比较严格全文匹配与 BM25，记录 Recall@5、MRR@5、无匹配负例比例、延迟、完整命令响应、二进制哈希，并校验原文片段和 generation。默认语料为人工编写的中英文问题、标识符变体及负例，仅用于回归，不代表真实用户或模型答案质量。`--dataset PATH` 可导入相同 JSON 结构的真实问题标注集；自定义数据集只报告指标，不套用合成语料的通过阈值。默认回归已接入交付检查。

词法检索的同步与离线工作流可单独运行：

```sh
python scripts/check_lexical_workflow.py target/release/okf
```

该验收使用 257 篇概念文档，通过 32 次真实 CLI 调用检查缺失索引、显式小扫描预算遗漏末尾证据、默认完整范围命中、目录限制、中文自然语言、无类型文档排除、输出预算、源文件更新、显式同步、旧 generation 拒绝和离线读取。另验证宿主允许将未命中的 `refreshtoken` 改写为能够命中的 `refreshToken`，不会因小写化去重而拦截驼峰拆词。分页检查覆盖 256 条匹配无重复无遗漏、极小预算后恢复、查询变化拒绝、同步后旧游标失效，以及严格全文和词法 context 续页。返回片段与原文字节、哈希及快照版本逐一核对。已接入 `check_delivery.py`，完整响应保存在 `target/verification/lexical-workflow.json`。

`check_agent_budgets.py` 使用 12 次真实 CLI 调用验证缺失索引恢复、五次有结果查询、三次空查询后继续第四次查询，以及完整披露字节核算。宿主集成测试另外验证超大响应未披露后允许重试，订阅响应可超过输出 token 提示但不能超过实际总预算。历史决策可用 `replay_agent_budgets.py PLAN OUTPUT --policy functionality-first-v1` 回放；不调用模型，也不证明后续回答质量。

## Agent CLI 消费评测协议

操作、策略约束、预算、评分和归档统一见 [Agent 答案质量评测](agent-evaluation.md)。确定性检索或模拟适配器通过不代表模型答案质量通过。

## 维护反馈回归

离线轨迹提案的输入契约、审阅边界与独立前后评测见 [维护反馈](maintenance-feedback.md)。`check_delivery.py` 执行 `check_maintenance.py` 和 `evaluate_maintenance.py`，保留发现阶段输入和完整前后报告。
