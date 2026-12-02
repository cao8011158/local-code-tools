# 本地代码图和文档检索

在 local-code-tools checkout 中执行以下命令。项目的 `.venv` 包含 `lct`、Code-Graph-RAG 0.6.31 的 `cgr` 和 Jedi。Agentic TRPG 配置使用 Voyage `voyage-code-4`。先为当前进程设置 `VOYAGE_API_KEY`，再刷新代码索引或使用 Dense／Hybrid 查询。

```powershell
uv sync --locked
uv run --locked lct up --config configs/agentic-trpg.toml
```

配置以 TOML 文件为基准解析相对路径。`name` 标识 CGR 工作区，`mcp_prefix` 可单独指定 Codex 服务名称的前缀，省略时为 `lct_<name>`。`index_dir` 保存图、BM25、发布状态和刷新日志，`model_cache` 可在项目间共享。独立配置使用不同的 `name`、`mcp_prefix` 和 `index_dir`。为现有配置增加仓库或改变路径、排除范围时，使用新的 `index_dir` 建立新索引，可沿用该配置的 `name` 和 `mcp_prefix`。

Qdrant 可以是已经监听回环地址的服务；示例只配置 `qdrant.url`，不会安装或启动服务。若要让 `up` 在服务未运行时启动本机二进制，先从 [Qdrant v1.16.3 release](https://github.com/qdrant/qdrant/releases/tag/v1.16.3) 下载并解压适合系统的发行包，再同时配置 `qdrant.executable`（可执行文件路径）和 `qdrant.directory`（本地运行数据目录），例如相对于 TOML 的 `../.local/qdrant/qdrant.exe` 和 `../.local/qdrant`。客户端固定为 1.17.1。

另一份配置只需要至少一个代码仓库。文档仓库可选。下面的配置复用已有的本地 Qdrant 和模型目录。

```toml
name = "python_sample"
index_dir = "../.local/python-sample"
model_cache = "../.local/model"

[qdrant]
url = "http://127.0.0.1:6333"

[repositories.APP]
kind = "code"
name = "sample"
path = "../../python-sample"
exclude = [".venv", "tests", "dist"]
```

再次运行 `up` 复用已有索引。修改代码或 Markdown 后主动刷新。

```powershell
uv run --locked lct refresh --config configs/agentic-trpg.toml --project SM
uv run --locked lct refresh --config configs/agentic-trpg.toml --project RE
uv run --locked lct refresh --config configs/agentic-trpg.toml --project DOC
uv run --locked lct hybrid-search --config configs/agentic-trpg.toml --project trpg-state-machine "SessionMemory publication"
uv run --locked lct doc-search --config configs/agentic-trpg.toml --category contract "SessionMemory 原子发布"
```

`up` 写入 `$CODEX_HOME/config.toml`，默认是 `~/.codex/config.toml`；只管理当前配置的两个 MCP 条目，不修改其他条目的启用状态。Agentic TRPG 配置使用前缀 `lct`。重新启动 Codex 会话后，用 `lct_graph.list_projects` 查看 CGR 项目名，例如 `trpg-state-machine`。将这个名字作为 `project` 传给 `lct_search.hybrid_search` 或图查询。代码检索也接受 `SM` 等代码仓库配置别名，省略 `project` 时搜索全部已配置的代码仓库。从检索结果继续查图时，把结果的 `qualified_name` 和 `graph_project` 分别作为 `qualified_name` 和 `project` 传给 `lct_graph.callees`，并设置 `depth=2`。

官方 MCP 以 `--read-only --workspace` 启动，Codex 只暴露 `resolve`、`definition`、`context`、`callers`、`callees`、`list_projects`。补充 MCP 还暴露 `search_docs`、`refresh_index` 和 `index_repository`。刷新使用配置别名。新增代码仓库时，向 `index_repository` 传入准确的 `workspace` 名称、Git checkout 的绝对根目录 `repo_path`、唯一的 CGR `project_name`；可选 `project` 是 LCT 别名，省略时等于 `project_name`。新增仓库记录保存在同一 `index_dir` 的 `repository_registry.json`，原有 `identity.json` 保持不变。失败后可用相同参数重试；失败的新仓库不会阻断未限定项目的旧仓库搜索，显式查询它会报未就绪。成功后重启只读 graph MCP，才能让其 `list_projects` 和图查询加载新成员。也可用 `python -m lct.entrypoint local-mcp --config <配置路径>` 单独启动补充 stdio MCP。

已成功发布的新仓库会持续保留在图工作区；之后刷新失败只影响它的搜索就绪状态，不撤销图工作区成员。普通刷新不会改变成员，因此不需要因成员变化重启 graph MCP。

若刷新完成后写入图工作区失败，可重试 `index_repository`，已就绪的索引会补写成员。新仓库的索引就绪且成员已写入图工作区后，混合检索才会返回该仓库的结果。若请求中断时文件已经写入，可用当前 graph MCP 的 `list_projects` 检查新成员是否已加载。缺少新项目时重启 graph MCP。

代码刷新调用 `.venv` 内的 `cgr start --repo-path ... --update-graph`。CGR 使用 SQLite 图、Jedi 和 Qdrant。Voyage 模式下，LCT 在配置的本机回环端口为 CGR 适配文档嵌入请求，向 Voyage 发送 CGR 提取的源码片段。保持 `voyage_document_port` 稳定，供 CGR 增量复用向量。Qdrant 按工作区和嵌入模型分别建集合，按项目载荷过滤。图及向量核对完成后发布 BM25；刷新失败时可查看阶段和日志。

DOC 检索使用独立 SQLite FTS5，默认读取根目录和 `docs/` 下的 Markdown，含未提交修改。文件指纹不变时跳过切分和写入。代码 BM25 仅更新内容或位置发生变化的记录。候选返回 `slot` 与 `channels`，用于区分配额和两路命中情况。代码查询按 `top_k // 5` 计算 BM25 名额，候选读取量受已发布索引规模约束。

代码检索读取 DOC 的 `docs/TERMINOLOGY.md`。用英文描述需要定位的代码，保留准确函数名和字段。已知别名映射到相同的英文标准名，供 Dense、Sparse 和 Hybrid 使用。Voyage 配置默认使用 Dense，原 UniXcoder 配置默认使用 Hybrid。可用 `mode` 或命令行 `--mode` 显式选择模式。DOC 检索使用中文标准名。只做 Sparse 或 DOC 搜索时可直接读取已发布的本地索引。

Voyage 工作区需要独立的 `index_dir`。代码和查询分别以 Voyage 的 document 和 query 类型嵌入，并使用同一模型和维度。仍使用本地 UniXcoder 的配置可省略 `embedding_model`，该配置的 CGR 模型快照和推理缓存继续按原方法管理。

## 0.6.31 的运行边界

- Windows 上，`StructureProcessor._directories_to_derive` 的 `Path.rglob` 会在检查排除规则之前进入大型目录。带 `--exclude .test-tmp --exclude .worktrees` 的 SM 冷建图仍可在目录枚举阶段停留数分钟。可观察 `SM-refresh.log` 中 Pass 1 的进度，目录很大的开发 checkout 可与用于索引的干净 checkout 分开配置。
- CGR 的向量查询选取模块直接定义的函数及方法，以及模块内类等容器定义的方法。图中其余定义仍可走图工具。代码 BM25 使用同一份向量候选节点清单。
- Python docstring 和函数源码一起进入向量输入。Voyage 模式对超长输入报告服务拒绝，本地 UniXcoder 模式的输入窗口为 512 tokens。
- Voyage 模式中，代码刷新和 Dense／Hybrid 查询会调用外部嵌入 API。CGR 图查询、Sparse 和 DOC 检索在本机执行。
