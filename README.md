# 波点桌面歌词

适配 **波点音乐**（`bodian_pc.exe`）的 Windows 桌面歌词工具：纯文字透明悬浮窗、逐字变速扫光、双语歌词、跟随波点启停、低内存占用。

![波点桌面歌词预览](预览.png)

![切换动画示意](切换动画示意.png)

## 下载使用

> **一键下载：** [`BodianDesktopLyrics-windows-x64.zip`（Windows x64，约 43.1 MB）](https://github.com/Foam6/Foam_bodian-music-speech-raiser/releases/latest/download/BodianDesktopLyrics-windows-x64.zip) · [查看 Releases 发行版](https://github.com/Foam6/Foam_bodian-music-speech-raiser/releases/latest)

1. 点击上方链接下载发布包（始终指向最新发行版；也可以在 [Releases](https://github.com/Foam6/Foam_bodian-music-speech-raiser/releases) 页面手动选择版本）。
2. 解压到任意文件夹（例如 `D:\豆包\波点桌面歌词`）；压缩包内是 `波点桌面歌词/` 文件夹。
3. 确认波点音乐安装在默认路径 `F:\bodian\bodian_pc.exe`；如果路径不同，可在 `%APPDATA%\BodianLyrics\config.json` 中修改 `bodian_exe`。
4. 双击 `波点桌面歌词.exe` 启动。`波点歌词守护.exe` 会按「跟随波点启停」设置自动协同工作。

> 系统要求：Windows 10 / 11 x64。程序已用 PyInstaller 打包为单文件，无需安装 Python。
>
> 仓库内不包含任何个人配置、日志或歌曲缓存；这些内容仅保存在本机 `%APPDATA%\BodianLyrics\` 下。

## 功能特性

- **纯文字悬浮歌词**：默认 `bg_alpha=0`，背景、投影、进度条全部透明，只显示歌词。
- **当前句 + 下一句**：默认字号 38，下一句为当前句的 50%；双语时外语在上、中文在下，中文副行约占 64%，下一句副行约占 78%。
- **自适应可调切句动画**：普通切换默认 300ms（上滑淡出 → 放大升位 → 淡入），可在设置页「切句时长」中调整为 50–1000ms；句间节奏很密时仍会按句长 40% 自动缩短，最短 90ms。换歌柔和淡入。
- **逐字变速扫光**：按酷我 `lrcx=1` 逐字时间轴（`[kuwo:xyz]` 换算）随真实语速非匀速推进，字边界按像素对齐；没有逐字时间轴时才用匀速兜底。
- **歌词同步与兜底**：以日志时间戳（换歌、`mpv` 播放/暂停、播放 URL 里的真实音频时长）加本地单调时钟按 1 倍速平滑推算进度，歌词不再忽快忽慢；切歌时会按 `mpv` 事件到实际出声的启动延迟（通常 0.3–0.7 秒）对齐，并在拿到 UIA 进度条时自动校准；检测到默认输出为蓝牙耳机/音箱时自动补偿约 0.22 秒 A2DP 无线延迟，换回有线/内置扬声器自动取消；UIA 进度百分比只用于拖动定位和启动延迟校准，最小化时忽略冻结值，不会因整数百分比四舍五入而周期性跳动。
- **按句延迟微调**：在全局歌词延迟之外，可以单独把当前显示的一句提前或延后（±0.1s/步，范围 ±2.0s），按歌曲自动保存到 `config.json` 的 `line_delays`，下次播放同一首歌仍生效；支持设置页按钮、右键菜单以及 `Ctrl+Alt+Shift+←/→` 快捷键。
- **歌词过滤**：过滤片头制作名单和宣传语，同时保留正文中与歌名同名的短句（例如《董小姐》里的“董小姐”）。
- **自由摆放与置顶**：位置可拖到屏幕任意位置（包括四边贴边和任务栏上方），按窗口中心选屏；透明留白可伸出屏幕；可在设置中重置位置。
- **跟随波点启停**：`波点歌词守护.exe` 每 0.5 秒检查 `bodian_pc.exe`；波点启动则拉起歌词，波点退出则通过命名管道 `BodianDesktopLyrics_v1` 发送 `quit` 让歌词优雅退出（超时强制结束），并兜底清空歌词缓存。守护进程单实例运行（`CreateMutexW`）。
- **低内存设计**：用 `ctypes` 替代 `psutil`；打包排除 `numpy`、`Pillow`、`psutil` 等大体积依赖；字体选择改为常用字体可编辑下拉框，避免 `QFontComboBox` 枚举全部字体造成内存暴涨；设置窗口关闭即销毁；歌词缓存只在当前歌曲播放期间临时存在，放完/切歌/启动/退出都会清空旧缓存；LRU 缓存字形路径（12）和描边位图（8）。
- **启动选项**：开机自启、启动时打开波点、跟随波点启停三项；取消勾选会删除对应启动项并停止守护进程。

## 设置页面

**打开方式**：双击歌词、右键歌词 →「设置…」、右键托盘图标 →「设置…」，或按 `Ctrl+Alt+Shift+O`。设置窗口为非模态窗口，所有调整都会立即生效并自动保存到 `%APPDATA%\BodianLyrics\config.json`；点击「完成」关闭后窗口会被销毁并释放临时内存。

设置页由上到下分为 7 个区域：

- **主题预设**：提供霜白、鎏金、樱粉、极光、薄荷、暮紫、落日 7 套配色，一键替换高亮色、未唱文字色和卡片背景色。主题只改配色，不会改动「背景不透明度」，纯文字模式保持不变；手动修改颜色后会退出当前预设主题。
- **字体**：字体下拉框列出常用中文字体（微软雅黑、黑体、宋体、楷体、仿宋、等线、Noto Sans SC 等），也支持直接输入任意已安装的字体名。字号范围 `16–76`（默认 `38`），右侧可勾选「粗体」（默认开启）。
- **颜色**：三块色板分别对应「已唱高亮色」「未唱文字色」「卡片背景色」，点击色板会打开系统取色器，选中后按钮上直接显示十六进制色值。
- **外观**：
  - **背景不透明度**：`0–100%`（默认 `0%`）。调到 `0%` 就是「纯文字模式」，卡片底板、投影和进度条全部透明，桌面上只剩歌词；
  - **窗口不透明度**：`30–100%`（默认 `100%`），控制整个歌词窗口的透明度；
  - **卡片宽度**：`420–1500 px`（默认 `780 px`，步进 `10 px`）；
  - **切句时长**：`50–1000 ms`（默认 `300 ms`，步进 `10 ms`），控制普通语速下上下句切换动画的基础时长；快歌或紧接句仍会自动按句长缩短，最短 `90 ms`（若设置值低于 `90 ms` 则按设置值）；
  - **显示下一句**（默认开启）：在主歌词下方显示下一句预览；
  - **显示底部进度条**（默认开启）：背景不透明度不低于 `2%` 时才会绘制；
  - **无音乐时自动隐藏**（默认关闭）：波点没有播放时自动收起歌词。
- **歌词同步**：
  - **歌词延迟**（全局）：可调范围 `-2.0 s ~ +2.0 s`（步进 `0.1 s`，默认 `0.0 s`）。正数让歌词整体晚出现，负数让歌词整体提前；歌词比声音慢（落后）就往右调大，歌词比声音快（跑在前面）就往左调小；旁边的「归零」按钮可一键恢复 `0.0 s`，平时也可用 `Ctrl+Alt+← / →` 微调。使用蓝牙耳机/音箱时会自动额外补偿约 `0.22 s` 无线延迟（换回有线/内置扬声器自动取消），仍觉得有偏差时再用全局或本句延迟微调；
  - **本句延迟**（按句）：只调整当前正在显示的这一句，「− 0.1s / + 0.1s」按钮每次 0.1 秒，范围 `±2.0 s`，正数=这句晚出现、负数=提前，旁边「归零」清除本句修正；下方显示当前句文本与已保存的修正值。按歌曲自动保存，重复副歌的每一次出现也能分别修正；也可用右键菜单或 `Ctrl+Alt+Shift+← / →` 操作。
- **窗口**：勾选「锁定歌词（鼠标穿透，不能拖动/右键）」可以防止误拖歌词，锁定时可右键托盘图标菜单解锁；点击「重置位置」可将歌词恢复到默认屏幕位置。
- **启动**：
  - **开机自动启动「波点桌面歌词」**：把歌词程序加入当前用户的开机启动项；
  - **启动时自动打开波点音乐**：歌词程序启动时自动拉起波点音乐；勾选这一项时会同时开启开机自启，保证开机后能联动打开波点；
  - **打开波点音乐时启动，关闭时自动退出**（默认开启）：由后台的 `波点歌词守护.exe` 负责——每 0.5 秒检查 `bodian_pc.exe`，波点启动时拉起歌词，波点退出时关闭歌词并清空临时缓存；取消勾选会停用守护进程并移除守护启动项。

底部按钮：「恢复默认」会重置全部配置和歌词位置（霜白主题、背景不透明度 `0%`、字号 `38`、切句时长 `300 ms`、全局延迟 `0.0 s`、清空所有按句延迟修正、跟随波点启停开启）；「完成」关闭设置窗口。

## 快捷键

| 快捷键 | 功能 |
| --- | --- |
| `Ctrl+Alt+Shift+L` | 显示 / 隐藏歌词 |
| `Ctrl+Alt+Shift+O` | 打开设置 |
| `Ctrl+Alt+↑` / `Ctrl+Alt+↓` | 增大 / 减小字号 |
| `Ctrl+Alt+←` / `Ctrl+Alt+→` | 全局歌词延迟 -0.1s / +0.1s（正数=晚出现，负数=提前） |
| `Ctrl+Alt+Shift+←` / `Ctrl+Alt+Shift+→` | 当前句延迟 -0.1s / +0.1s（按歌曲保存，正数=晚出现） |

## 文件说明

| 路径 | 说明 |
| --- | --- |
| [`Releases`](https://github.com/Foam6/Foam_bodian-music-speech-raiser/releases/latest) | 最新 Windows 发布包 `BodianDesktopLyrics-windows-x64.zip`（含主程序、守护程序、使用说明和源码） |
| `src/main.py` | 桌面歌词主程序入口 |
| `src/widgets.py` | 歌词窗口绘制、扫光与切句动画 |
| `src/tracker.py` | 波点播放状态、日志与进度推算 |
| `src/lyrics.py` | 歌词解析、逐字时间轴与缓存 |
| `src/settings_dialog.py` | 设置窗口 |
| `src/watchdog.py` | 跟随启停守护进程 |
| `src/config.py` | 配置读写 |
| `src/procutil.py` | Windows 进程与窗口工具（ctypes） |
| `使用说明.txt` | 随发布包附带的中文使用说明 |

## 从源码运行 / 构建

```powershell
python -m pip install -r requirements.txt
python src/main.py
```

构建单文件程序：

```powershell
python -m PyInstaller --noconfirm --clean --onefile --windowed --name 波点桌面歌词 --icon src/assets/icon.ico --add-data "src/assets;assets" --paths src --exclude-module PyQt6.QtWebEngineCore --exclude-module PyQt6.QtQml --exclude-module PyQt6.QtQuick --exclude-module tkinter --exclude-module unittest --exclude-module pydoc --exclude-module numpy --exclude-module PIL --exclude-module psutil --exclude-module yaml --exclude-module multiprocessing src/main.py
python -m PyInstaller --noconfirm --clean --onefile --windowed --name 波点歌词守护 --icon src/assets/icon.ico --paths src --exclude-module PyQt6.QtWebEngineCore --exclude-module PyQt6.QtQml --exclude-module PyQt6.QtQuick --exclude-module tkinter --exclude-module unittest --exclude-module pydoc --exclude-module numpy --exclude-module PIL --exclude-module psutil --exclude-module yaml --exclude-module multiprocessing src/watchdog.py
```