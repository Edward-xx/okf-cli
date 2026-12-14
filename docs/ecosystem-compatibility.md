# 生态格式兼容边界

本页记录当前源码对固定样例的消费边界，核对日期为 2026-12-11。CLI 版本、OKF 规范版本、生产者版本和云产品能力分别记录；可读取 Markdown 不等于支持生产者的全部关系或云端往返同步。

## 依据与样例

| 来源 | 固定依据 | 本地验证范围 |
| --- | --- | --- |
| OKF 核心规范 | [v0.3 固定提交](https://github.com/open-knowledge-format/open-knowledge-format/blob/527e81aff55992be21507e97004286789126f88c/SPEC.md) | 既有 v0.3、旧版及未声明版本回归，规则见 [CLI 矩阵](cli-contract.md#版本兼容矩阵) |
| Data Agent Kit curate-context | [官方指南](https://docs.cloud.google.com/knowledge-catalog/docs/curate-context-sets-data-agent-kit)，2026-12-11 核对 | 指南描述 OKF v0.2 本地 bundle、kcmd 与产品工作区；本仓库没有捕获其真实云端导出，不宣称产品端到端认证 |
| kcmd / Metadata as Code | [knowledge-catalog 固定提交](https://github.com/GoogleCloudPlatform/knowledge-catalog/tree/584bf47192d3e38a312a15d8627f107c86ebf570/toolbox/mdcode) | 上游 `demo/okf/catalog` 的 14 份原始 Markdown；根索引未声明版本，按未声明版本规则消费 |
| Knowledge Compiler | [v1.3.0 固定提交](https://github.com/GoogleCloudPlatform/knowledge-compiler/tree/434e5a23054319286d79ead45ee32e511c7749ba/examples/starter-vault) | 完整 starter vault 的 32 份 Markdown，含 21 个 wiki 概念、根索引、日志、子目录索引与原始材料；根索引声明 v0.3 |

kcmd 在该提交的 [布局文档](https://github.com/GoogleCloudPlatform/knowledge-catalog/blob/584bf47192d3e38a312a15d8627f107c86ebf570/toolbox/mdcode/docs/concept.md) 明确描述 v0.3，而 Data Agent Kit 指南仍描述 v0.2。不能用当前 kcmd 源码替代 Data Agent Kit 的版本声明，也不能给未声明版本的 demo 补写版本。

两套新增上游样例均按 Apache-2.0 保留许可证和原始文件，来源路径、提交、Git blob ID 与 SHA-256 见 [清单](../fixtures/upstream/manifest.json)，归属说明见 [ECOSYSTEM-NOTICE](../fixtures/upstream/ECOSYSTEM-NOTICE.md)。`track: false` 固定这些样例，不自动追踪 HEAD；升级须重新审查版本和消费边界。`fixtures/ecosystem/kcmd-workspace` 是本项目编写的边界样例，依据固定源码中的序列化形状，不是假称的生产者导出结果。

## 能力矩阵

这里的“消费”仅指已实现并验证的行为；“原文保留”不代表字段参加搜索、审核等级或图计算。

| 格式或字段 | 归属 | okf-cli 行为 | 未提供的能力 |
| --- | --- | --- | --- |
| 带 `type` 的 Markdown、标准元数据、来源与生命周期 | OKF | 按核心契约分类、检索、读取、诊断；状态与相关性分开表达 | 不因生产者名称自动提高 trust |
| 根 `index.md` 的 `okf_version` | OKF | v0.3 文件相对路径；旧版和未声明版本保留受控回退 | 不从安装工具版本猜测包版本 |
| 标准 Markdown 链接和标准路径字段 | OKF | `neighbors` 与显式一跳上下文保留位置／字段、哈希和 generation | 引用不推断为支持或冲突；不抓取外部 URI |
| `status: deprecated` 与 `superseded_by` | OKF | 保留旧概念，提供有效替代边和导航 | 不自动用新概念覆盖旧证据 |
| Attested Computation | OKF | 消费声明、原文和现有结构／资源诊断 | 不执行 SQL、代码、工具或验证其业务结果 |
| `_links.yaml`，包括嵌套目录中的同名文件 | kcmd EntryLink 序列化约定 | 不解释、不索引；本地源文件保持不变 | 不导入 definition、synonym、schema-join 等类型化边；不计入索引 generation |
| `catalog.yaml`、`.kcmd/`、`context-set.yaml`、`entrygroup.yaml` | kcmd 工作区与同步协议 | 不作为 OKF 概念或配置消费；应绑定实际 bundle 目录 | 不操作云资源、冲突合并、push/pull、发布范围或身份映射 |
| frontmatter `links`、`x-kcmd`、旧 `extra` residue | kcmd 扩展 | 在 Markdown 原文／离线原文中保留；未知字段不改写 | 不恢复 Catalog Entry/Aspect/EntryLink，不解释其关系或提供无损云端往返保证 |
| `x-kc-corroborates/complements/extends/contradicts/supersedes` | Knowledge Compiler 扩展 | 原文保留；类型化语义不进入核心图 | 不推断佐证、补充、扩展、冲突、替代；未来需独立兼容层 |
| 旧未加前缀的类型化关系字段 | Knowledge Compiler 旧约定 | 按未知字段保留原文 | 不自动迁移成 `x-kc-*`，不将 `supersedes` 当作标准 `superseded_by` |
| `[[wikilinks]]` | 生产者／编辑器语法 | 作为正文文本保留 | 不作为标准 Markdown 图边解析，也不自动改写 |

非概念 Markdown 的原文可读取和同步，但不参与概念搜索或概念图。保留未知 frontmatter 字段的原文不保证搜索卡片会返回这些字段。YAML sidecar 不进入索引：修改它而不改 Markdown 或目录库存，不改变 generation；因此 generation 只能证明已同步的正文与目录快照，不能证明整个产品工作区版本。`validate` 成功也不表示被忽略的 YAML 有效。

## 本地目录使用

```sh
# kcmd 工作区：绑定 bundle/，不是包含 catalog.yaml 的工作区根。
okf bundle add catalog-notes --path /exports/context-workspace/bundle

# Knowledge Compiler v1.3.0：绑定 vault 根，不能只绑定 wiki/。
okf bundle add compiled-notes --path /exports/starter-vault
okf sync compiled-notes
okf context --query "BigQuery partitioning" --bundle compiled-notes --lexical --relations
```

Compiler 的 `/wiki/...` 标准路径依赖 vault 根及其 `index.md`。kcmd demo 本身位于 `demo/okf/catalog`，应绑定实际样例目录；它与管理工作区中的 `bundle/` 路径约定不能机械互换。本阶段只读取本地导出或样例目录，没有安装、执行生产者工具，也没有进行云端读写。

## 验证与剩余边界

`python scripts/check_ecosystem.py target/release/okf`（Windows 使用 `.exe`）离线校验新增固定样例的原文、索引、检索和替代导航，并使用独立合成样例证明：标准边可见，产品专属关系不被解释，sidecar 不被索引或改写，其变更不影响正文 generation。测试响应按 Schema 校验，报告保存在 `target/verification/ecosystem.json`。

既有 `acceptance.py` 自动纳入新增原始 Markdown，继续覆盖旧版和未声明版本样例；`check_upstream.py` 核对本地 SHA-256，并在清单提供 Git blob ID 时校验原始 Git 对象身份。原文完整性、格式消费与模型回答质量是不同结论。本地通过不证明真实 Data Agent Kit 导出、所有 kcmd 布局、云端权限、生产者更新后的版本或类型化关系语义已获支持。
