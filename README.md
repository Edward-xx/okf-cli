# okf-cli

面向 Agent 的 [Open Knowledge Format（OKF）](https://github.com/open-knowledge-format/open-knowledge-format) 知识消费 CLI。通过概览、目录、检索和原文读取，逐步获取任务所需的知识。

- 只读访问本地目录或固定提交的 Git 知识包。
- 支持元数据检索、同步后的正文检索与离线读取，以及 OKF 格式校验。
- 提供 JSON 响应、文件引用和原文字节定位，便于 Agent 继续探索和引用证据。

## 安装与构建

预编译包的下载、平台要求和升级步骤见 [安装与发行](docs/releases.md)。当前源码可能包含未发布功能，发行包能力以对应发行说明为准。

从源码安装需要 Rust stable 和 C 编译环境。在仓库根目录执行：

```sh
cargo install --locked --path apps/okf-cli
okf --help
```

确保 Cargo 的 `bin` 目录已加入 PATH。Windows 工具链和独立二进制构建见 [源码构建](docs/releases.md#源码构建)。

## 快速使用

在仓库根目录绑定示例知识包，然后查看概览、展开目录、检索并读取原文：

```sh
okf bundle add handbook --path ./examples/knowledge --scope project
okf context --bundle handbook --format json
okf browse '@handbook/services' --format json
okf search "认证" --bundle handbook --format json
okf read '@handbook/services/auth' --format json
```

需要按正文检索自然语言问题时，先同步，再使用词法相关性排序：

```sh
okf sync handbook
okf search "如何处理认证失败" --bundle handbook --lexical --format json
```

`--lexical` 支持部分词项匹配，不是语义搜索；应根据返回原文判断是否足以回答，片段不足时继续读取。默认元数据查询和严格全文查询仍要求全部查询词匹配。索引查询默认覆盖选定索引范围，受超时和容量限制；结果未返回完时按 `page.next_cursor` 续页，详见 [预算与分页](docs/cli-contract.md#预算与分页)。

需要补充其他段落、引用脚注和声明来源时，可显式增加 `--evidence`。主片段保持不变，补充原文分别定位并共用输出预算；省略或未解析来源会明确标记，必要时仍需按 generation 补读，详见 [证据披露](docs/cli-contract.md#原文片段与证据补全)。

已同步后可增加 `--lexical-index` 使用持久化词项索引，减少稀疏命中查询的原文加载；评分和扫描范围保持一致。旧库或失效派生数据自动回退原文扫描。该选项增加同步和磁盘成本，默认查询仍使用扫描路径，详见 [词法检索契约](docs/cli-contract.md)。

需要关联定义、依据或替代概念时，可用 `okf context --query "问题" --bundle handbook --lexical --relations`。它从本页结果显式扩展出向一跳，在剩余预算内独立披露关联原文和关系证据；不会替换旧结果或把引用解释为事实支持，详见 [关系扩展契约](docs/cli-contract.md#关系导航与扩展检查)。

检查知识包格式：

```sh
okf validate handbook --format json
```

更多用法见 [CLI 使用与校验参考](docs/cli-contract.md)，包括 Git 绑定、正文检索、离线读取、配置和分页。也可用 `okf <命令> --help` 查看参数。

## Agent Skill

将内置 [okf-cli Skill](skills/okf-cli/SKILL.md) 安装到 Agent 使用的技能目录：

```sh
okf skill install .agents/skills/okf-cli
```

Skill 入口提供基本流程，详细命令参考按场景加载。安装同时提供入口和参考文件，已有目标文件不会被覆盖。

## 文档

| 文档 | 内容 |
| --- | --- |
| [设计与实现](docs/architecture.md) | 架构、模块职责和实现边界 |
| [CLI 使用与校验参考](docs/cli-contract.md) | 命令、参数、响应及 OKF 检查规则 |
| [验证与评测](docs/verification.md) | 开发检查、上游监测与检索评测方法 |
| [Agent 答案质量评测](docs/agent-evaluation.md) | 模型接入、运行约束、评分与归档 |
| [维护反馈](docs/maintenance-feedback.md) | 从显式消费轨迹生成审阅提案及独立回归 |
| [生态兼容矩阵](docs/ecosystem-compatibility.md) | 固定上游样例、标准字段与扩展的消费边界 |
| [安装与发行](docs/releases.md) | 构建、安装、升级和发布流程 |
| [变更记录](CHANGELOG.md) | 各版本变化 |

文档按职责维护：命令行为以 CLI 参考为准，设计依据写入架构文档，版本变化写入变更记录，验证与发行文档只保留可复用流程。测试报告、日志、评分、临时脚本和发布草稿不进入文档目录；固定测试语料及其许可证保留在 `fixtures/`。

## 许可证

[MIT](LICENSE)
