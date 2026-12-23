#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""OKXUAI desktop launcher — board crush F chart + live trader."""
from __future__ import annotations

import logging
import os
import sys
import threading
import time
import tkinter as tk
import webbrowser
from datetime import datetime
from pathlib import Path
from typing import Any
from tkinter import messagebox, ttk

from dotenv import load_dotenv

# Dev: add src/; frozen: package already on path
if not getattr(sys, "frozen", False):
    ROOT = Path(__file__).resolve().parent
    sys.path.insert(0, str(ROOT / "src"))

from okxuai.chart_server import ChartServer, board_display_meta  # noqa: E402
from okxuai.client import OkxClient  # noqa: E402
from okxuai.live_board_crush import BJ  # noqa: E402
from okxuai.lockfile import ProcessLock, acquire_board_live_lock  # noqa: E402
from okxuai.paths import app_root  # noqa: E402

__version__ = "0.5.136"

_GUI_SETTINGS = "gui_settings.json"


def _attach_console_for_cli() -> None:
    """Frozen exe is windowed (no console). Attach/alloc so bat + live logs stay visible."""
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return
    flags = (
        "--live-board-multi",
        "--live-board",
        "--live",
        "--live-structure",
        "--cli",
        "--chart",
        "--once",
        "--dry-run",
    )
    if not any(a in sys.argv for a in flags):
        return
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        if kernel32.GetConsoleWindow() == 0:
            # Prefer parent .bat console; else create one
            if not kernel32.AttachConsole(0xFFFFFFFF):  # ATTACH_PARENT_PROCESS = -1
                kernel32.AllocConsole()
        sys.stdout = open("CONOUT$", "w", encoding="utf-8", errors="replace")
        sys.stderr = open("CONOUT$", "w", encoding="utf-8", errors="replace")
        sys.stdin = open("CONIN$", "r", encoding="utf-8", errors="replace")
    except Exception:
        pass


def _import_multi_runner():
    """Load scripts/run_live_board_multi.py from app root (release ships it)."""
    scripts_dir = app_root() / "scripts"
    multi_py = scripts_dir / "run_live_board_multi.py"
    if not multi_py.exists():
        raise FileNotFoundError(f"缺少 {multi_py}")
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    import run_live_board_multi as multi  # type: ignore

    return multi


def _launch_live_multi_cli() -> int:
    """CLI 实盘统一走 multi（--live / --live-board / --live-board-multi）。"""
    scripts_dir = app_root() / "scripts"
    multi_py = scripts_dir / "run_live_board_multi.py"
    if not multi_py.exists():
        msg = f"缺少 {multi_py}（请用完整 release 包，含 scripts\\run_live_board_multi.py）"
        print(msg, flush=True)
        try:
            (app_root() / "runs" / "live_boot_error.txt").write_text(msg, encoding="utf-8")
        except Exception:
            pass
        raise SystemExit(msg)
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    try:
        from run_live_board_multi import main as multi_main
    except Exception as e:
        msg = f"无法加载多账号脚本: {e}"
        print(msg, flush=True)
        try:
            (app_root() / "runs" / "live_boot_error.txt").write_text(msg, encoding="utf-8")
        except Exception:
            pass
        raise SystemExit(msg) from e

    # Drop launcher-only flags so multi argparse does not see them
    _drop = {"--live-board-multi", "--live-board", "--live", "--live-structure"}
    sys.argv = [sys.argv[0]] + [a for a in sys.argv[1:] if a not in _drop]
    return int(multi_main() or 0)


def _load_board_recommend() -> dict:
    import json

    names: list[str] = []
    pref = (os.getenv("BOARD_RECOMMEND") or "").strip()
    if pref:
        names.append(pref)
        names.append(Path(pref).name)
    names.append("recommend_F_flip05_trail.json")
    for name in names:
        for p in (app_root() / "runs" / Path(name).name, app_root() / name):
            if p.exists():
                try:
                    return json.loads(p.read_text(encoding="utf-8")) or {}
                except Exception:
                    pass
    return {}


def _board_tip_text(rec: dict | None = None) -> str:
    disp = board_display_meta(rec or _load_board_recommend())
    return (
        f"{disp['subtitle']}；"
        "可手动平；手动新开 SWAP 会被扫掉。"
    )


def _board_confirm_text(rec: dict | None = None) -> str:
    disp = board_display_meta(rec or _load_board_recommend())
    return f"Crush flip05：{disp['subtitle']}"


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


class OkxuaiApp(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title(f"OKXUAI 打榜Crush flip05 · 实盘 v{__version__}")
        self.geometry("620x460")
        self.chart: ChartServer | None = None
        self._live_thread: threading.Thread | None = None
        self._live_preflight_thread: threading.Thread | None = None
        self._live_stop = threading.Event()
        self._live_lock: ProcessLock | None = None
        self._live_traders: list = []
        self._live_mode = ""

        load_dotenv(app_root() / ".env", override=True)
        settings = _load_gui_settings()
        try:
            self.port = int(settings.get("chart_port") or os.getenv("CHART_PORT") or 8766)
        except ValueError:
            self.port = 8766

        frm = ttk.Frame(self, padding=16)
        frm.pack(fill=tk.BOTH, expand=True)

        ttk.Label(frm, text="打榜 Crush flip05 · 图表 + 自动下单", font=("", 12, "bold")).pack(
            anchor="w"
        )
        rec = _load_board_recommend()
        tip = ttk.Label(
            frm,
            text=_board_tip_text(rec),
            wraplength=560,
        )
        tip.pack(anchor="w", pady=(4, 0))
        tip2 = ttk.Label(
            frm,
            text="双击本程序即可；图表与多账号可分开。只开一份，勿多开实盘。",
            wraplength=560,
            foreground="#a65c00",
        )
        tip2.pack(anchor="w", pady=(0, 12))

        row = ttk.Frame(frm)
        row.pack(fill=tk.X, pady=4)
        ttk.Label(row, text="端口").pack(side=tk.LEFT)
        self.port_var = tk.StringVar(value=str(self.port))
        ttk.Entry(row, textvariable=self.port_var, width=8).pack(side=tk.LEFT, padx=8)
        ttk.Label(
            row, text="改端口后点「启动图表」；会写入 runs/gui_settings.json", foreground="#666"
        ).pack(side=tk.LEFT, padx=4)

        btns = ttk.Frame(frm)
        btns.pack(fill=tk.X, pady=6)
        self.btn_start = ttk.Button(btns, text="启动图表", command=self._start)
        self.btn_start.pack(side=tk.LEFT)
        self.btn_open = ttk.Button(btns, text="打开浏览器", command=self._open, state=tk.DISABLED)
        self.btn_open.pack(side=tk.LEFT, padx=8)
        self.btn_stop = ttk.Button(btns, text="停图表", command=self._stop, state=tk.DISABLED)
        self.btn_stop.pack(side=tk.LEFT)

        live_row = ttk.Frame(frm)
        live_row.pack(fill=tk.X, pady=8)
        self.btn_live = ttk.Button(live_row, text="启动实盘", command=self._start_live)
        self.btn_live.pack(side=tk.LEFT)
        self.btn_live_stop = ttk.Button(
            live_row, text="停实盘", command=self._stop_live, state=tk.DISABLED
        )
        self.btn_live_stop.pack(side=tk.LEFT, padx=8)

        self.status = ttk.Label(frm, text="未启动")
        self.status.pack(anchor="w", pady=(8, 0))
        self.live_status = ttk.Label(frm, text="实盘: 未运行")
        self.live_status.pack(anchor="w", pady=(4, 0))

        accounts_dir = app_root() / "accounts"
        n_acc = 0
        if accounts_dir.is_dir():
            n_acc = len(
                [
                    p
                    for p in accounts_dir.glob("*.env")
                    if not p.name.startswith("_") and not p.name.startswith(".")
                    and p.stem.strip().lower() not in {"default", "_root"}
                ]
            )
        env_path = app_root() / ".env"
        conf = (os.getenv("CONFIRM_LIVE") or "no").strip().lower()
        env_hint = (
            f"{'已找到 .env' if env_path.exists() else '未找到 .env'} · CONFIRM_LIVE={conf}"
            f" · accounts 有效 env={n_acc}"
        )
        ttk.Label(frm, text=env_hint, foreground="#666").pack(anchor="w", pady=(4, 0))

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
        self.after(300, self._start)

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

    def _start(self) -> None:
        port = self._parse_port()
        if port is None:
            return
        if self.chart is not None:
            if int(getattr(self.chart, "port", -1) or -1) == port:
                self.status.configure(text=f"图表已在运行：{self.chart.url}")
                webbrowser.open(self.chart.url)
                return
            self._stop()
        self.port = port
        _save_gui_settings(chart_port=port)
        from okxuai.runtime_limits import (
            is_low_spec,
            log_runtime_profile,
            open_browser_on_chart_start,
        )

        log_runtime_profile("gui")
        open_br = open_browser_on_chart_start()
        try:
            self.chart = ChartServer(host="127.0.0.1", port=self.port)
            self.chart.start(open_browser=open_br)
        except OSError as e:
            self.chart = None
            messagebox.showerror(
                "启动失败",
                f"{e}\n\n若提示端口占用：先关掉占用 {self.port} 的旧进程，或换一个端口。",
            )
            return
        if is_low_spec() and not open_br:
            self.status.configure(
                text=f"低配模式 · 图表 {self.chart.url}（未开浏览器，点「打开浏览器」）"
            )
        else:
            self.status.configure(text=f"图表：{self.chart.url}（已保存端口 {self.port}）")
        self.btn_start.configure(state=tk.NORMAL)
        self.btn_open.configure(state=tk.NORMAL)
        self.btn_stop.configure(state=tk.NORMAL)

    def _open(self) -> None:
        if self.chart:
            webbrowser.open(self.chart.url)
        else:
            port = self._parse_port() or self.port
            webbrowser.open(f"http://127.0.0.1:{port}/")

    def _stop(self) -> None:
        if self.chart:
            self.chart.stop()
            self.chart = None
        self.status.configure(text="图表已停止")
        self.btn_start.configure(state=tk.NORMAL)
        self.btn_open.configure(state=tk.DISABLED)
        self.btn_stop.configure(state=tk.DISABLED)

    def _start_live(self) -> None:
        if self._live_thread and self._live_thread.is_alive():
            return
        if self._live_preflight_thread and self._live_preflight_thread.is_alive():
            return
        try:
            multi = _import_multi_runner()
        except Exception as e:
            messagebox.showerror("无法加载", str(e))
            return

        accounts_dir = app_root() / "accounts"
        found = multi.discover_account_envs(accounts_dir)
        if not found:
            messagebox.showerror(
                "无账号",
                f"请在 {accounts_dir} 放入 *.env，或配置根目录 .env",
            )
            return
        names = ", ".join((aid or "default") for aid, _ in found)
        if not messagebox.askyesno(
            "确认实盘",
            f"将启动 {len(found)} 个账号：{names}\n"
            f"{_board_confirm_text()}\n确认启动？",
        ):
            return

        try:
            self._live_lock = acquire_board_live_lock(app_root())
        except SystemExit as e:
            messagebox.showerror("已在运行", str(e))
            return
        except Exception as e:
            messagebox.showerror("锁失败", str(e))
            return

        # Preflight hits OKX per account (equity / pos_mode / lever). Must NOT run on
        # the Tk UI thread — otherwise the window looks frozen for tens of seconds.
        self._live_stop.clear()
        self.btn_live.configure(state=tk.DISABLED)
        self.btn_live_stop.configure(state=tk.NORMAL)
        self.live_status.configure(
            text=f"预检中… 0/{len(found)}（权益/持仓模式/杠杆，请稍候）"
        )

        def _release_live_lock() -> None:
            try:
                if self._live_lock is not None:
                    self._live_lock.release()
            except Exception:
                pass
            self._live_lock = None

        def _preflight_fail(msg: str, *, soft: bool = False) -> None:
            _release_live_lock()
            self._live_preflight_thread = None
            self.btn_live.configure(state=tk.NORMAL)
            self.btn_live_stop.configure(state=tk.DISABLED)
            self.live_status.configure(text="实盘: 未运行")
            if soft:
                return
            messagebox.showerror("无法启动", msg)

        def _preflight_job() -> None:
            traders: list = []
            try:
                multi.assert_unique_account_state_dirs([aid for aid, _ in found])
                total = len(found)
                for i, (account_id, env_path) in enumerate(found, start=1):
                    if self._live_stop.is_set():
                        self.after(0, lambda: _preflight_fail("用户取消预检", soft=True))
                        return
                    aid = account_id or "default"

                    def _st(msg: str, i=i, t=total, a=aid) -> None:
                        self.after(
                            0,
                            lambda m=msg, i=i, t=t, a=a: self.live_status.configure(
                                text=f"预检中… {i}/{t} {a}（{m}）"
                            ),
                        )

                    _st("加载配置")
                    tr = multi.build_trader(account_id, env_path, dry=False)
                    if self._live_stop.is_set():
                        self.after(0, lambda: _preflight_fail("用户取消预检", soft=True))
                        return
                    _st("OKX 权益/模式/杠杆")
                    block = tr.preflight_failed()
                    if block:
                        raise SystemExit(f"[{aid}] {block}")
                    traders.append(tr)
                multi.assert_unique_api_keys(traders)
            except SystemExit as e:
                self.after(0, lambda m=str(e): _preflight_fail(m))
                return
            except Exception as e:
                self.after(0, lambda m=str(e): _preflight_fail(m))
                return
            if self._live_stop.is_set():
                self.after(0, lambda: _preflight_fail("用户取消预检", soft=True))
                return
            self.after(0, lambda ts=traders: self._begin_live_after_preflight(multi, ts))

        self._live_preflight_thread = threading.Thread(
            target=_preflight_job, name="board-live-preflight", daemon=True
        )
        self._live_preflight_thread.start()

    def _begin_live_after_preflight(self, multi: Any, traders: list) -> None:
        """UI-thread: start the live loop after background preflight succeeded."""
        self._live_preflight_thread = None
        if self._live_stop.is_set():
            try:
                if self._live_lock is not None:
                    self._live_lock.release()
            except Exception:
                pass
            self._live_lock = None
            self._live_ui_stopped()
            return

        self._live_traders = traders
        self._live_mode = "multi"
        if self.chart is not None:
            try:
                self.chart.set_live_traders(traders)
            except Exception:
                pass
        log_path = app_root() / "runs" / "live_board_multi.log"
        try:
            fh = logging.FileHandler(log_path, encoding="utf-8")
            fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
            root_log = logging.getLogger()
            if not any(
                isinstance(h, logging.FileHandler)
                and getattr(h, "baseFilename", "") == str(log_path)
                for h in root_log.handlers
            ):
                root_log.addHandler(fh)
        except Exception:
            pass

        def _loop() -> None:
            try:
                want_1h = bool(
                    getattr(traders[0].cfg, "board_rank_open24_1h", False)
                )
                want_kind = "1h" if want_1h else "ticker"
                freeze_label = "1H冻榜" if want_1h else "ticker冻榜"
                for tr in traders:
                    tr._entries_armed = False
                self.after(
                    0,
                    lambda n=len(traders), fl=freeze_label, w1=want_1h: self.live_status.configure(
                        text=(
                            f"等待{fl}…({n}号) 算好前只巡检仓位不开新仓"
                            if w1
                            else f"拉取{fl}…({n}号)"
                        )
                    ),
                )

                warm_box: dict[str, Any] = {}

                def _prog(sec: float, phase: str) -> None:
                    self.after(
                        0,
                        lambda s=sec, p=phase, n=len(traders), fl=freeze_label: self.live_status.configure(
                            text=f"等待{fl}…({n}号) {p} {s:.0f}s"
                        ),
                    )

                def _warm_job() -> None:
                    try:
                        if want_1h:
                            self.after(
                                0,
                                lambda n=len(traders): self.live_status.configure(
                                    text=f"补齐近24根1H…({n}号)"
                                ),
                            )

                            def _ens_prog(done: int, total: int, sec: float) -> None:
                                self.after(
                                    0,
                                    lambda d=done, t=total, s=sec, n=len(traders): self.live_status.configure(
                                        text=f"补齐近24根1H…({n}号) {d}/{t} {s:.0f}s"
                                    ),
                                )

                            traders[0].ensure_1h_history_for_board(
                                need_bars=24, on_progress=_ens_prog
                            )
                        warm_box["r"] = traders[0].warmup_entry_freeze(
                            stop_flag=self._live_stop.is_set,
                            on_progress=_prog,
                        )
                    except Exception as e:
                        warm_box["err"] = e

                warm_th = threading.Thread(
                    target=_warm_job, name="board-freeze-warmup", daemon=True
                )
                warm_th.start()
                if want_1h:
                    # 1H build can take minutes — keep managing positions meanwhile.
                    while warm_th.is_alive() and not self._live_stop.is_set():
                        t0 = time.time()
                        for aid, out, err in multi.parallel_tick_round(
                            traders, needers=[]
                        ):
                            if self._live_stop.is_set():
                                break
                            act = "ERR" if err else (out or {}).get("action")
                            self.after(
                                0,
                                lambda a=aid, act=act, n=len(traders), fl=freeze_label: self.live_status.configure(
                                    text=f"等待{fl}…({n}号) 巡检 {a}:{act}"
                                ),
                            )
                        poll = max(5.0, min(float(tr.cfg.poll_sec) for tr in traders))
                        multi.sleep_for_poll(
                            poll,
                            time.time() - t0,
                            stop_wait=lambda sec: self._live_stop.wait(timeout=sec),
                        )
                else:
                    # Ticker freeze is one public tickers call (~1s). Do NOT start a
                    # full multi-account manage tick first — that made startup look
                    # like a long "等待ticker冻榜" even after freeze was ready.
                    self.after(
                        0,
                        lambda n=len(traders): self.live_status.configure(
                            text=f"拉取ticker冻榜…({n}号) 约1次公网tickers"
                        ),
                    )
                    while warm_th.is_alive() and not self._live_stop.is_set():
                        warm_th.join(timeout=0.2)
                warm_th.join(timeout=5.0)
                if self._live_stop.is_set():
                    return
                if warm_box.get("err"):
                    log.exception("freeze warmup failed: %s", warm_box["err"])
                    for tr in traders:
                        tr._entries_armed = False
                    self.after(
                        0,
                        lambda: self.live_status.configure(
                            text="冻榜失败：只巡检不开仓（请停止后重试）"
                        ),
                    )
                    # Keep manage-only until user stops.
                    while not self._live_stop.is_set():
                        t0 = time.time()
                        multi.parallel_tick_round(traders, needers=[])
                        poll = max(5.0, min(float(tr.cfg.poll_sec) for tr in traders))
                        multi.sleep_for_poll(
                            poll,
                            time.time() - t0,
                            stop_wait=lambda sec: self._live_stop.wait(timeout=sec),
                        )
                    return
                wr = warm_box.get("r") or {"ok": False, "reason": "no_result"}
                if not wr.get("ok"):
                    log.error("freeze warmup not ok: %s", wr)
                    for tr in traders:
                        tr._entries_armed = False
                    self.after(
                        0,
                        lambda w=wr: self.live_status.configure(
                            text=f"冻榜未就绪: {w.get('reason') or 'fail'}（只巡检）"
                        ),
                    )
                    while not self._live_stop.is_set():
                        t0 = time.time()
                        multi.parallel_tick_round(traders, needers=[])
                        poll = max(5.0, min(float(tr.cfg.poll_sec) for tr in traders))
                        multi.sleep_for_poll(
                            poll,
                            time.time() - t0,
                            stop_wait=lambda sec: self._live_stop.wait(timeout=sec),
                        )
                    return
                fr = traders[0]._rank_freeze or {}
                hk = traders[0]._rank_freeze_key
                if (
                    not fr.get("rets")
                    or not hk
                    or str(fr.get("kind") or "") != want_kind
                ):
                    log.error(
                        "freeze warmup missing %s — stay manage-only kind=%s",
                        want_kind,
                        fr.get("kind"),
                    )
                    for tr in traders:
                        tr._entries_armed = False
                    self.after(
                        0,
                        lambda fl=freeze_label, k=fr.get("kind"): self.live_status.configure(
                            text=f"{fl}未就绪 kind={k or '-'}（只巡检）"
                        ),
                    )
                    while not self._live_stop.is_set():
                        t0 = time.time()
                        multi.parallel_tick_round(traders, needers=[])
                        poll = max(5.0, min(float(tr.cfg.poll_sec) for tr in traders))
                        multi.sleep_for_poll(
                            poll,
                            time.time() - t0,
                            stop_wait=lambda sec: self._live_stop.wait(timeout=sec),
                        )
                    return
                for tr in traders:
                    tr.apply_freeze_snapshot(
                        hk,
                        kind=str(fr.get("kind") or wr.get("kind") or ""),
                        rets=dict(fr.get("rets") or {}),
                        vols=dict(fr.get("vols") or {}),
                    )
                    tr._entries_armed = True
                arm_after = (os.environ.get("BOARD_ARM_AFTER_HOUR") or "").strip()
                if arm_after:
                    for tr in traders:
                        tr._entries_armed = False
                    logging.info(
                        "BOARD entries deferred until hour=%s (manage-only meanwhile)",
                        arm_after,
                    )
                    self.after(
                        0,
                        lambda h=arm_after, n=len(traders): self.live_status.configure(
                            text=f"已就绪·等整点 {h} 再开仓({n}号)"
                        ),
                    )
                    while not self._live_stop.is_set():
                        from okxuai.live_board_crush import _bj_hour_open_ms

                        hk_now, _ = _bj_hour_open_ms()
                        if hk_now == arm_after:
                            wr2 = traders[0].warmup_entry_freeze(
                                stop_flag=self._live_stop.is_set,
                                timeout_sec=60.0,
                            )
                            fr2 = traders[0]._rank_freeze or {}
                            hk2 = traders[0]._rank_freeze_key or hk_now
                            if wr2.get("ok") and fr2.get("rets") and hk2 == arm_after:
                                for tr in traders:
                                    tr.apply_freeze_snapshot(
                                        hk2,
                                        kind=str(fr2.get("kind") or wr2.get("kind") or ""),
                                        rets=dict(fr2.get("rets") or {}),
                                        vols=dict(fr2.get("vols") or {}),
                                    )
                                    tr._entries_armed = True
                                logging.info(
                                    "BOARD armed at hour=%s n=%s",
                                    hk2,
                                    len(fr2.get("rets") or {}),
                                )
                                break
                        t0 = time.time()
                        multi.parallel_tick_round(traders, needers=[])
                        poll = max(1.0, min(float(tr.cfg.poll_sec) for tr in traders))
                        # Arm-after: still wake at hour-open; keep ≤2s mid-hour.
                        rem = multi.poll_sleep_sec(poll, time.time() - t0)
                        self._live_stop.wait(timeout=max(0.5, min(2.0, rem)))
                    if self._live_stop.is_set():
                        return
                if want_1h:
                    traders[0].start_1h_board_prewarm(stop_flag=self._live_stop.is_set)
                self.after(
                    0,
                    lambda w=wr, n=len(traders), fl=freeze_label: self.live_status.configure(
                        text=(
                            f"{fl}就绪 n={w.get('n_rets')} {w.get('sec')}s → 开仓({n}号)"
                        )
                    ),
                )

                while not self._live_stop.is_set():
                    t0 = time.time()
                    now = datetime.now(BJ)
                    needers = [tr for tr in traders if multi._may_need_entry_board(tr, now)]
                    if needers:
                        self.after(
                            0,
                            lambda n=len(traders), fl=freeze_label: self.live_status.configure(
                                text=(
                                    f"实盘跑中…({n}号) 补仓轮询"
                                    if not want_1h
                                    else f"实盘跑中…({n}号) 等{fl}后开仓"
                                )
                            ),
                        )
                    else:
                        self.after(
                            0,
                            lambda n=len(traders): self.live_status.configure(
                                text=f"实盘巡检仓位…({n}号)"
                            ),
                        )
                    parts: list[str] = []
                    for aid, out, err in multi.parallel_tick_round(
                        traders, needers=needers
                    ):
                        if self._live_stop.is_set():
                            break
                        if err is not None:
                            parts.append(f"{aid}:ERR")
                        else:
                            parts.append(
                                f"{aid}:{(out or {}).get('action')} "
                                f"legs={(out or {}).get('open_legs')} "
                                f"eq={(out or {}).get('equity')}"
                            )
                    msg = f"实盘({len(traders)}号): " + " | ".join(parts[:6])
                    self.after(0, lambda m=msg: self.live_status.configure(text=m))
                    poll = max(5.0, min(float(tr.cfg.poll_sec) for tr in traders))
                    multi.sleep_for_poll(
                        poll,
                        time.time() - t0,
                        stop_wait=lambda sec: self._live_stop.wait(timeout=sec),
                    )
            finally:
                try:
                    traders[0].stop_1h_board_prewarm()
                except Exception:
                    pass
                try:
                    if self._live_lock is not None:
                        self._live_lock.release()
                except Exception:
                    pass
                self._live_lock = None
                self.after(0, self._live_ui_stopped)

        self._live_thread = threading.Thread(target=_loop, name="board-live-multi", daemon=True)
        self._live_thread.start()
        self.btn_live.configure(state=tk.DISABLED)
        self.btn_live_stop.configure(state=tk.NORMAL)
        self.live_status.configure(text=f"实盘运行中… ({len(traders)})")

    def _live_ui_stopped(self) -> None:
        self._live_mode = ""
        self._live_traders = []
        self._live_preflight_thread = None
        if self.chart is not None:
            try:
                self.chart.set_live_traders(None)
            except Exception:
                pass
        self.btn_live.configure(state=tk.NORMAL)
        self.btn_live_stop.configure(state=tk.DISABLED)
        self.live_status.configure(text="实盘: 已停止")

    def _stop_live(self) -> None:
        self._live_stop.set()
        if self._live_preflight_thread and self._live_preflight_thread.is_alive():
            self.live_status.configure(text="实盘: 取消预检…")
        else:
            self.live_status.configure(text="实盘: 正在停止…")

    def _on_close(self) -> None:
        self._stop_live()
        self._stop()
        self.destroy()


def main() -> int:
    _attach_console_for_cli()
    try:
        log_path = app_root() / "okxuai_boot.log"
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

    if "--cli" in sys.argv or "--chart" in sys.argv:
        from okxuai.chart_server import run_forever

        port = 8766
        for i, a in enumerate(sys.argv):
            if a == "--port" and i + 1 < len(sys.argv):
                port = int(sys.argv[i + 1])
        run_forever(port=port, open_browser="--no-browser" not in sys.argv)
        return 0

    if (
        "--live-board" in sys.argv
        or "--live" in sys.argv
        or "--live-structure" in sys.argv
        or "--live-board-multi" in sys.argv
    ):
        load_dotenv(app_root() / ".env", override=True)

    # Board crush live: only multi runner (1 env = single account)
    if (
        "--live-board-multi" in sys.argv
        or "--live-board" in sys.argv
        or ("--live" in sys.argv and "--live-structure" not in sys.argv)
    ):
        raise SystemExit(_launch_live_multi_cli())

    if "--live-structure" in sys.argv:
        from okxuai.live_structure import LiveStructureTrader, config_structure_from_recommend

        if (os.getenv("CONFIRM_LIVE") or "").strip().lower() not in {"yes", "1", "true"}:
            raise SystemExit("CONFIRM_LIVE not yes")
        dry = "--dry-run" in sys.argv
        key = os.getenv("OKX_LIVE_API_KEY") or os.getenv("OKX_API_KEY")
        secret = os.getenv("OKX_LIVE_API_SECRET") or os.getenv("OKX_API_SECRET")
        phrase = os.getenv("OKX_LIVE_API_PASSPHRASE") or os.getenv("OKX_API_PASSPHRASE")
        try:
            max_margin = float(os.getenv("MAX_MARGIN_USDT") or 300)
        except ValueError:
            max_margin = 300.0
        cfg = config_structure_from_recommend(
            dry_run=dry,
            poll_sec=20.0,
            max_margin_usdt=max_margin,
            use_15m_assist="--no-15m" not in sys.argv,
            inst_id=os.getenv("INST_ID") or "XAU-USDT-SWAP",
        )
        client = OkxClient(key or "x", secret or "y", phrase or "z", demo=False)
        trader = LiveStructureTrader(client, cfg)
        logging.info(
            "structure live boot margin=%s 15m=%s dry=%s",
            cfg.max_margin_usdt,
            cfg.use_15m_assist,
            cfg.dry_run,
        )
        if not dry:
            trader.preflight()
        if "--once" in sys.argv:
            print(trader.tick())
            return 0
        trader.run_forever()
        return 0

    try:
        app = OkxuaiApp()
        app.mainloop()
    except Exception:
        logging.exception("GUI crashed")
        raise
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        logging.exception("fatal")
        raise
