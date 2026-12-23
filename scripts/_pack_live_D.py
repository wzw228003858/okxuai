#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Pack Strategy D live only (zip + OKXUAI_D.exe). No A/C.

Usage:
  python scripts/_pack_live_D.py --no-env --no-state --with-exe
  python scripts/_pack_live_D.py --no-exe
  python scripts/_pack_live_D.py --out D:/out.zip
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import zipfile
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BJ = timezone(timedelta(hours=8))

SCRIPTS = [
    "run_live_D.py",
    "run_live_A.py",  # refused; points to D + A_XX.env
    "run_live_book.py",
    "run_live_board_multi.py",
]

RUNS_FILES = [
    "recommend_F_D_bj01_ps60_h1div.json",
    "recommend_structure.json",
    "recommend_box_dense_tp6.json",
    "recommend_box_overlay.json",
    "universe_wf_deny.json",
    "universe_wf_allow.json",
    "deny_useless_like.json",
]

STATE_FILES = [
    "live_board_crush_state.json",
    "live_board_crush_latest.json",
]


def _copy(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def _is_book_env(stem: str, book: str) -> bool:
    s = str(stem or "").strip()
    if not s:
        return False
    b = str(book or "").strip().upper()
    u = s.upper()
    if u == b:
        return True
    return len(s) >= 2 and s[0].upper() == b and s[1] in "0123456789_-."


def _is_d_env(stem: str) -> bool:
    return _is_book_env(stem, "D")


def _is_a_env(stem: str) -> bool:
    return _is_book_env(stem, "A")


def _is_pack_env(stem: str) -> bool:
    """D正手 + A反手（同 D 进程）。"""
    return _is_d_env(stem) or _is_a_env(stem)


def _write_readme(
    dst: Path, *, include_env: bool, include_state: bool, has_exe: bool
) -> None:
    stamp = datetime.now(tz=BJ).strftime("%Y-%m-%d %H:%M BJ")
    lines = [
        "OKXUAI · Strategy D 打板实盘包（仅 D，含图表）",
        f"打包时间: {stamp}",
        "",
        "策略",
        "  D = bj01 打板基线（含 act10 + wif + aave soft8 + aixbt）",
        "  mild_thin + 留carry + h1div + blag0.3%/4m + dom2",
        "  skip_dd_6h 空10% / 多8% + hold15 + sm08L + h60 + vh + park4 + fade3 + act10 + wif + aave + aixbt",
        "  h60：peak≥0.2% 且 hold≥40（仍窗30 / 上限60 / mae3%）",
        "  act10：软峰[1%,2%)首2h → 峰后≥4h阴跌+深≤−2%+below−2%≥70认反抽",
        "        → 再阴跌≥1h红分≥52% → 收盘≤起涨且rc≤−2%、未收复峰则市价平",
        "  wif：首小时MAE≥3% → 触3%后再磨≥600m → 峰<0.5% → MAE≥6% → 仍红 → 未收复则平",
        "  aave soft8：前2h软峰≥1%且首次摸1%≥8m；持仓≥4h；峰<3%；rc≤−5%仍红；",
        "             首次rc≤−1%后未收复（峰≥3%作废）",
        "  aixbt：空单；峰<0.6%；dump1∈[5,15]；h60深≥3.5%；首次破≈5%∈[80,150]仍红则平",
        "  保险柜：仓位按 500+0.6×(总权益−500)，不划转资金",
        "  开仓：每波 3−已持仓；0 点占满后 1 点不再开",
        "  洗空：0/1 点前 50 秒平一次（预备）；其余整点到点看一次。轮询不再洗",
        "  仅一份 D 进程：D_* 正手；A_* 同栈反手（D 开空→A 开多）",
        "",
        "账号（干净包需自备）",
        "  正手: 复制 accounts/_example.env → D_xxx.env",
        "  反手: 复制 accounts/A_XX.env.example → A_XX.env（同币反手，挂进同一 D 进程）",
        "  填: CONFIRM_LIVE=yes + OKX_API_KEY/SECRET/PASSPHRASE",
        "  只开一份: python scripts/run_live_D.py 或 OKXUAI_D.exe",
        "  不要再开 run_live_A.py",
        "  状态: runs/accounts/<env文件名>/",
        "",
    ]
    if include_env:
        lines += [
            "  ※ 本包含本机 accounts/D*.env 与 A*.env（密钥）— 仅放你自己的机器。",
            "",
        ]
    if include_state:
        lines += [
            "状态",
            "  已打入 D/A live state。干净启动可删 runs/accounts/*/live_board_crush_state.json",
            "",
        ]
    else:
        lines += ["状态", "  未打入 state；启动后从交易所 adopt。", ""]

    if has_exe:
        lines += [
            "Windows（推荐）",
            "  1. 解压后填好 accounts/D*.env（正手）与可选 A_XX.env（反手）",
            "  2. 双击 OKXUAI_D.exe",
            "  3. 「启动图表」会自动开。",
            "     「启动 D」：只在 0/1 点组名单并真实下单。其它小时不下单。",
            "     只开一份 D 进程（D_* 正手 + A_* 反手同进程）。",
            "  CLI: OKXUAI_D.exe --chart",
            "       OKXUAI_D.exe --live-D",
            "",
        ]
    lines += [
        "Python 启动（Linux / 无 exe）",
        "  pip install -r requirements.txt",
        "  python scripts/run_live_D.py",
        "  CHART_BOOK=D python -c \"from okxuai.chart_server import run_forever; run_forever(port=8767)\"",
        "  或: ./start_D.sh / ./start_chart.sh",
        "",
        "注意",
        "  - 不要与本机同一 API 同时开两套 D",
        "  - 图表只显示 D（CHART_BOOK=D，端口 8767）",
        "  - K 线按需拉到 data/candles/",
        "",
    ]
    (dst / "README_SERVER.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _write_starters(dst: Path) -> None:
    (dst / "start_D.sh").write_text(
        "#!/usr/bin/env bash\nset -euo pipefail\n"
        "cd \"$(dirname \"$0\")\"\nmkdir -p runs/logs\n"
        "export PYTHONUNBUFFERED=1 PYTHONPATH=\"$PWD/src${PYTHONPATH:+:$PYTHONPATH}\"\n"
        "exec python3 scripts/run_live_D.py\n",
        encoding="utf-8",
    )
    (dst / "start_chart.sh").write_text(
        "#!/usr/bin/env bash\nset -euo pipefail\n"
        "cd \"$(dirname \"$0\")\"\nmkdir -p runs/logs\n"
        "export PYTHONUNBUFFERED=1 CHART_BOOK=D "
        "PYTHONPATH=\"$PWD/src${PYTHONPATH:+:$PYTHONPATH}\"\n"
        "exec python3 -c \"from okxuai.chart_server import run_forever; run_forever(port=8767)\"\n",
        encoding="utf-8",
    )
    (dst / "start_D.cmd").write_text(
        "@echo off\r\ncd /d \"%~dp0\"\r\n"
        "if not exist runs\\logs mkdir runs\\logs\r\n"
        "set PYTHONUNBUFFERED=1\r\nset PYTHONPATH=%~dp0src\r\n"
        "python scripts\\run_live_D.py\r\n",
        encoding="utf-8",
    )
    (dst / "start_chart.cmd").write_text(
        "@echo off\r\ncd /d \"%~dp0\"\r\n"
        "set PYTHONUNBUFFERED=1\r\nset CHART_BOOK=D\r\nset PYTHONPATH=%~dp0src\r\n"
        "python -c \"from okxuai.chart_server import run_forever; run_forever(port=8767)\"\r\n",
        encoding="utf-8",
    )


def _ensure_example_env() -> None:
    dst = ROOT / "accounts" / "_example.env"
    if dst.is_file():
        return
    src = ROOT / "dist" / "release" / "accounts" / "_example.env"
    if src.is_file():
        _copy(src, dst)


def _build_exe() -> Path:
    _ensure_example_env()
    spec = ROOT / "OKXUAI_D.spec"
    if not spec.is_file():
        raise SystemExit(f"missing {spec}")
    distpath = ROOT / "dist" / "d_exe"
    workpath = ROOT / "dist" / "d_exe_work"
    distpath.mkdir(parents=True, exist_ok=True)
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        f"--distpath={distpath}",
        f"--workpath={workpath}",
        str(spec),
    ]
    print("building exe:", " ".join(cmd), flush=True)
    r = subprocess.run(cmd, cwd=str(ROOT))
    if r.returncode != 0:
        raise SystemExit(f"PyInstaller failed rc={r.returncode}")
    exe = distpath / "OKXUAI_D.exe"
    if not exe.is_file():
        raise SystemExit(f"exe not found: {exe}")
    return exe


def pack(
    *,
    out_zip: Path | None,
    include_env: bool,
    include_state: bool,
    with_exe: bool,
) -> Path:
    _ensure_example_env()
    stamp = datetime.now(tz=BJ).strftime("%Y%m%d_%H%M")
    name = f"okxuai_live_D_{stamp}"
    stage = ROOT / "dist" / name
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True)

    src_pkg = ROOT / "src" / "okxuai"
    for p in src_pkg.rglob("*"):
        if not p.is_file():
            continue
        if p.suffix in {".pyc", ".pyo"} or "__pycache__" in p.parts:
            continue
        if p.name.endswith(".corrupt_bak") or p.name.endswith("_recovered.py"):
            continue
        rel = p.relative_to(ROOT / "src")
        _copy(p, stage / "src" / rel)

    for s in SCRIPTS:
        src = ROOT / "scripts" / s
        if not src.is_file():
            raise SystemExit(f"missing script: {src}")
        _copy(src, stage / "scripts" / s)
    _copy(ROOT / "main_d.py", stage / "main_d.py")

    web = ROOT / "web"
    if not (web / "chart.html").is_file():
        raise SystemExit("missing web/chart.html")
    for p in web.rglob("*"):
        if p.is_file() and "__pycache__" not in p.parts:
            _copy(p, stage / "web" / p.relative_to(web))

    for f in RUNS_FILES:
        src = ROOT / "runs" / f
        if src.is_file():
            _copy(src, stage / "runs" / f)

    (stage / "accounts").mkdir(parents=True, exist_ok=True)
    readme_acc = ROOT / "accounts" / "README.txt"
    if readme_acc.is_file():
        _copy(readme_acc, stage / "accounts" / "README.txt")
    ex = ROOT / "accounts" / "_example.env"
    if ex.is_file():
        _copy(ex, stage / "accounts" / "_example.env")
    aex = ROOT / "accounts" / "A_XX.env.example"
    if aex.is_file():
        _copy(aex, stage / "accounts" / "A_XX.env.example")
    if include_env:
        for env in sorted((ROOT / "accounts").glob("*.env")):
            if env.name.endswith(".example") or env.name.startswith("_"):
                continue
            if _is_pack_env(env.stem):
                _copy(env, stage / "accounts" / env.name)

    if include_state:
        acc_root = ROOT / "runs" / "accounts"
        for env in sorted((ROOT / "accounts").glob("*.env")):
            stem = env.stem
            if not _is_pack_env(stem):
                continue
            adir = acc_root / stem
            if not adir.is_dir():
                continue
            for sf in STATE_FILES:
                sp = adir / sf
                if sp.is_file():
                    _copy(sp, stage / "runs" / "accounts" / stem / sf)

    has_exe = False
    if with_exe:
        exe = _build_exe()
        _copy(exe, stage / "OKXUAI_D.exe")
        has_exe = True

    (stage / "requirements.txt").write_text(
        "requests>=2.31.0\npython-dotenv>=1.0.0\n", encoding="utf-8"
    )
    _write_readme(
        stage, include_env=include_env, include_state=include_state, has_exe=has_exe
    )
    _write_starters(stage)
    (stage / "runs" / "logs").mkdir(parents=True, exist_ok=True)
    (stage / "runs" / "logs" / ".gitkeep").write_text("", encoding="utf-8")
    (stage / "data" / "candles").mkdir(parents=True, exist_ok=True)
    (stage / "data" / "candles" / ".gitkeep").write_text("", encoding="utf-8")

    if out_zip is None:
        out_zip = ROOT / "dist" / f"{name}.zip"
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    if out_zip.exists():
        out_zip.unlink()
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for p in stage.rglob("*"):
            if p.is_file():
                zf.write(p, arcname=str(Path(name) / p.relative_to(stage)))

    return out_zip


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--no-env", action="store_true", help="omit accounts/D*.env")
    ap.add_argument("--no-state", action="store_true", help="omit live state json")
    ap.add_argument(
        "--with-exe",
        action="store_true",
        default=True,
        help="build OKXUAI_D.exe (default on Windows)",
    )
    ap.add_argument("--no-exe", action="store_true", help="skip PyInstaller exe")
    args = ap.parse_args()
    with_exe = bool(args.with_exe) and not bool(args.no_exe)
    if with_exe and sys.platform != "win32":
        print("WARN: --with-exe on non-Windows; skipping exe", flush=True)
        with_exe = False
    out = pack(
        out_zip=args.out,
        include_env=not args.no_env,
        include_state=not args.no_state,
        with_exe=with_exe,
    )
    size_mb = out.stat().st_size / (1024 * 1024)
    print(f"OK {out}")
    print(f"size={size_mb:.1f} MB")
    if with_exe:
        print("unpack → fill accounts/D*.env → double-click OKXUAI_D.exe")
    else:
        print("unpack → pip install -r requirements.txt → start_D / start_chart")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
