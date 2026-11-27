# Trigpoint

把一个 Python 仓库变成可交互、可缩放的代码地图。原则是**规则搭骨架，AI 做解释**：地图上的边来自静态分析，AI 只负责解释（以及将来明确标出的推断边）。

## 一键启动

```bash
pip install trigpoint        # 发布到 PyPI 之前，用下面的源码安装
cd 你的仓库
trigpoint
```

`trigpoint` 会依次：

1. 用 `ast` 解析仓库里的 `.py` 文件，把索引存进 `~/.trigpoint/projects/<仓库>/index.db`（不往你的仓库写任何文件；文件没变就直接用缓存）；
2. 在 `127.0.0.1` 上启动本地服务（默认端口 7420，被占用就顺延），同时挂上 agent；
3. 打开浏览器进入地图。

在同一个仓库里再次输入 `trigpoint`，会直接打开已经在运行的那个实例，不会重复启动。按 Ctrl+C 停止。

```
trigpoint [PATH] [--port N] [--no-open] [--reindex]
trigpoint index [PATH] [--json]   # 只建索引
trigpoint set-key                 # 保存你自己的 Anthropic API key（问答用）
trigpoint doctor                  # 检查环境
```

`trig` 是 `trigpoint` 的短别名。

## 地图怎么读

- **总览**：每个方块是一个模块，外框是包（目录）。方块底部的细条是该模块的调用边解析率。
- **放大**：双击模块（或点“放大进入这个模块”）进入模块内部，看到类、函数、方法和它们之间的调用，左右两侧是模块外的调用方和被调用方。
- **边分三级**：
  - 实线 **已解析**：作用域、import、`self`/`super()` 规则能唯一确定的调用；
  - 虚线 **多候选**：只能按名字匹配到仓库里 1–5 个同名函数，全部保留并标出，可能不准（默认隐藏，可在图例里打开）；
  - 点线 **AI 推断**：预留给 AI 推断的边，永远单独标出，不会和静态边混在一起。
- **解析率** = 已解析调用点 /（已解析 + 多候选 + 未解析）。调用内置函数或第三方库的调用点不计入。

## 问答（agent）

右侧“问答”页里的 agent 使用你自己的 Anthropic API key（`ANTHROPIC_API_KEY` 或 `trigpoint set-key`），默认模型 `claude-opus-5-5`（可用 `TRIGPOINT_MODEL` 覆盖）。

第一次在某个仓库里使用前，页面会说明会发送什么：你的问题，以及 agent 通过工具主动读取的内容（符号名、调用关系、它打开的源码片段，每次最多 400 行）。仓库不会整体上传，每次工具调用都列在回答上方。agent 只有只读工具：`search_symbols`、`get_symbol`、`read_file`、`module_dependencies`。

## 开发

```bash
# Python
uv venv && . .venv/bin/activate
uv pip install -e ".[dev]"
pytest

# 前端（React + React Flow + ELK.js），产物输出到 src/trigpoint/web/dist
cd web && npm install && npm run build
npm run dev   # 开发模式，把 /api 代理到 127.0.0.1:7420（另开终端运行 trigpoint --no-open）

# 打包：构建 wheel 时如果前端没构建，会自动调用 npm 构建
uv build
```

发布到 PyPI 的 wheel 自带构建好的前端，最终用户不需要 Node.js。

## 结构

```
src/trigpoint/
  cli.py              trigpoint 命令：索引 → 服务 → 打开浏览器；单实例检测
  indexer/python_ast.py   ast 解析，调用点分级（已解析/多候选/未解析/外部）
  indexer/store.py        SQLite 索引
  graph.py            总览 / 模块 / 符号视图的数据
  server.py           FastAPI：JSON API、agent 流式接口、前端静态文件
  agent.py            Claude + 只读工具（之后可替换成其他 agent 运行时）
web/                  前端源码
tests/                pytest，tests/fixtures/sample 是一个小样例仓库
```

## 路线

当前是骨架：端到端能跑通，分析能力先薄后厚。下一步：

- 接入 scip-python（需要 Node）提升解析率，`ast` 结果作为兜底；
- Leiden 聚类替换目录分组，并保证缩放层级和提交之间布局稳定；
- 框架适配器（Flask / FastAPI / Django / Celery / ORM）；
- AI 聚类命名、模块摘要、推断边（单独标出）；
- reviewer 切片：git diff 加 1–2 跳邻居。
