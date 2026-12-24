# -*- coding: utf-8 -*-
"""FileGuard - Windows 全盘文件增删监控工具（桌面窗口）。"""
from __future__ import annotations

import ctypes
import os
import queue
import sys
import threading
import time
import tkinter as tk
from collections import deque
from datetime import datetime
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
except Exception:
    pass

import winsound

from etw_process import EtwProcessTracker
from storage import (
    ACTION_LABELS, DEFAULT_CONFIG, EventStore, append_guard_log,
    load_config, save_config,
)
from tray import TrayIcon, make_ico
from watch_core import DEFAULT_EXCLUDES, MonitorEngine, is_admin, list_fixed_drives

APP_TITLE = "FileGuard · 系统文件变动监控"
MAX_UI_ROWS = 2000
POLL_MS = 150
ACT_DISPLAY = {"all": "全部", "created": "新增", "deleted": "删除",
               "renamed": "重命名/移动", "modified": "修改"}
ACT_BY_LABEL = {v: k for k, v in ACT_DISPLAY.items()}


class FileGuardApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.cfg = load_config()
        self.store = EventStore()
        self.event_q = queue.Queue()
        self.status_q = queue.Queue()
        self.pending_unresolved = []
        self.tracker = EtwProcessTracker(on_status=self._on_etw_status)
        self.engine = None
        self.tray = None
        self.running = False
        self.start_time = None
        self.total_seen = self.store.count()
        self.rate_window = deque()
        self.pending_alerts = []
        self.last_alert_ts = 0.0
        self.drive_status = {}
        self.drive_vars = {}
        self.event_vars = {}
        self.alert_vars = {}
        self.filter_action = tk.StringVar(value=ACT_DISPLAY["all"])
        self.filter_keyword = tk.StringVar(value="")
        self.status_text = tk.StringVar(value="尚未启动")
        self.banner_var = tk.StringVar(value="")
        self.buf_var = tk.StringVar(value=str(self.cfg.get("buffer_size", 262144)))
        self.interval_var = tk.StringVar(value=str(self.cfg.get("alert_interval", 3.0)))
        self.icon_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "guard.ico")
        self._closing = False

        self._setup_window()
        self._build_ui()
        self._init_tray()
        self._refresh_drives()
        self._load_events_into_ui()
        self._refresh_stats()
        if self.cfg.get("etw_process", True):
            self.tracker.start()
        self.start_monitor()

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(POLL_MS, self._poll)

    # ---------------- UI 构建 ----------------
    def _setup_window(self):
        self.root.title(APP_TITLE)
        self.root.geometry("1220x780")
        self.root.minsize(960, 620)
        self.root.configure(bg="#f4f6fa")
        try:
            self.root.iconbitmap(self.icon_path) if os.path.exists(self.icon_path) else None
        except Exception:
            pass

        style = ttk.Style()
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure("TFrame", background="#f4f6fa")
        style.configure("Card.TFrame", background="#ffffff", relief="flat")
        style.configure("TLabel", background="#f4f6fa", foreground="#25324a", font=("Microsoft YaHei UI", 9))
        style.configure("Card.TLabel", background="#ffffff", foreground="#25324a", font=("Microsoft YaHei UI", 9))
        style.configure("Title.TLabel", background="#f4f6fa", foreground="#16233d",
                        font=("Microsoft YaHei UI", 13, "bold"))
        style.configure("Sub.TLabel", background="#f4f6fa", foreground="#6b7a94",
                        font=("Microsoft YaHei UI", 8))
        style.configure("TButton", font=("Microsoft YaHei UI", 9), padding=(10, 5))
        style.configure("Primary.TButton", font=("Microsoft YaHei UI", 9, "bold"), padding=(12, 6),
                        background="#2563eb", foreground="#ffffff", borderwidth=0)
        style.map("Primary.TButton", background=[("active", "#1d4ed8")])
        style.configure("Danger.TButton", font=("Microsoft YaHei UI", 9, "bold"), padding=(12, 6),
                        background="#dc2626", foreground="#ffffff", borderwidth=0)
        style.map("Danger.TButton", background=[("active", "#b91c1c")])
        style.configure("TEntry", font=("Microsoft YaHei UI", 9))
        style.configure("TCombobox", font=("Microsoft YaHei UI", 9))
        style.configure("Treeview", font=("Consolas", 9), rowheight=24,
                        background="#ffffff", fieldbackground="#ffffff", foreground="#1f2937")
        style.configure("Treeview.Heading", font=("Microsoft YaHei UI", 9, "bold"),
                        background="#e8eef8", foreground="#1e3a5f")
        style.map("Treeview", background=[("selected", "#dbeafe")])
        # 事件行颜色标签
        style.configure("Created.Treeview", foreground="#047857")
        style.configure("Deleted.Treeview", foreground="#dc2626")
        style.configure("Renamed.Treeview", foreground="#b45309")
        style.configure("Modified.Treeview", foreground="#4b5563")

    def _build_ui(self):
        root = self.root
        # 顶部栏
        top = tk.Frame(root, bg="#ffffff", height=64, highlightbackground="#dbe3ef", highlightthickness=1)
        top.pack(fill="x", padx=0, pady=0)
        title_box = tk.Frame(top, bg="#ffffff")
        title_box.pack(side="left", padx=18, pady=10)
        tk.Label(title_box, text="◈  FileGuard", bg="#ffffff", fg="#1d4ed8",
                 font=("Microsoft YaHei UI", 15, "bold")).pack(side="left")
        tk.Label(title_box, text="系统文件增删实时监控", bg="#ffffff", fg="#64748b",
                 font=("Microsoft YaHei UI", 9)).pack(side="left", padx=(12, 0), pady=(4, 0))
        self.state_badge = tk.Label(top, text="● 未启动", bg="#f1f5f9", fg="#64748b",
                                    font=("Microsoft YaHei UI", 9, "bold"), padx=10, pady=4)
        self.state_badge.pack(side="left", padx=10)

        btns = tk.Frame(top, bg="#ffffff")
        btns.pack(side="right", padx=16)
        self.toggle_btn = ttk.Button(btns, text="暂停监控", style="Primary.TButton", command=self.toggle_monitor)
        self.toggle_btn.pack(side="left", padx=4)
        ttk.Button(btns, text="最小化到托盘", command=self.hide_to_tray).pack(side="left", padx=4)
        ttk.Button(btns, text="使用说明", command=self._show_help).pack(side="left", padx=4)

        # 管理员提示条
        self.admin_bar = tk.Frame(root, bg="#fff7ed", highlightbackground="#fed7aa", highlightthickness=1)
        if not is_admin():
            self.admin_bar.pack(fill="x", padx=10, pady=(8, 0))
            tk.Label(self.admin_bar, text="⚠ 当前非管理员权限：系统目录事件可能不完整，且无法启用 ETW 进程溯源。",
                     bg="#fff7ed", fg="#9a3412", font=("Microsoft YaHei UI", 9)).pack(side="left", padx=12, pady=6)
            ttk.Button(self.admin_bar, text="以管理员身份重启", command=self._restart_as_admin).pack(side="right", padx=10)

        body = tk.Frame(root, bg="#f4f6fa")
        body.pack(fill="both", expand=True, padx=10, pady=10)

        # 左侧配置栏
        left = tk.Frame(body, bg="#ffffff", width=300, highlightbackground="#dbe3ef", highlightthickness=1)
        left.pack(side="left", fill="y", padx=(0, 10))
        left.pack_propagate(False)
        self._build_settings(left)

        # 右侧内容区
        right = tk.Frame(body, bg="#f4f6fa")
        right.pack(side="left", fill="both", expand=True)

        # 告警横幅
        self.banner = tk.Frame(right, bg="#fee2e2", highlightbackground="#fca5a5", highlightthickness=1)
        self.banner_lbl = tk.Label(self.banner, textvariable=self.banner_var, bg="#fee2e2", fg="#991b1b",
                                   font=("Microsoft YaHei UI", 9, "bold"), anchor="w", justify="left", wraplength=760)
        self.banner_lbl.pack(side="left", fill="x", expand=True, padx=12, pady=7)
        tk.Button(self.banner, text="×", bg="#fee2e2", fg="#991b1b", bd=0,
                  font=("Segoe UI", 12, "bold"), cursor="hand2", command=self._hide_banner).pack(side="right", padx=8)

        # 统计卡片
        stats = tk.Frame(right, bg="#ffffff", highlightbackground="#dbe3ef", highlightthickness=1)
        stats.pack(fill="x", pady=(0, 8))
        self.stat_labels = {}
        items = [
            ("累计事件", "total", "#1d4ed8"),
            ("今日新增", "created", "#047857"),
            ("今日删除", "deleted", "#dc2626"),
            ("今日重命名", "renamed", "#b45309"),
            ("实时速率", "rate", "#6d28d9"),
        ]
        for idx, (label, key, color) in enumerate(items):
            cell = tk.Frame(stats, bg="#ffffff")
            cell.pack(side="left", fill="x", expand=True, padx=14, pady=10)
            tk.Label(cell, text=label, bg="#ffffff", fg="#64748b",
                     font=("Microsoft YaHei UI", 8)).pack(anchor="w")
            self.stat_labels[key] = tk.Label(cell, text="0", bg="#ffffff", fg=color,
                                             font=("Microsoft YaHei UI", 15, "bold"))
            self.stat_labels[key].pack(anchor="w", pady=(2, 0))
            if idx < len(items) - 1:
                tk.Frame(stats, bg="#e5eaf3", width=1).pack(side="left", fill="y", pady=12)

        # 筛选工具条
        bar = tk.Frame(right, bg="#ffffff", highlightbackground="#dbe3ef", highlightthickness=1)
        bar.pack(fill="x", pady=(0, 8))
        tk.Label(bar, text="类型", bg="#ffffff", fg="#475569", font=("Microsoft YaHei UI", 9)).pack(side="left", padx=(12, 4), pady=8)
        act_cb = ttk.Combobox(bar, textvariable=self.filter_action, width=13, state="readonly",
                              values=list(ACT_DISPLAY.values()))
        act_cb.pack(side="left", padx=2)
        act_cb.bind("<<ComboboxSelected>>", lambda e: self._load_events_into_ui())
        kw_entry = tk.Entry(bar, textvariable=self.filter_keyword, width=28,
                            font=("Microsoft YaHei UI", 9))
        kw_entry.pack(side="left", padx=(10, 2), pady=8)
        ttk.Button(bar, text="搜索", command=self._load_events_into_ui).pack(side="left", padx=2)
        kw_entry.bind("<Return>", lambda e: self._load_events_into_ui())
        ttk.Button(bar, text="导出 CSV", command=self._export_csv).pack(side="right", padx=4, pady=8)
        ttk.Button(bar, text="清理 7 天前", command=self._purge_old).pack(side="right", padx=4)
        ttk.Button(bar, text="清空日志", command=self._clear_logs).pack(side="right", padx=4)

        # 事件表格
        table_frame = tk.Frame(right, bg="#ffffff", highlightbackground="#dbe3ef", highlightthickness=1)
        table_frame.pack(fill="both", expand=True)
        columns = ("time", "action", "process", "path", "new_path")
        self.tree = ttk.Treeview(table_frame, columns=columns, show="headings", selectmode="extended")
        self.tree.heading("time", text="时间", anchor="w")
        self.tree.heading("action", text="类型", anchor="w")
        self.tree.heading("process", text="操作进程", anchor="w")
        self.tree.heading("path", text="路径 / 原路径", anchor="w")
        self.tree.heading("new_path", text="新路径", anchor="w")
        self.tree.column("time", width=145, stretch=False)
        self.tree.column("action", width=90, stretch=False)
        self.tree.column("process", width=175, stretch=False)
        self.tree.column("path", width=460, stretch=True)
        self.tree.column("new_path", width=280, stretch=True)
        for act, tag in (("created", "Created"), ("deleted", "Deleted"),
                         ("renamed", "Renamed"), ("modified", "Modified")):
            self.tree.tag_configure(act, foreground={
                "created": "#047857", "deleted": "#dc2626",
                "renamed": "#b45309", "modified": "#4b5563"}[act])
        vsb = ttk.Scrollbar(table_frame, orient="vertical", command=self.tree.yview)
        hsb = ttk.Scrollbar(table_frame, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        hsb.grid(row=1, column=0, sticky="ew")
        table_frame.grid_rowconfigure(0, weight=1)
        table_frame.grid_columnconfigure(0, weight=1)
        self.tree.bind("<Double-1>", self._on_row_double_click)

        # 底部状态栏
        status_bar = tk.Frame(root, bg="#e8eef8", height=26)
        status_bar.pack(fill="x", side="bottom")
        tk.Label(status_bar, textvariable=self.status_text, bg="#e8eef8", fg="#334155",
                 font=("Microsoft YaHei UI", 8), anchor="w").pack(side="left", padx=12, pady=4)
        tk.Label(status_bar, text="双击事件行可打开所在目录", bg="#e8eef8", fg="#64748b",
                 font=("Microsoft YaHei UI", 8)).pack(side="right", padx=12)

    def _build_settings(self, parent):
        canvas = tk.Canvas(parent, bg="#ffffff", highlightthickness=0)
        scrollbar = ttk.Scrollbar(parent, orient="vertical", command=canvas.yview)
        inner = tk.Frame(canvas, bg="#ffffff")
        canvas.create_window((0, 0), window=inner, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        inner.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        scroll_cmd = lambda e: canvas.yview_scroll(int(-1 * (e.delta / 120)), "units")
        canvas.bind("<MouseWheel>", scroll_cmd)
        inner.bind("<MouseWheel>", scroll_cmd)

        def section(title):
            f = tk.Frame(inner, bg="#ffffff")
            f.pack(fill="x", padx=14, pady=(14, 4))
            tk.Label(f, text=title, bg="#ffffff", fg="#1d4ed8",
                     font=("Microsoft YaHei UI", 9, "bold")).pack(anchor="w")
            tk.Frame(inner, bg="#e5eaf3", height=1).pack(fill="x", padx=14)
            return f

        # 监控磁盘
        sec = section("监控磁盘")
        self.drive_frame = tk.Frame(sec, bg="#ffffff")
        self.drive_frame.pack(fill="x", pady=6)
        ttk.Button(sec, text="刷新磁盘列表", command=self._refresh_drives).pack(anchor="w")

        # 事件类型
        sec = section("记录事件类型")
        ev_frame = tk.Frame(sec, bg="#ffffff")
        ev_frame.pack(fill="x", pady=6)
        for key, text in (("created", "新增文件/目录"), ("deleted", "删除文件/目录"),
                          ("renamed", "重命名 / 移动"), ("modified", "修改内容（高负载）")):
            var = tk.BooleanVar(value=self.cfg["events"].get(key, False))
            self.event_vars[key] = var
            ttk.Checkbutton(ev_frame, text=text, variable=var).pack(anchor="w", pady=2)

        # 进程溯源
        sec = section("进程溯源（ETW）")
        self.etw_var = tk.BooleanVar(value=bool(self.cfg.get("etw_process", True)))
        ttk.Checkbutton(sec, text="记录操作文件的进程名与 PID",
                        variable=self.etw_var).pack(anchor="w", pady=4)
        tk.Label(sec, text="需管理员权限；进程信息约 1~2 秒后补全",
                 bg="#ffffff", fg="#94a3b8",
                 font=("Microsoft YaHei UI", 8)).pack(anchor="w")

        # 告警设置
        sec = section("即时告警")
        al_frame = tk.Frame(sec, bg="#ffffff")
        al_frame.pack(fill="x", pady=6)
        for key, text in (("alert_enabled", "启用即时告警"), ("alert_deleted", "删除时告警"),
                          ("alert_created", "新增时告警"), ("alert_renamed", "移出/重命名时告警"),
                          ("alert_sound", "告警提示音"), ("alert_popup", "强提醒弹窗")):
            var = tk.BooleanVar(value=bool(self.cfg.get(key, False)))
            self.alert_vars[key] = var
            ttk.Checkbutton(al_frame, text=text, variable=var).pack(anchor="w", pady=2)
        row = tk.Frame(sec, bg="#ffffff")
        row.pack(fill="x", pady=4)
        tk.Label(row, text="合并间隔(秒)", bg="#ffffff", fg="#475569",
                 font=("Microsoft YaHei UI", 8)).pack(side="left")
        ttk.Entry(row, textvariable=self.interval_var, width=6).pack(side="right")

        # 排除规则
        sec = section("排除规则（每行一条）")
        tk.Label(sec, text="支持目录段、盘符前缀、通配符 * ?", bg="#ffffff", fg="#94a3b8",
                 font=("Microsoft YaHei UI", 8)).pack(anchor="w")
        self.exclude_text = ScrolledText(sec, height=12, font=("Consolas", 8),
                                         bg="#f8fafc", fg="#334155", relief="solid", bd=1,
                                         wrap="none")
        self.exclude_text.insert("1.0", "\n".join(self.cfg.get("excludes", DEFAULT_EXCLUDES)))
        self.exclude_text.pack(fill="x", pady=6)
        ttk.Button(sec, text="恢复默认排除规则",
                   command=lambda: self._set_excludes(DEFAULT_EXCLUDES)).pack(anchor="w")

        # 缓冲区
        sec = section("性能设置")
        buf_row = tk.Frame(sec, bg="#ffffff")
        buf_row.pack(fill="x", pady=6)
        tk.Label(buf_row, text="事件缓冲区", bg="#ffffff", fg="#475569",
                 font=("Microsoft YaHei UI", 8)).pack(side="left")
        ttk.Combobox(buf_row, textvariable=self.buf_var, width=11, state="readonly",
                     values=["65536", "131072", "262144", "524288", "1048576"]).pack(side="right")

        ttk.Button(inner, text="保存配置并重启监控", style="Primary.TButton",
                   command=self.apply_config).pack(fill="x", padx=14, pady=14)

    # ---------------- 配置与引擎 ----------------
    def _collect_config(self):
        cfg = dict(self.cfg)
        cfg["drives"] = [d for d, var in self.drive_vars.items() if var.get()]
        cfg["excludes"] = [line.strip() for line in self.exclude_text.get("1.0", "end").splitlines()
                           if line.strip() and not line.strip().startswith("#")]
        cfg["events"] = {k: v.get() for k, v in self.event_vars.items()}
        cfg["alert_enabled"] = self.alert_vars["alert_enabled"].get()
        cfg["alert_deleted"] = self.alert_vars["alert_deleted"].get()
        cfg["alert_created"] = self.alert_vars["alert_created"].get()
        cfg["alert_renamed"] = self.alert_vars["alert_renamed"].get()
        cfg["alert_sound"] = self.alert_vars["alert_sound"].get()
        cfg["alert_popup"] = self.alert_vars["alert_popup"].get()
        cfg["etw_process"] = self.etw_var.get()
        try:
            cfg["alert_interval"] = max(0.0, float(self.interval_var.get()))
        except ValueError:
            cfg["alert_interval"] = 3.0
        try:
            cfg["buffer_size"] = int(self.buf_var.get())
        except ValueError:
            cfg["buffer_size"] = 262144
        cfg["watch_modify"] = cfg["events"].get("modified", False)
        return cfg

    def _refresh_drives(self):
        selected = set(self.cfg.get("drives", []))
        for w in self.drive_frame.winfo_children():
            w.destroy()
        self.drive_vars.clear()
        drives = list_fixed_drives(True)
        if not drives:
            tk.Label(self.drive_frame, text="未检测到磁盘", bg="#ffffff", fg="#94a3b8").pack()
            return
        for letter, label, kind in drives:
            var = tk.BooleanVar(value=(letter in selected))
            self.drive_vars[letter] = var
            ttk.Checkbutton(self.drive_frame, text=f"{letter}  {label} ({kind})",
                            variable=var).pack(anchor="w", pady=2)

    def _set_excludes(self, patterns):
        self.exclude_text.delete("1.0", "end")
        self.exclude_text.insert("1.0", "\n".join(patterns))

    def apply_config(self):
        self.cfg = self._collect_config()
        if not self.cfg["drives"]:
            messagebox.showwarning("配置无效", "请至少选择一个监控磁盘。")
            return
        save_config(self.cfg)
        self._sync_etw_tracker()
        self.stop_monitor()
        self.start_monitor()
        messagebox.showinfo("已应用", "配置已保存，监控已按新设置重启。")

    def _sync_etw_tracker(self):
        if self.cfg.get("etw_process", True):
            if not self.tracker.available:
                self.tracker.start()
        else:
            self.tracker.stop()
            self.pending_unresolved.clear()

    def _on_etw_status(self, state, message):
        self.status_q.put(("ETW", state, message))
        append_guard_log(f"[ETW] {state}: {message}")

    def start_monitor(self):
        if self.running:
            return
        self.cfg = self._collect_config()
        if not self.cfg["drives"]:
            self._set_status("请至少勾选一个监控磁盘")
            return
        save_config(self.cfg)
        self.drive_status = {d: "启动中" for d in self.cfg["drives"]}
        self.engine = MonitorEngine(
            drives=self.cfg["drives"],
            excludes=self.cfg["excludes"],
            on_event=self._on_raw_event,
            on_status=self._on_engine_status,
            buffer_size=self.cfg.get("buffer_size", 262144),
            watch_modify=self.cfg.get("watch_modify", False),
        )
        self.running = True
        self.start_time = time.time()
        self.engine.start()
        self._update_state_badge()
        append_guard_log(f"启动监控: {','.join(self.cfg['drives'])}, 排除 {len(self.cfg['excludes'])} 条")

    def stop_monitor(self):
        if not self.running:
            return
        self.running = False
        if self.engine:
            self.engine.stop()
            self.engine = None
        self._update_state_badge()
        self._set_status("监控已停止")
        append_guard_log("停止监控")

    def toggle_monitor(self):
        if self.running:
            self.stop_monitor()
        else:
            self.start_monitor()

    def _on_raw_event(self, kind, path, new_path, drive):
        ts = time.time()
        if self.tracker.available and self.cfg.get("etw_process", True):
            pid, proc_name, proc_path = self.tracker.lookup(path, ts)
            if pid or proc_name:
                self.event_q.put((ts, kind, path, new_path, drive, pid, proc_name, proc_path))
            else:
                # ETW 实时事件存在约 1~2 秒投递延迟，挂起等待补齐进程信息
                self.pending_unresolved.append((ts, kind, path, new_path, drive))
                if len(self.pending_unresolved) > 8000:
                    self.pending_unresolved.pop(0)
        else:
            self.event_q.put((ts, kind, path, new_path, drive, 0, "", ""))

    def _on_engine_status(self, drive, state, message):
        self.status_q.put((drive, state, message))

    def _update_state_badge(self):
        if self.running:
            self.state_badge.config(text="● 监控中", bg="#dcfce7", fg="#15803d")
            self.toggle_btn.config(text="暂停监控", style="Danger.TButton")
        else:
            self.state_badge.config(text="● 已暂停", bg="#fef3c7", fg="#b45309")
            self.toggle_btn.config(text="启动监控", style="Primary.TButton")

    def _set_status(self, text):
        self.status_text.set(text)
        if self.tray:
            self.tray.update_tooltip(f"FileGuard | {text[:100]}")

    # ---------------- 事件处理 ----------------
    def _poll(self):
        try:
            while True:
                drive, state, message = self.status_q.get_nowait()
                self.drive_status[drive] = state
                if drive == "ETW":
                    etw_tag = "进程溯源: 已启用" if self.tracker.available else "进程溯源: 未启用"
                    self._set_status(" | ".join(f"{d}: {s}" for d, s in self.drive_status.items())
                                     + "  ·  " + etw_tag)
                    continue
                if state in ("error", "overflow"):
                    append_guard_log(f"[{drive}] {state}: {message}")
                    self.banner_var.set(f"⚠ {drive} {message}")
                    self.banner.pack(fill="x", pady=(0, 8))
                etw_tag = "进程溯源: 已启用" if self.tracker.available else "进程溯源: 未启用"
                self._set_status(" | ".join(f"{d}: {s}" for d, s in self.drive_status.items())
                                 + "  ·  " + etw_tag
                                 + (f"  ·  {message}" if state in ("error", "overflow") else ""))
        except queue.Empty:
            pass

        # 处理等待 ETW 进程信息补全的事件
        if self.pending_unresolved:
            now = time.time()
            still = []
            for item in self.pending_unresolved:
                ts, kind, path, new_path, drive = item
                pid, proc_name, proc_path = self.tracker.lookup(path, ts)
                if pid or proc_name or (now - ts > 4.0):
                    self.event_q.put((ts, kind, path, new_path, drive, pid, proc_name, proc_path))
                else:
                    still.append(item)
            self.pending_unresolved = still

        batch = []
        limit = 800
        try:
            while len(batch) < limit:
                batch.append(self.event_q.get_nowait())
        except queue.Empty:
            pass

        if batch:
            ev_cfg = self.cfg["events"]
            filtered = [e for e in batch if ev_cfg.get(e[1], True)]
            self.total_seen += len(filtered)
            if filtered:
                self.store.insert_many(filtered)
                now = time.time()
                self.rate_window.append((now, len(filtered)))
                while self.rate_window and now - self.rate_window[0][0] > 5:
                    self.rate_window.popleft()
                self._append_to_tree(filtered)
                self._collect_alerts(filtered)
                self._refresh_stats()
        self._flush_alerts()
        self.root.after(POLL_MS, self._poll)

    def _current_action(self):
        return ACT_BY_LABEL.get(self.filter_action.get(), "all")

    @staticmethod
    def _proc_label(proc_name: str, pid: int) -> str:
        if proc_name:
            return f"{proc_name} ({pid})" if pid else proc_name
        return "—"

    def _append_to_tree(self, events):
        act_filter = self._current_action()
        kw = self.filter_keyword.get().strip().lower()
        rows = []
        for ts, kind, path, new_path, drive, pid, proc_name, proc_path in events:
            if act_filter != "all" and kind != act_filter:
                continue
            if kw and kw not in path.lower() and kw not in new_path.lower() \
                    and kw not in proc_name.lower() and kw not in proc_path.lower():
                continue
            rows.append((datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S"),
                         ACTION_LABELS.get(kind, kind), self._proc_label(proc_name, pid),
                         path, new_path, kind))
        if not rows:
            return
        for time_s, label, proc, path, new_path, kind in rows:
            self.tree.insert("", "end", values=(time_s, label, proc, path, new_path), tags=(kind,))
        children = self.tree.get_children()
        excess = len(children) - MAX_UI_ROWS
        if excess > 0:
            self.tree.delete(*children[:excess])
        if act_filter == "all" and not kw:
            self.tree.yview_moveto(1.0)

    def _collect_alerts(self, events):
        if not self.cfg.get("alert_enabled", True):
            return
        for ts, kind, path, new_path, drive, pid, proc_name, proc_path in events:
            proc = self._proc_label(proc_name, pid)
            if kind == "deleted" and self.cfg.get("alert_deleted", True):
                self.pending_alerts.append(("删除", path, ts, proc))
            elif kind == "created" and self.cfg.get("alert_created", False):
                self.pending_alerts.append(("新增", path, ts, proc))
            elif kind == "renamed" and self.cfg.get("alert_renamed", True):
                self.pending_alerts.append(("移出/重命名", f"{path}  →  {new_path}", ts, proc))

    def _flush_alerts(self):
        if not self.pending_alerts:
            return
        interval = float(self.cfg.get("alert_interval", 3.0))
        now = time.time()
        if now - self.last_alert_ts < interval:
            return
        alerts = self.pending_alerts[:500]
        self.pending_alerts = self.pending_alerts[500:]
        self.last_alert_ts = now

        kinds = sorted({a[0] for a in alerts})
        title = f"检测到文件变动：{' / '.join(kinds)} ({len(alerts)} 项)"
        lines = [f"[{a[0]}] {a[1]}" + (f"  by {a[3]}" if len(a) > 3 and a[3] != "—" else "")
                 for a in alerts[:3]]
        if len(alerts) > 3:
            lines.append(f"… 另有 {len(alerts) - 3} 项，请查看主窗口日志")
        body = "\n".join(lines)
        self.banner_var.set("⚠ " + " | ".join(lines[:2]) + (f"  （共 {len(alerts)} 项）" if len(alerts) > 2 else ""))
        self.banner.pack(fill="x", pady=(0, 8))
        if self.tray:
            self.tray.notify(title, body, "error" if "删除" in kinds else "warning")
        if self.cfg.get("alert_sound", True):
            try:
                winsound.MessageBeep(winsound.MB_ICONHAND if "删除" in kinds else winsound.MB_ICONEXCLAMATION)
            except Exception:
                pass
        if self.cfg.get("alert_popup", False):
            threading.Thread(target=self._force_popup, args=(title, body), daemon=True).start()

    @staticmethod
    def _force_popup(title, body):
        try:
            ctypes.windll.user32.MessageBoxW(0, body[:800], title, 0x40)
        except Exception:
            pass

    def _hide_banner(self):
        self.banner.pack_forget()

    def _refresh_stats(self):
        self.stat_labels["total"].config(text=str(self.total_seen))
        today = self.store.stats_today()
        self.stat_labels["created"].config(text=str(today.get("created", 0)))
        self.stat_labels["deleted"].config(text=str(today.get("deleted", 0)))
        self.stat_labels["renamed"].config(text=str(today.get("renamed", 0)))
        now = time.time()
        rate = sum(c for t, c in self.rate_window) / 5.0
        self.stat_labels["rate"].config(text=f"{rate:.1f}/s")

    def _load_events_into_ui(self):
        for item in self.tree.get_children():
            self.tree.delete(item)
        act = self._current_action()
        act = None if act == "all" else act
        kw = self.filter_keyword.get().strip() or None
        rows = self.store.query(limit=MAX_UI_ROWS, action=act, keyword=kw)
        for rid, time_s, kind, path, new_path, pid, proc_name, proc_path in rows:
            self.tree.insert("", "end",
                             values=(time_s, ACTION_LABELS.get(kind, kind),
                                     self._proc_label(proc_name, pid), path, new_path),
                             tags=(kind,))

    # ---------------- 操作 ----------------
    def _on_row_double_click(self, event):
        item = self.tree.focus()
        if not item:
            return
        path = self.tree.item(item, "values")[3]
        parent = os.path.dirname(path.rstrip("\\"))
        if os.path.isdir(parent):
            try:
                os.startfile(parent)
            except Exception:
                pass

    def _export_csv(self):
        act = self._current_action()
        act = None if act == "all" else act
        kw = self.filter_keyword.get().strip() or None
        out = filedialog.asksaveasfilename(
            title="导出事件日志", defaultextension=".csv",
            filetypes=[("CSV 文件", "*.csv"), ("所有文件", "*.*")],
            initialfile=f"fileguard_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv",
        )
        if not out:
            return
        n = self.store.export_csv(out, action=act, keyword=kw)
        messagebox.showinfo("导出完成", f"已导出 {n} 条记录到：\n{out}")

    def _clear_logs(self):
        if messagebox.askyesno("确认", "确定清空全部历史事件记录吗？此操作不可撤销。"):
            self.store.clear()
            self.total_seen = 0
            self.rate_window.clear()
            self._load_events_into_ui()
            self._refresh_stats()

    def _purge_old(self):
        n = self.store.purge_before(7)
        self.total_seen = self.store.count()
        self._load_events_into_ui()
        self._refresh_stats()
        messagebox.showinfo("清理完成", f"已删除 {n} 条 7 天前的记录。")

    @staticmethod
    def _show_help():
        messagebox.showinfo(
            "使用说明",
            "1. 勾选要监控的磁盘，点击「保存配置并重启监控」生效。\n\n"
            "2. 排除规则每行一条，不区分大小写：\n"
            "   • 目录段：如 $Recycle.Bin、Temp、AppData\\Local\\Temp\n"
            "   • 盘符前缀：如 C:\\Windows、D:\\Backup\n"
            "   • 通配符：如 *.tmp、~$*、*.log\n\n"
            "3. 全盘监控会产生大量系统后台事件，建议保留默认排除规则；\n"
            "   若托盘提示『事件缓冲溢出』，可调大事件缓冲区。\n\n"
            "4. 删除/移出事件会触发托盘气泡 + 提示音 + 界面红色横幅，\n"
            "   相同事件在设定间隔内自动合并，避免弹窗风暴。\n\n"
            "5. 双击表格中的事件行可打开该文件所在目录。\n"
            "   关闭窗口默认最小化到系统托盘，右键托盘图标可退出。\n\n"
            "6. 日志保存在程序目录 data/events.db，支持导出 CSV（含 PID 与进程路径）。\n\n"
            "7. 进程溯源基于 ETW 内核事件，需管理员权限；可记录是哪个进程\n"
            "   创建/删除/移动了文件。由于 ETW 投递存在约 1~2 秒延迟，\n"
            "   进程列会在事件产生后稍后补全；导出 CSV 可查看完整进程路径。",
        )

    @staticmethod
    def _restart_as_admin():
        try:
            ctypes.windll.shell32.ShellExecuteW(
                None, "runas", sys.executable, f'"{os.path.abspath(__file__)}"', None, 1
            )
        except Exception as e:
            messagebox.showerror("提权失败", str(e))

    # ---------------- 托盘与退出 ----------------
    def _init_tray(self):
        try:
            if not os.path.exists(self.icon_path):
                make_ico(self.icon_path)
        except Exception:
            self.icon_path = None
        self.tray = TrayIcon(
            on_show=lambda: self.root.after(0, self.show_window),
            on_toggle=lambda: self.root.after(0, self.toggle_monitor),
            on_quit=lambda: self.root.after(0, self.quit_app),
            icon_path=self.icon_path,
        )
        self.tray.start()

    def hide_to_tray(self):
        self.root.withdraw()
        if self.tray:
            self.tray.notify("FileGuard 仍在后台运行", "监控持续进行中，右键托盘图标可查看或退出。", "info")

    def show_window(self):
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def _on_close(self):
        if self.cfg.get("minimize_to_tray", True) and self.tray:
            self.hide_to_tray()
        else:
            self.quit_app()

    def quit_app(self):
        if self._closing:
            return
        self._closing = True
        self.stop_monitor()
        self.pending_unresolved.clear()
        self.tracker.stop()
        if self.tray:
            self.tray.stop()
        try:
            self.store.close()
        except Exception:
            pass
        self.root.destroy()


def main():
    os.makedirs(os.path.join(os.path.dirname(os.path.abspath(__file__)), "data"), exist_ok=True)
    make_ico(os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "guard.ico"))
    root = tk.Tk()
    app = FileGuardApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
