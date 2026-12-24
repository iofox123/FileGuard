# -*- coding: utf-8 -*-
"""FileGuard 桌面程序启动入口（无控制台窗口，双击运行）。"""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

# 兼容本机多个 Python 安装：若默认解释器缺少 tkinter，自动切换到可用解释器
try:
    import tkinter  # noqa: F401
except ImportError:
    fallback = r"C:\Users\Administrator\AppData\Local\Programs\Python\Python314\pythonw.exe"
    if os.path.exists(fallback) and os.path.abspath(sys.executable).lower() != fallback.lower():
        subprocess.Popen([fallback, os.path.abspath(__file__)], cwd=HERE)
        sys.exit(0)
    raise

from app import main

if __name__ == "__main__":
    main()
