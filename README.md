# 海克斯助手

**海克斯助手**是一个 Windows 本地只读辅助工具：你在海克斯大乱斗里正常选择卡牌，它自动识别你最终选了哪张海克斯，并据此给出候选推荐与六件出装建议。

> [!WARNING]
> **合规与账号风险**
>
> 本项目未经 Riot Games 或腾讯批准，也不属于官方产品。Riot 的第三方应用政策可能限制在对局中展示胜率、替玩家下结论等用途，使用本工具可能带来账号处罚风险，作者不保证账号安全。
>
> 工具的定位是个人学习与本地使用，不提供任何必胜承诺。请自行判断是否使用。
>
> 技术边界：只读屏幕像素和电脑上官方客户端提供的本地只读数据。**不读取游戏进程内存、不注入、不 Hook、不修改或重发包、不拦截或模拟键鼠输入、不自动点选或刷新卡牌。**

## 功能

- **自动识别已选海克斯卡牌（主要功能）**：识别三张或四张候选；你在游戏里正常点击选择后，自动判断你最终拿到的是哪一张，把海克斯ID写入「本局已选海克斯」，并马上用于推荐排序和出装更新。它**不会替你选卡或刷新**，不监听、不模拟键鼠；识别只读屏幕像素，不读取游戏隐藏状态。实际效果可能受分辨率、地图光效、皮肤或游戏UI变化影响，不保证每局100%正确；漏记可手动补选，误记可点撤销，也可设置 `LOL_COACH_SELECTION_AUTO=0` 关闭。
- **候选识别**：识别三/四选一候选名称；支持单个槽位刷新，刷新后立即显示新卡牌。
- **对局状态**：读取官方 Live Client Data API，识别当前英雄、敌方阵容与敌我装备。
- **出装建议**：结合英雄本命统计、已选强化符文、敌我阵容和已购买装备推荐六件路线；心之钢等小件会推动推荐向坦克路线调整。
- **悬浮窗**：无边框深色置顶**完整**面板，可拖动位置；同一个窗口注册到 Windows 任务栏，并额外提供系统托盘图标。**平时不显示，只有检测到海克斯候选才自动弹出；选完或候选关闭被确认后继续保留约3秒，再自动最小化回任务栏**，避免长期遮挡游戏画面。
- **托盘/任务栏控制**：显示或隐藏浮窗、暂停或恢复识别、正常退出。
- **本地调试日志**：`logs/assistant.log` 文本日志与 `logs/selection-debug.jsonl` 结构化亮度/卡位/提交日志；默认不保存游戏截图。
- **分辨率自适应**：运行中自动读取游戏窗口实际客户区宽高。支持常见16:9配置，代码针对1080p、1440p、4K UHD做了归一化；1440p为本机实机标定，1080p/4K目前仅离线截图缩放校验，非16:9不保证。

## 界面与操作

- 程序启动、选人阶段和普通对局中默认最小化在任务栏/托盘，不显示浮窗；OCR、自动记录已选和推荐计算在后台照常运行，不依赖浮窗可见。
- 检测到海克斯候选后，浮窗自动恢复并显示完整推荐（首选/刷新建议、候选排序、已选海克斯、出装与针对分析）；下一轮候选仍会再次自动弹出，不会额外打开第二个窗口。
- OCR确认候选关闭/已选完后，由候选自动弹出的浮窗继续显示约3秒，然后自动最小化回任务栏。期间候选重新出现会取消收回计时并保持显示。
- 点击任务栏按钮或在托盘选择「显示/隐藏浮窗」可主动查看或收回同一个浮窗。非候选时手动显示的浮窗会一直保留，直到你手动隐藏或最小化；候选期间手动最小化或隐藏只对当前轮生效，下一轮新候选仍会自动弹出。
- 浮窗标题栏 `－` 折叠/展开详细推荐，`✕` 退出。
- 错过自动记录时，可在浮窗内按轮次手动点选；已记录条目可撤销。
- 右键托盘菜单：显示/隐藏浮窗、暂停识别/恢复识别、退出助手。

## 开箱即用便携版（Windows，无需安装Python）

前往 **[GitHub Releases](https://github.com/guojiazhuxi/lol-hex-assistant/releases/latest)** 下载单文件 **`HexAssistant-v1.2.0-win64.exe`**（约109.5 MB）。

- 系统要求：Windows 10/11 64位；不需要安装Python、pip或任何依赖；
- EXE已包含Python解释器、Tk、OpenCV、ONNX Runtime、RapidOCR模型、系统托盘组件与全部游戏元数据；
- **双击即可运行**，没有命令行黑窗；首次启动单文件会在后台解包到系统临时目录，通常需要约3–6秒，之后自动检测对局；
- 放到任意可写目录即可，不需要项目源码；
- 运行数据写入`%LOCALAPPDATA%\HexAssistant\`：`logs\assistant.log`、`logs\runtime.json`、`logs\selection-debug.jsonl`、`config\window.json`；可用环境变量`HEX_ASSISTANT_HOME`覆盖数据目录；
- 这是本地构建的未签名程序，首次下载可能被Windows SmartScreen或杀毒软件提示；请只从本仓库Releases下载并自行核对SHA-256；
- SHA-256：`731cc745ce5de3e49246c4e229080456b22a977c18682093a0081deea70bddbe`。

如果希望从源码运行或自行重新打包，继续看下面的步骤。

## 环境要求

- Windows 10/11，64位
- Python 3.12
- 《英雄联盟》PC客户端；推荐“无边框窗口”模式
- 主要依赖：RapidOCR(ONNX Runtime)、OpenCV、NumPy、mss、Pillow、pywin32、pystray、requests。

依赖版本见 [requirements.txt](requirements.txt)。OCR模型、OpenCV等体积较大，首次安装需联网。

## 快速开始

```powershell
# 1. 获取公开仓库（把 <repo-url> 换成实际地址）
git clone <repo-url>
cd <repo-dir>

# 2. 创建隔离的虚拟环境
py -3.12 -m venv .venv

# 3. 安装依赖
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# 4. 前台运行（开发/查看详细输出）
.\.venv\Scripts\python.exe assistant.py

# 或者后台无控制台运行
.\start_assistant.bat
```

`start_assistant.bat` 通过 `run_assistant.py` 启动：读取 `.venv\pyvenv.cfg` 指向的底层 `pythonw.exe`，再显式加载 `.venv\Lib\site-packages`。这样避免 Windows 上工作区内 `.venv` 启动器继承低完整性标签后无法注册托盘图标的问题；不修改系统权限。

### 重新构建单文件EXE

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
powershell -ExecutionPolicy Bypass -File scripts\build_windows.ps1
```

输出位于`dist\HexAssistant.exe`。构建脚本使用[packaging/HexAssistant.spec](packaging/HexAssistant.spec)收集Python运行时、Tk、OpenCV、ONNX Runtime、RapidOCR模型、pystray及`data/`，并生成SHA-256。源码运行时日志仍在项目`logs/`；冻结便携版则自动改用`%LOCALAPPDATA%\HexAssistant\`。

停止：

- 托盘右键「退出助手」，或浮窗 `✕`；或
- 双击 `stop_assistant.bat`。

开发预览（不监控真实游戏）：

```powershell
.\.venv\Scripts\python.exe assistant.py --demo offer
```

`--demo`为界面预览，会保持浮窗显示；实际对局使用事件驱动显隐，不需要加任何环境变量。

## 检测流程摘要

1. **窗口**：按标题定位真实的 League of Legends 游戏窗口，`GetClientRect` 读取客户区尺寸，`enable_dpi_awareness` 避免逻辑像素缩放。
2. **分辨率**：`lol_assistant/resolution.py` 自动分类；OCR、亮度ROI、蓝按钮模板均相对实际尺寸计算。
3. **OCR**：截取标题带，自动调整放大倍数使输入宽度接近3584像素；置信度高的单槽变化立即发布，低置信度变化需连续两次一致。逐槽刷新不会因其他槽位同时变化而丢失。
4. **亮度/按钮**：约每125ms读取三/四个内部矩形；HSV的V通道均值，采样密度约固定在每框1万点。同步匹配底部蓝按钮。
5. **确认**：蓝按钮消失前最后1秒内选相对自身正常基线增益最高的有效帧；随后等待OCR报告候选清空并继续确认蓝按钮没有持续保留，才写入已选。
6. **兜底**：低置信度、找不到有效窗口、没采到有效高亮时不猜；手动补选和撤销始终可用。

详细调参常量集中在 `lol_assistant/selection_auto.py` 顶部，代码内有中文注释与实测错例说明。

## 目录结构

```text
assistant.py                  主入口（Live监控、OCR、选卡、UI线程）
run_assistant.py              普通权限启动引导（加载venv依赖）
requirements-build.txt        构建便携EXE的额外工具
start_assistant.bat           后台启动
stop_assistant.bat / scripts  停止本机助手
packaging/HexAssistant.spec   PyInstaller单文件便携版配置
scripts/build_windows.ps1     一键构建便携版并输出SHA-256
lol_assistant/
  live_client.py              Live Client API、LCU gameId只读
  vision.py                   RapidOCR候选识别、逐槽共识
  selection_auto.py           自动识别最终选择卡位与ID（主要功能）
  state.py                    线程安全共享状态、按gameId恢复
  loadout.py/context.py/reroll.py/meta.py  推荐与数据分析
  resolution.py               分辨率自动识别
  ui.py                       无边框浮窗、任务栏/托盘联动
  tray.py                     Windows托盘
  window_settings.py          浮窗位置保存
  paths.py                    源码/冻结EXE的只读资源与可写数据目录
  tencent_source.py           旧实验通道（默认关闭，已确认当前环境上游不产出所需事件）
  hud_research.py              旧离线研究采集（默认关闭）
data/                         本地英雄/装备/海克斯元数据与按钮模板
native/                       可选本地原生启动器源码与图标
tests/test_core.py            核心自动化测试
tests/test_overlay_presence.py 候选事件显隐、3秒收回与手动控制测试
```

## 数据与隐私

- 不收集遥测，不上传对局数据，不需要账号密码。
- `logs/runtime.json` 保存用于恢复的数值状态，可能包括：英雄ID、数值对局 `gameId`、候选与已选海克斯ID、装备ID、卡位亮度日志。不含召唤师名、Riot ID、密码或token。
- `logs/assistant.log`、`logs/selection-debug.jsonl` 仅在本机，**不要直接公开上传**：其中可能有对局ID、英雄/卡牌记录等使用痕迹。
- 命令行 `--debug-vision` 会在 `logs/vision-debug` 保存标题带截图，仅用于本地排查；默认关闭。历史研究脚本可能保存更多画面，已不包含在公开仓库中。
- 游戏内截图、真实运行日志、个人配置、虚拟环境和本机路径均被 `.gitignore` 排除。

## 分辨率

| 客户区 | 自动配置 | 状态 |
|---|---|---|
| 1920×1080 | 1080p Full HD | 归一化支持；真实截图缩放离线校验 |
| 2560×1440 | 1440p QHD | 实机标定与多局验证 |
| 3840×2160 | 4K UHD | 归一化支持；离线缩放校验 |
| 其他16:9 | 自动缩放 | 尽力支持，首次需观察日志 |
| 非16:9 | 标记不支持自动校准 | 不保证卡位/按钮识别 |

亮度采样按高度自动选步长（1440p约4px、1080p约3px、4K约6px），保持每框约1万点。OCR动态缩放保持输入宽约3584px，避免4K无谓增大CPU或1080p文字过小。

## 已选自动识别的已知限制

- 属于已经上线的**正式功能**，已通过多局实机迭代和回归测试；受画面间接推断的客观限制，不承诺所有局100%正确。
- OCR在发光、淡出、画面压缩时可能短时误读；通过多次采样、槽位共识和最终候选表校正降低风险。
- 蓝按钮模板可能受分辨率、UI更新、皮肤、遮挡影响；活动阈值0.36与选后否决阈值0.50为当前环境实测值。
- 未读取鼠标/键盘，无法知道精确按下时刻；通过蓝按钮消失与卡面亮点近似。
- 默认三/四卡。若布局变化、找不到有效候选位置或检测置信不足，宁可不记录，保留手动补记。
- 关闭自动记录：设置环境变量 `LOL_COACH_SELECTION_AUTO=0` 后启动；保留OCR、推荐与手动标记。

## 测试

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

测试覆盖数据加载与推荐、装备购买感知、状态恢复（含gameId）、OCR逐槽刷新、亮度错例回放、多卡位置、蓝按钮模板、分辨率归一化，以及候选事件驱动的浮窗显隐、3秒延迟收回与手动控制。当前48项通过。

## 致谢

感谢以下公开项目、接口与开源工具；它们为本项目提供了数据、协议参考或基础设施，不代表其作者认可或参与本项目：

- **[valkia/aramgg_client](https://github.com/valkia/aramgg_client)**：其公开文档与研究帮助我们理解了 aramgg 客户端数据及 iCreate 本地海克斯事件格式，是项目早期探索和旧实验通道的重要参考。当前默认启用的 OCR、亮度与按钮时序识别为本项目自行实现，不依赖该项目运行。
- **[aramgg](https://data.dtodo.cn)**：提供海克斯大乱斗英雄、强化符文、装备统计与图标元数据接口，以及配套的客户端数据版本和校验清单。
- **Riot Games／《英雄联盟》**：提供 Live Client Data API、LCU 本地只读接口及游戏数据格式与环境。
- 开源依赖的维护者与贡献者：**[RapidOCR](https://github.com/RapidAI/RapidOCR)**、**[ONNX Runtime](https://github.com/microsoft/onnxruntime)**、**[OpenCV](https://github.com/opencv/opencv)**、**[NumPy](https://github.com/numpy/numpy)**、**[python-mss](https://github.com/BoboTiG/python-mss)**、**[Pillow](https://github.com/python-pillow/Pillow)**、**[pywin32](https://github.com/mhammond/pywin32)**、**[pystray](https://github.com/moses-palmer/pystray)**、**[Requests](https://github.com/psf/requests)**、**[RapidFuzz](https://github.com/rapidfuzz/RapidFuzz)**、**[PyCryptodome](https://github.com/Legrandin/pycryptodome)**、**[pypinyin](https://github.com/mozillazg/python-pinyin)**。
- 特别感谢实际参与实机测试、指出误识别案例并帮助校准卡位、逐槽刷新、蓝按钮时序与分辨率适配的使用者与朋友；没有这些真实反馈就没有现在的识别稳定性。

## 数据来源与声明

- `data/aramgg-16.24.2` 为公开社区接口提供的英雄/强化符文/装备统计数据与图标元数据；其权利归 aramgg / Riot Games 等原权利方所有，本项目仅作个人学习查询，不主张拥有这些游戏数据或商标。
- 本项目与 Riot Games、腾讯、WeGame、aramgg 均无关联或背书。
- 本项目代码没有附带开源许可证文件，公开可见不等同于授予商业使用、再分发或去除风险提示的许可；如需采用许可证请由仓库所有者决定。
- 游戏版本更新后统计与ID数据可能需要更新；旧实验通道不是运行依赖，默认关闭。
