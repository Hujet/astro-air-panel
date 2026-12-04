# 抄 PowerToys 的样子

> 结论先说:**PowerToys 没有自己的设计系统,它用的是 Windows 的(Fluent 2)**。
> 所以"模仿它的风格"不是去找一套皮肤,而是把 WinUI 的默认值搬过来 ——
> 中性灰的表面层次、4px 圆角、1px 发丝描边、系统强调色、20/14 的字号阶。

## 1. 它是基于什么搭的

| 部分 | 技术 | 关键事实 |
|---|---|---|
| Runner(`PowerToys.exe`) | **C++ / Win32** | 常驻进程:托盘图标、热键、模块生命周期。模块是 DLL,`LoadLibraryW` 进来后走 `powertoy_create()` → `PowertoyModuleIface` 接口 |
| 各功能模块 | C++ 为主,少量 C# | 每个工具一个 DLL,加载进 Runner 进程;少数带独立编辑器的(FancyZones 编辑器、Workspaces)是 **C# + WPF**,MouseWithoutBorders 还是 WinForms |
| Settings UI(`PowerToys.Settings.exe`) | **C# + WinUI 3 + Windows App SDK** | 非打包(unpackaged)的 .NET 桌面应用,MVVM;与 Runner **分进程**,之间用**命名管道传 JSON**(`TwoWayPipeMessageIPC`)—— 这样 UI 可以不提权而 Runner 提权 |
| 安装包 | **WiX 工具集 → MSI** | 带 C++ custom action;x64 / ARM64 双架构 |
| 更新 | 自带 updater | 查 GitHub Releases → 下 MSI → 静默安装;设置存在 `%LOCALAPPDATA%\Microsoft\PowerToys`,与程序目录**分离**,所以升级不会冲掉配置 |

一句话:**外壳是 C++ Runner,脸是 WinUI 3 的 XAML,而 XAML 里没写几个自定义值 —— 全是 Fluent 资源。**

这就是为什么它看起来"很 Windows":它没有发明颜色,用的是
`CardBackgroundFillColorDefaultBrush`、`TextFillColorSecondaryBrush`、
`AccentFillColorDefaultBrush` 这些**主题资源**,系统换强调色它跟着换。

## 2. 视觉拆解:可抄的七条

| 维度 | PowerToys / Fluent 2 | 本仓库原值 | `powertoys` 皮肤 |
|---|---|---|---|
| 窗口底 / 卡片 / 内嵌块 | `#202020` / `#2C2C2C` / `#383838` | `#0B0E13` / `#151A22` / `#1D2531` | 已改 |
| 浅色档 | `#F3F3F3` / `#FFFFFF` / `#F5F5F5` | `#F2F4F7` / `#FFFFFF` / `#F0F3F7` | 已改 |
| 圆角 | 控件 4,卡片 4 | 卡片 10,控件 7 | 4 / 4 |
| 描边 | 1px 发丝,`#3D3D3D`(深)/`#E3E3E3`(浅) | `#252D3A` | 已改 |
| 强调色 | 系统强调色:深 `#60CDFF`,浅 `#005FB8` | 青 `#4FC3D7` | 已改 |
| 字号阶 | 页标题 20 / 卡片标题 14 / 正文 14 / 说明 12 | 16 / 15 / 12 / 11 | 20 / 15 / **13** / 12 |
| 控件高度 | 32(输入框、按钮),列表行 30~32,标题栏 48 | 26 / 24 / 44 | 32 / 30 / 48 |
| 页边距 | 24,卡片内边距 16,卡片间距 8 | 16 / 12 / 10 | 已改 |

两条**不是数值**的规矩,抄错就一眼假:

1. **深色档的强调色是浅蓝,压在上面的字必须是深色。** `ON_ACCENT` 在深色档
   是 `#06232E`,不是白 —— 原来的青底白字抄过来会变成白字压浅蓝,糊成一片。
2. **层次靠明度差,不靠边框。** 底色 → 卡片 → 内嵌块三级递进,描边只是
   "把边界说清楚",不是主要手段。反过来(同一个底色 + 到处 1px 框)就是
   那种又硬又平的界面。

## 3. 已经落地的东西

```
astro_smb_qt/skins/__init__.py      # 皮肤注册表 + install(name)
astro_smb_qt/skins/powertoys.py     # 唯一一份值:颜色 / 圆角 / 间距 / 字号
```

它**只改 token,不出一个 QSS 选择器** —— `theme.py` 那条"页面上不许出现字面
色值"的规矩因此仍然成立,换皮肤不会有哪一页漏掉。

跑起来看:

```powershell
python -m astro_smb_qt --host "<设备或本地目录>" --skin powertoys
# 也可以:set ASTRO_SMB_QT_SKIN=powertoys
```

不带 `--skin` 就是原样,`skins` 这层一行都不生效。三条刻意的例外:

* **红光档一个值都不改。** 那是天文刚需,PowerToys 的配色里没有对应物;
  皮肤只把圆角/间距/字号的改动带过去(见对照图第三张)。
* **正文 13px 而不是 WinUI 的 14。** 这一层的卡片是 236~330px 的定宽图表
  格,14px 会把导星/空间两页的数值列挤出去。13 是"看得出是 Fluent、还塞得下"。
* **`Radius.CHIP` 不动。** 胶囊靠足够大的值自己收成半圆,写死会在大字号下
  退化成圆角矩形。

## 4. 想抄的是"升级",那要抄的是行为

PowerToys 的更新体验不在颜色里,在这四条:

1. **不打断。** 检查版本是后台的,发现新版本只在设置页顶部插一条 `InfoBar`
   (新版号 + "查看更新内容" + "立即更新"),从不弹模态框。
2. **能静默装。** MSI 带 `/quiet /norestart`;先下到 `%LOCALAPPDATA%` 的缓存
   目录,校验签名/哈希再执行,失败就保持旧版本并静默重试(不打扰)。
3. **配置与程序分离。** 设置落在用户目录,所以升级是"换程序"而不是"重装";
   `what's new` 只在**版本号变化后的第一次启动**出现一次。
4. **频率有闸。** 每 24 小时最多查一次,离线/失败不报错。

对应的落点:`packaging/astro-smb-tool.spec` 那边加一个独立的
`update_check.py`(只读 GitHub Releases 的 `tag_name`),结果写进
`astro_smb_app/settings.py` 的一份 `pending_update`;UI 侧用现成的
`InfoBar` 位置(浏览页顶栏那条)展示。真正安装交给打包器,不要在应用里
自己解压覆盖 —— 那是"下次启动起不来"的经典来源。

## 5. 不建议抄的

* **Mica / 亚克力材质。** Qt 里做不出真正的系统材质,硬做只能是截图模糊,
  功耗和观感双输。纯色 `BG` 已经能拿到八成像。
* **模块品牌资产**(每个工具的手绘图标)。那是 PowerToys 的身份,不是风格。
* **MVVM + 命名管道 IPC 的分层。** 那是"UI 与提权进程分离"逼出来的架构;
  单进程 Python 应用照抄只会多两个抽象层。
