#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build a portable F_sl10 BT kit (scripts + slim src) for another PC.

Does NOT include candle cache (too large). Target machine needs
data/candles/*_USDT_SWAP_1H.json (and finer bars for drill), or network
+ first run with BT_SKIP_UNIVERSE_SYNC unset to fill gaps.

Usage:
  python scripts/_pack_portable_fsl10_bt.py
  python scripts/_pack_portable_fsl10_bt.py --with-1h   # add ~0.6GB 1H cache
"""
from __future__ import annotations

import argparse
import ast
import shutil
import zipfile
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
SRC = ROOT / "src" / "okxuai"
OUT_NAME = "okxuai_bt_fsl10_portable"
STAGING = ROOT / "runs" / "bt_flows" / OUT_NAME
ZIP_PATH = ROOT / "runs" / "bt_flows" / f"{OUT_NAME}.zip"

BJ = timezone(timedelta(hours=8))

SEED_SCRIPTS = [
    "_bt_F_sl10_live_last1y_daily.py",
    "_bt_one_day_eq.py",
    "_bt_pack_live_fsl10_noblock_intrabar.py",
    "retest_F_live_now.py",
    "retest_live_6slot_anytime.py",
    "retest_live_8slot_hold18_last1y.py",
    "retest_live_onboard_offboard.py",
    "bt_intrabar.py",
]

OKXUAI_FILES = [
    "__init__.py",
    "paths.py",
    "history.py",
    "funding.py",
]


def collect_script_deps(seeds: list[str]) -> list[str]:
    need: set[str] = set()
    q = list(seeds)
    seen: set[str] = set()
    while q:
        name = q.pop()
        if name in seen:
            continue
        seen.add(name)
        p = SCRIPTS / name
        if not p.exists():
            raise SystemExit(f"missing script: {name}")
        need.add(name)
        tree = ast.parse(p.read_text(encoding="utf-8"))
        for n in ast.walk(tree):
            mods: list[str] = []
            if isinstance(n, ast.Import):
                mods = [a.name.split(".")[0] for a in n.names]
            elif isinstance(n, ast.ImportFrom) and n.module:
                mods = [n.module.split(".")[0]]
            for m in mods:
                if m.startswith("okxuai"):
                    continue
                cand = f"{m}.py"
                if (SCRIPTS / cand).exists() and cand not in seen:
                    q.append(cand)
    return sorted(need)


def write_slim_init(dst: Path) -> None:
    dst.write_text(
        '"""Slim okxuai package for portable F_sl10 backtest only."""\n'
        "__all__: list[str] = []\n",
        encoding="utf-8",
    )


def write_run_bt(dst: Path) -> None:
    dst.write_text(
        '''#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Portable entry: F_sl10 基线回测（recommend_F_sl10，最近一年）。

Examples:
  python run_bt.py                 # last1y 基线（precise1m / 复利）
  python run_bt.py last1y 500
  python run_bt.py 2026-09-02..2026-09-09 500
  python run_bt.py yesterday 500

Env:
  BT_SKIP_UNIVERSE_SYNC=1   离线：不刷新 instruments / 不补 1H
  BT_SKIP_TIP=1             离线：不拉最新 K
  BT_EQ0=500
  BT_COARSE=1               粗 1H（SL before TP），不带 1m 也能跑
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))


def main() -> int:
    args = list(sys.argv[1:])
    if args and args[0] in {"-h", "--help", "help"}:
        print(__doc__)
        return 0
    env = os.environ.copy()
    env.setdefault("BT_SKIP_UNIVERSE_SYNC", "1")
    env.setdefault("BT_SKIP_TIP", "1")
    env.setdefault("PYTHONPATH", str(ROOT / "src") + os.pathsep + str(ROOT / "scripts"))
    if not args or args[0].lower() in {"last1y", "1y", "baseline", "base"}:
        if args:
            args = args[1:]
        if args:
            env["BT_EQ0"] = str(args[0])
        return subprocess.call(
            [sys.executable, "-u", str(ROOT / "scripts" / "_bt_F_sl10_live_last1y_daily.py")],
            cwd=str(ROOT),
            env=env,
        )
    if args and str(args[0]).lower() in {"yesterday", "yday"}:
        from datetime import datetime, timedelta, timezone
        _bj = timezone(timedelta(hours=8))
        args = [(datetime.now(_bj) - timedelta(days=1)).strftime("%Y-%m-%d"), *args[1:]]
    cmd = [sys.executable, str(ROOT / "scripts" / "_bt_one_day_eq.py"), *args]
    return subprocess.call(cmd, cwd=str(ROOT), env=env)


if __name__ == "__main__":
    raise SystemExit(main())
''',
        encoding="utf-8",
    )


def write_readme(dst: Path) -> None:
    dst.write_text(
        f"""# OKXUAI F_sl10 便携回测包

打好时间: {datetime.now(BJ).strftime("%Y-%m-%d %H:%M BJ")}

## 这是什么

现网 **F_sl10**（anytime 8slot · TP3% · SL10% · hold18 · 无窗）的可离线/可拷贝回测脚本包。

- 默认：**无前3分钟封锁**（`entry_block_first_sec=0`）
- 默认：**同根 TP/SL 下钻**（`IntraBarResolver`）
- 仓位：复利 `eq*0.95/8`（种子权益默认 1300，可改）
- 宇宙：本地 `data/candles/*_USDT_SWAP_1H.json` ∩ 交易所 live USDT-SWAP（开跑可同步）

对照配置：`runs/recommend_F_sl10.json`

## 另一台电脑怎么跑

### 1. 环境

- Windows / Linux，Python **3.10+**
- `pip install -r requirements.txt`（只要 `requests`）

### 2. 数据（必须）

把本机的 K 线缓存挂到本包的 `data/candles/`：

```bat
link_data.bat D:\okxuai\data
```

或手动拷贝：

- **1H（必带）**：`*_USDT_SWAP_1H.json`（全市场）
- **下钻（建议带）**：同币种的 `30m` / `15m` / `5m` / `1m`
- 资金费（可选）：`data/funding/*_funding.json`

联网首次跑时不要设 `BT_SKIP_UNIVERSE_SYNC`，可自动补缺（很慢）。

### 3. 命令

基线最近一年（默认，离线）：

```bat
cd okxuai_bt_fsl10_portable
set BT_SKIP_UNIVERSE_SYNC=1
set BT_SKIP_TIP=1
python run_bt.py
```

指定种子权益：

```bat
python run_bt.py last1y 500
```

短窗：

```bat
python run_bt.py 2026-09-02..2026-09-09 500
```

结果写到 `runs/bt_flows/`。

没带 1m 下钻时：`set BT_COARSE=1`（1H 同 bar 按 SL before TP）。

## 目录

```
run_bt.py                 入口
requirements.txt
scripts/                  BT 脚本链
src/okxuai/               history / funding / paths（精简包）
runs/recommend_F_sl10.json
data/candles/             ← 你自己拷 K 线
```

## 注意

- 不对齐实盘规则的结果不要当上线依据；本包参数已按现网 F_sl10 硬编码。
- 禁止前视；同 bar 双触靠下钻区分。
- 不要用固定本金表当主结论。
""",
        encoding="utf-8",
    )


def write_link_data_bat(dst: Path) -> None:
    dst.write_text(
        "@echo off\r\n"
        "REM Copy or junction candle cache into this pack.\r\n"
        "REM Usage: link_data.bat D:\\okxuai\\data\r\n"
        "setlocal\r\n"
        "cd /d \"%~dp0\"\r\n"
        "if \"%~1\"==\"\" (\r\n"
        "  echo Usage: link_data.bat ^<path-to-okxuai-data-or-candles^>\r\n"
        "  echo Example: link_data.bat D:\\okxuai\\data\r\n"
        "  exit /b 1\r\n"
        ")\r\n"
        "set SRC=%~1\r\n"
        "if exist \"%SRC%\\candles\" set SRC=%SRC%\\candles\r\n"
        "if exist \"data\\candles\" rmdir /s /q \"data\\candles\" 2>nul\r\n"
        "mkdir data 2>nul\r\n"
        "mklink /J \"data\\candles\" \"%SRC%\"\r\n"
        "if errorlevel 1 (\r\n"
        "  echo Junction failed — robocopy 1H only...\r\n"
        "  mkdir data\\candles 2>nul\r\n"
        r"  robocopy \"%SRC%\" \"data\\candles\" *_USDT_SWAP_1H.json /NFL /NDL /NJH /NJS /nc /ns /np\r\n"
        ")\r\n"
        "echo Done.\r\n",
        encoding="utf-8",
    )


def write_requirements(dst: Path) -> None:
    dst.write_text("requests>=2.31.0\n", encoding="utf-8")


def write_bat(dst: Path) -> None:
    dst.write_text(
        "@echo off\r\n"
        "cd /d \"%~dp0\"\r\n"
        "if not defined BT_SKIP_UNIVERSE_SYNC set BT_SKIP_UNIVERSE_SYNC=1\r\n"
        "python run_bt.py %*\r\n",
        encoding="utf-8",
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--with-1h", action="store_true", help="include data/candles *_1H.json (~0.6GB)")
    ap.add_argument("--keep-staging", action="store_true")
    args = ap.parse_args()

    scripts = collect_script_deps(SEED_SCRIPTS)
    if STAGING.exists():
        shutil.rmtree(STAGING)
    (STAGING / "scripts").mkdir(parents=True)
    (STAGING / "src" / "okxuai").mkdir(parents=True)
    (STAGING / "runs").mkdir(parents=True)
    (STAGING / "data" / "candles").mkdir(parents=True)
    (STAGING / "data" / "funding").mkdir(parents=True)
    (STAGING / "runs" / "bt_flows").mkdir(parents=True)

    for name in scripts:
        shutil.copy2(SCRIPTS / name, STAGING / "scripts" / name)

    for name in OKXUAI_FILES:
        src = SRC / name
        if not src.exists():
            raise SystemExit(f"missing {src}")
        if name == "__init__.py":
            write_slim_init(STAGING / "src" / "okxuai" / name)
        else:
            shutil.copy2(src, STAGING / "src" / "okxuai" / name)

    rec = ROOT / "runs" / "recommend_F_sl10.json"
    if rec.exists():
        shutil.copy2(rec, STAGING / "runs" / "recommend_F_sl10.json")
    deny = ROOT / "runs" / "deny_useless_like.json"
    if deny.exists():
        shutil.copy2(deny, STAGING / "runs" / "deny_useless_like.json")

    write_run_bt(STAGING / "run_bt.py")
    write_readme(STAGING / "README.md")
    write_requirements(STAGING / "requirements.txt")
    write_bat(STAGING / "run_bt.bat")
    write_link_data_bat(STAGING / "link_data.bat")
    (STAGING / "data" / "candles" / "README.txt").write_text(
        "Put *_USDT_SWAP_1H.json here (full market).\n"
        "For intrabar drill also copy 30m/15m/5m/1m for symbols you trade.\n",
        encoding="utf-8",
    )

    n_1h = 0
    if args.with_1h:
        src_c = ROOT / "data" / "candles"
        dst_c = STAGING / "data" / "candles"
        for f in sorted(src_c.glob("*_USDT_SWAP_1H.json")):
            shutil.copy2(f, dst_c / f.name)
            n_1h += 1
        print(f"copied 1H files={n_1h}", flush=True)

    if ZIP_PATH.exists():
        ZIP_PATH.unlink()
    with zipfile.ZipFile(ZIP_PATH, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for p in STAGING.rglob("*"):
            if p.is_file():
                zf.write(p, arcname=str(Path(OUT_NAME) / p.relative_to(STAGING)))

    size_mb = ZIP_PATH.stat().st_size / (1024 * 1024)
    print(f"scripts={len(scripts)} zip={ZIP_PATH} size_mb={size_mb:.1f} with_1h={bool(args.with_1h)} n_1h={n_1h}")
    if not args.keep_staging:
        # keep staging folder too — easier to copy without unzip
        pass
    print(f"folder={STAGING}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
