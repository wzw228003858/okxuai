# -*- mode: python ; coding: utf-8 -*-
"""OKXUAI D one-file Windows build (PyInstaller) — chart + D live only."""

from PyInstaller.utils.hooks import collect_all, collect_submodules

datas = [
    ("web", "web"),
    ("runs/recommend_F_D_bj01_ps60_h1div.json", "runs"),
    ("runs/recommend_structure.json", "runs"),
    ("runs/recommend_box_dense_tp6.json", "runs"),
    ("runs/recommend_box_overlay.json", "runs"),
    ("runs/deny_useless_like.json", "runs"),
    ("runs/universe_wf_deny.json", "runs"),
    ("runs/universe_wf_allow.json", "runs"),
    ("scripts/run_live_D.py", "scripts"),
    ("scripts/run_live_book.py", "scripts"),
    ("scripts/run_live_board_multi.py", "scripts"),
    ("accounts/_example.env", "accounts"),
    ("accounts/README.txt", "accounts"),
]
binaries = []
hiddenimports = collect_submodules("okxuai")
hiddenimports += [
    "dotenv",
    "requests",
    "urllib3",
    "certifi",
    "charset_normalizer",
    "idna",
    "tkinter",
    "tkinter.ttk",
    "tkinter.messagebox",
    "run_live_book",
    "run_live_board_multi",
    "run_live_D",
]

for pkg in ("certifi", "requests", "urllib3", "charset_normalizer", "idna"):
    try:
        d, b, h = collect_all(pkg)
        datas += d
        binaries += b
        hiddenimports += h
    except Exception:
        pass

a = Analysis(
    ["main_d.py"],
    pathex=["src", "scripts"],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="OKXUAI_D",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
