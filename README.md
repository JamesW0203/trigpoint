# Trigpoint

把一个代码仓库变成可交互、可缩放的代码地图。目前支持 **Python、JavaScript、TypeScript（含 JSX/TSX）、C、C++**，同一个仓库里可以混着用。原则是**规则搭骨架，AI 做解释**：地图上的边来自静态分析，AI 负责给目录起名、写摘要，以及明确标出、附带依据的推断边。

## 一键启动

```bash
pip install trigpoint        # 发布到 PyPI 之前，用下面的源码安装
cd 你的仓库
trigpoint
```

`trigpoint` 会依次：

1. 解析仓库里的源文件（Python 用标准库 `ast`，JS/TS 和 C/C++ 用 tree-sitter），把索引存进 `~/.trigpoint/projects/<仓库>/index.db`（不往你的仓库写任何文件；文件没变就直接用缓存）；
2. 在 `127.0.0.1` 上启动本地服务（默认端口 7420，被占用就顺延），同时挂上 agent；
3. 打开浏览器进入地图。

在同一个仓库里再次输入 `trigpoint`，会直接打开已经在运行的那个实例，不会重复启动。按 Ctrl+C 停止。

```
trigpoint [PATH] [--port N] [--no-open] [--reindex]
trigpoint index [PATH] [--json]   # 只建索引
trigpoint set-key                 # 可选：保存一个 Anthropic API key（pi / Claude Code 已经登录就不需要；--clear 删除）
trigpoint setup-agent             # 本机没有 pi 时提前装好内置的 Node.js + pi（不装也行，开启问答时会自动装）
trigpoint precise [PATH]          # 开启 SCIP 精确解析并立即跑一次（之后每次启动自动在后台跑）
trigpoint explain [PATH]          # 开启 AI 解释并立即补齐（--off 关闭），打印花费
trigpoint doctor                  # 检查环境
```

`trig` 是 `trigpoint` 的短别名。

## 地图怎么读

- **总览**：每个方块是一个模块（一个源文件），外框是目录；只套着一个子目录的目录会合并显示成 `src/app` 这样的路径。方块上的 `py`/`ts`/`js`/`c`/`c++` 标出语言，底部的细条是该模块的调用边解析率。
- **放大**：双击模块（或点“放大进入这个模块”）进入模块内部，看到类、函数、方法和它们之间的调用，左右两侧是模块外的调用方和被调用方。
- **边分三级**：
  - 实线 **已解析**：作用域、import、`self`/`super()`（JS/TS 里是 `this`/`super`）规则能唯一确定的调用；
  - 虚线 **多候选**：只能按名字匹配到仓库里 1–5 个同名函数，全部保留并标出，可能不准（默认隐藏，可在图例里打开）；
  - 紫色点线 **AI 推断**：开启 AI 解释后才有，永远单独标出，不会和静态边混在一起，每条都附依据的代码行（见下文）。图例里可以隐藏。
- **解析率** = 已解析调用点 /（已解析 + 多候选 + 未解析）。调用内置函数或第三方库的调用点不计入。页面右上角按语言分别给出文件数和解析率（鼠标悬停看明细）。

## 多语言是怎么做的

每种语言一个“前端”，都产出同一套与语言无关的索引（符号、调用点、边、每个文件的统计），数据库、地图和问答只认这一套。符号 id：Python 是点分名（`shop.models.Order.total`），JS/TS 是文件路径加 `#`（`src/api/client.ts#Client.get`）。

JS/TS 前端用 tree-sitter 找出定义、import/export 和所有调用点（包括 JSX 里的 `<Button />`），再按 Node/TypeScript 的规则解析：

- 相对路径补扩展名和 `index`（`./x` → `x.ts`、`x/index.tsx`；TS ESM 写的 `./x.js` → `x.ts`）；
- `tsconfig.json`/`jsconfig.json` 的 `baseUrl` 和 `paths` 别名（如 `@/components/Button`），支持相对路径的 `extends`；
- 仓库里的 workspace 包按 `package.json` 的 `name` 解析，`main` 指向 `dist/` 时回到 `src/`；
- ES 模块的具名、默认、命名空间导入和 `export * from` 桶文件，以及 CommonJS 的 `require`、`module.exports`、`exports.x`；
- `this.x()`、`super.x()`、`new Client().get()`、`const c = new Client(); c.get()`、带类型注解的参数 `(c: Client) => c.get()`。

其余 `obj.method()` 只能按名字匹配，归为多候选；链在第三方库调用后面的（`fetch(u).then()`）算外部。tree-sitter 能容错解析，只有大面积语法错误的文件才会标红。`.d.ts`、`*.min.js` 和 `node_modules`、`dist`、`.next` 等目录不解析。

### C/C++

C/C++ 没有 import，规则按编译器和链接器能看到的东西来：

- `#include` 建文件图：引号形式先找同目录，再找 include 根目录（有 `compile_commands.json` 就用它的 `-I`，否则用名为 `include`、`src` 等的目录和仓库根），最后按唯一的路径后缀匹配；
- 自由函数 `f()`：在当前文件或它（递归）include 的文件里声明过、并且仓库里只有一个定义时算已解析，`static` 函数只在本文件里算，命名空间会缩小候选；
- `Foo::bar()`、`ns::f()`、`this->m()`、方法里隐式的 `this` 调用（会查基类）、以及声明了类型的局部变量或成员（`Point p; p.norm()`、`auto* c = new Circle(); c->area()`）按作用域解析；类型是 `std::` 或仓库外的类型时算外部；
- 类外定义的方法（`double Point::norm() const {}`）放在定义它的文件里，id 带上类名（`src/point.cpp#geo::Point::norm`）。

`.h` 文件里出现 `namespace`、`class X {`、`template<`、`::` 等 C++ 写法就按 C++ 解析，否则跟随仓库里 C 和 C++ 源文件的多数。`third_party`、`thirdparty`、`vendor`、`cmake-build-*` 目录不解析。

宏不展开，藏在宏里的调用看不到。但库里常见的“装饰宏”会先处理掉再解析，否则 tree-sitter 认不出后面的类和函数：仓库里每个定义都只是空、`inline`/`static` 这类关键字、`__declspec(...)`、`__attribute__((...))`、`[[...]]` 或其他装饰宏的宏（如 `class SPDLOG_API logger`、`SPDLOG_INLINE void ...`、`JSON_HEDLEY_NON_NULL(1)`）替换成等长空格；`NLOHMANN_JSON_NAMESPACE_BEGIN/END` 这类开关命名空间的宏改写成 `namespace x{` 和 `}`，长的 `template<...>` 宏改写成 `template<class T>`。替换都不改变行列位置。

实测（只用规则）：redis 的 C 96%，spdlog 58%，nlohmann/json 48%。C 很少有对象方法调用，所以规则就够；C++ 里大量 `obj.method()` 的接收者类型写成 `auto` 或来自函数返回值，要靠 scip-clang。

## 精确解析（SCIP）

规则解析几秒内给出地图；开启精确解析后，Trigpoint 会在后台用 [SCIP](https://github.com/scip-code/scip) 索引器再分析一遍，把只能按名字猜的边升级：

- **scip-typescript**（基于 TypeScript 编译器）分析 TS/JS。沿用你的每个 `tsconfig.json`（保留 `paths` 别名），不属于任何 tsconfig 的 JS 文件再单独补一遍；
- **scip-python**（基于 pyright）分析 Python；
- **scip-clang**（基于 Clang）分析 C/C++，需要 `compile_commands.json`，见下文。

开启方式：页面右上角点“开启精确解析”，或运行 `trigpoint precise`。只安装仓库用到的语言的索引器。scip-typescript 和 scip-python 按包内 lockfile 锁定版本，首次安装到 `~/.trigpoint/runtime`（约 80 MB），和问答共用 Node（需要 Node ≥ 22.23.4，没有就下载便携版）。中间结果放在 `~/.trigpoint/projects/<仓库>/`，Trigpoint 自己**不会往你的仓库写文件**（C/C++ 的 CMake 配置见下文），代码也不会离开本机。完成后页面自动刷新，右上角显示“已精确解析”，悬停可看升级了多少调用点。

对应规则：tree-sitter / ast 先记下每一个调用点（解析率的分母），SCIP 的每个引用按“文件 + 行 + 被调用的名字”对上调用点：

- 指向仓库里我们索引的符号 → **已解析**；
- 指向依赖或标准库（仓库里没有定义）→ **外部**，不再计入解析率；
- 指向局部变量、接口成员等我们不画的符号，或者对不上 → 保持规则结果。规则已经确定的边不会被推翻。

实测（规则 → 精确）：excalidraw 的 TypeScript 76% → 94%（约 25 秒），Trigpoint 自己的 Python 84% → 98%。文件改动后会重建索引并重新精确解析。

### C/C++ 和 compile_commands.json

scip-clang 是一个单文件程序，锁定 0.4.3 版本并校验 SHA256，第一次精确解析 C/C++ 仓库时下载到 `~/.trigpoint/runtime`（Linux x86_64 约 150 MB，macOS Apple 芯片约 70 MB；官方没有 Windows 和 Intel Mac 版本，这些平台上 C/C++ 只用规则解析）。

它需要知道每个文件怎么编译，也就是 `compile_commands.json`。Trigpoint 按这个顺序找：

1. 环境变量 `TRIGPOINT_COMPDB`（文件或所在目录）；
2. 仓库根目录，或往下两层的构建目录（`build/`、`out/Debug/`、`cmake-build-debug/` 等，取最新的）；
3. 都没有、但仓库根目录有 `CMakeLists.txt` 时，**在你点“开启精确解析”/“重试”或运行 `trigpoint precise` 之后**（每个仓库第一次都要点一下，后台自动启动不会跑 CMake），运行一次 CMake 配置（不构建目标），生成到 `~/.trigpoint/projects/<仓库>/cmake-build`。**这一步会执行项目的 CMake 脚本**，包括 `try_compile`、`execute_process` 和 `FetchContent` 下载，和你自己配置项目一样；不想要可以设 `TRIGPOINT_CMAKE=0`。配置失败会记下来，点重试或运行 `trigpoint precise` 时才重新配置。少数项目的 CMake 脚本会往源码树里写文件，这是 Trigpoint 唯一可能间接改动仓库的地方。

Make 项目可以用 `bear -- make` 生成，Meson 会在构建目录里自动生成。没有的话页面会提示，C/C++ 继续用规则结果，其他语言照常精确解析。只分析仓库里、我们也解析的源文件（不分析 `_deps`、`third_party` 等）。

实测（规则 → 精确）：spdlog 58% → 73%（CMake 自动生成，约 4 秒），nlohmann/json 48% → 58%（216 个编译单元，约 3.5 分钟），redis 的 C 96% → 99%（用 compiledb 生成，约 16 秒）。剩下的主要是模板里依赖模板参数的调用（编译器在实例化前也不知道是谁），以及没进 `compile_commands.json` 的文件（示例、基准测试等）。

## AI 解释

规则搭骨架，AI 做解释。页面右上角点“开启 AI 解释”（或运行 `trigpoint explain`），Trigpoint 会：

- 给每个**目录**起一个说明用途的名字（显示在路径前面，例如“订单与支付 payments”），附一句话说明；
- 给每个**模块**和其中主要的类、函数写一句话**摘要**（详情面板里带紫色“AI 摘要”标签，悬停地图节点也能看到）；
- 补**推断边**（紫色点线，tier 为 `inferred`）：
  - 静态分析只能按名字匹配到几个候选的调用点（多候选，或候选不超过 12 个的未解析），AI 结合上下文从**候选里**选一个，或者判断都不是（比如接收者是第三方对象）。只能从候选里选，选不出就不画；把握低的也不画；
  - 静态调用图看不到的依赖：作为回调或线程入口传进去的函数、字符串/表驱动的分派、事件处理、注册表等。必须给出创建这条依赖的代码行，Trigpoint 会核对那一行（±2 行、并且在发起方的函数体内）确实包含这段代码，目标也必须能唯一对应到仓库里的一个符号，否则丢弃。
  
  详情面板里每条 AI 推断边下面都列出依据：文件和行号、那一行代码、AI 给的理由、其他候选。顶部的解析率旁边会显示“含 AI 推断”的解析率，悬停能看到各有多少条。静态分析的边、解析率本身都不会被改动。

**成本和速度。** 每个模块一次请求，摘要、符号摘要、调用点判断和隐藏依赖一起问，源码只发一次（单个文件最多约 6 万字符）；目录命名按层级批量问。最多 4 个请求并行，连接最多的模块先问。结果按**内容哈希**缓存在 `~/.trigpoint/projects/<仓库>/ai.db`：文件不变就不会再花钱，改了哪个文件只重问哪个；目录名只跟目录里有哪些文件有关，所以不会因为改代码而变来变去。开启后每次启动或文件变化时自动在后台补齐；精确解析在跑时会先等它跑完，只问 SCIP 也解决不了的调用点。测试文件（和地图上“隐藏测试”的规则一样）不解释。Trigpoint 默认不设花费上限：花多少、额度够不够，由你自己的 agent 管（pi 或 Claude Code 的登录、包月套餐的额度、服务商的消费上限）。想让 Trigpoint 到某个金额就暂停，设 `TRIGPOINT_AI_BUDGET`（或 `config.json` 里的 `ai_budget_usd`），单位美元，超出就暂停，点“继续”再跑；不知道价格的模型（比如包月的 coding plan）这时按已知最贵的模型折算，会比实际偏高。开启前弹窗会显示要解释多少个模块、预计花多少钱；`trigpoint explain` 在终端里会先问一句（`--yes` 跳过），在脚本里运行这个命令本身就算同意。目录里有模块没解释成功时，这个目录先不起名，下次补齐后再起；同一份内容连续失败两次（比如太长或被拒绝）就不再等它，先用其余模块起名，它以后解释成功了目录会重新起名。按“停止”或 Ctrl+C 会立即掐断正在进行的请求。Trigpoint 自己这个仓库（40 个非测试模块）的估算是 $1.6 左右。

**谁来回答。** AI 解释和问答用同一个 agent 后端（默认 pi，也可以是 Claude Code，见下面的“Agent 后端”），模型、key 或登录都跟问答一致。每个问题是一次全新的对话：agent 只拿到一个“提交”工具（`tp_submit_module` 或 `tp_submit_groups`，参数就是答案的 JSON schema）。工具先按 schema 检查答案：不合格（比如被长度上限截断）就作为工具错误退回给模型重写，连续 3 次不合格就算这个模块失败；合格就马上结束这次对话，不多花一轮。agent 进程常驻在一个小进程池里：一个进程同时只能跑一个对话，所以池子大小就是并行解释的模块数，默认 4（`TRIGPOINT_AI_CONCURRENCY`，设成 1 也能用，只是慢）；问答另有自己的进程。默认和问答用同一个模型，`TRIGPOINT_AI_MODEL` 或 `config.json` 里的 `ai_model` 可以单独换（用后端自己的写法，pi 是 `provider/model`，Claude Code 是 `claude-sonnet-5-5` 这样的 id）；思考强度默认 low（`TRIGPOINT_AI_THINKING`）。费用优先用后端报告的实际花费（pi 每次请求都报）；Claude Code 只在一轮结束时报花费，而 Trigpoint 拿到答案就结束它，所以用它时按它报的 token 数乘价目表估算。设了预算时，不认识的模型按最贵的估，预算照样能停住。输出语言默认简体中文（`TRIGPOINT_AI_LANG`）。`TRIGPOINT_AI=0` 在所有仓库关闭这个功能。

**发送什么。** 每个非测试源文件的内容、它的符号列表、没能确定的调用点所在行和候选函数的签名，以及目录结构和模块摘要。关闭 AI 解释后地图上的 AI 内容立即消失，缓存保留，再开启不会重复花钱。

## Agent 后端

所有发给模型的东西（问答、AI 解释）都走一个可插拔的 agent 后端，接口在 `src/trigpoint/backends/`。用 `TRIGPOINT_AGENT`（或 `config.json` 里的 `agent_backend`）选：

| 后端 | 怎么接 | 模型和登录 |
|---|---|---|
| `pi`（默认） | `pi --mode rpc` 子进程；Trigpoint 的工具通过一个 pi 扩展注册进去 | 你自己的 pi：它的配置、登录和默认模型，见下面“问答” |
| `claude-code` | `claude -p` 的 stream-json 模式常驻进程；Trigpoint 的工具作为一个 MCP 服务（`python -m trigpoint.mcp_server`）接进去 | Claude Code 自己的登录；在 Trigpoint 里存了 key（或设了 `ANTHROPIC_API_KEY`）时用这个 key。模型 `TRIGPOINT_CLAUDE_MODEL`，默认 `claude-opus-5-5`。`claude` 不在 PATH 上时用 `TRIGPOINT_CLAUDE` 指定 |

工具只定义一次（`agent_tools.py`），两个后端拿到的是同一份。两个后端都被锁死在这些工具上：pi 自带的 bash/edit/write/read、扩展、MCP、skills 都关掉；Claude Code 用 `--tools ""` 关掉全部内置工具、`--strict-mcp-config` 只加载 Trigpoint 的 MCP 服务、在一个空目录里运行（被分析仓库的 `CLAUDE.md`、设置、hooks 都不会加载），并关掉你自己的全局 `CLAUDE.md` 和自动记忆，不让它们跟着每个问题发出去。用户级设置仍然读取，所以你给 Claude Code 装的插件和 hooks 仍然生效，Claude Code 也会在系统提示前面加上它自己的一段开头。以后加 OpenCode 之类，只要在 `backends/` 里写一个 `Backend` 和 `Session`。

## 问答（agent）

右侧“问答”页由 agent 后端驱动（默认 [pi](https://pi.dev)）。Trigpoint 在后台为问答常驻一个 agent 进程，同一个对话里可以连续追问，“新对话”会清空上下文。下面讲 pi 的情况；用 Claude Code 时装好 `claude`（`brew install --cask claude-code`）并登录即可。

**用你自己的 pi。** 和 Claude Code 一样，电脑上装了 pi，Trigpoint 就直接用它：PATH 上的 `pi`（或 `TRIGPOINT_PI` 指定的，需要 pi ≥ 1.1），连同它自己的配置目录（`~/.pi/agent`，或 `PI_CODING_AGENT_DIR`）、登录（`/login`、`pi auth login`、环境变量里的 key）和默认模型（`settings.json` 里的 `defaultProvider` / `defaultModel`）。不需要给 Trigpoint 填 key。只用 Homebrew 的话：

```bash
brew install pi-coding-agent   # 装 pi（会一起装上 Node）
pi                             # 第一次运行，输入 /login 登录一个模型服务商
```

页面上会显示用的是哪个 pi、哪个模型；pi 还没有能用的模型时，页面会提示你去登录。

**本机没有 pi 时。** Trigpoint 自己装一份，放在 `~/.trigpoint/runtime`，不影响系统：

1. 先找系统里的 Node ≥ 22.19（或 `TRIGPOINT_NODE` 指定的；`brew install node` 装的就行），版本够就直接用；
2. 不够或没有，就从 nodejs.org 下载官方便携版 Node 24 LTS，按官方 SHASUMS256 校验后解压；
3. 用包内自带的 lockfile 执行 `npm ci --ignore-scripts` 安装锁定版本的 pi（目前 1.7.0），所有人装到的依赖完全一致。

这些只在你第一次点“开启问答”时发生（约 200 MB，网络正常时十几秒），之后启动直接可用；不开问答就不会下载任何东西。也可以用 `trigpoint setup-agent` 提前装好。即使本机有 pi，也可以用 `TRIGPOINT_PI=bundled` 强制用内置的这份。地图本身完全不依赖 Node。

**模型和 key。** 默认用 pi 自己的默认模型。想让 Trigpoint 用别的，把 `TRIGPOINT_MODEL` 设成任意 pi 支持的 `provider/model`（例如 `openai/gpt-5`）。key 是可选的：在页面里或用 `trigpoint set-key` 存一个 Anthropic key 后，Trigpoint 启动 pi 时会带上它（`ANTHROPIC_API_KEY`），pi 没有自己的默认模型时就用 `anthropic/claude-opus-5-5`。key 保存在 `~/.trigpoint/config.json`（权限 600，仅当前用户可读），页面底部的“key …xxxx”可以更换或删除；设置了环境变量 `ANTHROPIC_API_KEY` 时以环境变量为准。想给 Trigpoint 单独一个 pi 配置目录，设 `TRIGPOINT_PI_AGENT_DIR`。

**发送什么。** 第一次在某个仓库里使用前，页面会说明会发送什么，确认后才开启。pi 被限制为只能使用 Trigpoint 的只读工具：`tp_search_symbols`、`tp_get_symbol`、`tp_read_file`（只能读仓库内文件，每次最多 400 行）、`tp_grep`、`tp_module_dependencies`。pi 自带的 bash/edit/write/read、扩展、MCP、skills、`AGENTS.md` 等上下文文件，以及被分析仓库里的 `.pi/` 配置都被关闭（你 pi 配置目录里的扩展、MCP 服务和 skills 也不会加载）。系统提示整个由 Trigpoint 提供，你 pi 配置目录里的 `SYSTEM.md` / `APPEND_SYSTEM.md` 不会混进来。这些都在内置的 pi 版本上端到端验证过；用你自己的 pi 时，靠的是它支持同样的开关（pi 1.1 起都有）。每次工具调用都按顺序显示在回答里。

## 开发

```bash
# Python
uv venv && . .venv/bin/activate
uv pip install -e ".[dev]"
pytest
# 含真实 pi 的端到端测试（模拟模型服务，不花钱）：
TRIGPOINT_HOME=/tmp/tp-e2e trigpoint setup-agent && TRIGPOINT_E2E_HOME=/tmp/tp-e2e pytest

# 前端（React + React Flow + ELK.js），产物输出到 src/trigpoint/web/dist
cd web && npm install && npm run build
npm run dev   # 开发模式，把 /api 代理到 127.0.0.1:7420（另开终端运行 trigpoint --no-open）

# 打包：构建 wheel 时如果前端没构建，会自动调用 npm 构建
uv build
```

发布到 PyPI 的 wheel 自带构建好的前端，最终用户不需要 Node.js。

### PR 自动审查

本仓库分支上的非草稿 PR 在打开、推送新提交、重新打开或从草稿转为正式时，`.github/workflows/pi-review.yml` 会用 pi 调用智谱 GLM（默认 `zai-coding-cn/glm-5.4`）审查，并在 PR 上留一条评论，之后每次推送原地更新；fork 来的 PR 拿不到 Secret，不审查。审查用的提示词在 `.github/pi-review/prompt.md`；pi 只有只读工具，拿不到 GitHub token。评论里带一个隐藏的结论标记，负责这个 PR 的 Claude 据此核实并决定合并还是打回，规则见 `CLAUDE.md`。

需要的配置（仓库 Settings → Secrets and variables → Actions）：

- Secret `GLM_API_KEY`：智谱 API key。没有时 `review` 检查只带一条警告、直接显示通过，不会留评论，所以不能把它当作审查通过。
- Variable `PI_REVIEW_BASE_URL`（可选）：按量付费的 key 设为 `https://open.bigmodel.cn/api/paas/v4`；GLM Coding Plan 的 key 不用设。
- Variable `PI_REVIEW_MODEL`（可选）：换模型，例如 `zai-coding-cn/glm-5.3`。

## 结构

```
src/trigpoint/
  cli.py              trigpoint 命令：索引 → 服务 → 打开浏览器；单实例检测
  indexer/model.py        与语言无关的索引数据模型（符号、边、每个文件的统计）
  indexer/discover.py     按扩展名找各语言的源文件
  indexer/python_ast.py   Python：ast 解析，调用点分级（已解析/多候选/未解析/外部）
  indexer/js_ts.py        JS/TS：tree-sitter 解析 + import/tsconfig/workspace 规则解析
  indexer/c_cpp.py        C/C++：tree-sitter 解析 + #include 图 + 作用域规则
  indexer/store.py        SQLite 索引（含每个调用点，供精确解析改写）
  indexer/c_macros.py     C/C++：解析前处理装饰宏（导出、内联、属性、命名空间宏）
  precise/            SCIP 精确解析：安装、运行 scip-typescript / scip-python、对齐调用点
  precise/clang.py        scip-clang：下载、找或生成 compile_commands.json、运行
  precise/scip_reader.py  不依赖 protobuf 的 SCIP 文件读取器
  graph.py            总览 / 模块 / 符号视图的数据
  server.py           FastAPI：JSON API、agent 流式接口、前端静态文件
  agent.py            问答：在所选后端上开对话 + 只读工具实现
  agent_tools.py      所有后端共用的工具定义（只读工具 + AI 解释的提交工具）
  backends/           可插拔 agent 后端：pi.py（pi RPC）、claude_code.py（claude -p stream-json）
  mcp_server.py       把工具作为 stdio MCP 服务提供给 Claude Code
  ai/                 AI 解释：按内容哈希缓存、每模块一次请求、核对答案后写进索引
  ai/prompts.py           提示词、答案 JSON schema、核对规则
  ai/llm.py               后端会话池：用提交工具拿结构化答案、计费
  runtime.py          找本机的 pi；没有就自动准备 Node.js 和 pi
  pi_ext/             pi 扩展：把只读工具注册给 pi，回调本地服务
  pi_runtime/         锁定的 pi 版本（package.json + package-lock.json）
web/                  前端源码
tests/                pytest；tests/fixtures/sample 是 Python 样例仓库，tests/fixtures/webapp 是 JS/TS 样例仓库，tests/fixtures/native 是 C/C++ 样例仓库
```

## 路线

当前是骨架：端到端能跑通，分析能力先薄后厚。下一步：

- 精确解析的增量更新（只重跑改动的项目），以及用 SCIP 的实现关系把接口方法调用展开成多候选；
- Go、Java、Rust 等语言；
- Leiden 聚类替换目录分组，并保证缩放层级和提交之间布局稳定；
- 框架适配器（Flask / FastAPI / Django / Celery / ORM）；
- AI 推断边的下一步：配合框架适配器把前端的 HTTP 请求连到后端路由；
- reviewer 切片：git diff 加 1–2 跳邻居。
