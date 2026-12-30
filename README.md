# 个性化求职本地系统（job-system）

一套跑在自己电脑上的求职作战系统：**画像素材库 + 岗位匹配评分 + 投递流水线 + 技能差距分析 + 简历制作器 + 本地看板**。
纯本地运行、数据不上传、核心零第三方依赖、不消耗 AI 额度。

> 仓库里只有**代码与示例数据**。你的简历、手机号、投递记录都在 `data/` 下，已被 `.gitignore` 排除，
> 不会因为 push 而泄露。clone 后跑一次 `python scripts/setup.py` 即可生成自己的副本。

## 从零开始（clone 后）

```bash
git clone <repo-url> && cd job-system
python -m pip install -r requirements.txt -i https://pypi.org/simple

python scripts/setup.py                         # 从 *.example 生成个人数据（会问姓名/电话/邮箱）
python scripts/setup.py --from-md 我的简历.md    # 已有 Markdown 简历：直接迁移
python scripts/setup.py --yes                   # 全用示例值，先跑起来看看

python scripts/jobhunter.py serve --open        # 打开看板
```

`setup.py` 做四件事：复制示例配置 → 填基本信息 → 初始化数据库 → 打印下一步。

### 哪些文件属于「你的数据」

| 路径 | 内容 |
|---|---|
| `data/profile.json` | 画像、技能权重（匹配分依据） |
| `data/resume.json` | 结构化简历（简历制作器的编辑对象） |
| `resumes/master/resume-master.md` | 简历 Markdown 主源（旧链路用） |
| `data/projects/*.md` | 项目 STAR 卡（面试素材） |
| `data/target-employers.md` | 目标单位观察清单 |
| `data/jobhunter.db` | 岗位库、投递时间线、面试记录 |
| `resumes/source/` `output/` `backups/` | 原始简历、导出物、自动备份 |

以上全部不进版本控制；同名的 `*.example.*` 是模板，会进库。

### 想改成自己的方向

- **换目标行业 / 地区** → 改 `data/profile.json` 的 `target` 与 `skills`；企业库 `data/employers.json` 整份替换即可。
- **换技能关注点** → `data/market-skills.json` 是差距分析的参照词表，按目标岗位增删。
- **换投递节奏** → `data/settings.json` 里各状态的预期停留天数。

## 桌面应用（推荐入口）

双击桌面上的 **「求职作战看板」** 图标即可启动：有独立窗口和任务栏图标，没有浏览器地址栏、没有黑色控制台窗口，关窗即退出（不残留后台进程）。

### 技术方案

| 层 | 选型 | 为什么 |
|---|---|---|
| 窗口壳 | pywebview 6（Windows 后端 = WinForms + WebView2） | 复用系统自带 WebView2，不用打包浏览器内核 |
| 页面 | 现有单文件 HTML 看板 | 与浏览器版同一套代码，不维护两份 UI |
| 服务 | `jobhunter.Handler`（标准库 http.server） | 后台线程绑 127.0.0.1:8650，daemon 线程随窗口退出 |
| 打包 | PyInstaller 6（onefile + windowed） | 单文件 exe，图标与资源内嵌 |
| 图标 | Pillow 逐尺寸渲染 → 手工封装 ICO | Vista+ 允许 ICO 内嵌 PNG，每个尺寸单独画，16px 不糊 |
| 快捷方式 | ctypes 直调 `IShellLinkW` + `IPersistFile` | 零依赖，绕开本机被拦的 PowerShell COM |

没选 Electron（运行时 100MB+，为一个本地看板不划算）和 Tauri（要 Rust 工具链）。成品 exe **13.9 MB**，依赖系统已有的 WebView2。

### 构建与安装

```bash
python scripts/make_icon.py      # 1. 生成 assets/app.ico（16~256 共 7 个尺寸）
python build.py                  # 2. 打包 dist/JobSystem.exe（约 18.6MB，自带示例数据）
python install.py                # 3. 建桌面 + 开始菜单快捷方式（自动先构建）
python install.py --uninstall    # 只删快捷方式，不动 data/ 里的求职数据
```

调试相关：
- `python build.py --console` —— 保留控制台，能看到 exe 启动崩溃的 traceback；
- `python build.py --onedir` —— 目录模式，启动更快，便于排查缺依赖；
- `JOBSYSTEM_PROBE=1 python desktop.py` —— 把 WebView2 实际视口/DPR 写进 `data/_probe.json`，排查布局问题。

### 免安装版（发给不装 Python 的人）

`python build.py` 产出的 `dist/JobSystem.exe` 是**自包含**的：

- 拷到任意空目录双击即用，首次运行自动在同目录铺开 `data/`（内置示例画像与简历）；
- 不需要 Python、不需要 `setup.py`、不需要联网；
- 系统要求：Windows 10/11 + WebView2 运行时（装过 Edge 的机器都有）；
- 18.6 MB 单文件，打包时**只带 `*.example.*` 示例数据，绝不含你的真实简历**。

发给别人的两种方式：

```bash
python build.py        # 产出 dist/JobSystem.exe
# ① 直接把 exe 传 GitHub Releases
# ② 或打包成 zip（exe + 使用说明）一起发
```

源码版与免安装版共用同一套数据格式：把仓库里的 `data/` 复制到 exe 旁边，
就能用同一个岗位库继续操作，反之亦然。

### 数据如何定位（重要）

数据（`data/`、`resumes/`）**不打进 exe**——那是可写资产，打进只读包内改了也存不住。
exe 启动时按「自身目录 → 上一级 → 上两级」找 `data/profile.json`，所以放在 `dist/` 或项目根都能跑，两种布局都兼容。

分发给他人：整个 `job-system` 目录一起复制（至少 `dist/JobSystem.exe` + `data/` + `resumes/`）。

### 实现上踩过的三个坑（改这块前先看）

- **DPI**：不声明 DPI 感知时，WebView2 视口比窗口大一圈，右侧页签直接被裁；但声明之后窗口尺寸必须传**逻辑像素**，再乘缩放比会把窗口撑出屏幕。
- **打包漏模块**：`jobhunter` 若在 `main()` 里动态导入，PyInstaller 静态分析看不到，exe 启动即静默消失；改为顶层导入并加 `--paths scripts`。
- **快捷方式图标**：`IShellLink::SetIconLocation` 的 vtable 索引是 **17**，16 是 `GetIconLocation`，写错会静默失败（图标变空白）；且必须传绝对路径。

## 快捷启动（备用方式）

不装桌面应用也能用：双击项目根目录的 **`启动看板.bat`**：自动探测 Python → 启动看板 → 自动打开浏览器。
控制台窗口关闭时服务停止；若 8650 端口已有看板在运行，脚本会直接复用并只打开浏览器。

> 想在桌面留入口：右键 `启动看板.bat` → 发送到 → 桌面快捷方式。

## 快速开始

```bash
cd job-system

# 1. 初始化（首次）
python scripts/jobhunter.py init

# 2. 录入一个岗位（JD 存到 jd.txt 后）
python scripts/jobhunter.py add-job --company "XX科技" --title "嵌入式开发实习" \
  --location "北京" --tags "STM32,实习" --jd-file jd.txt

# 3. 看匹配分与详情
python scripts/jobhunter.py match 1
python scripts/jobhunter.py show 1

# 4. 投递状态流转
python scripts/jobhunter.py pipeline 1 --to evaluated
python scripts/jobhunter.py pipeline 1 --to applied --note "Boss 直聘投递"

# 5. 漏斗统计 / Web 看板
python scripts/jobhunter.py stats
python scripts/jobhunter.py serve        # http://127.0.0.1:8650

# 6. JD 定制简历建议 → 定制 → 导出 Word
python scripts/jobhunter.py tailor 1
python scripts/export_docx.py output/resumes/variants/resume-1-XX科技-建议.md
```

## 目录结构

```
job-system/
├── desktop.py                # 桌面应用入口（原生窗口 + 内嵌服务）
├── build.py                  # 一键打包 dist/JobSystem.exe
├── install.py                # 安装/卸载：桌面与开始菜单快捷方式
├── 启动看板.bat              # 备用启动方式（浏览器）
├── assets/app.ico            # 应用图标（窗口/任务栏/快捷方式共用，7 尺寸）
├── web/resume-editor.html    # 简历制作器（单文件前端，无构建）
├── data/
│   ├── profile.example.json  # 画像模板（setup 后生成 profile.json，后者不进库）
│   ├── resume.example.json   # 简历模板（setup 后生成 resume.json）
│   ├── settings.json         # 跟进节奏（各状态预期停留天数）+ 周目标
│   ├── market-skills.json    # 市场技能词表（差距分析的参照系）
│   ├── employers.json        # 示例企业库（可整份替换）
│   ├── projects/example-*.md # 示例项目卡（自己的卡用同名规则，不进库）
│   ├── questions/*.md        # 面试题库
│   └── jobhunter.db          # SQLite：岗位 + 时间线 + 面试记录（不进库）
├── resumes/master/resume-master.example.md   # 简历 Markdown 模板
├── output/
│   ├── resumes/variants/     # 按岗位/侧重点定制的简历（不进库）
│   ├── weekly/               # 生成的周报（不进库）
│   ├── examples/             # 看板截图等演示素材
│   └── export/               # CSV 导出
├── dist/                     # 构建产物 JobSystem.exe（不进库）
├── backups/                  # 自动备份（不进库）
└── scripts/
    ├── setup.py              # ★ 初始化个人数据（clone 后先跑这个）
    ├── jobhunter.py          # CLI + Web 看板与 API（纯标准库）
    ├── insights.py           # 跟进提醒 / 差距分析 / 周报 / 面试复盘（纯函数）
    ├── resume_schema.py      # 简历数据模型：md↔json、归一化、校验
    ├── resume_engine.py      # 简历侧重引擎（只重排不改写）
    ├── resume_docx.py        # 结构化简历 → Word（python-docx）
    ├── migrate_resume.py     # Markdown 主源 → resume.json（一次性迁移）
    ├── export_docx.py        # Markdown → Word（旧链路）
    ├── make_icon.py          # 生成多尺寸 app.ico
    └── make_shortcut.py      # 创建 .lnk（ctypes 调 COM，零依赖）
```

## 命令一览

| 命令 | 说明 |
|---|---|
| `init` | 初始化数据库 |
| `add-job --company --title [--location --url --tags] [--jd-file]` | 录入岗位（JD 走文件或 stdin） |
| `list [--status]` | 岗位列表（按匹配分排序） |
| `show <id>` | 详情 + 投递时间线 |
| `match <id>` | 重算匹配分并输出命中/缺失技能 |
| `pipeline <id> --to <状态> [--note]` | 投递状态流转 |
| `stats` | 状态分布 + 转化漏斗 |
| `tailor <id>` | 生成 JD 定制建议书 |
| `gen-resume [<id>] [--emphasis auto\|embedded\|power\|vision\|general] [--intent "…"] [--focus "词1,词2"] [--docx]` | 按侧重点生成定制简历（只重排主源，不新增经历） |
| `export` | 导出 CSV（utf-8-sig，Excel 直开） |
| `employers [--category] [--region] [--keyword]` | 查预存企业库（26 家，含官方招聘入口） |
| `backup` | 备份数据库到 backups/ |
| `followup [--json]` | 待跟进提醒：按「当前状态停留天数」判超期，给可执行建议 |
| `gap [--top N] [--json]` | 技能差距：JD 要什么 vs 我有什么，分四级给动作 |
| `weekly [--days 7] [--out 路径]` | 生成周报 Markdown（默认存 output/weekly/） |
| `interview add\|list\|stats` | 面试复盘：记录题目与自评、看高频题 |
| `serve [--port 8650]` | 启动本地 Web 看板 |

状态机：`collected → evaluated → applied → written_test → interviewing → offer`；任意非终态可 → `rejected` / `dropped`；终态不可再流转。

## 看板与简历工作台

`serve` 启动后可做全部日常操作，不必回到命令行：

- **看板页**：漏斗可视化、状态卡片筛选、关键词搜索、行点击详情抽屉（JD / 技能命中缺失 / 投递时间线 / 状态流转）、**＋ 新增岗位**（粘贴 JD 即自动评分）、**顶部待办条**（超期未推进的岗位数，点「去看看」跳洞察页）
- **洞察页**：技能差距清单（四级分类 + 条形图）、一键周报、被反复问到的面试题
- **简历工作台**：左侧直接编辑并保存简历主源（自动备份到 `backups/resume/`）；右侧选岗位 + 侧重点生成定制简历、预览 Markdown、一键导出 Word
- **企业库**：26 家**示例**企业（电网/发电/装备/电建/军工/省属），按类别与关键词筛选，直达官方招聘入口，可一键带入新增岗位表单。示例以西南地区电力/自动化单位为主，可按自己目标地区整份替换 `data/employers.json`
- **岗位抽屉内**：状态流转 + **面试复盘**（记轮次/日期/题目/自评，自动进高频题统计）

### 投递节奏与待办（`followup`）

`data/settings.json` 里给每个状态配一个「正常停留天数」，超过就进待办。默认值：

| 状态 | 预期停留 | 超期后该干什么 |
|---|---|---|
| 已收集 | 3 天 | 跑 match 看差距，不匹配就 dropped，别占着看板 |
| 已评估 | 3 天 | 投递窗口比准备时间短，先投再看 |
| 已投递 | 14 天 | 走官方渠道查进度，或找 HR/内推礼貌问一次 |
| 笔试 | 7 天 | 同时准备面试，别等通知才开始 |
| 面试中 | 10 天 | 发感谢信顺带问进度，超过两周基本可判冷处理 |

直接改数字即可，刷新看板立刻生效。**停留天数按「最后一条状态流转」算，不是按录入时间**，所以在详情抽屉里流转一次就会重置计时。

### 技能差距分析（`gap`）

口径很关键：`score_jd` 里的 `missing` 语义是「JD 没提到我有这个」，**不等于「岗位要但我不会」**。把 missing 求和会得出完全错误的结论。真正的差距用独立词表算：

1. `data/market-skills.json`（32 条央国企/嵌入式常见要求）去所有 JD 里捞，得到「市场要求什么、被提到几次」；
2. 对照 `profile.json` 的技能池判断我到底会不会；
3. 再对照**简历主源**和**项目卡**两份文本，判断这份能力有没有落笔——证据只认这两份文本，技能清单里写一行不算数。

于是分出四级，每级对应不同动作：

| 等级 | 含义 | 动作 |
|---|---|---|
| `write` 改简历 | 项目卡有素材、简历没写 | 十分钟见效，先做 |
| `learn` 要补 | 画像里确实没有，但 JD 高频 | 决定投递命中率 |
| `weak` 补证据 | 技能清单声明了，简历和项目卡都没有例子 | 补经历，或从简历删掉，否则追问就穿帮 |
| `have` 已占住 | 简历已写明 | 只做统计 |

> 项目卡 05（本系统）登记在 `profile.json` 的 `portfolio` 而非 `projects`，不参与证据判断——它正文里提到「C++/RTOS 是虚标」，算进语料会被误当成证据。

### 周报与面试复盘

- `weekly` 按 events 表的真实流转统计，含本周动作、目标完成度（`settings.weekly_goal`）、累计转化漏斗、待跟进清单、下周重点（直接引用 gap 结论）。
- `interview add --job 3 --round 技术面 --at 2026-10-28 --rating 3 --questions-file q.txt`，题目按行切分；`interview stats` 聚合出现 ≥2 次的题——反复问的就是这家单位真正在意的。

### 企业库数据

`data/employers.json`：每家企业含 `name/group/category/region/province/priority/recruit/channel/fit/undergrad/notes`。
招聘入口**只收录官方渠道**（如国网 `zhaopin.sgcc.com.cn`、南网 `zhaopin.csg.cn`、华电 `rencaishichang.chd.com.cn`）；
标 `todo` 的入口未核实，使用前须以官网公告为准。数据更新日期见文件 `updated` 字段。

### 本地 API

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/jobs` · `/api/jobs/<id>` | 列表 / 详情（含 score_detail + events） |
| POST | `/api/jobs` | 新增岗位（company/title 必填，jd 参与评分） |
| POST | `/api/jobs/<id>/status` | 状态流转 |
| GET | `/api/stats` | 卡片 / 漏斗 / 近期 |
| GET | `/api/followup` | 待跟进清单（超期天数 + 建议动作） |
| GET | `/api/gap` | 技能差距（四级分类 + 优先级排序） |
| GET | `/api/weekly?days=7` | 周报 Markdown |
| GET · POST | `/api/interviews[?job_id=3]` | 面试记录（列表 + 全局统计）/ 新增一条 |
| GET | `/api/presets` | 侧重点预设 |
| GET | `/api/employers?category=&region=&q=` | 企业库（含官方招聘入口） |
| GET · PUT | `/api/resume/master` | 读取 / 保存简历主源（保存前自动备份） |
| GET · PUT | `/api/resume/data` | 结构化简历读写（简历制作器用） |
| GET | `/api/resume/templates` | 模板清单（前端不硬编码） |
| POST | `/api/resume/docx` | 结构化简历 → Word |
| POST | `/api/resume/markdown` | 结构化简历 → Markdown（供老链路） |
| GET | `/resume-editor` | 简历制作器页面（不是 API） |
| GET | `/api/resume/variants` | 变体列表 |
| POST | `/api/resume/variants` | 生成变体（job_id / emphasis / intent / focus） |
| GET | `/api/resume/variants/<name>` | 读取变体 Markdown |
| POST | `/api/resume/variants/<name>/docx` | 导出 Word |

## 简历制作器（结构化编辑）

入口：看板「简历工作台」页签顶部的 **打开简历制作器 →**，或直接访问 `/resume-editor`。

### 为什么要有它

原来简历主源是 `resume-master.md`，纯文本能排版、能导出，但做不到三件事：**换模板、调模块顺序、字段级编辑**。所以引入 `data/resume.json` 作为可编辑主源，Markdown 降级为**导出格式之一**（`resume_schema.to_markdown()` 反向导出，`gen-resume` / `tailor` 老链路继续可用）。

首次使用需迁移一次：

```bash
python scripts/migrate_resume.py          # resume-master.md → data/resume.json
python scripts/migrate_resume.py --force  # 覆盖已有的 resume.json
```

### 数据模型（故意做浅）

| 层 | 内容 | 说明 |
|---|---|---|
| `basics` | 姓名 / 求职意向 / 联系方式[] | 固定字段 |
| `sections[]` | 有序段落 | `kind=list`（纯要点）、`kind=entries`（小标题 + 要点） |
| `theme` | 模板 / 主题色 / 字号 / 行距 | 只影响呈现，不动内容 |

**不做**「学校 / 专业 / 起止时间」这种强 schema 表单——那是从零填简历的做法，对已有 Markdown 内容是倒退。通用「段落 + 条目」模型既撑得起模板与排序，又不逼人填一堆用不上的字段。

### 四个核心环节

1. **模板展示** —— 4 套：经典单栏（央国企最稳）、现代双栏（色块标题条）、极简留白、紧凑一页。顶栏切换即时生效，主题色任意调。
2. **内容填写** —— 左侧表单：基本信息 + 每段一张卡片；条目可增删，段落可上移/下移/隐藏/删除。
3. **实时预览** —— 右侧 A4 纸张（210×297mm），按容器宽度自动缩放；改一个字立刻反映到版面上。
4. **预览与导出** —— PDF（浏览器打印，`@page A4`，打印时自动隐藏编辑器）、Word（`resume_docx.py`，控制字号/边距/标题下划线）、Markdown（反向导出，供老链路使用）。

编辑自动保存（防抖 700ms），保存前旧版备份到 `backups/resume/`。

### 关键设计取舍

| 取舍点 | 选择 | 代价 / 理由 |
|---|---|---|
| 结构化程度 | 浅（段落 + 条目） | 换模板、排序都够用；极端定制能力弱于字段级 schema |
| 前端 | 原生 JS 单 HTML，零构建 | 可直接打进 exe；代价是代码量比 Vue 方案多 |
| 模板实现 | 同一套 DOM + 4 组 CSS | 加模板只需写 CSS，不用复制结构；代价是模板自由度受限 |
| 预览缩放 | `transform: scale` + 绝对定位 | 所见即所得；纸张必须脱离文档流，否则 794px 布局宽度会撑破容器 |
| PDF 导出 | 浏览器打印 | 零依赖、中文字体不折腾；代价是要在打印对话框选「另存为 PDF」 |
| Word 导出 | 后端 python-docx，**进程内生成** | 版式与中文字体可控，且不需要外部解释器；代价是 exe 体积 +10MB |

### 已知限制

- 段落排序用 ↑↓ 按钮，没做拖拽（拖拽要处理触摸/滚动冲突，收益不抵成本）；
- 内容超过一页时，第二页顶部没有页边距（浏览器 `@page` 的固有限制），建议用「紧凑一页」模板压回一页；
- PDF 走系统打印对话框，需要手动选「另存为 PDF」（换来的是零依赖与所见即所得）。

> 早期版本用子进程调托管 venv 生成 Word，实测在 windowed 打包下会导致主进程在导出完成后退出；
> 已改为把 python-docx 打进包、进程内生成，源码环境缺依赖时才回退子进程。

## 匹配分口径

`score = 100 × Σ(命中技能权重) / Σ(全部技能权重)`，技能别名在 JD 中做子串匹配（不区分大小写）。
权重在 `data/profile.json` 的 `skills` 数组中，按目标岗位定制，可随时人工调整。该分数是**确定性关键词覆盖度**，零成本；需要语义级润色时再接外部 AI 工具。

## 与 AI 助手配合（可选）

CLI 被设计成可被脚本或 AI 助手驱动：命令都是确定性的，关键命令支持 `--json` 输出便于解析。
如果你有自己的助手，可以直接让它照上面的命令表操作，例如「录入这个 JD」「给岗位 3 生成定制简历」。
本仓库不包含任何助手配置，只是一个纯本地工具。

## 备份与版本

- `git` 管理本目录（`.gitignore` 已排除 backups/）；改完大动作建议 commit 一次。
- 删除/批量改动前先 `python scripts/jobhunter.py backup`。

## 实施进度

- [x] P0 骨架 + 画像 + 3 张项目 STAR 卡 + 简历主源 v1
- [x] P1 岗位库 + 匹配评分 + 投递流水线（CLI）
- [x] P2 Web 看板 + JD 定制建议 + Word 导出脚本
- [x] P3 题库种子（embedded-core.md）
- [x] P3 投递节奏提醒 + 待办条（`settings.json` 可调）
- [x] P3 技能差距分析（市场词表 + 证据四级分类）
- [x] P3 周报生成 + 面试复盘与高频题聚合
- [x] P4 桌面应用：原生窗口 + 单文件 exe + 自制图标 + 桌面/开始菜单快捷方式
- [x] P4 简历制作器：结构化数据 + 4 套模板 + 实时 A4 预览 + PDF/Word/Markdown 三路导出
- [ ] P3 简历主源按反馈持续迭代、秋招模式切换


## 隐私与许可证

- 本仓库只包含代码与虚构示例数据：示例姓名、学校均为虚构，邮箱为 example 域名，手机号为占位号；截图均为演示数据，不代表真实投递记录。
- 个人数据（profile、简历、投递记录、数据库）默认被 `.gitignore` 排除，只保存在本地。
- 示例企业库中的招聘入口为各单位官方公开渠道，使用前请以官网公告为准，企业库可整份替换为自己的目标清单。
- 本项目以 MIT 许可证开源，见 [LICENSE](LICENSE)。
