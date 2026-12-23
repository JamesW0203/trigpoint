# Trigpoint

把一个代码仓库变成可交互、可缩放的代码地图。目前支持 **Python、JavaScript、TypeScript（含 JSX/TSX）、C、C++**，同一个仓库里可以混着用。原则是**规则搭骨架，AI 做解释**：地图上的边来自静态分析，AI 负责给目录起名、写摘要，以及明确标出、附带依据的推断边。

## 一键启动

```bash
pip install trigpoint        # 发布到 PyPI 之前，用下面的源码安装
cd 你的仓库
trigpoint
```

`trigpoint` 会依次：

1. 解析仓库里的源文件（Python 用标准库 `ast`，JS/TS 和 C/C++ 用 tree-sitter），把索引存进 `~/.trigpoint/projects/<仓库>/index.db`（不往你的仓库写文件，除非你在页面上切换分支，见下文“文件树、分支和 PR 对比”；文件没变就直接用缓存）；
2. 在 `127.0.0.1` 上启动本地服务（默认端口 7420，被占用就顺延），同时挂上 agent；
3. 打开浏览器进入地图。

在同一个仓库里再次输入 `trigpoint`，会直接打开已经在运行的那个实例，不会重复启动。按 Ctrl+C 停止。

```
trigpoint [PATH] [--port N] [--no-open] [--reindex]
trigpoint index [PATH] [--json]   # 只建索引
trigpoint setup-agent             # 本机没有 pi 时提前装好内置的 Node.js + pi（不装也行，开启问答时会自动装）
trigpoint precise [PATH]          # 开启 SCIP 精确解析并立即跑一次（之后每次启动自动在后台跑）
trigpoint doctor                  # 检查环境
trigpoint --lang en               # 换成英文（zh 换回中文），会记住
```

**中英双语。** 页面右上角的“中 / EN”和 `--lang` 是同一个设置：页面、后端提示、命令行输出和 AI 摘要一起换语言，存在 `~/.trigpoint/config.json`，默认中文；环境变量 `TRIGPOINT_LANG` 优先。AI 摘要按语言分别缓存：换语言后，已经解释过的模块先照旧显示原来那种语言的摘要（AI 选定的调用和推断边不受影响），点开时才用新语言重写，切回去不用重写。问答按你提问用的语言回答。

`trig` 是 `trigpoint` 的短别名。

## 地图怎么读

- **一张固定的地图，按比例尺换层级**：整个仓库只排一次版，从最底层开始：每个类和函数是一块，高度按代码行数。有调用关系的块排成流程图：仓库最外层的目录和文件、同一个文件里的函数，调用方在左、被调用的在右，排法和 Graphviz、dagre、ELK 这些画流程图的工具一样（分层的 Sugiyama 布局：先拆环，再按调用深度分栏，然后来回调整每栏里的顺序让连线少交叉，长链太宽就折成几行）。只用静态分析确定的调用、import 和继承来排，多候选和 AI 推断的边不影响位置，所以代码不变，地图就不动。没有调用关系的块：文件里的按源码顺序排成报纸式的几栏，目录里的按大小拼起来。目录里的子目录、文件不排成流程，因为大小相差很大的块排成一栏一栏会空出大片地方，而且会一层层放大整张图。所有层级共用这一套几何，缩放只换块里画的细节，块的位置和形状不变。
- **首屏怎么排**：顶层布局按地图打开时窗口的实际大小计算，之后改窗口大小或刷新数据都不会重排。每个顶层块的最小尺寸按它要显示的内容算：名字、统计行和列表的前 3 行，最大不超过 210 × 124 像素。块太小时先收紧间距，尽量保留调用分栏和大目录的相对大小。仍放不下时，先拆开过高的栏，必要时再按调用顺序折行，让每个块都不小于自己的最小尺寸。顶层条目多到窗口放不下时，首屏仍展示全图，可以放大查看。
- **四个层级**（窗口底栏的比例尺，分界线是整张图一起换层级的位置，蓝色短线是现在的缩放；切换时淡入。点层级名直接缩放过去，落在屏幕中间的块上；中间没有块就去最近的一块，选中的块在屏幕里时去选中的那块）：
  1. **目录**：顶层目录（和根目录下的文件）是实心块，里面淡淡画出下一级的文件；连线是目录之间的依赖；
  2. **文件**：每个文件是一块，标出语言（`py`/`ts`/`js`/`c`/`c++`）、行数和它的类与函数；上一级的目录变成灰底外框。只套着一个子目录的目录合并显示成 `src/app` 这样的路径；
  3. **函数**：每个类和函数是一块，像类图一样带图标和行数，类里列出方法，下面用缩小的源码当缩略图；这一级只画鼠标所在或选中的块的调用，免得满屏乱线；
  4. **代码**：每块显示真实代码（带行号和语法高亮）。目前只读，编辑写回还没做。
- **没选中东西时**：右侧详情列出被最多文件用到的文件（只数静态分析确定的边）和最大的文件，点一个就飞过去；鼠标和快捷键怎么用收在下面的“操作方法”里。
- **收起面板**：页面顶栏两端的按钮把左边的文件栏、右边的详情和问答栏收起来；收起后只在窗口边上留一条细边，鼠标移过去面板就浮在地图上滑出来，移开自动收回（正在里面打字时不收）。收起与否按面板记在浏览器里。
- **调整面板宽度**：拖文件栏或详情/问答栏靠地图那一侧的边就能改宽度，固定着和滑出来时都能拖；双击这条边回到默认宽度，键盘聚焦后可用左右方向键微调。宽度按面板记在浏览器里；文件栏最多占窗口 30%，右栏最多 45%，地图至少留四分之一。
- **名字不随缩放变小**：目录、文件框的标题和代码层每个函数卡片的名字在屏幕上始终保持可读的大小，像地图上的地名；在固定的代码层缩小看全局时，代码本身缩没了，函数名和连线还在。
- **固定层级**（比例尺旁边的勾选框，快捷键 L）：像离合器，勾上后缩放只改比例、不换层级，这时点比例尺上的层级直接换挡；搜索、双击这类“去那里”的操作会把固定的层级换到能看到目标的那一级。取消勾选回到当前比例对应的层级。
- **放大**：双击块（或右键“进入下一级”）放大到它的下一级；搜索结果和详情里的链接会把地图飞到那个块。
- **小地图**（地图右下角）：地图没有全部露出来时才出现，蓝框是现在看到的范围，可以拖。
- **后退、前进**：点窗口底栏最左边的 ← / →，回到平移、缩放或跳转前后的视角。后退后再去别处，原来的前进记录就会清空。视角历史只用按钮操作，不占用编辑器的撤销和重做快捷键。
- **从问答看代码**：点回答中的符号、带行号的源码路径或流程卡片中的单个步骤，地图会以固定字号显示目标代码，优先让指定行或定义出现在视野中。点“在地图上看整条流程”仍会缩放到能看见所有步骤。
- **操作**（和 Figma 一样）：触控板两指滑动平移、捏合缩放；鼠标滚轮平移，按住 ⌘/Ctrl 滚动缩放；按住空格拖动或按住中键拖动也能平移。块里放不下的内容（文件里的函数列表、长名字、代码）可以在块里滚动，带滚动条：**先点选这个块**，之后在它上面两指滑动或滚轮只滚这个块，滚到头也不会带动地图；没选中的块上两指滑动和滚轮只平移地图，不会滚到块里面。要平移地图，把指针移出选中的块，或按 Esc 取消选中。捏合照样缩放。在空白处（或目录框里的空白处）按住左键拖是**框选**，macOS 开了“三指拖移”时三指拖就是框选。点目录框的标题选中整个目录。
- **选中之后**：⇧ 点击加入或移出选区，⌘A 全选，Esc 清空。块要先选中才能拖，拖选区里的任意一块整组一起走；拖过的位置按仓库记住，右键“放回原处”或在空白处右键“全部放回原处”。框选多个时，选区内部的连线加粗高亮，和外面相连的连线变淡，其余变暗；选区上方的工具条和右键菜单里有**问 AI**（把选中的块一起带进右侧问答，比如问“这几个是什么关系”）、**缩放到选区**（⇧2）和**复制路径**（⌘C）。
- **边分三级**：
  - 实线 **已解析**：作用域、import、`self`/`super()`（JS/TS 里是 `this`/`super`）规则能唯一确定的调用；
  - 虚线 **多候选**：只能按名字匹配到仓库里 1–5 个同名函数，全部保留并标出，可能不准（默认隐藏，可在图例里打开）；
  - 紫色点线 **AI 推断**：只出现在你让 AI 解释过的模块里，永远单独标出，不会和静态边混在一起，每条都附依据的代码行（见下文）。图例里可以隐藏。
- **解析率** = 已解析调用点 /（已解析 + 多候选 + 未解析）。调用内置函数或第三方库的调用点不计入。页面右上角按语言分别给出文件数和解析率（鼠标悬停看明细）。

## 文件树、分支和 PR 对比

页面左边是像 VS Code 一样的侧栏：

- **文件树**：仓库里所有的文件（README、配置文件也在），只隐藏 `.git` 和 `.gitignore` 忽略的文件。左右联动：在树里点文件或目录，地图上对应的块会选中、发光，地图飞过去；在地图上选中块（或框选几个），树会展开到对应的文件或目录并高亮。地图上没有的文件（不是源码的）点了在右侧直接看内容。
- **切换分支**：侧栏顶部的分支按钮列出本地和远程分支（最近提交的排前面，可以输入筛选）。选中就在**你的仓库里真的执行 `git switch`**，和在终端里切一样，编辑器里的文件也会跟着变；远程分支会建一个同名的本地跟踪分支。切完地图自动重建。有没提交的改动时**不会切**，会列出这些文件，请你先提交或 stash；Trigpoint 不会替你 stash。这是 Trigpoint 唯一会改动你仓库的操作，而且只在你点的时候发生。
- **对比 PR / 对比分支**：
  - “对比 PR…”用你本机已经登录的 `gh` 列出这个仓库打开的 PR（只读取标题、作者和分支名），选一个就用 `gh pr checkout` 切到它的分支，并从远程拉一下它要合并进的分支，然后对比；
  - “对比分支…”把当前代码和你选的分支比，不切分支。
  
  对比的算法和 GitHub 的 PR 一样：从两个分支分叉的那个提交开始比，所以合并目标分支后来又加的提交不算这次的改动。比的是**当前检出的代码，包括还没提交的改动**，所以颜色和地图上的行号对得上。
- **颜色**：绿色是新增，橙色是修改，红色是删除。文件树里文件名变色，右边标 `A` / `M` / `D`（重命名标 `R`），删除的文件加删除线；目录按里面的文件算：全是新增就是绿，全删了就是红，其余有改动就是橙。地图上改动过的目录、文件和函数按同样的颜色发光（像幻灯片里的“发光”效果：颜色贴着块的边最浓，往外几个像素渐渐淡掉，没有一圈实线；选中的块用同样的方式发蓝光）：
  - 一个函数或类，所有行都是新的、而且定义那一行不是替换旧代码来的，算新增；只改了其中几行，或者删了里面的行，算修改；类里有方法改了，类也算修改；
  - 被删掉的源码文件会作为红色虚线的“幽灵块”画回它原来的目录，点它在右侧看删掉前的内容；
  - 勾上“只看改动的文件”，树里只留改动过的文件。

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

规则搭骨架，AI 做解释。建索引、打开、缩放、浏览地图**只用规则**，几秒内出图，不调用任何模型，也不等它。地图上能马上看到的“粗略说明”都来自规则：模块的 docstring 或文件头注释（没有的话列出它最大的几个类和函数），函数的 docstring / JSDoc 第一行，目录的文件数、行数、语言和最大的文件。

AI 只在你明确要它的时候才工作，一次只做一件事：

- **选中或点开一个模块**（选中它里面的类或函数也算；停留不到半秒就点走的不算），或者在问答里问到它：详情面板里的 AI 栏开始生成，地图照常操作，结果几秒到几十秒后填进这一栏。这一次请求会写出模块的摘要和主要函数、类的摘要，并补上这个模块里的**推断边**（紫色点线，tier 为 `inferred`）：
  - 静态分析只能按名字匹配到几个候选的调用点（多候选，或候选不超过 12 个的未解析），AI 结合上下文从**候选里**选一个，或者判断都不是（比如接收者是第三方对象）。只能从候选里选，选不出就不画；把握低的也不画；
  - 静态调用图看不到的依赖：作为回调或线程入口传进去的函数、字符串/表驱动的分派、事件处理、注册表等。必须给出创建这条依赖的代码行，Trigpoint 会核对那一行（±2 行、并且在发起方的函数体内）确实包含这段代码，目标也必须能唯一对应到仓库里的一个符号，否则丢弃。

  详情面板里每条 AI 推断边下面都列出依据：文件和行号、那一行代码、AI 给的理由、其他候选。静态分析的边、解析率都不会被改动。
- **选中一个目录**（点目录框）：AI 给它起一个说明用途的昵称，地图上昵称和路径一起显示（例如“订单与支付 payments”），附一句话说明。起名只看目录结构、文件名、每个文件的 docstring 第一行和主要符号名，**不发源码**，所以很快；子目录已经起过名的，父目录会参考。

缩放和切换层级不会触发任何请求，也不做预取。结果按**内容哈希**缓存在 `~/.trigpoint/projects/<仓库>/ai.db`：文件不变就不会再问，改了哪个文件，下次点开时只重问那一个；目录昵称只跟目录里有哪些文件和子目录有关，不会因为改代码而变来变去。重启后看过的内容直接从缓存显示。旧版本全量跑出来的模块解释会在第一次启动时认领回来（读一遍文件，只做一次），不用重新花钱；内容已经改了的也留着，文件改回去（比如切回原来的分支）时直接复用。失败的请求在 AI 栏里显示原因，点“重试”再问。花费和额度完全由你的 agent 管：请求算在 pi、Claude Code 或 Codex 自己的登录上（API key、订阅或 coding plan 的额度、服务商的消费上限），Trigpoint 不估价、不设上限。第一次用之前会说明会发送什么，确认一次（和问答共用）。

**谁来回答。** AI 解释和问答用同一个 agent 后端（默认 pi，也可以是 Claude Code 或 Codex，见下面的“Agent 后端”），模型和登录都跟问答一致。每个问题是一次全新的对话：agent 只拿到一个“提交”工具（`tp_submit_module` 或 `tp_submit_groups`，参数就是答案的 JSON schema）。工具先按 schema 检查答案：不合格（比如被长度上限截断）就作为工具错误退回给模型重写，连续 3 次不合格就算这次失败；合格就马上结束这次对话，不多花一轮。agent 进程放在一个小进程池里（5 分钟没有新请求就关掉，下次点开时再启动）：一个进程同时只能跑一个对话，所以池子大小就是能同时解释几个模块，默认 4（`TRIGPOINT_AI_CONCURRENCY`），你连着点开好几个模块时它们并行生成；问答另有自己的进程。默认和问答用同一个模型，`TRIGPOINT_AI_MODEL` 或 `config.json` 里的 `ai_model` 可以单独换（用后端自己的写法，pi 是 `provider/model`，Claude Code 是 `opus` 或 `claude-sonnet-5-5` 这样的 id，Codex 是它列出的模型 id）；思考强度默认 low（`TRIGPOINT_AI_THINKING`），不跟问答框上选的 effort 走，摘要求快。输出语言跟随 Trigpoint 的语言（中 / EN），`TRIGPOINT_AI_LANG` 可以单独指定。`TRIGPOINT_AI=0` 在所有仓库关闭这个功能。

**发送什么。** 只发你点开的那个模块的文件内容（单个文件最多约 6 万字符）、它的符号列表、没能确定的调用点所在行和候选函数的签名；目录起名只发结构、文件名、docstring 第一行和符号名。整个仓库不会被批量发送。

## Agent 后端

所有发给模型的东西（问答、AI 解释）都走一个可插拔的 agent 后端，接口在 `src/trigpoint/backends/`。在页面“问答”输入框底部那一排选：**agent**（pi / Claude Code / Codex）、**模型**（列出这个 agent 能用的模型，选“默认”就用它自己的默认模型，“其他模型…”可以手填任意 id）和 **effort**（思考强度，只列这个模型支持的档位）。改了立刻生效，问答和 AI 解释一起切过去；屏幕上的对话还在，接着问时新的 agent 会先拿到前面问答的简短回放；选择记在 `~/.trigpoint/config.json` 的 `agent` 里，每个 agent 各记各的模型和 effort，切回来还是上次的选择。

| 后端 | 怎么接 | 模型和登录 |
|---|---|---|
| `pi`（默认） | `pi --mode rpc` 子进程；Trigpoint 的工具通过一个 pi 扩展注册进去 | 你自己的 pi：它的配置、登录和默认模型，见下面“问答” |
| `claude-code` | `claude -p` 的 stream-json 模式常驻进程；Trigpoint 的工具作为一个 MCP 服务（`python -m trigpoint.mcp_server`）接进去 | Claude Code 自己的登录和默认模型；模型列表是 `opus` / `sonnet` / `haiku`，effort 是 low 到 max。`claude` 不在 PATH 上时用 `TRIGPOINT_CLAUDE` 指定 |
| `codex` | `codex app-server`（JSON-RPC）常驻进程，每个对话一个临时线程；工具同样走那个 MCP 服务 | Codex 自己的登录（`codex login`）、服务商和默认模型；模型和 effort 列表来自 Codex 按你账号给的 `model/list`。`brew install --cask codex` 或 `npm i -g @openai/codex`；`codex` 不在 PATH 上时用 `TRIGPOINT_CODEX` 指定 |

工具只定义一次（`agent_tools.py`），各个后端拿到的是同一份。不管哪个后端，agent 自带的执行命令、读写文件的工具都关着。会话分两种。**问答**在被分析的仓库里运行，带上你平时给这个 agent 的说明，回答方式和你直接用它时一样（比如公司流程）：Claude Code 读你自己和仓库里的 `CLAUDE.md`（仓库的那份通过 `--add-dir` 加 `CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD` 加载）、你的自动记忆和用户级设置，并且可以用 `Skill` 加载你的 skills，内置工具只留 `Skill`。仓库自己的 `.claude/settings*.json`、skills、命令和 `.mcp.json` 都不加载：无头模式的 Claude Code 不做工作区信任检查，一个你只是克隆下来看看的仓库能借这些设置执行命令（hooks、`apiKeyHelper`），或者把请求连同 key 发到别的服务器（`env`），实测都会生效；Codex 读仓库的 `AGENTS.md` 和你的记忆（仓库里的 `.codex/config.toml` 只有你在 Codex 里信任过这个仓库才会读）（skills 要靠读文件的工具，Codex 线程里没有，所以仍然关掉）；pi 读你自己和仓库的 `AGENTS.md` 等上下文文件（skills 要靠 pi 的 read 工具，已关闭）。问答还会加载你给这个 agent 配好的 MCP 服务（Jira 之类的 connector），工具调用照样在回答里列出：pi 读你配置目录里的 `mcp.json`，用 pi 内置的 MCP 扩展连接，工具通过 `tool_search` 找到后调用（你设成 direct 的直接给模型），pi 的 `codemode`（跑脚本）不开；Claude Code 不加 `--strict-mcp-config`，加载你用户级、本地级、插件和 claude.ai 的 MCP 服务，内置工具仍只有 `Skill`，需要批准的工具调用交给 Trigpoint 的 MCP 服务里的 `tp_approve`（`--permission-prompt-tool`，模型看不到它），它只放行 MCP 工具；Codex 不再停用你的 MCP 服务，批准策略是 `on-request`，没有标成只读的 connector 工具会来问 Trigpoint，Trigpoint 只批准 MCP 工具调用，其余请求一律拒绝。connector 自己能做的事（比如建工单）agent 也能做，这是你在那个 agent 里配好的能力；仓库自带的 MCP 配置（`.mcp.json`、`.pi/mcp.json`）不加载。**AI 摘要**只看代码：Claude Code 和 Codex 在一个空目录里运行，pi 在仓库里运行但关掉上下文文件，都不读任何 `CLAUDE.md` / `AGENTS.md`、记忆和 skills，Claude Code 只读用户级设置、关掉斜杠命令。具体开关：pi 关掉自带的 bash/edit/write/read、扩展、skills（摘要时还关掉 MCP）；Claude Code 用 `--tools` 只留 `Skill`（摘要时为空）、摘要时用 `--strict-mcp-config` 只加载 Trigpoint 的 MCP 服务，你装的插件和用户级 hooks 仍然生效，Claude Code 也会在系统提示前面加上它自己的一段开头；Codex 的每个线程都关掉 shell、看图、计划、目标、网页搜索、应用和插件这些自带工具，关掉 hooks 和 skills 说明，沙箱只读，除了 MCP 工具调用不批准任何操作（摘要时停用你自己配的 MCP 服务）；它新近的模型会用“代码模式”，工具在一段 JavaScript 里调用（没有文件、网络和 shell），里面多出来的 `apply_patch` 会被只读沙箱拒绝。Codex 没有开关能不发你自己的全局 `~/.codex/AGENTS.md`，摘要时这一份也会跟着发出去。以后加 OpenCode 之类，只要在 `backends/` 里写一个 `Backend` 和 `Session`，再在 `config.AGENTS` 里登记名字。

## 问答（agent）

右侧“问答”页由 agent 后端驱动（默认 [pi](https://pi.dev)）。Trigpoint 在后台为问答常驻一个 agent 进程，同一个对话里可以连续追问。

**历史对话**：每次问答都存在本机 `~/.trigpoint/projects/<仓库>/chats.db`（按仓库分开，不写进仓库），像 VS Code / T3 Code 的 agent 插件一样，重新打开页面会回到上次的对话。问答页顶上的标题栏点开是以前的对话列表（可搜索、重命名、删除），右边的“+”开新对话。翻看旧对话不调用模型、不花 token，代码链接和流程卡片照样能点；回答之后仓库有了新提交的，那一轮会标出“回答时代码在 abc1234”。在旧对话里接着问（或换了 agent、模型、effort，或重启过 Trigpoint）时，agent 开一个新会话，第一条消息先带上之前每一轮的问题和最终回答（最近的优先，总共约 24k 字符，不带当时读过的代码），需要细节它会用工具再读。agent 自己的会话一律不落盘。

界面和 T3 Code 这类 coding agent 一样：你的问题在右边，agent 读过的代码收成一行“查看了 N 处代码”（点开看每一步，回答进行中自动展开），回答按 Markdown 显示，里面的符号名可以点、点了在地图上定位。回答中途可以点发送键位置的停止键：停下的只是这一个回答，对话还在，接着问时 agent 记得前面说过什么（Claude Code 用的是它自己按 Esc 时的中断）。切到“详情”页再回来，对话不会丢。下面讲 pi 的情况；用 Claude Code 或 Codex 时，装好并登录（`brew install --cask claude-code` / `brew install --cask codex`，再 `codex login`），在问答输入框底部切过去即可。

**用你自己的 pi。** 和 Claude Code 一样，电脑上装了 pi，Trigpoint 就直接用它：PATH 上的 `pi`（或 `TRIGPOINT_PI` 指定的，需要 pi ≥ 1.1），连同它自己的配置目录（`~/.pi/agent`，或 `PI_CODING_AGENT_DIR`）、登录（`/login`、`pi auth login`、环境变量里的 key）和默认模型（`settings.json` 里的 `defaultProvider` / `defaultModel`）。Trigpoint 自己不存 key。只用 Homebrew 的话：

```bash
brew install pi-coding-agent   # 装 pi（会一起装上 Node）
pi                             # 第一次运行，输入 /login 登录一个模型服务商
```

页面上会显示用的是哪个 pi、哪个模型；pi 还没有能用的模型时，页面会提示你去登录。

**本机没有 pi 时。** Trigpoint 自己装一份，放在 `~/.trigpoint/runtime`，不影响系统：

1. 先找系统里的 Node ≥ 22.19（或 `TRIGPOINT_NODE` 指定的；`brew install node` 装的就行），版本够就直接用；
2. 不够或没有，就从 nodejs.org 下载官方便携版 Node 24 LTS，按官方 SHASUMS256 校验后解压；
3. 用包内自带的 lockfile 执行 `npm ci --ignore-scripts` 安装锁定版本的 pi（目前 1.7.0），所有人装到的依赖完全一致。

这些只在你第一次点“开启问答”时发生（约 200 MB，网络正常时十几秒），之后启动直接可用；不用问答、也不点开 AI 解释，就不会下载任何东西。也可以用 `trigpoint setup-agent` 提前装好。即使本机有 pi，也可以用 `TRIGPOINT_PI=bundled` 强制用内置的这份。地图本身完全不依赖 Node。

**模型和登录。** 默认用 pi 自己的默认模型和登录，Trigpoint 不替你选模型、不存 key。想换模型，在问答页的模型下拉里选（列的是你的 pi 已经配好的模型），或者在“其他模型…”里填任意 pi 支持的 `provider/model`（例如 `openai/gpt-5`）。pi 还没有能用的模型时，在终端里登录好，再点页面上的“我已经在终端登录好了”。想给 Trigpoint 单独一个 pi 配置目录，设 `TRIGPOINT_PI_AGENT_DIR`。旧版本用 `trigpoint set-key` 存过的 key 不再使用，可以从 `~/.trigpoint/config.json` 里删掉 `anthropic_api_key` 这一行。

**发送什么。** 第一次在某个仓库里使用前，页面会列出要点：发给谁、发什么、agent 能不能改东西；完整说明可以展开看，确认后才开启。pi 拿到的是 Trigpoint 的只读工具：`tp_search_symbols`、`tp_get_symbol`、`tp_read_file`（只能读仓库内文件，每次最多 400 行）、`tp_grep`、`tp_module_dependencies`，外加一个画流程卡片的 `tp_show_flow`（只把步骤交给页面显示，不读也不改任何东西）。pi 自带的 bash/edit/write/read、扩展、skills，以及被分析仓库里的 `.pi/` 配置（包括 `.pi/mcp.json`）都被关闭；问答会带上你自己和仓库的 `AGENTS.md` 等上下文文件，以及你 pi 配置目录 `mcp.json` 里的 MCP 服务，AI 摘要两样都不带（你 pi 配置目录里的扩展和 skills 一直不加载）。系统提示整个由 Trigpoint 提供，你 pi 配置目录里的 `SYSTEM.md` / `APPEND_SYSTEM.md` 不会混进来。这些都在内置的 pi 版本上端到端验证过；用你自己的 pi 时，靠的是它支持同样的开关（pi 1.1 起都有）。每次工具调用（包括 connector 的）都按顺序显示在回答里；`tp_show_flow` 不单列一行，它交上的流程就是回答里的那张卡片（被退回的那几次不显示）。

**流程卡片。** 问“数据从进来到结果出来怎么走”这类问题时，agent 读完代码会调用 `tp_show_flow`，交上按顺序排好的步骤（函数、方法或类的 id，加一句这一步做什么）。Trigpoint 先在索引里核对每个 id，不存在的连同几个相近的候选退回给 agent 重交；再在静态调用图里查相邻两步的关系：上一步调用下一步、下一步调用上一步（常见于数据回到调用方，但数据往哪边走，边里看不出）、同一个函数调用了这两步（谁先谁后边里看不出），或者静态分析看不到任何关系，并标出依据的边是已解析、多候选还是 AI 推断。核对过的流程在回答里显示成一张卡片：点某一步，地图飞过去并选中它，问答栏留在原处；点“在地图上看整条流程”，地图选中所有步骤并缩放到全部可见，块上挂着步骤序号，只要选中的块里都有这张卡片的步骤（在地图上自己点也算，方法所在的类、缩远后所在的文件都算），序号就一直在。回答正文里用反引号写的符号 id 和文件路径（可带 `:行号`）也都能点。

## 开发

```bash
# Python
uv venv && . .venv/bin/activate
uv pip install -e ".[dev]"
pytest
# 含真实 pi 的端到端测试（模拟模型服务，不花钱）：
TRIGPOINT_HOME=/tmp/tp-e2e trigpoint setup-agent && TRIGPOINT_E2E_HOME=/tmp/tp-e2e pytest

# 前端（React + React Flow），产物输出到 src/trigpoint/web/dist
cd web && npm install && npm run build
npm run dev   # 开发模式，把 /api 代理到 127.0.0.1:7420（另开终端运行 trigpoint --no-open）

# 打包：构建 wheel 时如果前端没构建，会自动调用 npm 构建
uv build
```

发布到 PyPI 的 wheel 自带构建好的前端，最终用户不需要 Node.js。

### PR 自动审查

本仓库分支上的非草稿 PR 在打开、推送新提交、重新打开或从草稿转为正式时，`.github/workflows/pi-review.yml` 会用 pi 调用智谱 GLM（默认 `zai-coding-cn/glm-5.3`）审查，并在 PR 上留一条评论，之后每次推送原地更新；fork 来的 PR 拿不到 Secret，不审查。审查用的提示词在 `.github/pi-review/prompt.md`；pi 只有只读工具，拿不到 GitHub token。评论里带一个隐藏的结论标记，负责这个 PR 的 Claude 据此核实并决定合并还是打回，规则见 `CLAUDE.md`。

需要的配置（仓库 Settings → Secrets and variables → Actions）：

- Secret `GLM_API_KEY`：智谱 API key。没有时 `review` 检查只带一条警告、直接显示通过，不会留评论，所以不能把它当作审查通过。
- Variable `PI_REVIEW_BASE_URL`（可选）：按量付费的 key 设为 `https://open.bigmodel.cn/api/paas/v4`；GLM Coding Plan 的 key 不用设。
- Variable `PI_REVIEW_MODEL`（可选）：换模型，例如 `zai-coding-cn/glm-5.4`。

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
  graph.py            总览 / 模块 / 符号视图的数据（对比时把删掉的文件放回地图）
  workspace/          文件树、分支、PR 对比（规则和用例，不直接调用 git）
    model.py              分支、PR、文件改动；哪些类和函数算新增/修改的规则
    use_cases.py          列文件、切分支（有未提交改动时拒绝）、对比、检出 PR
    ports.py              它需要的版本控制和 PR 来源接口
  adapters/           workspace 接口的实现
    git_cli.py            git 命令行：ls-files、for-each-ref、switch、merge-base + diff
    github_cli.py         gh 命令行：列出 PR、检出 PR
    plain_directory.py    不在 git 仓库里的目录：只有文件树
  server.py           FastAPI：JSON API、agent 流式接口、前端静态文件；组装 workspace 用哪些实现
  agent.py            问答：在所选后端上开对话 + 只读工具实现
  agent_tools.py      所有后端共用的工具定义（只读工具 + AI 解释的提交工具）
  backends/           可插拔 agent 后端：pi.py（pi RPC）、claude_code.py（claude -p stream-json）
  mcp_server.py       把工具作为 stdio MCP 服务提供给 Claude Code
  ai/                 AI 解释：按需（选中/点开时）一次解释一个模块或目录，按内容哈希缓存，核对答案后写进索引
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
- reviewer 切片：在 PR 对比的基础上，只显示改动的块和它们 1–2 跳的邻居；
- 文件级的行内 diff（右侧显示红绿行），以及修改过的类里具体是哪个方法被删了。
