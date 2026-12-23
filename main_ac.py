#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""OKXUAI A/C launcher — chart + Strategy A + Strategy C."""
from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading
import webbrowser
from pathlib import Path
from tkinter import messagebox, ttk
import tkinter as tk

from dotenv import load_dotenv

if not getattr(sys, "frozen", False):
    ROOT = Path(__file__).resolve().parent
    sys.path.insert(0, str(ROOT / "src"))

from okxuai.chart_server import ChartServer  # noqa: E402
from okxuai.paths import app_root  # noqa: E402

__version__ = "0.5.136-AC"

_GUI_SETTINGS = "gui_settings.json"


def _attach_console_for_cli() -> None:
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return
    flags = ("--live-A", "--live-C", "--live-a", "--live-c", "--chart", "--cli")
    if not any(a in sys.argv for a in flags):
        return
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        if kernel32.GetConsoleWindow() == 0:
            if not kernel32.AttachConsole(0xFFFFFFFF):
                kernel32.AllocConsole()
        sys.stdout = open("CONOUT$", "w", encoding="utf-8", errors="replace")
        sys.stderr = open("CONOUT$", "w", encoding="utf-8", errors="replace")
        sys.stdin = open("CONIN$", "r", encoding="utf-8", errors="replace")
    except Exception:
        pass


def _settings_path() -> Path:
    p = app_root() / "runs"
    p.mkdir(parents=True, exist_ok=True)
    return p / _GUI_SETTINGS


def _load_gui_settings() -> dict:
    path = _settings_path()
    if not path.exists():
        return {}
    try:
        import json

        return json.loads(path.read_text(encoding="utf-8")) or {}
    except Exception:
        return {}


def _save_gui_settings(**kwargs: object) -> None:
    import json

    cur = _load_gui_settings()
    cur.update({k: v for k, v in kwargs.items() if v is not None})
    _settings_path().write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")


def _count_book_envs(book: str) -> int:
    d = app_root() / "accounts"
    if not d.is_dir():
        return 0
    n = 0
    for p in d.glob("*.env"):
        if p.name.startswith("_") or p.name.startswith("."):
            continue
        stem = p.stem.strip()
        u = stem.upper()
        if u == book.upper():
            n += 1
        elif len(stem) >= 2 and stem[0].upper() == book.upper() and stem[1] in "0123456789_-.":
            n += 1
    return n


def _pause_console(msg: str = "") -> None:
    """Keep Windows console open after fatal exit so the reason is readable."""
    if msg:
        print(msg, flush=True)
    if sys.platform != "win32":
        return
    try:
        input("\n按回车关闭… ")
    except Exception:
        import time

        time.sleep(8.0)


def _book_lock_held(book: str) -> bool:
    try:
        from okxuai.lockfile import ProcessLock, board_book_lock_path

        return bool(ProcessLock.is_held(board_book_lock_path(app_root(), book)))
    except Exception:
        return False


def _run_book_cli(book: str) -> int:
    scripts_dir = app_root() / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    # Drop launcher-only flags so run_live_book argparse does not see them
    # (unknown --live-A/--live-C → argparse exit code 2).
    _drop = {
        "--live-A",
        "--live-C",
        "--live-a",
        "--live-c",
        "--chart",
        "--cli",
        "--no-browser",
    }
    book_argv = [a for a in sys.argv[1:] if a not in _drop and not a.lower().startswith("--live-")]
    try:
        from run_live_book import run_book  # type: ignore

        return int(run_book(book, argv=book_argv) or 0)
    except SystemExit as e:
        code = e.code
        if isinstance(code, int) and code == 0:
            return 0
        _pause_console(str(code) if code not in (None, 0) else f"{book} 已退出")
        return int(code) if isinstance(code, int) else 1
    except Exception as e:
        _pause_console(f"{book} 启动失败: {e}")
        return 1


def _spawn_book(book: str) -> subprocess.Popen:
    """Start A or C in a new console (exe self or python script)."""
    root = app_root()
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    flag = f"--live-{book.upper()}"
    if getattr(sys, "frozen", False):
        cmd = [str(Path(sys.executable).resolve()), flag]
    else:
        py = sys.executable
        cmd = [py, str(root / "scripts" / f"run_live_{book.upper()}.py")]
    kw: dict = {
        "cwd": str(root),
        "env": env,
    }
    if sys.platform == "win32":
        kw["creationflags"] = subprocess.CREATE_NEW_CONSOLE  # type: ignore[attr-defined]
    return subprocess.Popen(cmd, **kw)


class OkxuaiACApp(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title(f"OKXUAI A/C 实盘 · 图表 v{__version__}")
        self.geometry("640x420")
        self.chart: ChartServer | None = None
        self._proc_a: subprocess.Popen | None = None
        self._proc_c: subprocess.Popen | None = None

        load_dotenv(app_root() / ".env", override=True)
        settings = _load_gui_settings()
        try:
            self.port = int(settings.get("chart_port") or os.getenv("CHART_PORT") or 8766)
        except ValueError:
            self.port = 8766

        frm = ttk.Frame(self, padding=16)
        frm.pack(fill=tk.BOTH, expand=True)

        ttk.Label(
            frm, text="Strategy A + C · 图表 + 双书实盘", font=("", 12, "bold")
        ).pack(anchor="w")
        ttk.Label(
            frm,
            text="A=a5g05_cs2_mfb10 · C=t03_a7g15 · 一书一进程 · 填好 accounts/A*.env 与 C*.env",
            wraplength=580,
        ).pack(anchor="w", pady=(4, 0))
        ttk.Label(
            frm,
            text="A 与 C 禁止同一 API；勿与本机同钥双开。",
            wraplength=580,
            foreground="#a65c00",
        ).pack(anchor="w", pady=(0, 12))

        row = ttk.Frame(frm)
        row.pack(fill=tk.X, pady=4)
        ttk.Label(row, text="端口").pack(side=tk.LEFT)
        self.port_var = tk.StringVar(value=str(self.port))
        ttk.Entry(row, textvariable=self.port_var, width=8).pack(side=tk.LEFT, padx=8)

        btns = ttk.Frame(frm)
        btns.pack(fill=tk.X, pady=6)
        self.btn_start = ttk.Button(btns, text="启动图表", command=self._start_chart)
        self.btn_start.pack(side=tk.LEFT)
        self.btn_open = ttk.Button(btns, text="打开浏览器", command=self._open, state=tk.DISABLED)
        self.btn_open.pack(side=tk.LEFT, padx=8)
        self.btn_stop = ttk.Button(btns, text="停图表", command=self._stop_chart, state=tk.DISABLED)
        self.btn_stop.pack(side=tk.LEFT)

        live = ttk.Frame(frm)
        live.pack(fill=tk.X, pady=10)
        self.btn_a = ttk.Button(live, text="启动 A", command=lambda: self._start_book("A"))
        self.btn_a.pack(side=tk.LEFT)
        self.btn_a_stop = ttk.Button(
            live, text="停 A", command=lambda: self._stop_book("A"), state=tk.DISABLED
        )
        self.btn_a_stop.pack(side=tk.LEFT, padx=6)
        self.btn_c = ttk.Button(live, text="启动 C", command=lambda: self._start_book("C"))
        self.btn_c.pack(side=tk.LEFT, padx=(16, 0))
        self.btn_c_stop = ttk.Button(
            live, text="停 C", command=lambda: self._stop_book("C"), state=tk.DISABLED
        )
        self.btn_c_stop.pack(side=tk.LEFT, padx=6)

        self.status = ttk.Label(frm, text="图表: 未启动")
        self.status.pack(anchor="w", pady=(8, 0))
        self.live_a = ttk.Label(frm, text=f"A: 未运行（env={_count_book_envs('A')}）")
        self.live_a.pack(anchor="w", pady=(4, 0))
        self.live_c = ttk.Label(frm, text=f"C: 未运行（env={_count_book_envs('C')}）")
        self.live_c.pack(anchor="w", pady=(4, 0))

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
        self.after(300, self._start_chart)
        self.after(2000, self._poll_procs)

    def _parse_port(self) -> int | None:
        try:
            port = int(self.port_var.get().strip() or "8766")
        except ValueError:
            messagebox.showerror("错误", "端口必须是数字")
            return None
        if not (1 <= port <= 65535):
            messagebox.showerror("错误", "端口范围 1–65535")
            return None
        return port

    def _start_chart(self) -> None:
        port = self._parse_port()
        if port is None:
            return
        if self.chart is not None:
            if int(getattr(self.chart, "port", -1) or -1) == port:
                self.status.configure(text=f"图表已在运行：{self.chart.url}")
                webbrowser.open(self.chart.url)
                return
            self._stop_chart()
        self.port = port
        _save_gui_settings(chart_port=port)
        try:
            from okxuai.runtime_limits import open_browser_on_chart_start

            open_br = open_browser_on_chart_start()
        except Exception:
            open_br = True
        try:
            self.chart = ChartServer(host="127.0.0.1", port=self.port)
            self.chart.start(open_browser=open_br)
        except OSError as e:
            self.chart = None
            messagebox.showerror("启动失败", f"{e}\n\n端口 {self.port} 可能被占用，换一个再试。")
            return
        self.status.configure(text=f"图表：{self.chart.url}")
        self.btn_open.configure(state=tk.NORMAL)
        self.btn_stop.configure(state=tk.NORMAL)

    def _open(self) -> None:
        if self.chart:
            webbrowser.open(self.chart.url)

    def _stop_chart(self) -> None:
        if self.chart:
            self.chart.stop()
            self.chart = None
        self.status.configure(text="图表: 已停止")
        self.btn_open.configure(state=tk.DISABLED)
        self.btn_stop.configure(state=tk.DISABLED)

    def _start_book(self, book: str) -> None:
        n = _count_book_envs(book)
        if n <= 0:
            messagebox.showerror(
                "无法启动",
                f"找不到 accounts/{book}*.env\n请复制 accounts/_example.env 填写 API。\n"
                f"（解压目录下的 accounts/，不是别的旧目录）",
            )
            return
        proc = self._proc_a if book == "A" else self._proc_c
        if proc is not None and proc.poll() is None:
            messagebox.showinfo("已在运行", f"{book} 实盘已在运行（本窗口拉起的进程）")
            return
        if _book_lock_held(book):
            messagebox.showerror(
                "无法启动",
                f"Strategy {book} 已有实例在跑（锁 runs/live_board_{book}.lock）。\n"
                f"请先停掉本机/服务器上已开的 {book}，再点启动。\n"
                f"同 API 禁止双开。",
            )
            return
        if not messagebox.askyesno(
            "确认",
            f"启动 Strategy {book}？\n将加载 {n} 个账号 env。\n"
            f"{'A=a5g05_cs2_mfb10' if book == 'A' else 'C=t03_a7g15'}",
        ):
            return
        try:
            p = _spawn_book(book)
        except Exception as e:
            messagebox.showerror("启动失败", str(e))
            return
        if book == "A":
            self._proc_a = p
            self.btn_a.configure(state=tk.DISABLED)
            self.btn_a_stop.configure(state=tk.NORMAL)
            self.live_a.configure(text=f"A: 运行中 pid={p.pid}（env={n}）")
        else:
            self._proc_c = p
            self.btn_c.configure(state=tk.DISABLED)
            self.btn_c_stop.configure(state=tk.NORMAL)
            self.live_c.configure(text=f"C: 运行中 pid={p.pid}（env={n}）")

    def _stop_book(self, book: str) -> None:
        proc = self._proc_a if book == "A" else self._proc_c
        if proc is None:
            return
        try:
            proc.terminate()
        except Exception:
            pass
        if book == "A":
            self._proc_a = None
            self.btn_a.configure(state=tk.NORMAL)
            self.btn_a_stop.configure(state=tk.DISABLED)
            self.live_a.configure(text=f"A: 已停止（env={_count_book_envs('A')}）")
        else:
            self._proc_c = None
            self.btn_c.configure(state=tk.NORMAL)
            self.btn_c_stop.configure(state=tk.DISABLED)
            self.live_c.configure(text=f"C: 已停止（env={_count_book_envs('C')}）")

    def _poll_procs(self) -> None:
        for book, attr, btn, btn_stop, label in (
            ("A", "_proc_a", self.btn_a, self.btn_a_stop, self.live_a),
            ("C", "_proc_c", self.btn_c, self.btn_c_stop, self.live_c),
        ):
            proc: subprocess.Popen | None = getattr(self, attr)
            if proc is not None and proc.poll() is not None:
                code = proc.returncode
                setattr(self, attr, None)
                btn.configure(state=tk.NORMAL)
                btn_stop.configure(state=tk.DISABLED)
                label.configure(
                    text=f"{book}: 已退出 code={code}（env={_count_book_envs(book)}）"
                )
        self.after(2000, self._poll_procs)

    def _on_close(self) -> None:
        self._stop_book("A")
        self._stop_book("C")
        self._stop_chart()
        self.destroy()


def main() -> int:
    _attach_console_for_cli()
    try:
        log_path = app_root() / "okxuai_ac_boot.log"
        (app_root() / "runs").mkdir(parents=True, exist_ok=True)
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s [%(levelname)s] %(message)s",
            handlers=[
                logging.FileHandler(log_path, encoding="utf-8"),
                logging.StreamHandler(sys.stdout),
            ],
        )
    except Exception:
        logging.basicConfig(level=logging.INFO)

    argv_l = [a.lower() for a in sys.argv]
    if "--cli" in sys.argv or "--chart" in sys.argv:
        from okxuai.chart_server import run_forever

        port = 8766
        for i, a in enumerate(sys.argv):
            if a == "--port" and i + 1 < len(sys.argv):
                port = int(sys.argv[i + 1])
        run_forever(port=port, open_browser="--no-browser" not in sys.argv)
        return 0

    if "--live-A" in sys.argv or "--live-a" in argv_l:
        return _run_book_cli("A")
    if "--live-C" in sys.argv or "--live-c" in argv_l:
        return _run_book_cli("C")

    OkxuaiACApp().mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
