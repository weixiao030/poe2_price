<div align="center">

# ⚗️ POE1 / POE2 物价补丁

**为《Path of Exile 1 / 2》国际服（官服 / Steam / Epic）与国服（WeGame）自动抓取行情、标注物品名与碑牌词缀参考价的桌面工具**

<p>
  <a href="https://github.com/weixiao030/poe2_price/releases/latest">
    <img src="https://img.shields.io/github/v/release/weixiao030/poe2_price?label=最新版本&color=176b55&style=flat-square" alt="Latest Release" />
  </a>
  <img src="https://img.shields.io/badge/平台-Windows%2010%2F11%20x64-0078D4?style=flat-square&logo=windows" alt="Windows x64" />
  <img src="https://img.shields.io/badge/UI-Electron%20%2B%20Vue%203-47848f?style=flat-square&logo=electron" alt="Electron Vue 3" />
  <img src="https://img.shields.io/badge/Python-3.13.17-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.13.17" />
  <img src="https://img.shields.io/badge/.NET-8.0.34-512BD4?style=flat-square&logo=dotnet" alt=".NET 8.0.34" />
  <a href="./使用许可.md">
    <img src="https://img.shields.io/badge/许可-开源免费%20%7C%20禁止商用-D93F0B?style=flat-square" alt="License" />
  </a>
</p>

<p>
  <a href="https://github.com/weixiao030/poe2_price/releases/latest">📦 下载最新版</a> ·
  <a href="docs/release-notes.md">📋 本次发布说明</a> ·
  <a href="更新日志.md">📝 完整更新日志</a> ·
  <a href="https://www.caimogu.cc/post/2403703.html">💬 踩蘑菇社区</a> ·
  <span>👥 聊天 / Bug 反馈群：<strong>168887742</strong></span>
</p>

</div>

> [!WARNING]
> **风险与使用提示**：本工具会修改游戏客户端资源文件（`Content.ggpk` / `Bundles2`），与其他第三方补丁一样**存在封号风险**。请确认可接受风险后再使用，并且务必在**完全关闭游戏与启动器**后运行更新或还原。**本软件完全免费开源，严禁商业使用或倒卖。**

---

## 📸 界面与效果预览

<p align="center">
  <img width="880" alt="桌面工作台与效果预览 1" src="https://github.com/user-attachments/assets/fa84867b-a49e-43a9-8247-884cd320649c" />
  <br />
  <img width="880" alt="桌面工作台与效果预览 2" src="https://github.com/user-attachments/assets/3b31063d-1289-4fbf-94da-0e6f5345ec23" />
</p>

---

## ✨ 核心特性

| 模块 | 能力说明 |
| :--- | :--- |
| **双版本 · 三服全兼容** | 统一桌面端支持 **POE1 & POE2**，覆盖官服独立端（`Content.ggpk`）、Steam / Epic（`Bundles2`）与国服 WeGame（`Bundles2`），缓存与还原备份按游戏与目录完全隔离。 |
| **通货与传奇智能标价** | POE1 用 `C / D` 显示，通货和传奇随行情分别配色，可一键切换纯文字。POE2 用 `E / C / D` 显示，小数截断不进位。 |
| **POE2 碑牌与词缀实时行情** | 独立开关控制「碑牌底材 / 暗金价格」与「碑牌词缀价格」；双服均自动取最新普通赛季行情，支持魔法/稀有双中位价动态合并、单笔挂牌与同季历史补价（`*` 标示低样本参考），不影响英文底材过滤器匹配。 |
| **POE2 岛屿传言评级提示** | 可选在岛屿传言名称中追加对应地图与 **S / A / B / C** 评级，支持单独开启或一键清理还原。 |
| **POE1 国际服一键汉化** | 桌面端内置独立入口，多镜像校验官方 SHA256 下载 `PoeChinese3`，支持自动识别汉化、简体/繁体或跟随游戏配置。 |
| **安全写入 · 随时还原** | 写入前校验游戏进程、独占锁与索引代次，写入后逐项读回校验；自动维护客户端专属物理/逻辑还原基线，支持一键无损还原。 |
| **托盘常驻 · 每小时自动更新** | 支持开机自启静默驻留托盘、每小时按已保存配置自动更新（游戏运行时每 2 分钟避让重查，失败按 1/5/15 分钟退避）。 |
| **签名在线更新 · 开箱即用** | 安装版内置已校验的 **Python 3.13.17 + .NET 8.0.34** 运行环境，免额外配置；支持 **Ed25519** 验签的 NSIS 差分/完整在线更新（国内主源与 5 个备用镜像），支持跨版本直升。 |

---

## 🚀 快速上手

### 1. 下载与安装

前往 [GitHub Releases](https://github.com/weixiao030/poe2_price/releases/latest) 下载最新安装程序：

- `POE-Price-Patch-<版本号>-x64-Setup.exe`：Windows x64 完整安装版（普通用户只需下载此文件）。
- `SHA256SUMS.txt`：发行文件校验摘要。

运行安装程序并选择安装位置，通过快捷方式启动即可。**无需放进游戏目录**，也无需本机安装 Python 或 .NET。

> [!TIP]
> **从 0.x 旧版迁移**：直接运行新版 Setup 安装即可自动保留现有设置与游戏目录备份。后续版本可直接在软件内「检查更新」跨版本直升。

### 2. 日常使用流程

1. 等待游戏官方客户端完成更新，然后**彻底关闭游戏本体与启动器**。
2. 打开 `POE 物价补丁`，在顶部切换 **POE 2** 或 **POE 1**，点击「自动识别」或手动选择包含 `Content.ggpk` / `Bundles2\_.index.bin` 的游戏根目录。
3. 核对价格赛季（默认「自动跟随最新赛季」，也可手动固定历史赛季）与补丁内容开关（通货、传奇、碑牌价格、碑牌词缀、岛屿传言提示）。
4. 点击底部 **「开始更新物价」** 并确认，窗口实时展示抓取、校验与写入日志；需要撤销时点击 **「还原补丁」**。
5. 可在「运行记录」查看最近 50 次任务日志，在「引用设置」配置主题、自定义背景、托盘、开机自启与每小时自动更新。

> [!IMPORTANT]
> **搭配第三方功能/汉化补丁时的顺序**：
> 1. 先安装匹配当前游戏版本的第三方功能/字体/汉化补丁，再运行本工具更新物价。
> 2. 需要更换或卸载第三方功能补丁前，请先在本工具中点击「还原补丁」。
> 3. 请妥善保留游戏根目录中的 `.poe1-price-patch` / `.poe2-price-patch` 专属还原备份，勿手动删除或覆盖索引。详见 [兼容性说明](docs/archive/reports/2026-12-14_POE2国服价格与功能补丁兼容性.md)。

---

## 📊 数据源与定价机制

本工具**不使用**官方 Trade 登录接口，所有行情均来自公开聚合源并内置多源独立降级：

| 游戏与服区 | 主数据源 | 补缺 / 专用数据源 |
| :--- | :--- | :--- |
| **POE2 国际服** | `poe.ninja`（通货与传奇） | `poe2scout` 按需补缺，碑牌使用词缀 API 与 `poe.ninja` 整件行情 |
| **POE2 国服** | `poecurrency.top`（`version=2`，本地 OCR 校验） | 国服整件/暗金碑牌 API、国服碑牌词缀（`server=cn`）、国际参考源仅补缺不覆盖 |
| **POE1 国际服** | `poe.ninja` | 同赛季 `poe2scout`（`pc`）补齐普通物品 |
| **POE1 国服** | `poecurrency.top`（`version=1`，本地 OCR 校验） | 普通物品缺价时用国际参考源补齐。传奇使用对应赛季 `poe.ninja` 的参考价 |

### 两代共用的五档配色

在 **补丁内容 → 自定义颜色** 点击色块或输入六位十六进制色值。深浅背景可预览价签。可逐档还原，或选择「恢复流放 2 默认配色」，然后点击「保存配色」。下次手动或每小时自动更新时生效。

| POE1 | POE2 | 默认颜色 |
| :--- | :--- | :--- |
| 低于 1C | E 档 | 原色 |
| 普通 C | 普通 C | 冷蓝 |
| 高价 C，或已换成 D 且不足 1D | 高价 C | 紫色 |
| 1D 起，未达到顶价 | 常规 D | 金色 |
| 顶价 D | 顶价 D | 红金渐变，自定义时为纯色 |

两代仅共享颜色。POE1 低于 1C 显示 `<1C`，其余价格达到 0.1D 时切换为 D。通货和传奇分别按行情分档，可在「执行动态」查看分界。关闭 POE1「动态价签配色」后会使用纯文字，保留已选颜色供 POE2 使用。

POE2 通货、传奇、碑牌名称与词缀默认使用这套配色。各档分界继续按原有行情与汇率计算。

在「补丁内容 → 碑牌显示」中关闭「词缀价签配色」，下次手动或自动更新后，碑牌词缀价签将改为纯文字，例如 `1~2D*`。数字、区间、低样本星号、词缀原有样式和其他价签配色都会保留。关闭「碑牌词缀价格」时，配色开关暂时停用并保留上次选择。「全部开启」会重新开启配色。

<details>
<summary><b>📖 展开查看详细定价规则、OCR 校验与碑牌算法说明</b></summary>

- **统一币种与显示**：POE2 通货、传奇、碑牌底材与词缀统一按本服汇率以 `E / C / D` 阶梯显示（达到 1C 显示 C，达到 1D 显示 D，小数最多两位直接截断不进位，混沌石/神圣石/崇高石及低价条目保留原有隐藏规则）。
- **国服本地 OCR 异常过滤**：通过 `price_sources/poecurrency_pricing.py` 分买卖两侧核对历史均价与上一笔报价，自动识别异常抬价与小数点丢失，不依赖 Token；国服已有报价不会被跨服价差覆盖，详细比价偏差保存在 `output/poe2_price_patch_latest/cn_international_price_comparisons.json`。
- **碑牌词缀与整件连续性**：
  - 碑牌底材、暗金与词缀统一跟随本服最新普通赛季行情，不受普通物价的历史赛季选择影响。
  - 魔法与稀有词缀分别取在售样本中位价：接近时动态合并，差距较大时按升序区间显示。
  - 采集进行中或个别词缀暂无足样本时，依次核对同服同赛季上一轮完整快照、本地记录、单笔挂牌与历史接口报价（低样本标注 `*`），再次更新逐项换新，不覆盖已有足样本价格。
- **赛季目录**  两代游戏都优先读取 poe.ninja。国服按 poecurrency.top 的赛季标识确认可选范围与开季状态。默认自动跟随最新赛季，也可为各游戏和服区单独固定赛季。国服新赛季暂无有效报价时会保留原补丁并提示稍后刷新。
- **只读契约巡检**：数据源巡检脚本见 `物价补丁/tools/audit_price_sources.py` 与 `desktop/scripts/audit-tablet-sources.py`，GitHub Actions 每 6 小时自动执行一次只读健康审计。

</details>

---

## 📝 近期更新（v1.1.23）

### 2026-12-24 · v1.1.23 — 优化软件更新测速切源并维护 12/24 游戏更新
- 优化软件在线更新与 POE1 汉化下载源：移除失效主源 `ghfast.top` 与限流/超时镜像，更新为 `gh.shiina-rimo.cafe`、`hk.gh-proxy.org`、`gh-proxy.com`、`gh.qninq.cn`、`ghproxy.mirror.skybyte.me`、`ghproxy.net` 6 个实测镜像；下载前并行测速自动优先最快的镜像，并将仍有可用备用源时的低速切源阈值提升至 `256 KB/s`（12 秒窗口，末源兜底 `64 KB/s`）。
- 核验 2026-12-24 POE2 国际服与国服客户端资源，修复 `Words.datc64` 内部英文键名与实际英文显示名不一致导致 9+ 件改名传奇（如綺夢、薩弗林的決心、艾許特拉之路、扎伊達的長壽、熔火信條、布萊納巴斯、賓登之角、蘿拉塔裂片、赦免宣言等）在国际服及国服参考补价中漏标的问题。
- 修复 POE1 国服 `poecurrency.top` 混沌石基础单位报价为 0 导致参考币种缺失的问题，并同步更新数据契约基线。

### 2026-12-23 · v1.1.22 — 修复 Windows 8.3 短路径导致更新报错
- 修复部分 Windows 机器（短中文或含空格用户名导致 `%TEMP%` 含 `~1` 8.3 短路径）触发 Windows PowerShell 5.1 路径规范化 Bug，在更新或还原清理临时目录时报错“指定路径 `C:\Users\...~1` 下的对象不存在（退出码 1）”的问题。
- 桌面端与全部 PowerShell 引擎脚本启动时自动将 `TEMP`/`TMP` 及工作目录规范化为 Win32 真实长路径，临时路径清理改为 .NET 安全删除并带容错兜底。

### 2026-12-21 · v1.1.21 — 兼容 DAT 奇数相对字符串偏移
- 修复部分 POE2 客户端因早期版本或第三方补丁在奇数堆基址的数据表中写入奇数相对字符串偏移（如 `0xc0d5f`），导致检测 `BaseItemTypes.datc64` 报错 `invalid string offset / cannot read BaseItemTypes name in row 0` 的问题。
- 同步兼容 `BaseItemTypes.datc64`、`Words.datc64` 与 `EndgameMaps.datc64` 读取奇数相对偏移；新追加字符串仍保持 2 字节相对对齐。

### 2026-12-21 · v1.1.20 — 修复 POE2 旧缓存超长路径导致更新失败
- 修复部分 Windows 机器（用户名较长且默认未开启长路径）在清理旧版 POE2 提取残留（如 `dat_files_latest\npc\...dds.header` 超过 260 字符）时报“找不到路径”并持续中断更新的问题。
- 改用 Win32 `\\?\` 扩展路径 API 安全清理提取缓存（不跟随目录联接、自动去除只读属性），遇到无关残留被占用时改为警告并继续更新。

### 2026-12-21 · v1.1.19 — 全量代码巡检与稳定性加固
- 修复按盘符自动识别 WeGame / Steam / GGG 游戏目录失效、POE2 国服逻辑还原因缺少英文底材表报错、PowerShell 5.1 捕获 stderr 误中断重试与回滚，以及 Windows 10 赛季查询未启用 TLS 1.2 的问题。
- 加固 `BundleExtractor` 写入与解析：Bundles2 索引改用临时文件刷盘后原子替换并清理失败残留包；批量提取兼容第三方不可读路径表；进程检测补齐 Epic 客户端与同目录 `Client.exe`。
- 修复行情与补丁构建隐患：修复碑牌词缀半开区间（`1|#` / `#|-1`）漏标、关闭传奇价格时误关暗金碑牌、POE2 `poe.ninja` 交易分类忽略 `core.primary`、POE1 审计引用币种错误、部分基线 ZIP 压缩报错、岛屿传言超长提示清理及并发 HTTP 缓存超时污染问题。
- 修复桌面端交互与更新稳定性：兼容未知/旧版配置项不再清空历史和目录；保留上次安装失败提醒不被启动检查覆盖；修复托盘退出残留子进程、切源下载旧请求未中止、本地验签期间触发超时、背景浓度滑块拖动卡顿与跨操作异步竞态。

### 2026-12-20 · v1.1.18 — POE2 国服更新与碑牌词缀配色开关
- 已核验 POE2 国服 WeGame 客户端 1.0.0.139 的物价、碑牌词缀和岛屿传言资源。
- 「碑牌显示」新增「词缀价签配色」，默认开启。关闭后仍显示价格、区间和低样本星号，保留词缀原有样式及其他物品的配色。
- 设置自动保存，下次手动或自动更新物价时生效。重复更新会复用相同的碑牌名称和资源路径，减少文件增长。

### 2026-12-19 · v1.1.17 — POE2 物价构建异常恢复
- 更新和还原时直接检查物品名及碑牌引用，避免导出临时表格时中断。检测进程异常退出时会重新检查一次。
- 物价进程出现访问冲突等异常时，自动降低并发并在新目录重试一次。保持原有赛季、报价筛选和配色规则。
- 仅更新核心物价、沿用同赛季缓存或重试失败时，界面会分别提示。清理碑牌引用时先在副本上操作，校验通过后再替换。

### 2026-12-18 · v1.1.16 — POE2 碑牌词缀提速与异常恢复
- 加快碑牌词缀标价。只解析与当前报价有关的补充描述，保留原有词缀、价格区间和配色规则。
- 并行生成碑牌词缀时如遇内存访问异常，软件会恢复临时文件并单独重试一次。重试仍失败时，其他已生成的物价可以继续安装。
- 每次启动软件后首次使用引擎时，自动校验并修复缺失或损坏的引擎文件，保留设置和游戏还原备份。

### 2026-12-18 · v1.1.14 — 国服征服者通货改名与多客户端更新修复
- 适配 POE2 国服 1.0.0.137。血兽树脂、血兽丝线、血兽油脂在行情网站仍使用旧名时也能匹配国服报价，游戏中保留新版名称。
- 行情网站同时列出新旧名称时优先使用新名报价。低价隐藏和异常报价过滤继续生效。
- 修复其他目录的游戏进程阻止当前客户端更新或还原的问题。当前游戏仍在运行、进程目录无法确认或文件被占用时，仍会停止写入。

### 2026-12-17 · v1.1.13 — 赛季目录优先使用忍者网
- POE1 和 POE2 的国际服、国服都优先从 poe.ninja 获取赛季名称。国服仍按本服开放的赛季取价，已固定的赛季继续生效。
- POE2 国际服在忍者网目录不可用或缺少当前赛季时改查 poe2scout。需要补价时按赛季全名核对，避免混用不同赛季的报价。
- 两服开季时间不一致时，只有确认是同一赛季才会使用国际服参考价。

### 2026-12-17 · v1.1.12 — 游戏更新兼容与五档配色
- 修复 Steam 等客户端的碑牌资源被其他只读程序打开时，整组碑牌词缀被跳过的问题。
- 两代默认采用流放 2 配色，支持逐档自定义、深浅预览和恢复默认。保留各自分档及换算规则。


### 2026-12-17 · v1.1.11 — POE1 动态价签与更新提速
- 通货、传奇分别动态配色，支持纯文字。修复低于 1C 的传奇漏标、长名称无法刷新、重复写入及旧价签残留。
- 仅更新传奇时，poe.ninja 请求缩减至汇率与 8 个传奇分类。取价与本地索引并行，重复数据表只检查一次。
- 修复备用源赛季滞后时可能混用旧报价的问题。仅更新传奇时，国服通货暂时缺价的赛季仍可选择。
- 缓存按目录、客户端、语言、赛季、范围及配色隔离。沿用前复核两张表的结构和原始译名。
- 两张物价表均无变化时跳过写入并读回复核。POE1 自动还原发现后装补丁时只还原物价表，保留其他资源。

### 2026-12-17 · v1.1.10 — POE2 更新提速与交易所价签优化
- POE2 国际服优先读取 poe.ninja，缺价时由同赛季 poe2scout 补齐，只缺传奇时跳过全量价格对下载。普通行情与碑牌并行获取，相同赛季的暗金碑牌只请求一次。国服继续使用本服主价。
- 游戏数据和碑牌模板合并提取，减少重复加载索引。更新时复用行情连接，并按站点选择直连或系统代理。
- 常规 C 价签改用较深的原生冷蓝 `<cold>`，提升交易所浅色按钮上的可读性。碑牌词缀保留深色提示框使用的亮蓝。

### 2026-12-16 · v1.1.9 — POE2 物价与碑牌词缀动态分档配色
- POE2 通货与底材价格默认启用按价值动态分档着色，基于全市场分布与实时 `D/C/E` 汇率自动计算分界线（T0 上红下金渐变、常规 D 稀有金黄、高价 C 预言紫、常规 C 工艺冰蓝、E 档位原色），精简原生标签避免通货交易所缩字。
- POE2 碑牌词缀同步启用动态分档着色，完整兼容 `Ctrl+C` 查价（易刷 / PoE Overlay II / Exile Exchange 2）与 SHSS / A大补丁样式。
- 加固彩色价签与旧版叠写残留的识别、重复更新与还原清理逻辑，POE1 保持原有纯文本格式不变。

### 2026-12-15 · v1.1.8 — 修复软件增量更新循环问题
- 修复软件在线增量更新在 180 MB 与差分大小之间反复循环的问题：单段差分自动合并 `<= 64 KB` 微小间隙，将数百次串行请求收敛为约 10 次请求，并将差分总超时调整为 5 分钟。
- 修复单段差分取消/超时不中止在途请求、未校验 HTTP `206`/分片长度及 `delta` 计数未清零的问题。
- 差分前自动校验并清理过期 `current.blockmap`，本地基线不匹配时直接回退完整安装包下载，并优化更新页面大小显示。

### 2026-12-15 · v1.1.7 — POE2 国际服简体补丁与第三方 GGPK 补丁全面兼容
- 修复国际服 GGPK 客户端安装第三方补丁（如 `EniBundle`）后因非标准目录哈希或未排序目录项导致的资源提取失败，并支持磁盘散包回退与真实错误透传。
- 全面兼容 A大 国际服 `1.0.0B` 双切简体/繁转简/繁体补丁、词缀补丁 V2.0 及国服 `V9.5`，岛屿传言按实际文本语种自动匹配简体、繁体或英文提示。
- 兼容第三方功能补丁的物品名装饰前缀与方括号标注，查价精准匹配的同时完整保留原展示名称。
- 软件自动更新与发布流程关闭 ZOS 源，仅使用国内主源与 5 个备用源。

### 2026-12-15 · v1.1.6 — POE2 碑牌单笔挂牌与历史补价、项目规范化
- POE2 碑牌词缀新增本服同赛季单笔挂牌与历史接口补价，保留原币种并标注 `*` 提示低样本，不影响已有足样本报价。
- 加固碑牌历史补价并发请求预算与缓存隔离，避免行情波动、超时或断网时覆盖已验证价格。
- 规范仓库文件夹与文档归档，清理过期发布工作流，重构并美化项目 README。

### 2026-12-15 · v1.1.5 — POE2 国服误价修复与补丁兼容
- 修正护甲片、巧匠石等物品被异常挂价抬高的问题，日志显示国服与国际服比价结果并保留低价隐藏规则。
- 国际服 GGPK 按精确路径提取与校验，缺包时提示具体路径和处理办法。
- 碑牌行情刷新慢时沿用同服同赛季完整快照与本地记录，按客户端表结构匹配词缀并兼容第三方功能补丁。

### 2026-12-14 · v1.1.4 — POE2 双服更新与还原修复
- 更新过程中检测到游戏索引变化时自动重新提取生成一次，再次变化则安全中止写入。
- 重复更新合并在用物价资源，写入并读回校验通过后再清理可确认归属的旧包；修复写入失败回滚覆盖问题。

> 完整历史更新记录（v0.5.1 – v1.1.23）请参阅 **[更新日志.md](更新日志.md)**。

---

## 🛠️ 开发者指南

开发与维护前建议先阅读：
- [开发说明](docs/开发说明.md) · [维护说明](docs/维护说明.md) · [桌面端说明](desktop/README.md)
- [核心迁移核对](docs/核心迁移核对.md) · [在线更新与发布指南](docs/软件增量更新与ZOS发布.md)
- [POE2 新赛季预解包](docs/POE2新赛季预解包.md) · [原生崩溃诊断](docs/原生崩溃诊断.md)

### 环境要求

| 依赖 | 版本要求 | 说明 |
| :--- | :--- | :--- |
| 操作系统 | Windows 10 / 11 x64 | 构建与打包需要 Windows 环境 |
| Node.js | 22.x | 桌面端构建、测试与打包 |
| Python | 3.10+（需 `pytest`、`cryptography`） | 核心回归测试与签名验证 |
| .NET SDK | 8.x | 仅重新编译 `BundleExtractor` 时需要 |

> 安装包内置校验后的 **Python 3.13.17** 与 **.NET Runtime 8.0.34**（见 [prepare_runtime.ps1](build/prepare_runtime.ps1)），最终用户无需配置运行环境。

### 仓库结构

```text
.
├── .github/workflows/             # CI 构建发布与 6 小时数据源只读审计
├── desktop/                       # Electron 主进程、Preload、Vue 3 界面、测试与打包脚本
│   ├── src/                       #   main / preload / renderer / shared
│   ├── resources/                 #   图标、worker.ps1、更新源与版本说明配置
│   ├── scripts/                   #   构建、运行时校验、安装包与在线更新端到端验证
│   └── tests/                     #   桌面端单元测试
├── 物价补丁/                       # 核心物价抓取、DAT/CSD 补丁生成与还原引擎
│   ├── tools/                     #   PowerShell 入口、Python 构建器、price_sources、提取器
│   └── 一键安装特殊补丁工具/        #   PatchBundle3 / PatchBundledGGPK3 写入工具
├── build/                         # BundleExtractor C# 源码、运行时准备、新赛季预解包与崩溃诊断脚本
├── restore-seeds/                 # 经兼容校验的官方还原种子
├── tests/                         # Python 全量回归测试集（980+ 用例）
├── docs/                          # 核心开发/维护/发布文档与核心溯源清单（core-provenance.json）
│   └── archive/                   #   历史版本验证记录、专项报告与维护归档
├── 更新日志.md                     # 全版本更新记录
└── 使用许可.md                     # 开源与禁止商用许可条款
```

### 本地开发与打包验证

```powershell
# 1. 安装依赖并准备内置运行时
npm ci --prefix desktop
npm --prefix desktop run prepare:runtime

# 2. 运行核心与桌面端测试
npm --prefix desktop run test:migration
python -m pytest tests -q
npm --prefix desktop test
node desktop/scripts/verify-auto-lock.mjs

# 3. 本地开发调试（可选指定隔离配置目录 POE_DESKTOP_DATA）
npm --prefix desktop run dev

# 4. 打包 Windows x64 安装版并执行全套端到端验收
npm --prefix desktop run dist
node desktop/scripts/verify-localize-entry.mjs
node desktop/scripts/verify-startup-notice.mjs
node desktop/scripts/verify-leagues.mjs
node desktop/scripts/verify-package.mjs --ci
node desktop/scripts/verify-startup.mjs --packaged
node desktop/scripts/verify-update-recovery.mjs --packaged
node desktop/scripts/verify-installer.mjs
node desktop/scripts/verify-compatibility.mjs
npm --prefix desktop run test:software-updates
```

> 产物输出至 `desktop/dist/`。运行 `npm --prefix desktop run updates:build` 可生成签名发布目录 `desktop/dist/update-publish/`；正式版本推送 `v<版本号>` 标签后由 GitHub Actions 自动完成构建、Ed25519 更新清单签名与 GitHub Release 发布。

<details>
<summary><b>🔧 展开查看底层 PowerShell 脚本调试参数</b></summary>

以下参数用于直接调用 `物价补丁/tools/` 下的核心脚本（非桌面 EXE 参数），调试时请在隔离副本中执行：

| 参数 | 说明 |
| :--- | :--- |
| `-SkipExtract` | 复用已有游戏数据缓存（POE2 仅允许配合 `-NoInstall` / `-NoOpenTool`，实际安装必重新提取） |
| `-NoInstall` | 仅生成补丁产物，不写入游戏文件 |
| `-NoPoe2dbFallback` | 禁用 poe2db 兜底翻译请求 |
| `-PatchScope <范围>` | `all` / `currency` / `uniques` / `none` |
| `-IslandRumourHints` | 启用 POE2 岛屿传言地图与评级提示 |
| `-Poe1Dir <路径>` / `-Poe2Dir <路径>` | 显式指定游戏根目录 |
| `-Poe1LanguageMode <模式>` | `auto` / `localization` / `zh-CN` / `zh-TW` / `config` |

桌面端支持通过环境变量 `POE_DESKTOP_DATA` 隔离用户数据目录，传入 `--hidden` 启动参数可静默驻留托盘；源码已构建时也可直接双击 [desktop/启动本地维护版.cmd](desktop/启动本地维护版.cmd) 启动独立维护实例。

</details>

---

## ⚖️ 使用许可

本项目开源免费，**严格禁止**商业使用、收费分发、未经授权的转载搬运和重新打包发布。完整条款请参阅 [使用许可.md](./使用许可.md)。

---

## ⭐ Star 历史

<p align="center">
  <img width="880" alt="Star History" src="https://github.com/user-attachments/assets/e6361bd8-a214-40f1-b145-37f86e842d8e" />
</p>
