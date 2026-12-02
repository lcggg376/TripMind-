<div align="center">

<img src="frontend/assets/brand/horizon.svg" width="64" height="64" alt="TripMind 标志">

# TripMind · 小七

用对话规划旅行，在地图上核对每一段路。出发前可以把行程装进手帐，回来后可以点亮去过的城市。

[功能与入口](#features) · [Agent 流程](#agent-flow) · [系统架构](#architecture) · [快速开始](#quick-start) · [开发文档](#docs)

</div>

<a id="features"></a>

## 功能与入口

| 想做什么 | 从哪里开始 | 可以得到什么 |
| --- | --- | --- |
| 规划一次旅行 | 在对话中给出目的地、日期和偏好 | 小七整理旅行需求单，确认后查询天气、检索高德地点，结合开放时间、预约和交通约束安排每天的路线。可以提供攻略链接、粘贴笔记，或明确要求搜索公开小红书攻略。 |
| 调整已保存的行程 | 在对话框输入 `@`，选中要改的行程版本 | 可以改期、替换景点、推荐同一处住宿或补充当地美食。调整后的行程另存为新版本，方便回看原方案。 |
| 核对一天怎么走 | 打开行程详情，切换日期，展开两地之间的交通 | 时间线和地图联动，住宿有专用标记。已查到的路段可查看步行时间、上下车站、换乘和途经站。住宿到景点也能纳入路线，待查路段可以继续补查。 |
| 整理出行资料 | 在行程详情选择「展开行程管理」 | 分栏查看地点、交通、住宿、餐饮、天气、预订、费用、行李清单。餐饮可列当地菜品和参考价，天气按出行日期匹配，超出预报范围时显示待更新状态。 |
| 编辑路线或带走手帐 | 行程详情的「编辑」，或当天标题右侧的路线菜单 | 可拖拽换序、增删和替换地点、调整时间。路线菜单可导出当天或整趟的 PDF、PNG 长图。单日手帐含时间线、路线图和八类明细，整趟手帐另有全程总览。 |
| 点亮去过的城市 | 登录后打开头像 →「我的旅行画像」→「查看旅行足迹」 | 在国内地图搜索城市，点亮或撤销到访。全国视图按省级地区汇总，进入省内可查看已点亮的城市。足迹随账号保存。 |

例如，在长沙三日行程上提出「把旅行改到 12 月 3–5 日，三天住同一家民宿」。打开新版本，可以逐日核对日期、天气和从住处出发的交通。推荐住宿会标明待预订，美食预算与实际费用记录分别展示。

足迹按实际到访手动记录。点亮长沙后，湖南随之点亮。如果长沙是湖南唯一点亮的城市，撤销后湖南也会熄灭。按年份回顾多次旅行的个人时间轴属于后续规划。[足迹与旅行时间轴设计](docs/superpowers/specs/2026-12-01-travel-footprints-design.md)

<a id="agent-flow"></a>

## Agent 流程

[![Agent 流程图。主 Agent 读取旅行需求，调用工具整理攻略、生成或修改行程，将结果带回对话。](docs/images/agent-flow.png)](docs/images/agent-flow.png)

- **新规划**先查当天预报和候选地点。模型为地点补充游览语义，OR-Tools CP-SAT 负责选择、排序和排程。独立校验会触发有限次候选修复，通过后再整理逐段交通。
- **修改行程**先定位历史版本并识别修改范围。改期会校对逐日日期，补住宿会更新相关交通。涉及路线重排时才进入 Planner 和 Reviewer，按需补搜地点或餐饮。
- **对话可继续**。主 Agent 可读取旅行记忆、更新需求单，也可以直接答复。当缺少必要信息或需要取舍时，用户补充后可以续跑。默认 ReAct 路径在当前对话任务内执行规划和修改工具。

实现入口见[主 Agent 工具](app/chat/tools.py)、[新规划与修改子图](app/planning/graph.py)和[日期调整](app/planning/revision_dates.py)。

<a id="architecture"></a>

## 系统架构

[![系统架构图。从桌面和移动网页，经 FastAPI、Runtime 和 Agent 编排，到排程、SQLite 与外部地图和搜索服务。](docs/images/system-architecture.png)](docs/images/system-architecture.png)

| 模块 | 职责 |
| --- | --- |
| Web 与原生客户端 | FastAPI 提供 React Web 工作台。桌面并排展示对话、行程与地图，手机浏览器可切换视图。iOS / Android 的 React Native 客户端复用后端 API，原生功能范围见[移动端说明](mobile-app/README.md)。 |
| API 与 Runtime | FastAPI 校验登录和资源归属。单节点 Runtime 管理排队、并发、取消、重试和等待补充。客户端通过 SSE 接收流式回复，并可按事件序号回放已持久化的任务进度。 |
| 存储与恢复 | SQLite 主库保存会话、需求单、旅行记忆、版本化行程、手动足迹和任务事件。LangGraph 使用独立的 SQLite 检查点恢复对话。 |
| 地图与外部服务 | 高德提供 POI、天气和交通数据，Redis 可选作缓存。主 Agent 与规划模型使用 DeepSeek，部分辅助模型可切换豆包。按需搜索公开攻略使用 Brave Search，并保留来源。 |
| 国内足迹 | Web「旅行画像」通过 FastAPI 的 `/api/footprints` 接口读取、点亮或撤销城市。SQLite 按账号保存到访城市，全国视图据此点亮对应省份。 |
| 旅行手帐 | 手帐从已保存行程生成，由服务端 Playwright 与 Chromium 排版，导出时无需重新请求模型或地图。 |

<a id="quick-start"></a>

## 快速开始

### 1. 安装后端

在含有 `run.py` 的仓库根目录创建 Python 3.12 虚拟环境。

**Windows PowerShell**

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env.local
```

**macOS / Linux**

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env.local
```

复制配置文件这一步仅在首次安装时执行。已有配置直接编辑项目根目录的 `.env.local`。

### 2. 按所用功能配置

| 功能 | 配置 |
| --- | --- |
| 注册、登录、国内足迹 | 启动后即可使用。足迹数据由本地服务提供。 |
| AI 对话与旅行规划 | 在 `.env.local` 填写 `DEEPSEEK_API_KEY`。查询地点、天气与交通还需高德 **Web 服务** Key，变量名为 `AMAP_API_KEY`。 |
| 浏览器中的高德底图 | 填写高德 **Web 端 JS API** 的 `AMAP_JS_KEY`、`AMAP_JS_SECURITY_CODE`。底图不可用时，有坐标的地点仍可用相对位置示意查看。 |
| 搜索公开攻略 | 填写 `BRAVE_SEARCH_API_KEY`。用户也可以直接粘贴资料。 |
| Redis 缓存 | 模板预填本机地址。使用其他地址时修改 `REDIS_URL`，不用时留空。 |

密钥和模型选择详见[环境模板](.env.example)、[模型配置](LLM_PROVIDERS.md)。服务凭据可在[高德开放平台](https://lbs.amap.com/)和[DeepSeek 平台](https://platform.deepseek.com/)获取。

**启用旅行手帐导出**时，在运行后端的同一账号下安装 Node.js 18+、项目依赖和 Chromium。Linux 服务器还需安装中文字体，例如 Noto CJK。

```sh
npm ci
npx playwright install chromium --only-shell
```

已有 Node.js 或 Chromium 可执行文件时，可通过 `TRIPMIND_NODE`、`TRIPMIND_CHROMIUM` 指定路径。Web 页面由 FastAPI 直接提供，浏览器需能加载入口引用的 React、Babel 等 CDN 资源。

### 3. 启动

```sh
python run.py
```

打开 [TripMind 本地首页](http://localhost:8765)，注册或登录。第一次可以试试「元旦去南京两天，喜欢博物馆，希望每天下午留一段自由时间」。修改 `.env.local` 后重启服务。

<a id="docs"></a>

## 开发与文档

| 想了解什么 | 入口 |
| --- | --- |
| 任务调度、SSE 与检查点 | [Agent Runtime](docs/agent-runtime.md) |
| 攻略采纳与逐段交通 | [探索结论与验收标准](docs/小红书攻略与详细行程探索/探索结论与验收标准.md) · [交通字段与回放](docs/小红书攻略与详细行程探索/逐段交通字段与回放.md) |
| 国内足迹与个人旅行时间轴的进度 | [设计文档](docs/superpowers/specs/2026-12-01-travel-footprints-design.md) · [分阶段任务清单](openspec/changes/add-city-footprints-and-travel-timeline/tasks.md) |
| 行程管理与手帐导出 | [行程管理界面](frontend/trip-management.jsx) · [手帐排版](app/planning/journal.py) · [导出回归测试](tests/test_day_export.py) |
| Web 与 iOS / Android 开发 | [Web 交互说明](docs/frontend-migration.md) · [原生客户端运行指南](mobile-app/README.md) |
| 产品与规划评测 | [项目介绍页](launch-page.html) · [产品展示素材](promotion/xiaohongshu/README.md) · [评测说明](tests/travel_benchmark/README.md) · [OpenSpec](openspec/) |

流程图描述默认配置 `CHAT_AGENT_MODE=react`、`PLANNING_VARIANT=A`。B / C 是可选规划实验，评测结果需结合所用流程解读。

### 运行测试

在项目根目录激活虚拟环境，按上面的步骤安装手帐渲染依赖后执行后端与 Web 状态测试。

```sh
python -m pip install pytest
python -m pytest
npm test
```

浏览器联调另开终端运行 `python run.py`，安装完整测试浏览器后执行以下命令。

```sh
npx playwright install chromium
npm run test:browser
```
