#!/usr/bin/env python3
"""Seed accounts/A.env from wzwzh.env (A book only; C needs its own API)."""
from __future__ import annotations

from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
src = ROOT / "accounts" / "wzwzh.env"
ex = ROOT / "accounts" / "A.env.example"
dst = ROOT / "accounts" / "A.env"
vals = dict(dotenv_values(src)) if src.exists() else {}
key = vals.get("OKX_LIVE_API_KEY") or vals.get("OKX_API_KEY") or ""
sec = vals.get("OKX_LIVE_API_SECRET") or vals.get("OKX_API_SECRET") or ""
ph = vals.get("OKX_LIVE_API_PASSPHRASE") or vals.get("OKX_API_PASSPHRASE") or ""
lines = []
for line in ex.read_text(encoding="utf-8").splitlines():
    if "=" in line and not line.strip().startswith("#"):
        k = line.split("=", 1)[0]
        if k in ("OKX_API_KEY", "OKX_LIVE_API_KEY"):
            lines.append(f"{k}={key}")
        elif k in ("OKX_API_SECRET", "OKX_LIVE_API_SECRET"):
            lines.append(f"{k}={sec}")
        elif k in ("OKX_API_PASSPHRASE", "OKX_LIVE_API_PASSPHRASE"):
            lines.append(f"{k}={ph}")
        else:
            lines.append(line)
    else:
        lines.append(line)
dst.write_text("\n".join(lines) + "\n", encoding="utf-8")
print(f"wrote {dst} has_key={bool(key)}")
