# FileGuard

FileGuard 是一个 Windows 桌面端系统文件变动监控工具。它可以实时记录磁盘中的文件新增、删除、重命名和移动操作，并尝试关联触发变动的进程。

## 功能

- 实时监控本机固定磁盘
- 记录新增、删除、重命名/移动和可选的修改事件
- 支持通过排除规则过滤系统目录、缓存、临时文件和回收站
- 使用 Windows ETW 获取操作进程的 PID、进程名和可执行文件路径
- 在桌面界面中搜索、筛选、统计和导出事件
- 支持托盘运行、提示音和删除/重命名告警
- 将事件保存到本地 SQLite 数据库
- 支持清理旧事件和全部事件

## 环境要求

- Windows
- Python 3.x
- 建议使用管理员权限运行，以便完整监控系统目录并启用 ETW 进程溯源
- 可选依赖：Tkinter。若默认 Python 缺少 Tkinter，启动程序会尝试切换到内置的 Python 3.14 路径

项目使用 Python 标准库及 Windows 原生 API，不需要安装第三方 Python 包。

## 启动

双击：

```text
启动 FileGuard.bat
```

该批处理会通过 `pythonw.exe` 隐藏控制台启动 [start.pyw](start.pyw)，并加载桌面界面。

也可以直接运行：

```powershell
pythonw start.pyw
```

首次以非管理员身份运行时，程序界面会提示“以管理员身份重启”，并提供相应操作入口。

## 基本使用

1. 启动后程序会自动读取 `data\config.json`。
2. 程序启动时会按配置监控选定磁盘并启动 ETW 进程溯源。
3. 事件表格会实时显示时间、类型、操作进程、原路径和新路径。
4. 可按事件类型或关键词筛选。
5. 双击事件行可打开所在目录。
6. 关闭主窗口默认最小化到系统托盘；右键托盘图标可暂停监控、重新显示或退出。
7. 完全退出前请使用托盘菜单中的“退出”，避免监控线程或 ETW 会话异常结束。

## 监控配置

当前配置保存在：

```text
data\config.json
```

主要配置项：

- `drives`：监控的磁盘盘符
- `excludes`：排除规则
- `events`：控制新增、删除、重命名和修改事件是否记录
- `watch_modify`：是否监控纯文件内容修改
- `buffer_size`：每个卷的 `ReadDirectoryChangesW` 缓冲区大小
- `alert_enabled`：是否启用告警
- `alert_deleted`：删除事件是否告警
- `alert_created`：新增事件是否告警
- `alert_renamed`：重命名/移动事件是否告警
- `alert_interval`：告警合并窗口
- `alert_sound`：是否播放提示音
- `alert_popup`：是否弹出托盘气泡
- `minimize_to_tray`：关闭窗口时是否最小化到托盘
- `etw_process`：是否启用 ETW 进程溯源

排除规则支持：

- 包含盘符的绝对路径前缀，例如 `C:\Windows`
- 包含多级目录的相对路径，例如 `AppData\Local\Temp`
- 普通目录段或文件名，例如 `$Recycle.Bin`
- 通配符，例如 `*.tmp` 和 `~$*`

修改排除规则或监控选项后，点击界面中的“应用”可重启监控。

## 数据和日志

- 事件数据库：`data\events.db`
- 配置文件：`data\config.json`
- 运行日志：`data\guard.log`
- 程序图标：`data\guard.ico`

事件包含时间、事件类型、原路径、新路径、磁盘盘符、PID、进程名和进程路径。

界面支持导出筛选后的事件为 UTF-8 BOM 格式的 CSV 文件。

## 项目结构

```text
FileGuard\
├─ app.py                  # Tkinter 主界面和告警逻辑
├─ watch_core.py           # Win32 文件监控和排除规则
├─ etw_process.py          # ETW 进程溯源
├─ storage.py              # 配置和 SQLite 存储
├─ tray.py                 # 系统托盘
├─ start.pyw               # 无控制台桌面启动入口
├─ 启动 FileGuard.bat       # Windows 快捷启动脚本
├─ 监控配置文档.md          # 实盘配置和运行说明
├─ README.md
└─ data\
   ├─ config.json          # 运行配置
   ├─ guard.log            # 启停和状态日志
   ├─ guard.ico            # 程序图标
   └─ events.db            # 事件数据库
```

## 注意事项

- 全盘监控可能产生大量事件，建议合理配置排除规则。
- 缓冲区溢出时界面会提示，可能需要增大 `buffer_size` 或减少监控范围。
- 短生命周期进程可能在事件记录前退出，因此部分事件只能得到 PID，无法解析进程名。
- ETW 进程溯源需要管理员权限或相应的性能日志权限。
- `__pycache__`、事件数据库、运行日志和本地配置属于运行时文件，已由 `.gitignore` 排除。
