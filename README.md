# Trigpoint

把一个 Python / TypeScript / JavaScript 仓库变成可交互、可缩放的代码地图。原则是**规则搭骨架，AI 做解释**：地图上的边来自静态分析（Python 用 `ast`，TS/JS 用 TypeScript 编译器），AI 只负责解释（以及将来明确标出的推断边）。

## 一键启动

```bash
pip install trigpoint        # 发布到 PyPI 之前，用下面的源码安装
cd 你的仓库
trigpoint
```

`trigpoint` 会依次：

1. 找出仓库里的源码文件、语言和包，对整个仓库做**语法级**解析：定义了哪些类和函数、谁 import 谁。结果存进 `~/.trigpoint/projects/<仓库>/index.db`（不往你的仓库写任何文件；文件没变就直接用缓存）；
2. 在 `127.0.0.1` 上启动本地服务（默认端口 7420，被占用就顺延），同时挂上 agent；
3. 打开浏览器进入地图。

调用关系不在启动时算，而是**你打开哪个包，才算哪个包**（见下面的“按需分层”）。

在同一个仓库里再次输入 `trigpoint`，会直接打开已经在运行的那个实例，不会重复启动。按 Ctrl+C 停止。

```
trigpoint [PATH] [--port N] [--no-open] [--reindex]
trigpoint index [PATH] [--json]   # 只建地图（骨架 + import 图）
trigpoint index --calls [PATH]    # 同时算完整个仓库的调用关系，并打印各语言的解析率
trigpoint set-key                 # 保存你自己的 Anthropic API key（问答用）
trigpoint setup-agent             # 提前装好 Node.js + pi（不装也行，开启问答时会自动装）
trigpoint doctor                  # 检查环境
```

`trig` 是 `trigpoint` 的短别名。

## 按需分层

| 层 | 内容 | 什么时候算 | 成本 |
|---|---|---|---|
| 1 骨架 | 文件、语言、包 | 每次启动 / 切回页面时，只看文件树 | 几乎为零 |
| 2 定义 + import 图 | 类、函数，以及文件之间谁 import 谁 | 有文件改动时，整个仓库只做语法解析 | 几百个文件不到 1 秒，不花 token |
| 3 调用图 | 函数之间谁调用谁 | **第一次打开某个包时**，算这个包的文件和 import 了它的文件（这样“谁调用了它”是完整的），之后缓存 | 一个包通常不到 1 秒，不花 token |
| 4 AI 解释 | 问答 | 只在你提问时 | 花 token |

任何文件改动都会让已缓存的调用图作废（一个文件的变化可能改变其他文件里调用的指向），但重算仍然只算你接下来打开的包。

**包**是打开地图的单位：有 `package.json`、`pyproject.toml` 或 `setup.py` 的目录，或者顶层的 Python package（有 `__init__.py`、上一级没有）。每个文件属于离它最近的包；不在任何包里的文件归仓库根目录。

## 地图怎么读

- **全部包**：每个方块是一个包，箭头表示包之间的 import。只有一个包的仓库会直接进入下一层。
- **包**：双击包进入，看到包里的文件（按目录分组）和文件之间的 import / 调用；和其他包之间的往来汇总成左右两侧的包节点。方块底部的细条是该文件的调用边解析率（打开过才有）。
- **文件**：双击文件进入，看到类、函数、方法和它们之间的调用，左右两侧是文件外的调用方和被调用方。
- **边分三级**：
  - 实线 **已解析**：import、作用域、`self`/`super()` 规则或 TypeScript 的类型检查能唯一确定的调用；
  - 虚线 **多候选**：只能按名字匹配到仓库里 1–5 个同名函数，全部保留并标出，可能不准（默认隐藏，可在图例里打开）；
  - 点线 **AI 推断**：预留给 AI 推断的边，永远单独标出，不会和静态边混在一起。
- **解析率** = 已解析调用点 /（已解析 + 多候选 + 未解析），只统计已经算过调用图的文件。调用内置函数或第三方库的调用点不计入。

代码的 id 是“文件路径”或“文件路径::限定名”，例如 `shop/models.py::Order.total`、`src/orders/service.ts::OrderService.create`，搜索、详情和问答里都用它。

## TypeScript / JavaScript 怎么解析

用 TypeScript 编译器（锁定 5.9.3），JS 也走同一套。它跑在 Node 上：

- 第一次分析含 TS/JS 的仓库时，Trigpoint 用系统里的 Node（≥ 14.17，或 `TRIGPOINT_NODE` 指定的），没有就从 nodejs.org 下载官方便携版（按 SHASUMS256 校验），再用包内自带的 lockfile 执行 `npm ci` 装好 TypeScript，都放在 `~/.trigpoint/runtime`。之后直接可用。只有 Python 的仓库完全不需要 Node。
- 每个文件按它所属的 `tsconfig` 解析：`paths` 别名、只引用其他 tsconfig 的 solution 风格 tsconfig 都认识。
- **不需要装 `node_modules`**：`@scope/pkg` 这类 workspace 包名会按各个 `package.json` 的名字映射回它的源码（`dist/` 入口会对应到 `src/`）。
- 调用的目标由类型检查器给出：变量的类型、类的继承、barrel 文件的转出、CommonJS 的 `require` / `module.exports`、React 的 `<Component />` 都能追到具体的函数。

已知的局限：

- 一个值如果来自第三方库（例如 `const api = axios.create()`、`const [params] = useSearchParams()`），在它上面的调用都算“外部”。这能挡住大量按名字瞎猜的边，但如果库对象里存的是你仓库的回调，再从库对象上调用它，这条边就看不到了（留给将来的 AI 推断边）；
- 被写成 `any` 的值（例如 `(x as any).handler()`）只能按名字匹配，所以是“多候选”；
- `obj[name]()` 这类计算出来的调用不追踪。

## 问答（agent）

右侧“问答”页由 [pi](https://pi.dev) 驱动。Trigpoint 在后台启动一个 `pi --mode rpc` 子进程，同一个对话里可以连续追问，“新对话”会清空上下文。

**Node.js 和 pi 怎么来的。** pi 是 Node 程序（需要 Node ≥ 22.19），准备方式和上面的 TypeScript 一样：系统里的 Node 版本够就用，不够就下载便携版 Node 24 LTS，再用包内的 lockfile `npm ci` 安装锁定版本的 pi（目前 1.7.0）。这些只在你第一次点“开启问答”时发生（约 200 MB，网络正常时十几秒），也可以用 `trigpoint setup-agent` 提前装好。

**模型和 key。** 默认模型 `anthropic/claude-opus-5-5`，key 来自 `ANTHROPIC_API_KEY` 或 `trigpoint set-key`。想换服务商，把 `TRIGPOINT_MODEL` 设成任意 pi 支持的 `provider/model`（例如 `openai/gpt-5`），并设置对应的 key 环境变量。pi 的配置目录默认隔离在 `~/.trigpoint/pi-agent`；想复用 `pi auth login` 的登录，把 `TRIGPOINT_PI_AGENT_DIR` 设为 `~/.pi/agent`。

**发送什么。** 第一次在某个仓库里使用前，页面会说明会发送什么，确认后才开启。pi 被限制为只能使用 Trigpoint 的只读工具：`tp_search_symbols`、`tp_get_symbol`（需要时会先算出这个符号所在包的调用图）、`tp_read_file`（只能读仓库内文件，每次最多 400 行）、`tp_grep`、`tp_module_dependencies`。pi 自带的 bash/edit/write/read、扩展、MCP、skills、`AGENTS.md` 等上下文文件，以及被分析仓库里的 `.pi/` 配置都被关闭。每次工具调用都按顺序显示在回答里。

## 开发

```bash
# Python
uv venv && . .venv/bin/activate
uv pip install -e ".[dev]"
pytest   # TS/JS 的测试需要 Node.js；第一次运行会从 npm 装一次锁定的 typescript
# 含真实 pi 的端到端测试（模拟模型服务，不花钱）：
TRIGPOINT_HOME=/tmp/tp-e2e trigpoint setup-agent && TRIGPOINT_E2E_HOME=/tmp/tp-e2e pytest

# 前端（React + React Flow + ELK.js），产物输出到 src/trigpoint/web/dist
cd web && npm install && npm run build
npm run dev   # 开发模式，把 /api 代理到 127.0.0.1:7420（另开终端运行 trigpoint --no-open）

# 打包：构建 wheel 时如果前端没构建，会自动调用 npm 构建
uv build
```

发布到 PyPI 的 wheel 自带构建好的前端，最终用户不需要为地图本身装 Node.js（分析 TS/JS 仓库时会按上面的方式自动准备）。

## 结构

内部（`codemap/`）只放代码地图本身的规则和用例，只定义接口；随技术选型变化的东西放在 `adapters/`，换存储或换解析器只改那里。

```
src/trigpoint/
  codemap/                 内部：不依赖 SQLite、Node、HTTP
    model.py               语言无关的模型：文件、包、符号、边、调用分级规则
    discovery.py           第 1 层：找文件、判断语言、划分包
    analyzer.py            语言解析器的接口（scan = 第 2 层，analyze_calls = 第 3 层）
    store.py               存储的接口
    use_cases.py           按需分层：什么时候算哪一层、打开一个包要算哪些文件
    views.py               地图三层（包 → 文件 → 符号）和详情面板的数据
  adapters/
    python/analyzer.py     Python 解析（标准库 ast）
    typescript/            TS/JS 解析：analyzer.py 启动并驱动 worker.mjs（Node 子进程，TypeScript 编译器）
      runtime/             锁定的 typescript 版本（package.json + package-lock.json）
    sqlite/store.py        存储实现
  project.py               组装：一个仓库用哪个存储、哪些解析器、哪个 agent
  cli.py                   trigpoint 命令：建地图 → 服务 → 打开浏览器；单实例检测
  server.py                FastAPI：JSON API、agent 流式接口、前端静态文件
  agent.py                 pi RPC 子进程管理 + 只读工具实现
  runtime.py               自动准备 Node.js、TypeScript 和 pi
  pi_ext/                  pi 扩展：把只读工具注册给 pi，回调本地服务
  pi_runtime/              锁定的 pi 版本
web/                       前端源码
tests/                     pytest；fixtures/sample 是 Python 样例，fixtures/ts_monorepo 是 TS/JS monorepo 样例
```

## 路线

当前是骨架：三种语言端到端能跑通，调用图按包按需计算。下一步：

- 问答里显示每次回答花了多少 token；
- Python 解析率继续提升（引入类型信息），`ast` 结果作为兜底；
- Leiden 聚类辅助分组，并保证缩放层级和提交之间布局稳定；
- 框架适配器（Flask / FastAPI / Django / Express / React Router）；
- AI 解释和推断边（单独标出），同样按包按需、有缓存，不对整个仓库批量跑；
- reviewer 切片：git diff 加 1–2 跳邻居。
