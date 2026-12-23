#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Pack Strategy A + C live for server deploy (zip + optional OKXUAI_AC.exe).

Usage:
  python scripts/_pack_live_AC.py --no-env --no-state --with-exe
  python scripts/_pack_live_AC.py --no-exe
  python scripts/_pack_live_AC.py --out D:/out.zip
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
    "run_live_A.py",
    "run_live_C.py",
    "run_live_book.py",
    "run_live_board_multi.py",
    "_check_live_AC_parity.py",
]

RUNS_FILES = [
    "recommend_F_A_a5g05_cs2_mfb10.json",
    "recommend_F_C_t03_a7g15.json",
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


def _is_book_env(stem: str) -> bool:
    s = str(stem or "").strip()
    if not s:
        return False
    u = s.upper()
    if u in ("A", "C"):
        return True
    return len(s) >= 2 and s[0].upper() in "AC" and s[1] in "0123456789_-."


def _write_readme(
    dst: Path, *, include_env: bool, include_state: bool, has_exe: bool
) -> None:
    stamp = datetime.now(tz=BJ).strftime("%Y-%m-%d %H:%M BJ")
    lines = [
        "OKXUAI · Strategy A + C 实盘包（含图表）",
        f"打包时间: {stamp}",
        "",
        "策略",
        "  A = 复用 D 出场（含 act10 + wif）。只差开仓小时 0–23、总仓 8",
        "  洗空：A 每个小时都是开仓小时，整点前 50 秒平一次。轮询不再洗",
        "  C = t03_a7g15 · 台账基线（账户绿宽轨 + max_new_at_open=2）",
        "  一书一进程；书内可多账号（accounts/A*.env / C*.env）",
        "",
        "账号（干净包需自备）",
        "  复制 accounts/_example.env → A_xxx.env / C_xxx.env",
        "  填: CONFIRM_LIVE=yes + OKX_API_KEY/SECRET/PASSPHRASE",
        "  A 与 C 禁止同一 API Key",
        "  状态: runs/accounts/<env文件名>/",
        "",
    ]
    if include_env:
        lines += ["  ※ 本包含本机 accounts/*.env（密钥）— 仅放你自己的机器。", ""]
    if include_state:
        lines += [
            "状态",
            "  已打入 live state。干净启动可删 runs/accounts/*/live_board_crush_state.json",
            "",
        ]
    else:
        lines += ["状态", "  未打入 state；启动后从交易所 adopt。", ""]

    if has_exe:
        lines += [
            "Windows（推荐）",
            "  1. 解压后填好 accounts/*.env",
            "  2. 双击 OKXUAI_AC.exe",
            "  3. 「启动图表」→「启动 A」/「启动 C」",
            "  CLI: OKXUAI_AC.exe --chart",
            "       OKXUAI_AC.exe --live-A",
            "       OKXUAI_AC.exe --live-C",
            "",
        ]
    lines += [
        "Python 启动（Linux / 无 exe）",
        "  pip install -r requirements.txt",
        "  python scripts/run_live_A.py",
        "  python scripts/run_live_C.py",
        "  python -c \"from okxuai.chart_server import run_forever; run_forever(port=8766)\"",
        "  或: ./start_A.sh / ./start_C.sh / ./start_chart.sh",
        "",
        "注意",
        "  - 不要与本机同一 API 同时开两套实盘",
        "  - 图表读 runs/accounts/*/live_board_crush_*.json",
        "  - K 线按需拉到 data/candles/",
        "",
    ]
    (dst / "README_SERVER.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _write_starters(dst: Path) -> None:
    (dst / "start_A.sh").write_text(
        "#!/usr/bin/env bash\nset -euo pipefail\n"
        "cd \"$(dirname \"$0\")\"\nmkdir -p runs/logs\n"
        "export PYTHONUNBUFFERED=1 PYTHONPATH=\"$PWD/src${PYTHONPATH:+:$PYTHONPATH}\"\n"
        "exec python3 scripts/run_live_A.py\n",
        encoding="utf-8",
    )
    (dst / "start_C.sh").write_text(
        "#!/usr/bin/env bash\nset -euo pipefail\n"
        "cd \"$(dirname \"$0\")\"\nmkdir -p runs/logs\n"
        "export PYTHONUNBUFFERED=1 PYTHONPATH=\"$PWD/src${PYTHONPATH:+:$PYTHONPATH}\"\n"
        "exec python3 scripts/run_live_C.py\n",
        encoding="utf-8",
    )
    (dst / "start_chart.sh").write_text(
        "#!/usr/bin/env bash\nset -euo pipefail\n"
        "cd \"$(dirname \"$0\")\"\nmkdir -p runs/logs\n"
        "export PYTHONUNBUFFERED=1 PYTHONPATH=\"$PWD/src${PYTHONPATH:+:$PYTHONPATH}\"\n"
        "exec python3 -c \"from okxuai.chart_server import run_forever; run_forever(port=8766)\"\n",
        encoding="utf-8",
    )
    (dst / "start_A.cmd").write_text(
        "@echo off\r\ncd /d \"%~dp0\"\r\n"
        "if not exist runs\\logs mkdir runs\\logs\r\n"
        "set PYTHONUNBUFFERED=1\r\nset PYTHONPATH=%~dp0src\r\n"
        "python scripts\\run_live_A.py\r\n",
        encoding="utf-8",
    )
    (dst / "start_C.cmd").write_text(
        "@echo off\r\ncd /d \"%~dp0\"\r\n"
        "if not exist runs\\logs mkdir runs\\logs\r\n"
        "set PYTHONUNBUFFERED=1\r\nset PYTHONPATH=%~dp0src\r\n"
        "python scripts\\run_live_C.py\r\n",
        encoding="utf-8",
    )
    (dst / "start_chart.cmd").write_text(
        "@echo off\r\ncd /d \"%~dp0\"\r\n"
        "set PYTHONUNBUFFERED=1\r\nset PYTHONPATH=%~dp0src\r\n"
        "python -c \"from okxuai.chart_server import run_forever; run_forever(port=8766)\"\r\n",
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
    """Build OKXUAI_AC.exe via PyInstaller; return path to exe."""
    _ensure_example_env()
    spec = ROOT / "OKXUAI_AC.spec"
    if not spec.is_file():
        raise SystemExit(f"missing {spec}")
    distpath = ROOT / "dist" / "ac_exe"
    workpath = ROOT / "dist" / "ac_exe_work"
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
    exe = distpath / "OKXUAI_AC.exe"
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
    name = f"okxuai_live_AC_{stamp}"
    stage = ROOT / "dist" / name
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True)

    # src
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

    # scripts + launcher source
    for s in SCRIPTS:
        src = ROOT / "scripts" / s
        if not src.is_file():
            raise SystemExit(f"missing script: {src}")
        _copy(src, stage / "scripts" / s)
    _copy(ROOT / "main_ac.py", stage / "main_ac.py")

    # web (chart)
    web = ROOT / "web"
    if not (web / "chart.html").is_file():
        raise SystemExit("missing web/chart.html")
    for p in web.rglob("*"):
        if p.is_file() and "__pycache__" not in p.parts:
            _copy(p, stage / "web" / p.relative_to(web))

    # runs recommends / deny
    for f in RUNS_FILES:
        src = ROOT / "runs" / f
        if src.is_file():
            _copy(src, stage / "runs" / f)

    # accounts
    (stage / "accounts").mkdir(parents=True, exist_ok=True)
    readme_acc = ROOT / "accounts" / "README.txt"
    if readme_acc.is_file():
        _copy(readme_acc, stage / "accounts" / "README.txt")
    ex = ROOT / "accounts" / "_example.env"
    if ex.is_file():
        _copy(ex, stage / "accounts" / "_example.env")
    if include_env:
        for env in sorted((ROOT / "accounts").glob("*.env")):
            if env.name.endswith(".example") or env.name.startswith("_"):
                continue
            if _is_book_env(env.stem):
                _copy(env, stage / "accounts" / env.name)

    if include_state:
        acc_root = ROOT / "runs" / "accounts"
        for env in sorted((ROOT / "accounts").glob("*.env")):
            stem = env.stem
            if not _is_book_env(stem):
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
        _copy(exe, stage / "OKXUAI_AC.exe")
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
    ap.add_argument("--no-env", action="store_true", help="omit accounts/*.env")
    ap.add_argument("--no-state", action="store_true", help="omit live state json")
    ap.add_argument(
        "--with-exe",
        action="store_true",
        default=True,
        help="build OKXUAI_AC.exe (default on Windows)",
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
        print("unpack → fill accounts/*.env → double-click OKXUAI_AC.exe")
    else:
        print("unpack → pip install -r requirements.txt → start_A / start_C / start_chart")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
