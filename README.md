# Astro Air Panel

[中文](#中文) · [English](#english)

> 我其实做这个软件的初衷很简单:我没办法在 Windows 上直接打开 ZWO 的 SMB
> 共享,又不想改 Windows 设置,于是就想着写一个文件传输工具。没想到写着写着,
> 总想再加一个功能、再加一个功能……现在就成这样了。

> This project started for a very simple reason: I could not open ZWO's SMB share
> directly on Windows, and I did not want to change my Windows settings. So I
> planned to build a small file-transfer tool. Then I kept thinking of one more
> feature, and one more after that... and this is what it has become.

Astro Air Panel(原名 Astro SMB Tool)是一个面向天文摄影工作流的 SMB 文件管理、
FITS 查看与拍摄日志分析工具。当前版本优先适配 ASIAIR 的共享目录与日志格式,
同时支持 Seestar 的状态读取,但软件本身是独立项目,并非 ZWO 产品。

Astro Air Panel (formerly Astro SMB Tool) is an SMB file manager, FITS viewer, and
imaging-log analyzer for astrophotography workflows. It currently focuses on
ASIAIR shares and log formats, and can also read Seestar status, but it is an
independent project and not a ZWO product.

![实时仪表盘 · Live dashboard](docs/screenshots/dashboard.png)

## 中文

### 主要功能

- **不改 Windows 策略直接连接 SMB**:使用 `impacket` 连接 SMB 2/3,不需要为匿名
  Guest 共享修改系统策略,也不依赖 SMB1。
- **完整文件管理**:浏览、搜索、上传、下载、续传、取消、并发分块传输、拖放、
  目录占用统计、传输队列,以及拍摄中的**跟随同步**(新帧自动入队)。
- **设备与存储发现**:扫描局域网 SMB 设备,识别直接插入电脑的天文设备存储卡,
  记住常用设备;也能通过 Seestar 原生协议只读获取 S50/S30 的设备状态。
- **实时仪表盘**:最新帧预览(自动拉伸 + 实时叠加)、导星四图(RA/DEC 曲线、
  散点、修正脉冲、星点质量)、指向与构图模拟、拍摄会话进度、月相与太阳高度、
  极轴误差,以及副设备状态。
- **拍摄记录还原**:解析 Autorun 与 PHD2 日志,按夜次、计划和目标重建时间线,
  汇总曝光、滤镜、自动对焦、自动居中和导星覆盖。
- **导星质量分析**:除导星日志外,还能从拍摄结果反推星点形状、帧间漂移与场旋;
  提供偏差散点、直方图、滚动 RMS、漂移率、修正脉冲与 RA 周期图等判读。
- **FITS 工作流**:读取 FITS 头与缩略图、彩色拉伸预览、全分辨率查看、
  星点检测与 tilt/像差分析、WCS 与本地星表辅助解算、Tycho 星表叠加。
- **叠加处理**:打开多帧 → 相位互相关对齐 → 平均/中位/Sigma 叠加 →
  画框背景提取 → 曲线与降噪 → 导出 TIFF/PNG,全流程本地完成。
- **一夜总结**:目标、总曝光、导星 RMS、极轴误差与主图,一键导出
  2560×1440 的 16:9 分享卡,也可导出单文件 HTML 会话报告。
- **3D 天球与拍摄足迹**:Tycho-2 星表 + 内置 NGC/IC/Messier 亮天体星表
  (878 条),查看目标在实际拍摄时段内的位置、指向和画幅覆盖。
- **存储分析**:treemap 加目录树,快速找到大文件与大目录。

![一夜总结 · Night summary](docs/screenshots/night-report.png)

### 界面

导航分四组:**概览**(实时仪表盘、一夜总结)、**数据**(浏览、拍摄记录、
导星分析)、**影像**(3D 天球、影像查看、叠加处理、存储分析)、
**设备**(设备管理、扫描设备、设备参数、历史曲线、传输)。

- 支持中文与英文,启动时按系统语言选择,可在界面里手动切换(需重启)。
  翻译仍在进行中。
- 三种显示模式:浅色 / 深色 / **红光**(暗房)模式;另提供可选的
  PowerToys 风格皮肤(`--skin powertoys`)。
- 托盘通知:帧延迟、导星 RMS 超限、磁盘将满(每类 10 分钟冷却)。

![拍摄记录 · Session log](docs/screenshots/records.png)

![导星分析 · Guiding analysis](docs/screenshots/guiding.png)

### 当前状态

两套界面都可用:

- **PySide6 / Qt 版**(`astro-smb-tool-qt`)—— Windows / macOS / Linux 通用,
  是跨平台交付的那一套。
- **WinUI 3 原生 Windows 版**(`astro-smb-tool-gui`)—— 需要 Windows 10 21H2+
  与 Windows App Runtime 2.3。

项目仍处于早期阶段,界面、配置格式和命令行参数都可能变化。

Python 要求为 3.13,依赖使用 [uv](https://docs.astral.sh/uv/) 管理。

### 安装与运行

```bash
git clone <repository-url>
cd astro-smb-tool
uv sync

# 跨平台界面(Windows / macOS / Linux)
uv run astro-smb-tool-qt

# Windows 原生界面(需要 Windows App Runtime)
uv run --extra winui astro-smb-tool-gui
```

**不给地址时会自动扫描本网段找设备** —— 不假设任何默认 IP。也可以手动输入
设备地址、本地盘符或本地目录(ZWO 卡直插电脑时走的是同一条代码路径)。

macOS 上从头开始的完整步骤见 [`START-HERE-macOS.md`](START-HERE-macOS.md)。

GitHub Releases 提供 Windows 免安装便携包与 Inno Setup 安装包的历史存档
(未签名:Windows SmartScreen 会提示一次,macOS 终端解开 `.tar.gz` 不会被
Gatekeeper 拦截),产物随附 SHA-256 与 GitHub 构建来源证明。

### CLI

远程路径格式为 `"共享名/目录/文件"`。共享名含空格时请保留引号。

```powershell
# 查看服务器与共享
uv run astro-smb-tool -H 192.168.x.x info
uv run astro-smb-tool -H 192.168.x.x shares

# 浏览、搜索和读取 FITS 头
uv run astro-smb-tool -H 192.168.x.x ls "EMMC Images/Autorun" -l
uv run astro-smb-tool -H 192.168.x.x find "EMMC Images" "*.fit" --limit 50
uv run astro-smb-tool -H 192.168.x.x header "EMMC Images/Autorun/Light/example.fit"

# 下载与上传
uv run astro-smb-tool -H 192.168.x.x get "EMMC Images/Autorun/Light" D:/astro/ --resume
uv run astro-smb-tool -H 192.168.x.x put D:/astro/plan.txt "EMMC Images/Plan"

# 容量与目录占用
uv run astro-smb-tool -H 192.168.x.x df
uv run astro-smb-tool -H 192.168.x.x du "EMMC Images/Autorun" -c
```

也可以用环境变量 `ASTRO_SMB_HOST` 设置默认设备地址。

### 可选星表

本地板解算需要 Tycho-2 打包星表(35.6 MB)。**界面上点「下载星表」就行** ——
没有打包镜像可下时,它会按实测可用的镜像顺序(china-vo → Harvard → NAO → CDS)
直接从上游取原始数据在本地构建完,不需要任何额外配置。NGC/IC/Messier
深天体星表已内置,无需下载。

想自己指定一份现成的 Tycho-2:

```bash
uv run python -m astro_smb.catalog_build --download --out tycho2_v1.bin
export ASTRO_SMB_CATALOG_PATH="$PWD/tycho2_v1.bin"      # Windows: $env:...
```

星表较大,不要提交到 Git 仓库。

### 路线图

- **补齐翻译**:i18n 的机制与词表(2000 余条)已经就位,界面也能切换语言,
  但英文译文尚未全覆盖。词汇表见 [`docs/i18n-glossary.md`](docs/i18n-glossary.md)。
- **签名与公证**。三平台四架构的免安装包已经能打了
  (`.github/workflows/release.yml`,打 tag 触发),但**都没签名**。
- 深化 Seestar 支持(目前只有只读状态),尝试支持更多天文自动化工具的
  日志与目录结构,例如 **Astroberry** 等。
- 继续完善设备适配、FITS 分析、板解算和导星质量诊断。

### 开发

```powershell
uv sync
uv run pytest tests/ -q
```

项目的线程模型、win32more/WinUI 3 约束、缓存设计和真机行为记录在
[`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md) 中。

### 致谢

本项目 fork 自 [DuskXi/astro-smb-tool](https://github.com/DuskXi/astro-smb-tool),
在原版的基础上持续开发至今:实时仪表盘、一夜总结分享卡、导星质量分析、
叠加处理、3D 天球与深天体星表、Seestar 状态、红光模式等均是在 fork 之后
新增或重写的功能。**感谢原作者 DuskXi 的出色工作** —— 没有这个起点,
就没有现在这个项目;上游的所有提交历史与设计决策都是本项目的基础。
欢迎有兴趣的朋友也去原版仓库看看。

### 许可与声明

本项目采用 [MIT License](LICENSE)(与上游一致)。

ASIAIR、Seestar、ZWO 以及其他产品或项目名称归各自权利人所有,仅用于说明
兼容性。本项目与这些厂商或项目没有隶属、授权或背书关系。可选巡天底图、
星表及其他第三方数据仍遵循各自的许可证和使用条款;3D 天球底图来自
ESO/S. Brunier — GigaGalaxy Zoom(CCBY 4.0),已在页内注明。

---

## English

### Highlights

- **Direct SMB access without changing Windows policy**: connects through
  `impacket` over SMB 2/3, without enabling insecure Guest access or SMB1.
- **Full file management**: browse, search, upload, download, resume, cancel,
  parallel chunked transfers, drag and drop, storage analysis, a transfer
  queue, and **follow sync** that enqueues new frames while a session runs.
- **Device and storage discovery**: scans SMB devices on the LAN, recognizes
  supported astronomy storage cards plugged into the computer, remembers
  known devices, and can read Seestar S50/S30 status over its native protocol.
- **Live dashboard**: latest-frame preview with auto stretch and live stacking,
  four guiding graphs (RA/DEC curves, scatter, pulse corrections, star
  quality), pointing and framing simulation, session progress, Moon/Sun,
  polar error, and a secondary-rig panel.
- **Imaging-session reconstruction**: parses Autorun and PHD2 logs, rebuilding
  nights, plans, targets, exposure timelines, filters, autofocus, autocenter,
  and guiding coverage.
- **Guiding-quality analysis**: analyzes guiding logs and can also infer
  star shapes, frame-to-frame drift, and field rotation from captured frames,
  with deviation scatter, histograms, rolling RMS, drift rate, correction
  pulses, and an RA periodogram.
- **FITS workflow**: reads FITS headers and thumbnails, generates
  color-stretched previews, and provides a full-resolution viewer with star
  detection, tilt/aberration analysis, WCS tools, and optional local-catalog
  plate solving with a Tycho overlay.
- **Stacking**: open frames → phase-correlation alignment →
  mean/median/sigma-clipped combine → fitted background extraction →
  curves and denoise → export TIFF/PNG, all locally.
- **Night summary**: target, total integration, guiding RMS, polar error, and
  a hero image, exported as a 2560×1440 16:9 share card or a single-file HTML
  session report.
- **3D sky and imaging footprints**: Tycho-2 plus a built-in bright
  NGC/IC/Messier catalog (878 entries), showing where and when a target was
  captured. Selecting a target constrains the time slider to its actual
  capture interval.
- **Storage analysis**: combines a treemap and directory tree to expose the
  largest files and folders quickly.

![Night summary · 一夜总结](docs/screenshots/night-report.png)

### Interface

Navigation comes in four groups: **Overview** (live dashboard, night summary),
**Data** (browse, session log, guiding analysis), **Imaging** (3D sky, image
viewer, stacking, storage analysis), and **Device** (devices, scan, device
setup, history, transfers).

- The interface ships in Chinese and English, picks a language from your
  system settings at startup, and can be switched from inside the app
  (switching needs a restart). Translation is still in progress.
- Three display modes: light / dark / **red-light** (darkroom) mode, plus an
  optional PowerToys-style skin (`--skin powertoys`).
- Tray notifications for delayed frames, guiding RMS excursions, and low disk
  space (10-minute cooldown per kind).

![Session log · 拍摄记录](docs/screenshots/records.png)

![Guiding analysis · 导星分析](docs/screenshots/guiding.png)

### Current status

Both front ends are usable today:

- **PySide6 / Qt** (`astro-smb-tool-qt`) runs on Windows, macOS, and Linux,
  and is the cross-platform edition.
- **Native WinUI 3 for Windows** (`astro-smb-tool-gui`) requires Windows 10
  21H2+ and Windows App Runtime 2.3.

The project is still young; UI details, configuration formats, and CLI options
may change.

Python 3.13 is required, and dependencies are managed with
[uv](https://docs.astral.sh/uv/).

### Install and run

```bash
git clone <repository-url>
cd astro-smb-tool
uv sync

# Cross-platform UI (Windows / macOS / Linux)
uv run astro-smb-tool-qt

# Native Windows UI (needs the Windows App Runtime)
uv run --extra winui astro-smb-tool-gui
```

**With no address given it scans your local subnet for the device** — no default
IP is assumed. You can also type a device address, a local drive, or a local
directory (a ZWO card plugged straight into the computer takes the same code
path).

For macOS, [`START-HERE-macOS.md`](START-HERE-macOS.md) walks through it from
scratch.

GitHub Releases keep archives of the portable Windows bundles and Inno Setup
installers (unsigned: Windows SmartScreen warns once; extracting the macOS
`.tar.gz` in a terminal does not trip Gatekeeper). Every artifact ships with a
SHA-256 sum and a GitHub build provenance attestation.

### CLI

Remote paths use the form `"Share Name/path/to/file"`. Keep the quotes when a
share name contains spaces.

```powershell
# Server information and shares
uv run astro-smb-tool -H 192.168.x.x info
uv run astro-smb-tool -H 192.168.x.x shares

# Browse, search, and inspect a FITS header
uv run astro-smb-tool -H 192.168.x.x ls "EMMC Images/Autorun" -l
uv run astro-smb-tool -H 192.168.x.x find "EMMC Images" "*.fit" --limit 50
uv run astro-smb-tool -H 192.168.x.x header "EMMC Images/Autorun/Light/example.fit"

# Download and upload
uv run astro-smb-tool -H 192.168.x.x get "EMMC Images/Autorun/Light" D:/astro/ --resume
uv run astro-smb-tool -H 192.168.x.x put D:/astro/plan.txt "EMMC Images/Plan"

# Capacity and directory usage
uv run astro-smb-tool -H 192.168.x.x df
uv run astro-smb-tool -H 192.168.x.x du "EMMC Images/Autorun" -c
```

Set `ASTRO_SMB_HOST` to define a default device address.

### Optional star catalog

Local plate solving uses a packed Tycho-2 catalog (35.6 MB). **Just press
"Download catalog" in the app** — when no packed mirror is available it fetches
the raw data straight from upstream (mirrors ordered by measured reachability:
china-vo → Harvard → NAO → CDS) and builds the catalog locally, with no extra
configuration. The bright NGC/IC/Messier deep-sky catalog is built in and needs
no download.

To point at a Tycho-2 catalog you already have:

```bash
uv run python -m astro_smb.catalog_build --download --out tycho2_v1.bin
export ASTRO_SMB_CATALOG_PATH="$PWD/tycho2_v1.bin"      # Windows: $env:...
```

The catalog is large and should not be committed to the Git repository.

### Roadmap

- **Finish the translations.** The i18n machinery and message catalog (2,000+
  entries) are in place and the UI can switch languages, but the English
  translation does not cover everything yet. Glossary:
  [`docs/i18n-glossary.md`](docs/i18n-glossary.md).
- **Signing and notarization.** Standalone bundles for three platforms and
  four architectures already build (`.github/workflows/release.yml`, on tag),
  but **none are signed**.
- Deepen Seestar support (currently read-only status) and explore logs and
  directory layouts from additional astronomy automation tools, including
  **Astroberry**.
- Continue improving device compatibility, FITS analysis, plate solving, and
  guiding-quality diagnostics.

### Development

```powershell
uv sync
uv run pytest tests/ -q
```

The threading model, win32more/WinUI 3 constraints, cache design, and
real-device findings are documented in [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md).

### Acknowledgments

This project is a fork of
[DuskXi/astro-smb-tool](https://github.com/DuskXi/astro-smb-tool) and has been
developed continuously on top of it: the live dashboard, the night-summary
share card, guiding-quality analysis, stacking, the 3D sky with its deep-sky
catalog, Seestar status, and the red-light mode were all added or rewritten
after the fork. **Sincere thanks to the original author, DuskXi** — without
that starting point this project would not exist; the upstream history and
design decisions remain its foundation. Do visit the original repository too.

### License and trademarks

This project is released under the [MIT License](LICENSE), same as upstream.

ASIAIR, Seestar, ZWO, and other product or project names belong to their
respective owners and are used only to describe compatibility. This project is
not affiliated with, authorized by, or endorsed by them. Optional survey
imagery, catalogs, and other third-party data remain subject to their own
licenses and terms; the 3D sky base image is ESO/S. Brunier — GigaGalaxy Zoom
(CCBY 4.0), credited in the page itself.
