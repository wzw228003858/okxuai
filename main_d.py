#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""OKXUAI D launcher — chart + Strategy D 打板基线 only."""
from __future__ import annotations

import logging
import os
import subprocess
import sys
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

__version__ = "0.5.136-D"

_GUI_SETTINGS = "gui_settings_D.json"

os.environ["CHART_BOOK"] = "D"
os.environ.setdefault(
    "BOARD_RECOMMEND", "runs/recommend_F_D_bj01_ps60_h1div.json"
)


def _attach_console_for_cli() -> None:
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return
    flags = ("--live-D", "--live-d", "--chart", "--cli")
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
    _settings_path().write_text(
        json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def _stem_belongs_book(book: str, stem: str) -> bool:
    b = str(book or "").strip().upper()
    s = str(stem or "").strip()
    if not s or s.startswith("_") or s.startswith("."):
        return False
    if s.upper() == b:
        return True
    if len(s) >= 2 and s[0].upper() == b and s[1] in "0123456789_-.":
        return True
    return False


def _count_book_envs(book: str = "D") -> int:
    d = app_root() / "accounts"
    if not d.is_dir():
        return 0
    return sum(
        1
        for p in d.glob("*.env")
        if not p.name.endswith(".example")
        and ".example." not in p.name
        and _stem_belongs_book(book, p.stem)
    )


def _d_process_env_counts() -> tuple[int, int, list[str], list[str]]:
    """D process loads D_* plus A_* invert peers. Returns (n_d, n_a, d_names, a_names)."""
    d = app_root() / "accounts"
    d_names: list[str] = []
    a_names: list[str] = []
    if not d.is_dir():
        return 0, 0, d_names, a_names
    for p in sorted(d.glob("*.env")):
        if p.name.endswith(".example") or ".example." in p.name:
            continue
        if p.name.startswith("_") or p.name.startswith("."):
            continue
        stem = p.stem.strip()
        if _stem_belongs_book("D", stem):
            d_names.append(p.name)
        elif _stem_belongs_book("A", stem):
            a_names.append(p.name)
    return len(d_names), len(a_names), d_names, a_names


def _env_status_text(running: str = "未运行", *, pid: int | None = None, code: int | None = None) -> str:
    n_d, n_a, _, _ = _d_process_env_counts()
    if pid is not None:
        head = f"D: 运行中 pid={pid}"
    elif code is not None:
        head = f"D: 已退出 code={code}"
    elif running == "已停止":
        head = "D: 已停止"
    else:
        head = f"D: {running}"
    return f"{head}（D={n_d} 反手A={n_a}）"


def _pause_console(msg: str = "") -> None:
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


def _run_book_cli() -> int:
    scripts_dir = app_root() / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    _drop = {
        "--live-D",
        "--live-d",
        "--chart",
        "--cli",
        "--no-browser",
    }
    book_argv = [
        a
        for a in sys.argv[1:]
        if a not in _drop and not a.lower().startswith("--live-")
    ]
    try:
        from run_live_book import run_book  # type: ignore

        return int(run_book("D", argv=book_argv) or 0)
    except SystemExit as e:
        code = e.code
        if isinstance(code, int) and code == 0:
            return 0
        _pause_console(str(code) if code not in (None, 0) else "D 已退出")
        return int(code) if isinstance(code, int) else 1
    except Exception as e:
        _pause_console(f"D 启动失败: {e}")
        return 1


def _spawn_d() -> subprocess.Popen:
    root = app_root()
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    env["CHART_BOOK"] = "D"
    env.pop("D_SIM_ORDER_HOUR", None)
    if getattr(sys, "frozen", False):
        cmd = [str(Path(sys.executable).resolve()), "--live-D"]
    else:
        cmd = [sys.executable, str(root / "scripts" / "run_live_D.py")]
    kw: dict = {"cwd": str(root), "env": env}
    if sys.platform == "win32":
        kw["creationflags"] = subprocess.CREATE_NEW_CONSOLE  # type: ignore[attr-defined]
    return subprocess.Popen(cmd, **kw)


class OkxuaiDApp(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title(f"OKXUAI D 打板 · 图表 v{__version__}")
        self.geometry("620x400")
        self.chart: ChartServer | None = None
        self._proc_d: subprocess.Popen | None = None

        load_dotenv(app_root() / ".env", override=True)
        settings = _load_gui_settings()
        try:
            self.port = int(
                settings.get("chart_port") or os.getenv("CHART_PORT") or 8767
            )
        except ValueError:
            self.port = 8767

        frm = ttk.Frame(self, padding=16)
        frm.pack(fill=tk.BOTH, expand=True)

        ttk.Label(
            frm, text="Strategy D · 打板基线 + 图表", font=("", 12, "bold")
        ).pack(anchor="w")
        ttk.Label(
            frm,
            text="bj01_dd6b：mild_thin + carry + h1div + blag0.3%/4m + dom2 + skip_dd_6h 10%。"
            "填 accounts/D*.env。",
            wraplength=560,
        ).pack(anchor="w", pady=(4, 0))
        ttk.Label(
            frm,
            text="本包只有 D。勿与本机已开的 D 同 API 双开。",
            wraplength=560,
            foreground="#a65c00",
        ).pack(anchor="w", pady=(0, 12))

        row = ttk.Frame(frm)
        row.pack(fill=tk.X, pady=4)
        ttk.Label(row, text="端口").pack(side=tk.LEFT)
        self.port_var = tk.StringVar(value=str(self.port))
        ttk.Entry(row, textvariable=self.port_var, width=8).pack(
            side=tk.LEFT, padx=8
        )

        btns = ttk.Frame(frm)
        btns.pack(fill=tk.X, pady=6)
        self.btn_start = ttk.Button(btns, text="启动图表", command=self._start_chart)
        self.btn_start.pack(side=tk.LEFT)
        self.btn_open = ttk.Button(
            btns, text="打开浏览器", command=self._open, state=tk.DISABLED
        )
        self.btn_open.pack(side=tk.LEFT, padx=8)
        self.btn_stop = ttk.Button(
            btns, text="停图表", command=self._stop_chart, state=tk.DISABLED
        )
        self.btn_stop.pack(side=tk.LEFT)

        live = ttk.Frame(frm)
        live.pack(fill=tk.X, pady=10)
        self.btn_d = ttk.Button(live, text="启动 D", command=self._start_d)
        self.btn_d.pack(side=tk.LEFT)
        self.btn_d_stop = ttk.Button(
            live, text="停 D", command=self._stop_d, state=tk.DISABLED
        )
        self.btn_d_stop.pack(side=tk.LEFT, padx=6)

        self.status = ttk.Label(frm, text="图表: 未启动")
        self.status.pack(anchor="w", pady=(8, 0))
        self.live_d = ttk.Label(frm, text=_env_status_text("未运行"))
        self.live_d.pack(anchor="w", pady=(4, 0))

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        logging.basicConfig(
            level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s"
        )
        self.after(300, self._start_chart)
        self.after(2000, self._poll_procs)

    def _parse_port(self) -> int | None:
        try:
            port = int(self.port_var.get().strip() or "8767")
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
            os.environ["CHART_BOOK"] = "D"
            self.chart = ChartServer(host="127.0.0.1", port=self.port)
            self.chart.start(open_browser=open_br)
        except OSError as e:
            self.chart = None
            messagebox.showerror(
                "启动失败", f"{e}\n\n端口 {self.port} 可能被占用，换一个再试。"
            )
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

    def _start_d(self) -> None:
        self._launch_d()

    def _launch_d(self) -> None:
        n_d, n_a, d_names, a_names = _d_process_env_counts()
        if n_d <= 0:
            messagebox.showerror(
                "无法启动",
                "找不到 accounts/D*.env\n请复制 accounts/_example.env 为 D_xxx.env 填写 API。",
            )
            return
        if self._proc_d is not None and self._proc_d.poll() is None:
            messagebox.showinfo("已在运行", "D 已在运行（本窗口拉起的进程）")
            return
        if _book_lock_held("D"):
            messagebox.showerror(
                "无法启动",
                "Strategy D 已有实例在跑（锁 runs/live_board_D.lock）。\n"
                "请先停掉本机已开的 D，再点启动。同 API 禁止双开。",
            )
            return
        a_line = (
            f"反手 A：{n_a} 个（{', '.join(a_names)}）\n"
            if n_a
            else "反手 A：0 个（放 accounts/A_XX.env 会自动挂进本进程）\n"
        )
        prompt = (
            f"启动 Strategy D？\n"
            f"正手 D：{n_d} 个（{', '.join(d_names)}）\n"
            f"{a_line}"
            "权益不足 50U 的号会跳过，不影响其它号。\n"
            "只在 0 点和 1 点组名单并真实下单。其它小时不下单。\n"
            "图表单独开。"
        )
        if not messagebox.askyesno("确认", prompt):
            return
        try:
            p = _spawn_d()
        except Exception as e:
            messagebox.showerror("启动失败", str(e))
            return
        self._proc_d = p
        self.btn_d.configure(state=tk.DISABLED)
        self.btn_d_stop.configure(state=tk.NORMAL)
        self.live_d.configure(text=_env_status_text(pid=p.pid))

    def _stop_d(self) -> None:
        proc = self._proc_d
        if proc is None:
            return
        try:
            proc.terminate()
        except Exception:
            pass
        self._proc_d = None
        self.btn_d.configure(state=tk.NORMAL)
        self.btn_d_stop.configure(state=tk.DISABLED)
        self.live_d.configure(text=_env_status_text("已停止"))

    def _poll_procs(self) -> None:
        proc = self._proc_d
        if proc is not None and proc.poll() is not None:
            code = proc.returncode
            self._proc_d = None
            self.btn_d.configure(state=tk.NORMAL)
            self.btn_d_stop.configure(state=tk.DISABLED)
            self.live_d.configure(text=_env_status_text(code=code))
        self.after(2000, self._poll_procs)

    def _on_close(self) -> None:
        self._stop_d()
        self._stop_chart()
        self.destroy()


def main() -> int:
    _attach_console_for_cli()
    os.environ["CHART_BOOK"] = "D"
    try:
        log_path = app_root() / "okxuai_d_boot.log"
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

        port = 8767
        for i, a in enumerate(sys.argv):
            if a == "--port" and i + 1 < len(sys.argv):
                port = int(sys.argv[i + 1])
        run_forever(port=port, open_browser="--no-browser" not in sys.argv)
        return 0

    if "--live-D" in sys.argv or "--live-d" in argv_l:
        return _run_book_cli()

    OkxuaiDApp().mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
