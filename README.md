# 波点桌面歌词

适配 **波点音乐**（`bodian_pc.exe`）的 Windows 桌面歌词工具：纯文字透明悬浮窗、逐字变速扫光、双语歌词、跟随波点启停、低内存占用。

![波点桌面歌词预览](预览.png)

![切换动画示意](切换动画示意.png)

## 下载使用

1. 下载发布包：[`release/波点桌面歌词_windows_x64.zip`](release/波点桌面歌词_windows_x64.zip)
2. 解压到任意文件夹（例如 `D:\豆包\波点桌面歌词`）。
3. 确认波点音乐安装在默认路径 `F:\bodian\bodian_pc.exe`；如果路径不同，可在 `%APPDATA%\BodianLyrics\config.json` 中修改 `bodian_exe`。
4. 双击 `波点桌面歌词.exe` 启动。`波点歌词守护.exe` 会按「跟随波点启停」设置自动协同工作。

> 系统要求：Windows 10 / 11 x64。程序已用 PyInstaller 打包为单文件，无需安装 Python。
>
> 仓库内不包含任何个人配置、日志或歌曲缓存；这些内容仅保存在本机 `%APPDATA%\BodianLyrics\` 下。

## 功能特性

- **纯文字悬浮歌词**：默认 `bg_alpha=0`，背景、投影、进度条全部透明，只显示歌词。
- **当前句 + 下一句**：默认字号 38，下一句为当前句的 50%；双语时外语在上、中文在下，中文副行约占 64%，下一句副行约占 78%。
- **自适应切句动画**：普通切换 300ms（上滑淡出 → 放大升位 → 淡入）；句间节奏很密时按句长 40% 自动缩短至 120–240ms，最短 90ms。换歌柔和淡入。
- **逐字变速扫光**：按酷我 `lrcx=1` 逐字时间轴（`[kuwo:xyz]` 换算）随真实语速非匀速推进，字边界按像素对齐；没有逐字时间轴时才用匀速兜底。
- **歌词同步与兜底**：优先读取 UIA 进度；波点窗口最小化/隐藏导致 UIA 数值冻结时，停用 UIA 采样，改用日志时间戳 + 本地时钟平滑推算，不回跳；读不到进度条时也能按日志时钟同步。
- **歌词过滤**：过滤片头制作名单和宣传语，同时保留正文中与歌名同名的短句（例如《董小姐》里的“董小姐”）。
- **自由摆放与置顶**：位置可拖到屏幕任意位置（包括四边贴边和任务栏上方），按窗口中心选屏；透明留白可伸出屏幕；可在设置中重置位置。
- **跟随波点启停**：`波点歌词守护.exe` 每 0.5 秒检查 `bodian_pc.exe`；波点启动则拉起歌词，波点退出则通过命名管道 `BodianDesktopLyrics_v1` 发送 `quit` 让歌词优雅退出（超时强制结束），并兜底清空歌词缓存。守护进程单实例运行（`CreateMutexW`）。
- **低内存设计**：用 `ctypes` 替代 `psutil`；打包排除 `numpy`、`Pillow`、`psutil` 等大体积依赖；字体选择改为常用字体可编辑下拉框，避免 `QFontComboBox` 枚举全部字体造成内存暴涨；设置窗口关闭即销毁；歌词缓存只在当前歌曲播放期间临时存在，放完/切歌/启动/退出都会清空旧缓存；LRU 缓存字形路径（12）和描边位图（8）。
- **启动选项**：开机自启、启动时打开波点、跟随波点启停三项；取消勾选会删除对应启动项并停止守护进程。

## 快捷键

| 快捷键 | 功能 |
| --- | --- |
| `Ctrl+Alt+Shift+L` | 显示 / 隐藏歌词 |
| `Ctrl+Alt+Shift+O` | 打开设置 |
| `Ctrl+Alt+↑` / `Ctrl+Alt+↓` | 增大 / 减小字号 |
| `Ctrl+Alt+←` / `Ctrl+Alt+→` | 提前 / 延后歌词延迟 |

## 文件说明

| 路径 | 说明 |
| --- | --- |
| `release/波点桌面歌词_windows_x64.zip` | 可直接运行的发布包（含主程序、守护程序、使用说明和源码） |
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
python -m PyInstaller --noconfirm --clean --onefile --windowed --name 波点桌面歌词 --icon src/assets/icon.ico --add-data "src/assets;assets" src/main.py
python -m PyInstaller --noconfirm --clean --onefile --windowed --name 波点歌词守护 --icon src/assets/icon.ico src/watchdog.py
```