"""OKXUAI chart HTTP server — board crush F live dashboard (+ legacy APIs)."""
from __future__ import annotations

import json
import logging
import os
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs, urlparse

from dotenv import dotenv_values, load_dotenv

from .box import scan_boxes, prune_overlapping_boxes
from .box_channel import apply_box_bias, scan_boxes_channel
from .box_dense import dense_ladder_plan
from .box_mtf import scan_boxes_mtf
from .box_trend import trend_of_box, trend_plan
from .box_v2 import scan_boxes_v2
from .client import OkxClient
from .history import data_dir, ensure_candles
from .live_board_crush import account_runs_dir
from .paths import app_root, resource_path
from .strategies import StrategyRouter
from .structure import StructureKind, StructureState, curve_band, label_detail, set_dense_thresholds, stamp_subkind
from .structure_detect import (
    contain_or_split_dense,
    collect_time_gaps,
    discover,
    finalize_chart_segments,
    update_structure,
    _tip_provisional,
    _segment_dict_from_state,
)
from .structure_gates import build_gate_context, classify_session

log = logging.getLogger("okxuai.chart")

def _rec_board_rank_1h(rec: dict[str, Any] | None, lc: dict[str, Any] | None = None) -> bool:
    """True when recommend wants 1H open-Nh board rank (legacy: board_rank_open24_1h)."""
    rec = rec or {}
    lc = lc if isinstance(lc, dict) else (rec.get("live_cfg") or {})
    for src in (rec, lc):
        if not isinstance(src, dict):
            continue
        if src.get("board_rank_1h") is not None:
            v = src.get("board_rank_1h")
            return bool(v.get("enabled") if isinstance(v, dict) else v)
        if src.get("board_rank_open24_1h") is not None:
            return bool(src.get("board_rank_open24_1h"))
    return False



def _root() -> Path:
    return app_root()


def _web_dir() -> Path:
    """Prefer exe-side web/ so operators can hot-replace chart.html without rebuild."""
    external = _root() / "web"
    if (external / "chart.html").is_file():
        return external
    bundled = resource_path("web")
    if (bundled / "chart.html").is_file():
        return bundled
    return external


def _runs_dir() -> Path:
    return _root() / "runs"

_BAR_SEC = {
    "1m": 60,
    "3m": 180,
    "5m": 300,
    "15m": 900,
    "30m": 1800,
    "1H": 3600,
    "2H": 7200,
    "4H": 14400,
    "1D": 86400,
}


def _load_structure_recommend() -> dict[str, Any]:
    path = _runs_dir() / "recommend_structure.json"
    bundled = resource_path("runs", "recommend_structure.json")
    params: dict[str, Any] = {
        "strategy": "structure_per_kind",
        "overlay_enabled": False,
        "use_15m_assist": True,
        "break_confirm_bars": 1,
    }
    for p in (path, bundled):
        if Path(p).exists():
            try:
                raw = json.loads(Path(p).read_text(encoding="utf-8"))
                params.update(raw.get("params") or raw)
                return {"params": params, "raw": raw}
            except Exception:
                continue
    return {"params": params}


def _load_recommend() -> dict[str, Any]:
    """Structure recommend first; dense retained for legacy box views. Overlay off by default."""
    params: dict[str, Any] = {
        "detector": "v2",
        "step": 1.0,
        "lookback": 24,
        "max_width_pct": 2.5,
        "lever": 20.0,
        "max_lots": 3,
        "max_atr_ratio": 0.95,
        "take_profit": 10.0,
        "edge_frac": 0.35,
        "min_box_width": 15.0,
        "v2_level_tol": 8.0,
        "v2_min_tests": 2,
        "v2_max_er": 0.4,
        "overlay_enabled": False,
        "sma_n": 48,
        "min_slope": 0.01,
        "trend_entry_frac": 0.25,
        "trend_tp_frac": 0.55,
        "trend_scale": 0.5,
        "rail_buffer": 1.0,
    }
    dense_paths = [
        _runs_dir() / "recommend_box_dense_tp6.json",
        resource_path("runs", "recommend_box_dense_tp6.json"),
    ]
    out: dict[str, Any] = {"params": params}
    for path in dense_paths:
        if path.exists():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                out = raw
                params.update(raw.get("params") or {})
                break
            except Exception:
                continue
    # structure recommend overrides (disables overlay by default)
    st = _load_structure_recommend().get("params") or {}
    params.update({k: v for k, v in st.items() if not isinstance(v, dict)})
    params["overlay_enabled"] = bool(st.get("overlay_enabled", False))
    out["params"] = params
    out["structure"] = st
    return out


def _read_client() -> OkxClient:
    """Read-only account client from root .env (no CONFIRM_LIVE gate)."""
    return _client_from_env_map(_load_env_map(""))


def _accounts_dir() -> Path:
    return _root() / "accounts"


def _load_env_map(account_id: str = "") -> dict[str, str]:
    """Load key/value from accounts/<id>.env or root .env when id empty/default."""
    aid = (account_id or "").strip()
    if aid and aid not in {".", "default", "_root"}:
        path = _accounts_dir() / f"{aid}.env"
        if not path.exists():
            path = _accounts_dir() / f"{aid}.ENV"
    else:
        path = _root() / ".env"
    if not path.exists():
        return {}
    raw = dotenv_values(path)
    return {str(k): str(v) for k, v in raw.items() if k and v is not None}


def _client_from_env_map(env: dict[str, str]) -> OkxClient:
    key = env.get("OKX_LIVE_API_KEY") or env.get("OKX_API_KEY") or ""
    secret = env.get("OKX_LIVE_API_SECRET") or env.get("OKX_API_SECRET") or ""
    phrase = env.get("OKX_LIVE_API_PASSPHRASE") or env.get("OKX_API_PASSPHRASE") or ""
    demo = (env.get("OKX_MODE") or "live").strip().lower() == "demo"
    c = OkxClient(
        key,
        secret,
        phrase,
        base_url=(env.get("OKX_BASE_URL") or "https://www.okx.com").rstrip("/"),
        demo=demo,
    )
    try:
        c.timeout = 8.0
    except Exception:
        pass
    return c


def _key_hint(env: dict[str, str]) -> str:
    key = (env.get("OKX_LIVE_API_KEY") or env.get("OKX_API_KEY") or "").strip()
    return f"…{key[-4:]}" if len(key) >= 4 else "(no key)"


BOOK_STAR = {
    "A": {
        "star": "a5g05_cs2_mfb10",
        "recommend": "recommend_F_A_a5g05_cs2_mfb10.json",
        "label": "A·主策略",
    },
    # C recommend kept for name→pack lookup; not listed as live chart book.
    "C": {
        "star": "t03_a7g15",
        "recommend": "recommend_F_C_t03_a7g15.json",
        "label": "C·补充（已踢）",
    },
    "D": {
        "star": "bj01_dd6b",
        "recommend": "recommend_F_D_bj01_ps60_h1div.json",
        "label": "D·打板基线",
    },
}

# Chart books. CHART_BOOK=A|D isolates one book per chart process (no mix).
_ALL_CHART_BOOKS = ("A", "D")
ACTIVE_CHART_BOOKS = _ALL_CHART_BOOKS  # legacy; prefer active_chart_books()


def active_chart_books() -> tuple[str, ...]:
    """Books visible in this chart process. CHART_BOOK=D → only D."""
    raw = str(os.environ.get("CHART_BOOK") or "").strip().upper()
    if raw in BOOK_STAR:
        return (raw,)
    return tuple(b for b in _ALL_CHART_BOOKS if b in BOOK_STAR)


def infer_book_from_account(account_id: str) -> str:
    """Match run_live_book naming: A / A1 / A_xxx → A; C… → C; else other."""
    s = (account_id or "").strip()
    if not s or s.lower() in {"default", "_root"}:
        return ""
    u = s.upper()
    if u in BOOK_STAR:
        return u
    if len(s) >= 2 and s[0].upper() in BOOK_STAR and s[1] in "0123456789_-.":
        return s[0].upper()
    return ""


def list_chart_accounts() -> list[dict[str, Any]]:
    """Accounts for chart dropdown — only this process's CHART_BOOK set."""
    books = set(active_chart_books())
    only = len(books) == 1
    out: list[dict[str, Any]] = []
    acc_dir = _accounts_dir()
    if acc_dir.is_dir():
        for p in sorted(acc_dir.glob("*.env")):
            if p.name.startswith("_") or p.name.startswith("."):
                continue
            if p.name.endswith(".example"):
                continue
            aid = p.stem.strip()
            if aid.lower() in {"default", "_root"}:
                continue
            env = _load_env_map(aid)
            book = infer_book_from_account(aid)
            bb = str(env.get("BOARD_BOOK") or "").strip().upper()
            if bb in BOOK_STAR:
                book = bb
            if not book or book not in books:
                continue
            star = BOOK_STAR.get(book, {})
            out.append(
                {
                    "id": aid,
                    "label": aid,
                    "book": book,
                    "book_label": star.get("label") or book,
                    "star": star.get("star") or "",
                    "recommend": star.get("recommend") or "",
                    "key_hint": _key_hint(env),
                    "has_key": bool(
                        env.get("OKX_API_KEY") or env.get("OKX_LIVE_API_KEY")
                    ),
                }
            )
    # Isolated D/A: primary stem first; mixed: A then D.
    out.sort(
        key=lambda a: (
            0 if str(a.get("id") or "").upper() == str(a.get("book") or "") else 1,
            0 if a.get("book") == ("D" if only and "D" in books else "A") else 1,
            str(a.get("id") or ""),
        )
    )
    # Isolated chart: never fall back to root .env "other" (would mix books).
    if not out and not only:
        root_env = _root() / ".env"
        if root_env.exists():
            env = _load_env_map("default")
            out.append(
                {
                    "id": "default",
                    "label": "根目录.env",
                    "book": "other",
                    "book_label": "其它",
                    "star": "",
                    "recommend": "",
                    "key_hint": _key_hint(env),
                    "has_key": bool(
                        env.get("OKX_API_KEY") or env.get("OKX_LIVE_API_KEY")
                    ),
                }
            )
    if not out and not only:
        out.append(
            {
                "id": "default",
                "label": "根目录.env(回退)",
                "book": "other",
                "book_label": "其它",
                "star": "",
                "recommend": "",
                "key_hint": "(no key)",
                "has_key": False,
            }
        )
    return out


def _normalize_account_id(account_id: str | None) -> str:
    aid = (account_id or "").strip()
    if not aid or aid in {".", "default", "_root"}:
        return "default"
    return aid


def _state_dir_for_account(account_id: str) -> Path:
    aid = _normalize_account_id(account_id)
    if aid == "default":
        return _runs_dir()
    return account_runs_dir(aid)


def _rows_to_chart(rows: list[list[Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for r in rows:
        try:
            ts_ms = int(r[0])
            out.append(
                {
                    "time": ts_ms // 1000,
                    "open": float(r[1]),
                    "high": float(r[2]),
                    "low": float(r[3]),
                    "close": float(r[4]),
                    "volume": float(r[5]) if len(r) > 5 else 0.0,
                }
            )
        except (TypeError, ValueError, IndexError):
            continue
    out.sort(key=lambda x: x["time"])
    return out


def board_display_meta(rec: dict[str, Any]) -> dict[str, Any]:
    """Human-readable labels from recommend pack (slots, trail/TP/SL, sizing, day_flow)."""
    lc = rec.get("live_cfg") if isinstance(rec.get("live_cfg"), dict) else {}
    g = rec.get("gates") if isinstance(rec.get("gates"), dict) else {}
    td = rec.get("trend_dir") if isinstance(rec.get("trend_dir"), dict) else {}
    stack = rec.get("stack") if isinstance(rec.get("stack"), dict) else {}
    bfreeze = rec.get("board_freeze") if isinstance(rec.get("board_freeze"), dict) else {}
    bdisp = rec.get("board_displace") if isinstance(rec.get("board_displace"), dict) else {}
    brank = rec.get("board_rank_1h") if isinstance(rec.get("board_rank_1h"), dict) else {}
    max_slots = int(rec.get("max_slots") or lc.get("max_slots") or 8)
    if max_slots < 1:
        max_slots = 1
    anytime = bool(rec.get("anytime_board", lc.get("anytime_board", True)))
    no_window = bool(rec.get("no_entry_window", lc.get("no_entry_window", True)))
    try:
        block_last = int(
            rec["entry_block_last_sec"]
            if rec.get("entry_block_last_sec") is not None
            else lc.get("entry_block_last_sec")
            if lc.get("entry_block_last_sec") is not None
            else 0
        )
    except Exception:
        block_last = 0
    if block_last < 0:
        block_last = 0
    # tp may be 0 (trail / no fixed TP); do not fall back to 0.03
    try:
        tp = float(
            rec["tp"]
            if "tp" in rec
            else stack["tp"]
            if "tp" in stack
            else lc.get("tp")
            if lc.get("tp") is not None
            else 0.0
        )
    except Exception:
        tp = 0.0
    sl = float(rec.get("sl") or stack.get("sl") or lc.get("sl") or 0.10)
    try:
        trail_arm = float(
            rec.get("trail_arm")
            if rec.get("trail_arm") is not None
            else stack.get("trail_arm")
            if stack.get("trail_arm") is not None
            else lc.get("trail_arm")
            or 0.0
        )
    except Exception:
        trail_arm = 0.0
    try:
        trail_gap = float(
            rec.get("trail_gap")
            if rec.get("trail_gap") is not None
            else stack.get("trail_gap")
            if stack.get("trail_gap") is not None
            else lc.get("trail_gap")
            or 0.005
        )
    except Exception:
        trail_gap = 0.005
    day_flow_mode = str(
        rec.get("day_flow_mode")
        or stack.get("day_flow_mode")
        or lc.get("day_flow_mode")
        or "off"
    ).strip().lower()
    try:
        day_flow_btc_thr = float(
            rec.get("day_flow_btc_thr")
            if rec.get("day_flow_btc_thr") is not None
            else stack.get("day_flow_btc_thr")
            if stack.get("day_flow_btc_thr") is not None
            else lc.get("day_flow_btc_thr")
            or 0.0
        )
    except Exception:
        day_flow_btc_thr = 0.0
    try:
        board_rank_h = int(
            rec.get("board_rank_h")
            if rec.get("board_rank_h") is not None
            else stack.get("board_rank_h")
            if stack.get("board_rank_h") is not None
            else lc.get("board_rank_h")
            or 24
        )
    except Exception:
        board_rank_h = 24
    lever = float(rec.get("lever") or 5.0)
    top_n = int(rec.get("top_n") or lc.get("top_n") or 5)
    min_abs = float(
        g.get("min_abs_ret")
        if g.get("min_abs_ret") is not None
        else (rec.get("min_abs_ret") or 0.05)
    )
    max_abs = float(
        g.get("max_abs_ret")
        if g.get("max_abs_ret") is not None
        else (rec.get("max_abs_ret") or 0.30)
    )
    min_disp = float(g.get("min_disp") or 0.08)
    freeze_hour = bool(
        rec.get("board_freeze_hour")
        if rec.get("board_freeze_hour") is not None
        else lc.get("board_freeze_hour")
        if lc.get("board_freeze_hour") is not None
        else bfreeze.get("enabled", False)
    )
    rank_1h = _rec_board_rank_1h(rec, lc) or bool(brank.get("enabled", False))
    displace = bool(
        g.get("board_displace_filter")
        if g.get("board_displace_filter") is not None
        else rec.get("board_displace_filter")
        if rec.get("board_displace_filter") is not None
        else lc.get("board_displace_filter")
        if lc.get("board_displace_filter") is not None
        else bdisp.get("enabled", False)
    )
    trend_on = bool(td["enabled"]) if "enabled" in td else bool(
        rec.get("trend_dir_enabled", lc.get("trend_dir_enabled", False))
    )
    slot_label = f"全天{max_slots}仓" if anytime else f"最多{max_slots}仓"
    window_label = "无窗" if no_window else "BJ开窗"
    if block_last > 0:
        bm = max(1, int(round(block_last / 60.0)))
        window_label = f"{window_label}·末{bm}分停开"
    if day_flow_mode in {"flip_long_up", "flip"}:
        thr_pct = int(round(day_flow_btc_thr * 1000)) / 10.0  # 0.5 for 0.005
        dir_label = f"日流翻多>{thr_pct:g}%"
    elif day_flow_mode in {"hedge_day_open", "hedge_day_open_prior"}:
        thr_pct = int(round(day_flow_btc_thr * 1000)) / 10.0
        dir_label = f"日开对冲±{thr_pct:g}%·both"
    elif day_flow_mode not in {"", "off", "0", "false", "none"}:
        dir_label = f"日流{day_flow_mode}"
    elif trend_on:
        dir_label = "趋势多空"
    else:
        dir_label = "跌幅空"
    if trail_arm > 0:
        exit_label = (
            f"trail{int(round(trail_arm * 100))}%/"
            f"{trail_gap * 100:g}%·硬SL{int(round(sl * 100))}%"
        )
        tp_label = (
            f"臂{int(round(trail_arm * 100))}%·距{trail_gap * 100:g}%"
        )
        tp_kind = "trail"
    else:
        # 现网无固定 TP；无 trail 时只显示硬 SL
        exit_label = f"SL{int(round(sl * 100))}%"
        tp_label = "trail关"
        tp_kind = "off"
    # 打板基线 bj01：覆盖 dir/window；峰停>0 才叠进出场标签
    bj01_on = bool(
        rec.get("bj01_rev_entry")
        if rec.get("bj01_rev_entry") is not None
        else stack.get("bj01_rev_entry")
        if stack.get("bj01_rev_entry") is not None
        else lc.get("bj01_rev_entry", False)
    )
    if bj01_on:
        hours = (
            rec.get("bj01_entry_hours")
            or stack.get("bj01_entry_hours")
            or lc.get("bj01_entry_hours")
            or (0, 1)
        )
        try:
            hh = ",".join(str(int(h) % 24) for h in hours)
        except Exception:
            hh = "0,1"
        dir_label = f"打板BJ{hh}点"
        window_label = f"仅{hh}点开仓"
        if bool(
            rec.get("bj01_skip_h1_after_h0_long_div")
            if rec.get("bj01_skip_h1_after_h0_long_div") is not None
            else stack.get("bj01_skip_h1_after_h0_long_div")
            if stack.get("bj01_skip_h1_after_h0_long_div") is not None
            else lc.get("bj01_skip_h1_after_h0_long_div", False)
        ):
            dir_label = f"{dir_label}·禁H1div"
        try:
            ps_min = float(
                rec.get("peak_stall_min")
                if rec.get("peak_stall_min") is not None
                else stack.get("peak_stall_min")
                if stack.get("peak_stall_min") is not None
                else lc.get("peak_stall_min")
                or 0
            )
        except Exception:
            ps_min = 0.0
        if ps_min > 0:
            exit_label = f"{exit_label}·峰停{int(ps_min)}m"
    board_bits = []
    if rank_1h and freeze_hour:
        if board_rank_h != 24:
            board_bits.append(f"1H开盘冻·{board_rank_h}h")
        else:
            board_bits.append("1H开盘冻榜")
    elif freeze_hour:
        board_bits.append("ticker整点冻榜")
    elif rank_1h:
        board_bits.append("1H开盘榜" if board_rank_h == 24 else f"1H·{board_rank_h}h")
    if displace:
        board_bits.append("假上榜拦")
    deny_meta = deny_list_from_recommend(rec)
    if deny_meta.get("enabled") and int(deny_meta.get("n") or 0) > 0:
        board_bits.append(f"禁开{int(deny_meta['n'])}")
    min_age_days = _min_list_age_days_from_recommend(rec)
    if min_age_days > 0:
        board_bits.append(f"新币≥{int(min_age_days)}天")
    try:
        skip_head = int(
            rec.get("skip_board_head")
            if rec.get("skip_board_head") is not None
            else stack.get("skip_board_head")
            if stack.get("skip_board_head") is not None
            else lc.get("skip_board_head")
            or 0
        )
    except Exception:
        skip_head = 0
    if skip_head > 0:
        board_bits.append(f"跳头{skip_head}")
    thin_mode = str(
        rec.get("bj01_thin_mode")
        or stack.get("bj01_thin_mode")
        or lc.get("bj01_thin_mode")
        or ""
    ).strip().lower()
    if "mild" in thin_mode:
        board_bits.append("薄量踢")
    try:
        blag = float(
            rec.get("entry_btc_lag_skip")
            if rec.get("entry_btc_lag_skip") is not None
            else stack.get("entry_btc_lag_skip")
            if stack.get("entry_btc_lag_skip") is not None
            else lc.get("entry_btc_lag_skip")
            or 0
        )
        blag_m = int(
            rec.get("entry_btc_lag_min")
            if rec.get("entry_btc_lag_min") is not None
            else stack.get("entry_btc_lag_min")
            if stack.get("entry_btc_lag_min") is not None
            else lc.get("entry_btc_lag_min")
            or 0
        )
    except Exception:
        blag, blag_m = 0.0, 0
    if blag > 0:
        board_bits.append(f"blag{blag * 100:g}%/{max(1, blag_m)}m")
    try:
        dom_bj = float(
            rec.get("bj01_dom_amp_ratio")
            if rec.get("bj01_dom_amp_ratio") is not None
            else stack.get("bj01_dom_amp_ratio")
            if stack.get("bj01_dom_amp_ratio") is not None
            else lc.get("bj01_dom_amp_ratio")
            or 1
        )
    except Exception:
        dom_bj = 1.0
    if dom_bj > 1.0 + 1e-12:
        board_bits.append(f"dom×{dom_bj:g}")
    try:
        dd6 = float(
            (rec.get("gates") or {}).get("skip_dd_6h")
            if (rec.get("gates") or {}).get("skip_dd_6h") is not None
            else rec.get("skip_dd_6h")
            if rec.get("skip_dd_6h") is not None
            else stack.get("skip_dd_6h")
            if stack.get("skip_dd_6h") is not None
            else lc.get("skip_dd_6h")
            or 0
        )
    except Exception:
        dd6 = 0.0
    if dd6 > 0:
        board_bits.append(f"dd6 {dd6 * 100:g}%")
    if bool(
        rec.get("flat_bj_carry_1h")
        if rec.get("flat_bj_carry_1h") is not None
        else stack.get("flat_bj_carry_1h")
        if stack.get("flat_bj_carry_1h") is not None
        else lc.get("flat_bj_carry_1h", False)
    ):
        board_bits.append("carry")
    board_label = "·".join(board_bits) if board_bits else "实时榜"
    if max_abs and max_abs > 0:
        abs_label = f"|r|{int(min_abs * 100)}%~{int(max_abs * 100)}%"
    else:
        abs_label = f"|r|≥{int(round(min_abs * 100))}%"
    subtitle = (
        f"{slot_label} · Top{top_n} · {exit_label} · "
        f"{lever:.0f}x · {window_label} · {dir_label} · {abs_label} · {board_label}"
    )
    if "max_margin_usdt" in rec:
        max_margin = float(rec["max_margin_usdt"])
    elif lc.get("max_margin_usdt") is not None:
        max_margin = float(lc["max_margin_usdt"])
    else:
        max_margin = float(rec.get("equity0") or 0)
    if max_margin <= 0:
        sizing = f"权益×0.95÷{max_slots}仓" if anytime else "权益×0.95÷窗数"
    else:
        sizing = f"cap {max_margin:.0f}U"
    entry_label = "轮询补仓" if anytime or no_window else "下一开窗"
    if bj01_on:
        entry_label = "整点/轮询"
    try:
        ps_cap = float(
            rec.get("peak_stall_cap")
            if rec.get("peak_stall_cap") is not None
            else stack.get("peak_stall_cap")
            if stack.get("peak_stall_cap") is not None
            else lc.get("peak_stall_cap")
            or 0
        )
    except Exception:
        ps_cap = 0.0
    try:
        ps_min_out = float(
            rec.get("peak_stall_min")
            if rec.get("peak_stall_min") is not None
            else stack.get("peak_stall_min")
            if stack.get("peak_stall_min") is not None
            else lc.get("peak_stall_min")
            or 0
        )
    except Exception:
        ps_min_out = 0.0
    return {
        "max_slots": max_slots,
        "subtitle": subtitle,
        "sizing": sizing,
        "tp": tp,
        "sl": sl,
        "trail_arm": trail_arm,
        "trail_gap": trail_gap,
        "tp_kind": tp_kind,
        "tp_label": tp_label,
        "day_flow_mode": day_flow_mode,
        "day_flow_btc_thr": day_flow_btc_thr,
        "dir_label": dir_label,
        "flow_label": dir_label,
        "abs_label": abs_label,
        "board_label": board_label,
        "entry_label": entry_label,
        "bj01_rev_entry": bool(bj01_on),
        "chart_freeze_only": bool(bj01_on),
        "peak_stall_min": ps_min_out,
        "peak_stall_cap": ps_cap,
        "skip_board_head": skip_head,
        "board_rank_h": board_rank_h,
        "lever": lever,
        "top_n": top_n,
        "min_abs_ret": min_abs,
        "max_abs_ret": max_abs,
        "min_disp": min_disp,
        "board_freeze_hour": freeze_hour,
        "board_rank_1h": rank_1h,
        "board_displace_filter": displace,
        "anytime_board": anytime,
        "no_entry_window": no_window,
        "entry_block_last_sec": block_last,
        "trend_dir_enabled": trend_on,
        "deny_skip_enabled": bool(deny_meta.get("enabled")),
        "deny_file": str(deny_meta.get("file") or ""),
        "deny_n": int(deny_meta.get("n") or 0),
        "deny_bases": list(deny_meta.get("bases") or []),
        "deny_instruments": list(deny_meta.get("instruments") or []),
        "min_list_age_days": float(min_age_days),
    }


def _min_list_age_days_from_recommend(rec: dict[str, Any]) -> float:
    lc = rec.get("live_cfg") if isinstance(rec.get("live_cfg"), dict) else {}
    min_age = rec.get("min_list_age") if isinstance(rec.get("min_list_age"), dict) else {}
    try:
        if "enabled" in min_age and not bool(min_age["enabled"]):
            return 0.0
        if min_age.get("days") is not None:
            return max(0.0, float(min_age["days"]))
        if rec.get("min_list_age_days") is not None:
            return max(0.0, float(rec["min_list_age_days"]))
        if lc.get("min_list_age_days") is not None:
            return max(0.0, float(lc["min_list_age_days"]))
    except Exception:
        return 0.0
    return 0.0


def deny_list_from_recommend(rec: dict[str, Any]) -> dict[str, Any]:
    """Load deny instruments for chart list (enabled + file from recommend)."""
    lc = rec.get("live_cfg") if isinstance(rec.get("live_cfg"), dict) else {}
    deny = rec.get("deny_skip") if isinstance(rec.get("deny_skip"), dict) else {}
    enabled = bool(deny["enabled"]) if "enabled" in deny else bool(
        rec.get("deny_skip_enabled", lc.get("deny_skip_enabled", False))
    )
    name = str(
        deny.get("file")
        or rec.get("deny_file")
        or lc.get("deny_file")
        or "universe_wf_deny.json"
    )
    instruments: list[str] = []
    bases: list[str] = []
    path = _runs_dir() / name
    if path.exists():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            for x in raw.get("instruments") or []:
                s = str(x).strip()
                if s:
                    instruments.append(s)
            for b in raw.get("bases") or []:
                b = str(b).strip().upper()
                if b and "-" not in b:
                    instruments.append(f"{b}-USDT-SWAP")
        except Exception:
            pass
    # unique keep order
    seen: set[str] = set()
    uniq: list[str] = []
    for inst in instruments:
        if inst not in seen:
            seen.add(inst)
            uniq.append(inst)
    instruments = uniq
    bases = sorted({i.split("-")[0] for i in instruments if i})
    return {
        "enabled": enabled,
        "file": name,
        "n": len(instruments) if enabled else 0,
        "instruments": instruments if enabled else [],
        "bases": bases if enabled else [],
    }


class ChartServer:
    def __init__(self, host: str = "127.0.0.1", port: int = 8766) -> None:
        self.host = host
        self.port = int(port)
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._candle_cache: dict[tuple[str, str], tuple[float, list[list[str]]]] = {}
        self._candle_inflight: dict[tuple[str, str], threading.Event] = {}
        self._structure_cache: dict[tuple[Any, ...], tuple[float, dict[str, Any]]] = {}
        self._gate_cache: tuple[float, Any] | None = None
        self._board_cache: tuple[float, dict[str, Any]] | None = None
        self._board_refreshing = False
        self._board_crush = None  # persistent dry trader (hour freeze / displace state)
        self._live_traders: list[Any] = []
        self._bg_stop = threading.Event()
        self._bg_threads: list[threading.Thread] = []
        # RLock: _get_board_crush / candle paths may re-enter via _get_client.
        self._lock = threading.RLock()
        self._client: OkxClient | None = None
        self._clients: dict[str, OkxClient] = {}
        self._watch_inst: str = "BTC-USDT-SWAP"
        # Sticky ticker lasts for chart board（缺价时回填，避免 ×价 挡可开）
        self._px_last: dict[str, float] = {}

    @property
    def url(self) -> str:
        browse = "127.0.0.1" if self.host in ("0.0.0.0", "::", "") else self.host
        return f"http://{browse}:{self.port}/"

    def _get_client(self, account_id: str = "") -> OkxClient:
        aid = _normalize_account_id(account_id)
        with self._lock:
            hit = self._clients.get(aid)
            if hit is not None:
                return hit
            env = _load_env_map("" if aid == "default" else aid)
            client = _client_from_env_map(env)
            self._clients[aid] = client
            if aid == "default":
                self._client = client
            return client

    def _slice_rows(self, rows: list[list[str]], limit: int) -> list[list[str]]:
        return rows[-limit:] if len(rows) > limit else rows

    def _load_candles_sync(
        self,
        inst_id: str,
        bar: str,
        limit: int,
        *,
        refresh_tip: bool,
    ) -> list[list[str]]:
        """Blocking candle load (disk + light tip)."""
        return ensure_candles(
            inst_id,
            bar,
            limit=max(limit, 100),
            # Chart only needs recent tip bars; smaller = faster OKX round-trip.
            tip_limit=12 if refresh_tip else 30,
            seed_months=14.0 if bar in ("1H", "1h") else 3.0,
            refresh_tip=refresh_tip,
        )

    def _refresh_candles_bg(self, inst_id: str, bar: str, limit: int) -> None:
        key = (inst_id, bar)
        try:
            rows = self._load_candles_sync(inst_id, bar, limit, refresh_tip=True)
            if rows:
                with self._lock:
                    self._candle_cache[key] = (time.time(), rows)
        except Exception as e:
            log.warning("bg candle refresh %s %s: %s", inst_id, bar, e)
        finally:
            with self._lock:
                done = self._candle_inflight.pop(key, None)
                if done is not None:
                    done.set()

    def _fetch_candles(
        self,
        inst_id: str,
        bar: str,
        limit: int,
        *,
        refresh_tip: bool | None = None,
    ) -> list[list[str]]:
        """Stale-while-revalidate: return cache immediately, tip-refresh in background."""
        key = (inst_id, bar)
        now = time.time()
        ttl = 3.0
        do_tip = True if refresh_tip is None else bool(refresh_tip)
        with self._lock:
            self._watch_inst = inst_id
            hit = self._candle_cache.get(key)
            inflight = key in self._candle_inflight
            if hit and len(hit[1]) >= min(limit, 40):
                age = now - hit[0]
                rows = hit[1]
                if age >= ttl and do_tip and not inflight:
                    self._candle_inflight[key] = threading.Event()
                    threading.Thread(
                        target=self._refresh_candles_bg,
                        args=(inst_id, bar, limit),
                        daemon=True,
                        name=f"candles-{inst_id}",
                    ).start()
                return self._slice_rows(rows, limit)
            if inflight:
                wait_ev = self._candle_inflight[key]
            else:
                wait_ev = None
                self._candle_inflight[key] = threading.Event()

        if wait_ev is not None:
            wait_ev.wait(timeout=12)
            with self._lock:
                hit = self._candle_cache.get(key)
                if hit and hit[1]:
                    return self._slice_rows(hit[1], limit)

        rows: list[list[str]] = []
        try:
            rows = self._load_candles_sync(inst_id, bar, limit, refresh_tip=do_tip)
        except Exception as e:
            log.warning("ensure_candles failed: %s", e)
            rows = []
        finally:
            with self._lock:
                if rows:
                    self._candle_cache[key] = (time.time(), rows)
                done = self._candle_inflight.pop(key, None)
                if done is not None:
                    done.set()
        return self._slice_rows(rows, limit) if rows else []

    def _get_gate_cached(self, rec: dict[str, Any]) -> Any:
        now = time.time()
        with self._lock:
            if self._gate_cache and now - self._gate_cache[0] < 90.0:
                return self._gate_cache[1]
        try:
            gate = build_gate_context(
                client=self._get_client(),
                use_dxy=bool(rec.get("use_dxy_bias", True)),
                use_news=bool(rec.get("use_news_halt", True)),
            )
        except Exception as e:
            log.warning("gates: %s", e)
            gate = None
        with self._lock:
            self._gate_cache = (now, gate)
        return gate

    def _load_board_recommend(self, account_id: str = "") -> dict[str, Any]:
        """Prefer A/C book pack from account name / BOARD_BOOK; else BOARD_RECOMMEND / flip05."""
        names: list[str] = []
        book = infer_book_from_account(account_id)
        chart_only = str(os.environ.get("CHART_BOOK") or "").strip().upper()
        if chart_only in BOOK_STAR:
            if not book:
                book = chart_only
            names.append(str(BOOK_STAR[chart_only]["recommend"]))
        if account_id:
            env = _load_env_map(
                ""
                if _normalize_account_id(account_id) == "default"
                else account_id
            )
            bb = str(env.get("BOARD_BOOK") or "").strip().upper()
            if bb in BOOK_STAR:
                book = bb
            pref_env = str(env.get("BOARD_RECOMMEND") or "").strip()
            if pref_env:
                names.append(Path(pref_env).name)
        if book and book in BOOK_STAR:
            names.append(str(BOOK_STAR[book]["recommend"]))
        pref = (os.getenv("BOARD_RECOMMEND") or "").strip()
        if pref:
            names.append(Path(pref).name)
        # Prefer A pack over legacy flip05 when no book yet
        if not book:
            names.append(str(BOOK_STAR["A"]["recommend"]))
        names.append("recommend_F_flip05_trail.json")
        seen: set[str] = set()
        for name in names:
            if not name or name in seen:
                continue
            seen.add(name)
            for p in (_runs_dir() / name, resource_path("runs", name)):
                if Path(p).exists():
                    try:
                        return json.loads(Path(p).read_text(encoding="utf-8"))
                    except Exception:
                        pass
        return {
            "sl": 0.10,
            "tp": 0.0,
            "top_n": 5,
            "lever": 5.0,
            "max_slots": 8,
            "max_margin_usdt": 0,
            "anytime_board": True,
            "no_entry_window": True,
            "board_freeze_hour": True,
            "board_rank_1h": False,
            "trail_arm": 0.03,
            "trail_gap": 0.005,
            "gates": {
                "min_disp": 0.08,
                "min_abs_ret": 0.05,
                "max_abs_ret": 0.30,
                "board_displace_filter": True,
                "bj_hour_allow": list(range(24)),
            },
        }

    def set_live_traders(self, traders: list[Any] | None) -> None:
        """Bind running live traders so chart can show the same hour freeze."""
        with self._lock:
            self._live_traders = list(traders or [])

    def _get_board_crush(self):
        """Reuse one dry trader so hour-freeze / displace prev-hour state stick."""
        from .live_board_crush import LiveBoardCrushTrader, config_from_recommend

        with self._lock:
            hit = self._board_crush
            if hit is not None:
                return hit
        # Create outside the first lock check so _get_client never nests under a
        # non-reentrant hold; still publish under lock to avoid duplicate traders.
        client = self._get_client()
        cfg = config_from_recommend(dry_run=True)
        created = LiveBoardCrushTrader(client, cfg)
        with self._lock:
            if self._board_crush is None:
                self._board_crush = created
            return self._board_crush

    def _resolve_live_freeze(self) -> dict[str, Any] | None:
        """Current-hour entry freeze: live memory → freeze_cache → latest.json.

        Same write-once file live uses (``board_freeze_cache/{hour}_{kind}.json``),
        so a separate ``--chart`` process still matches live opens.
        """
        from .live_board_crush import (
            _1h_rank_usable,
            _bj_hour_open_ms,
            _load_entry_freeze_disk,
            _OPEN_NH_1H_CACHE,
            _OPEN_NH_1H_LOCK,
        )

        hour_key, _hour_ts = _bj_hour_open_ms()
        rec = self._load_board_recommend()
        rank_1h = _rec_board_rank_1h(rec)
        want_kind = "1h" if rank_1h else "ticker"

        with self._lock:
            traders = list(self._live_traders or [])
        for tr in traders:
            try:
                if str(getattr(tr, "_rank_freeze_key", "") or "") != hour_key:
                    continue
                fr = getattr(tr, "_rank_freeze", None)
                if not isinstance(fr, dict) or not fr.get("rets"):
                    continue
                kind = str(fr.get("kind") or "")
                # Ignore leftover 1H freeze when live is on ticker mode (and vice versa).
                if rank_1h and kind and kind != "1h":
                    continue
                if (not rank_1h) and kind and kind != "ticker":
                    continue
                hit = {
                    "hour_key": hour_key,
                    "kind": kind or want_kind,
                    "rets": dict(fr.get("rets") or {}),
                    "vols": dict(fr.get("vols") or {}),
                    "px": dict(fr.get("px") or {}),
                    "source": "live_memory",
                }
                if want_kind == "1h" and not dict(hit.get("px") or {}):
                    try:
                        from .live_board_crush import _ensure_entry_freeze_px

                        px_fill = _ensure_entry_freeze_px(
                            hit,
                            hour_key=hour_key,
                            hour_ts=int(_hour_ts),
                            kind="1h",
                        )
                        if px_fill:
                            hit["px"] = px_fill
                            # Push into live memory so subsequent polls / commit stay sticky.
                            try:
                                fr["px"] = px_fill
                            except Exception:
                                pass
                    except Exception:
                        pass
                return hit
            except Exception:
                continue

        # Authoritative write-once freeze (same path live restores on restart).
        try:
            disk_fr = _load_entry_freeze_disk(hour_key, want_kind)
        except Exception:
            disk_fr = None
        if isinstance(disk_fr, dict) and disk_fr.get("rets"):
            hit = {
                "hour_key": hour_key,
                "kind": str(disk_fr.get("kind") or want_kind),
                "rets": dict(disk_fr.get("rets") or {}),
                "vols": dict(disk_fr.get("vols") or {}),
                "px": dict(disk_fr.get("px") or {}),
                "source": f"disk_freeze_cache:{want_kind}",
            }
            if want_kind == "1h" and not dict(hit.get("px") or {}):
                try:
                    from .live_board_crush import _ensure_entry_freeze_px

                    px_fill = _ensure_entry_freeze_px(
                        hit,
                        hour_key=hour_key,
                        hour_ts=int(_hour_ts),
                        kind="1h",
                    )
                    if px_fill:
                        hit["px"] = px_fill
                except Exception:
                    pass
            return hit

        # Only fall back to process 1H cache when entry freeze is 1H-ranked.
        if rank_1h:
            with _OPEN_NH_1H_LOCK:
                hit = _OPEN_NH_1H_CACHE.get(hour_key)
            if hit is not None and _1h_rank_usable(hit):
                return {
                    "hour_key": hour_key,
                    "kind": "1h",
                    "rets": dict(hit.get("rets") or {}),
                    "vols": dict(hit.get("vols") or {}),
                    "px": dict(hit.get("px") or {}),
                    "source": "1h_cache",
                }

        # Prefer newest account latest.json (active live), not alphabetically first.
        paths: list[Path] = [
            _runs_dir() / "live_board_crush_latest.json",
            _runs_dir() / "live_board_crush_dry_latest.json",
        ]
        acc = _runs_dir() / "accounts"
        acc_paths: list[Path] = []
        if acc.is_dir():
            for aid_dir in acc.iterdir():
                if aid_dir.is_dir():
                    acc_paths.append(aid_dir / "live_board_crush_latest.json")
                    acc_paths.append(aid_dir / "live_board_crush_dry_latest.json")
        acc_paths.sort(
            key=lambda p: p.stat().st_mtime if p.exists() else 0.0,
            reverse=True,
        )
        paths.extend(acc_paths)
        for path in paths:
            if not path.exists():
                continue
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                bf = raw.get("board_freeze") if isinstance(raw, dict) else None
                if not isinstance(bf, dict):
                    continue
                if str(bf.get("hour_key") or "") != hour_key:
                    continue
                if not bf.get("rets"):
                    continue
                kind = str(bf.get("kind") or "")
                if rank_1h and kind and kind != "1h":
                    continue
                if (not rank_1h) and kind and kind != "ticker":
                    continue
                return {
                    "hour_key": hour_key,
                    "kind": kind or want_kind,
                    "rets": dict(bf.get("rets") or {}),
                    "vols": dict(bf.get("vols") or {}),
                    "px": dict(bf.get("px") or {}),
                    "source": f"disk:{path.parent.name}/{path.name}",
                }
            except Exception:
                continue
        # 1H not ready yet — do not fall back to ticker provisional display.
        return None

    def _resolve_live_ticker_freeze(self) -> dict[str, Any] | None:
        """Sticky hour-open ticker freeze (survives 1H replace)."""
        from .live_board_crush import _bj_hour_open_ms, _load_entry_freeze_disk

        hour_key, _ = _bj_hour_open_ms()
        with self._lock:
            traders = list(self._live_traders or [])
        for tr in traders:
            try:
                tf = getattr(tr, "_rank_freeze_ticker", None)
                if isinstance(tf, dict) and tf.get("rets"):
                    tf_hk = str(tf.get("hour_key") or "")
                    if tf_hk and tf_hk != hour_key:
                        continue
                    # Ticker preview may exist before 1H entry freeze is installed.
                    return {
                        "hour_key": tf_hk or hour_key,
                        "kind": "ticker",
                        "rets": dict(tf.get("rets") or {}),
                        "vols": dict(tf.get("vols") or {}),
                        "source": "live_memory_ticker",
                    }
                if str(getattr(tr, "_rank_freeze_key", "") or "") != hour_key:
                    continue
                # Legacy: entry freeze still ticker
                fr = getattr(tr, "_rank_freeze", None)
                if (
                    isinstance(fr, dict)
                    and fr.get("rets")
                    and str(fr.get("kind") or "") == "ticker"
                ):
                    return {
                        "hour_key": hour_key,
                        "kind": "ticker",
                        "rets": dict(fr.get("rets") or {}),
                        "vols": dict(fr.get("vols") or {}),
                        "source": "live_memory",
                    }
            except Exception:
                continue

        try:
            disk_fr = _load_entry_freeze_disk(hour_key, "ticker")
        except Exception:
            disk_fr = None
        if isinstance(disk_fr, dict) and disk_fr.get("rets"):
            return {
                "hour_key": hour_key,
                "kind": "ticker",
                "rets": dict(disk_fr.get("rets") or {}),
                "vols": dict(disk_fr.get("vols") or {}),
                "source": "disk_freeze_cache:ticker",
            }

        paths: list[Path] = [
            _runs_dir() / "live_board_crush_latest.json",
            _runs_dir() / "live_board_crush_dry_latest.json",
        ]
        acc = _runs_dir() / "accounts"
        acc_paths: list[Path] = []
        if acc.is_dir():
            for aid_dir in acc.iterdir():
                if aid_dir.is_dir():
                    acc_paths.append(aid_dir / "live_board_crush_latest.json")
                    acc_paths.append(aid_dir / "live_board_crush_dry_latest.json")
        acc_paths.sort(
            key=lambda p: p.stat().st_mtime if p.exists() else 0.0,
            reverse=True,
        )
        paths.extend(acc_paths)
        for path in paths:
            if not path.exists():
                continue
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(raw, dict):
                    continue
                bf = raw.get("board_freeze_ticker")
                if not isinstance(bf, dict) or not bf.get("rets"):
                    # Fall back: current freeze still ticker-kind
                    cur = raw.get("board_freeze")
                    if (
                        isinstance(cur, dict)
                        and cur.get("rets")
                        and str(cur.get("kind") or "") == "ticker"
                        and str(cur.get("hour_key") or "") == hour_key
                    ):
                        bf = cur
                    else:
                        continue
                if str(bf.get("hour_key") or "") != hour_key:
                    continue
                return {
                    "hour_key": hour_key,
                    "kind": "ticker",
                    "rets": dict(bf.get("rets") or {}),
                    "vols": dict(bf.get("vols") or {}),
                    "source": f"disk:{path.parent.name}/{path.name}",
                }
            except Exception:
                continue
        return None

    def _board_loser_rows(
        self,
        rets: dict[str, float],
        *,
        vols: dict[str, float],
        px: dict[str, float],
        top_n: int,
        min_abs: float,
        max_abs: float,
        min_vol: float,
        board_ok: bool,
        limit: int = 20,
        displace_on: bool = False,
        prev_top: list[str] | None = None,
        prev_rets: dict[str, float] | None = None,
        long_board: bool = False,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Build chart rows + picks with deny / 新币未满龄 / |r|≥max_abs 顺延 (same as live TopN).

        ``long_board=True`` → 涨幅榜多（ret 降序、rr>0）；默认跌幅榜空。
        顺延只让出坑位；``pass/openable`` 仍须过 abs/vol/价/假上榜等门控后才可开。
        """
        from .history import inst_too_young, load_inst_list_times
        from .live_board_regime import passes_board_displace

        side = "long" if long_board else "short"
        ranked = sorted(rets.items(), key=lambda x: x[1], reverse=bool(long_board))
        rec = self._load_board_recommend()
        deny = set(
            deny_list_from_recommend(rec).get("instruments")
            or []
        )
        min_age_days = _min_list_age_days_from_recommend(rec)
        list_times = load_inst_list_times() if min_age_days > 0 else {}
        now_ms = int(time.time() * 1000)
        try:
            max_abs_f = float(max_abs)
        except Exception:
            max_abs_f = 0.30
        # ≤0 / ≥10 = 无上限（与 BT eff_max_abs_ret、D 书 max_abs_ret=0 一致）
        eff_max = 1e9 if (max_abs_f <= 0.0 or max_abs_f >= 10.0) else max_abs_f
        abs_need = (
            f"|r|≥{min_abs*100:.0f}%"
            if eff_max >= 1e8
            else f"|r|∈[{min_abs*100:.0f}%,{max_abs_f*100:.0f}%)"
        )

        def young(inst: str) -> bool:
            return inst_too_young(
                str(inst),
                now_ms,
                min_list_age_days=min_age_days,
                list_times=list_times,
            )

        # 顺延后 TopN（与实盘 _pick_board 一致）
        # 未过 min_vol 不占坑（仍会进 rows 展示，量门控红）
        pool_top: list[str] = []
        for inst, rr in ranked:
            if float(vols.get(inst) or 0) < float(min_vol):
                continue
            if inst in deny:
                continue
            if young(inst):
                continue
            try:
                if abs(float(rr)) >= eff_max:
                    continue
            except Exception:
                continue
            pool_top.append(str(inst))
            if len(pool_top) >= top_n:
                break
        prev_top = list(prev_top or [])
        prev_rets = dict(prev_rets or {})
        displace_ready = bool(displace_on and prev_rets)

        rows_all: list[dict[str, Any]] = []
        picks: list[dict[str, Any]] = []
        pool_i = 0
        scan_n = max(int(limit) * 4, 80, int(top_n) * 8)
        for rank, (inst, rr) in enumerate(ranked[:scan_n]):
            ar = abs(float(rr))
            vol = float(vols.get(inst) or 0)
            in_deny = inst in deny
            is_young = young(inst)
            overshoot = ar >= eff_max
            vol_gate_skip = vol < float(min_vol)
            # 量不足：不占 Top 顺延坑，但仍展示
            free_skip = in_deny or is_young or overshoot or vol_gate_skip
            if not free_skip:
                pool_i += 1
            in_top_pool = (not free_skip) and pool_i <= top_n
            px_ok = inst in px and float(px.get(inst) or 0) > 0
            side_ok = float(rr) > 0 if long_board else float(rr) < 0
            abs_ok = ar >= min_abs and ar < eff_max and side_ok
            vol_ok = vol >= min_vol
            if displace_ready and in_top_pool:
                disp_ok = passes_board_displace(
                    inst,
                    now_top=pool_top,
                    now_rets=rets,
                    prev_top=prev_top,
                    prev_rets=prev_rets,
                    long_board=bool(long_board),
                )
            else:
                # 未开假上榜 / 上一小时未就绪：与实盘一致先放行
                disp_ok = True
            gate_ok = (
                (not in_deny)
                and (not is_young)
                and abs_ok
                and vol_ok
                and px_ok
                and disp_ok
            )
            is_openable = bool(board_ok and gate_ok and in_top_pool)
            row = {
                "inst": inst,
                "ret": rr,
                "px": px.get(inst),
                "live_px": None,
                "vol": vol,
                "rank": rank + 1,
                "pool_slot": pool_i if in_top_pool else None,
                "side": side,
                "free_skip": free_skip,
                "pass": is_openable,
                "openable": is_openable,
                "gates": {
                    "pass": is_openable,
                    "checks": {
                        "top_pool": {
                            "ok": in_top_pool,
                            "need": f"Top{top_n}(deny/新币/超幅顺延)",
                            "enabled": True,
                            "note": (
                                "禁开顺延"
                                if in_deny
                                else (
                                    "新币顺延"
                                    if is_young
                                    else (
                                        "超幅顺延"
                                        if overshoot
                                        else ("量不足不占坑" if vol_gate_skip else "")
                                    )
                                )
                            ),
                        },
                        "abs_ret": {
                            "ok": abs_ok,
                            "value": rr,
                            "need": abs_need,
                            "enabled": True,
                        },
                        "vol": {
                            "ok": vol_ok,
                            "value": vol,
                            "need": f"≥{min_vol/1e6:.0f}M",
                            "enabled": True,
                        },
                        "px": {
                            "ok": px_ok,
                            "value": px.get(inst),
                            "need": "有价",
                            "enabled": True,
                        },
                        "displace": {
                            "ok": disp_ok,
                            "need": "非假上榜",
                            "enabled": bool(displace_on),
                            "note": (
                                ""
                                if displace_ready
                                else ("假上榜开·待上小时" if displace_on else "关闭")
                            ),
                        },
                        "deny": {
                            "ok": not in_deny,
                            "need": "不在deny",
                            "enabled": bool(deny),
                            "value": "黑名单" if in_deny else "通过",
                        },
                        "list_age": {
                            "ok": not is_young,
                            "need": f"上市≥{min_age_days:.0f}天",
                            "enabled": min_age_days > 0,
                            "value": "未满龄" if is_young else "通过",
                        },
                    },
                },
            }
            rows_all.append(row)
            if is_openable and len(picks) < top_n:
                picks.append(
                    {
                        "inst": inst,
                        "px": row["px"],
                        "ret": rr,
                        "pass": True,
                        "openable": True,
                        "side": side,
                    }
                )
            if len(picks) >= top_n and rank + 1 >= max(limit, top_n * 3):
                break

        openable_rows = [r for r in rows_all if r.get("pass")]
        free_rows = [
            r for r in rows_all if r.get("free_skip") and not r.get("pass")
        ]
        other_rows = [
            r
            for r in rows_all
            if (not r.get("pass")) and (not r.get("free_skip"))
        ]
        out_rows: list[dict[str, Any]] = list(openable_rows)
        seen: set[str] = {r["inst"] for r in out_rows}
        free_budget = max(6, int(limit) - len(out_rows))
        for row in free_rows:
            if len([x for x in out_rows if x.get("free_skip")]) >= free_budget:
                break
            if row["inst"] in seen:
                continue
            out_rows.append(row)
            seen.add(row["inst"])
        for row in other_rows:
            if len(out_rows) >= max(int(limit), len(openable_rows)):
                break
            if row["inst"] in seen:
                continue
            out_rows.append(row)
            seen.add(row["inst"])
        out_rows.sort(key=lambda r: int(r.get("rank") or 0))
        return out_rows, picks

    def _annotate_bj01_freeze_openable(
        self,
        *,
        rec: dict[str, Any],
        freeze: dict[str, Any] | None,
        frozen_losers: list[dict[str, Any]],
        frozen_gainers: list[dict[str, Any]],
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str, str]:
        """D/bj01：可开/可多只标 dominate 一侧 + turn/swing/跳头后的入选币。

        返回 (short_picks, long_picks, active_side, note)。
        非 0/1 点或无冻榜时清空两侧 openable。
        """
        from datetime import datetime, timedelta, timezone

        BJ = timezone(timedelta(hours=8))
        empty: list[dict[str, Any]] = []
        if not freeze or not freeze.get("rets"):
            for row in list(frozen_losers) + list(frozen_gainers):
                if isinstance(row, dict):
                    row["pass"] = False
                    row["openable"] = False
                    g = row.get("gates") if isinstance(row.get("gates"), dict) else {}
                    g["pass"] = False
                    row["gates"] = g
                    row["tag_note"] = "无冻榜"
            return empty, empty, "short", "no_freeze"

        lc = rec.get("live_cfg") if isinstance(rec.get("live_cfg"), dict) else {}
        stack = rec.get("stack") if isinstance(rec.get("stack"), dict) else {}
        hours = (
            rec.get("bj01_entry_hours")
            or stack.get("bj01_entry_hours")
            or lc.get("bj01_entry_hours")
            or (0, 1)
        )
        try:
            hour_set = {int(h) % 24 for h in hours}
        except Exception:
            hour_set = {0, 1}
        bj_h = int(datetime.now(BJ).strftime("%H"))
        if bj_h not in hour_set:
            for row in list(frozen_losers) + list(frozen_gainers):
                if not isinstance(row, dict):
                    continue
                row["pass"] = False
                row["openable"] = False
                g = row.get("gates") if isinstance(row.get("gates"), dict) else {}
                g["pass"] = False
                row["gates"] = g
                row["tag_note"] = f"非BJ{','.join(str(h) for h in sorted(hour_set))}点"
            return empty, empty, "short", f"off_hour_{bj_h}"

        try:
            tr = self._get_board_crush()
        except Exception:
            tr = None
        if tr is None or not hasattr(tr, "_bj01_build_pick_jobs"):
            return empty, empty, "short", "no_trader"

        board = {
            "rets": dict(freeze.get("rets") or {}),
            "vols": dict(freeze.get("vols") or {}),
            "px": dict(freeze.get("px") or {}),
            "hour_ts": freeze.get("hour_ts") or freeze.get("ts") or 0,
            "kind": freeze.get("kind") or "",
        }
        # 图表展示用：按空仓满波算「本波可开名单」，不因已持仓把标签抹掉
        saved_legs = list(getattr(tr.state, "open_legs", None) or [])
        jobs: list = []
        why = ""
        try:
            tr.state.open_legs = []
            jobs, why = tr._bj01_build_pick_jobs(board)
        except Exception as e:
            log.warning("chart bj01 annotate: %s", e)
            try:
                tr.state.open_legs = saved_legs
            except Exception:
                pass
            return empty, empty, "short", f"err:{e!r}"
        try:
            tr.state.open_legs = saved_legs
        except Exception:
            pass

        pick_long: set[str] = set()
        pick_short: set[str] = set()
        long_picks: list[dict[str, Any]] = []
        short_picks: list[dict[str, Any]] = []
        for side, _cap, rows in jobs or []:
            for item in rows or []:
                if isinstance(item, (list, tuple)) and len(item) >= 1:
                    inst = str(item[0])
                    px = float(item[1]) if len(item) > 1 else 0.0
                    rr = float(item[2]) if len(item) > 2 else 0.0
                elif isinstance(item, dict):
                    inst = str(item.get("inst") or item.get("inst_id") or "")
                    px = float(item.get("px") or 0)
                    rr = float(item.get("rr") or item.get("ret") or 0)
                else:
                    continue
                if not inst:
                    continue
                rec_p = {
                    "inst": inst,
                    "px": px,
                    "ret": rr,
                    "pass": True,
                    "openable": True,
                    "side": str(side),
                }
                if str(side).lower() == "long":
                    pick_long.add(inst)
                    long_picks.append(rec_p)
                else:
                    pick_short.add(inst)
                    short_picks.append(rec_p)

        # 跳头：主池最极端且未入选
        head_skip: set[str] = set()
        try:
            sk = max(0, int(getattr(tr.cfg, "skip_board_head", 0) or 0))
            if sk > 0 and hasattr(tr, "_bj01_pool"):
                for long_board, side_s, bag in (
                    (True, "long", pick_long),
                    (False, "short", pick_short),
                ):
                    if side_s == "long" and not pick_long and pick_short:
                        continue
                    if side_s == "short" and not pick_short and pick_long:
                        continue
                    pool = tr._bj01_pool(
                        board, long_board=long_board, entry_side=side_s
                    )
                    for row in pool[:sk]:
                        inst = str(row[2])
                        if inst and inst not in bag:
                            head_skip.add(inst)
        except Exception:
            pass

        active = "long" if pick_long and not pick_short else (
            "short" if pick_short and not pick_long else (
                "long" if len(pick_long) >= len(pick_short) else "short"
            )
        )
        if pick_long and pick_short:
            active = "mix"

        def _mark(rows: list[dict[str, Any]], *, side: str) -> None:
            want = pick_long if side == "long" else pick_short
            other_has = bool(pick_short if side == "long" else pick_long)
            for row in rows:
                if not isinstance(row, dict):
                    continue
                inst = str(row.get("inst") or "")
                g = row.get("gates") if isinstance(row.get("gates"), dict) else {}
                checks = g.get("checks") if isinstance(g.get("checks"), dict) else {}
                if inst in head_skip:
                    ok = False
                    note = "跳头"
                elif inst in want:
                    ok = True
                    note = "打板入选"
                elif want:
                    ok = False
                    note = "未入选"
                elif other_has:
                    ok = False
                    note = "对边开仓"
                elif why:
                    ok = False
                    note = str(why)
                else:
                    ok = False
                    note = "未入选"
                row["pass"] = ok
                row["openable"] = ok
                row["tag_note"] = note
                g["pass"] = ok
                checks["bj01"] = {
                    "ok": ok,
                    "need": "打板池·定边·跳头",
                    "enabled": True,
                    "note": note,
                }
                g["checks"] = checks
                row["gates"] = g

        _mark(frozen_losers, side="short")
        _mark(frozen_gainers, side="long")
        note = why or f"bj01_{active}_L{len(pick_long)}_S{len(pick_short)}"
        return short_picks, long_picks, active if active != "mix" else "long", note

    def _chart_day_flow_state(
        self, rec: dict[str, Any], *, max_slots: int, day_str: str
    ) -> dict[str, Any]:
        """Resolve flip05 day_flow / trend jobs for chart labels + 涨幅榜显隐."""
        from .live_board_regime import btc_prior_day_ret, day_flow_side_jobs

        disp = board_display_meta(rec)
        mode = str(disp.get("day_flow_mode") or "off").strip().lower()
        if mode in {"", "0", "false", "none"}:
            mode = "off"
        thr = float(disp.get("day_flow_btc_thr") or 0.0)
        trend_on = bool(disp.get("trend_dir_enabled"))
        show_long = mode in {
            "flip_long_up",
            "flip",
            "hedge_day_open",
            "hedge_day_open_prior",
        } or trend_on
        bj01_on = bool(disp.get("bj01_rev_entry"))
        if bj01_on:
            # 打板双冻榜选边；图表只展示冻榜，不展示实时涨/跌幅榜
            show_long = True
        jobs: list[dict[str, Any]] = [{"side": "short", "cap": int(max_slots)}]
        regime = str(disp.get("dir_label") or "") if bj01_on else "跌幅空"
        if not regime:
            regime = "打板" if bj01_on else "跌幅空"
        btc_prior: float | None = None
        try:
            tr = None
            with self._lock:
                live = list(self._live_traders or [])
            if live:
                tr = live[0]
            if tr is None:
                tr = self._get_board_crush()
            if mode not in {"off"} and tr is not None and hasattr(tr, "_day_flow_jobs"):
                try:
                    tr._refresh_trend_closes(light=True)
                    btc_prior = btc_prior_day_ret(
                        getattr(tr, "_trend_closes", None) or [], day_str
                    )
                except Exception:
                    btc_prior = None
                raw_jobs = tr._day_flow_jobs(day_str)
                if raw_jobs:
                    jobs = [
                        {"side": str(s), "cap": int(c)} for s, c in raw_jobs
                    ]
                else:
                    jobs = []
            elif mode not in {"off"}:
                raw_jobs = day_flow_side_jobs(
                    mode,
                    btc_ret=None,
                    thr=thr,
                    max_slots=max_slots,
                )
                jobs = (
                    [{"side": str(s), "cap": int(c)} for s, c in raw_jobs]
                    if raw_jobs
                    else [{"side": "short", "cap": int(max_slots)}]
                )
            elif trend_on and tr is not None and hasattr(tr, "_regime_now"):
                reg = str(tr._regime_now(day_str, light=True) or "")
                regime = reg or "趋势"
                from .live_board_regime import dir_side_jobs

                bull = str(getattr(getattr(tr, "cfg", None), "trend_bull_mode", "long") or "long")
                raw_jobs = dir_side_jobs(reg or "range", bull_mode=bull, max_slots=max_slots)
                jobs = [{"side": str(s), "cap": int(c)} for s, c in raw_jobs]
                show_long = True
        except Exception as e:
            log.warning("chart day_flow state: %s", e)
        active_long = any(str(j.get("side")) == "long" for j in jobs)
        if mode in {"flip_long_up", "flip"}:
            thr_pct = int(round(thr * 1000)) / 10.0
            if active_long:
                regime = f"翻多·涨幅(BTC先验>{thr_pct:g}%)"
            else:
                prior_s = (
                    f"{btc_prior * 100:.2f}%"
                    if btc_prior is not None
                    else "—"
                )
                regime = f"开空·跌幅(先验{prior_s})"
        elif mode in {"hedge_day_open", "hedge_day_open_prior"}:
            thr_pct = int(round(thr * 1000)) / 10.0
            side = "多" if active_long else "空"
            hedge_side = ""
            try:
                with self._lock:
                    live = list(self._live_traders or [])
                if live and getattr(live[0], "state", None) is not None:
                    hedge_side = str(
                        getattr(live[0].state, "hedge_flow_side", "") or ""
                    )
            except Exception:
                pass
            if hedge_side:
                side = "多" if hedge_side == "long" else "空"
            regime = f"日开对冲·现{side}(±{thr_pct:g}%)"
            show_long = True
        elif trend_on and not regime:
            regime = "趋势多空"
        return {
            "day_flow_mode": mode,
            "day_flow_btc_thr": thr,
            "day_flow_btc_prior": btc_prior,
            "side_jobs": jobs,
            "regime": regime,
            "show_long_board": bool(show_long),
            "active_side": "long" if active_long else "short",
            "trend_dir_enabled": bool(trend_on),
        }

    def api_meta(self, account_id: str = "") -> dict[str, Any]:
        load_dotenv(_root() / ".env", override=True)
        accounts = list_chart_accounts()
        aid = _normalize_account_id(account_id)
        if not account_id and accounts:
            aid = str(accounts[0].get("id") or aid)
        # Match selected account env for CONFIRM display
        env = _load_env_map(aid if aid != "default" else "")
        for k, v in env.items():
            if k and v is not None:
                os.environ.setdefault(k, v)
        rec = self._load_board_recommend(aid)
        g = rec.get("gates") or {}
        book = infer_book_from_account(aid)
        star_info = BOOK_STAR.get(book, {})
        disp = board_display_meta(rec)
        from .runtime_limits import (
            chart_use_ticker_board,
            is_low_spec,
            rank_max_workers,
        )

        low = is_low_spec()
        strategy_name = (
            f"board_crush_{book}_{star_info.get('star')}"
            if book and star_info
            else "board_crush_F"
        )
        chart_books = active_chart_books()
        only_book = chart_books[0] if len(chart_books) == 1 else ""
        if only_book == "D":
            app_name = "OKXUAI·打板D"
            note = "独立打板图表：仅 D 账号/推荐；与 A 隔离"
        elif only_book == "A":
            app_name = "OKXUAI·策略A"
            note = "独立 A 图表：仅 A 账号/推荐；与 D 隔离"
        else:
            app_name = "OKXUAI"
            note = (
                "多书图表（不推荐）；请用 start_chart_A / start_chart_D"
                if not low
                else "低配多书"
            )
        return {
            "app": app_name,
            "strategy": strategy_name,
            "book": book or "other",
            "book_label": star_info.get("label")
            or ("其它" if not book else book),
            "chart_book": only_book or ",".join(chart_books),
            "star": star_info.get("star") or str(rec.get("name") or ""),
            "subtitle": disp["subtitle"],
            "trend_dir_enabled": bool(disp.get("trend_dir_enabled")),
            "symbols": ["BTC-USDT-SWAP", "ETH-USDT-SWAP", "SOL-USDT-SWAP"],
            "default_symbol": "BTC-USDT-SWAP",
            "bars": ["1H"],
            "default_bar": "1H",
            "lever": disp["lever"],
            "sl": disp["sl"],
            "tp": disp["tp"],
            "trail_arm": float(disp.get("trail_arm") or 0),
            "trail_gap": float(disp.get("trail_gap") or 0),
            "tp_kind": str(disp.get("tp_kind") or "tp"),
            "tp_label": str(disp.get("tp_label") or ""),
            "day_flow_mode": str(disp.get("day_flow_mode") or "off"),
            "day_flow_btc_thr": float(disp.get("day_flow_btc_thr") or 0),
            "dir_label": str(disp.get("dir_label") or ""),
            "flow_label": str(disp.get("flow_label") or disp.get("dir_label") or ""),
            "abs_label": str(disp.get("abs_label") or ""),
            "board_label": str(disp.get("board_label") or ""),
            "bj01_rev_entry": bool(disp.get("bj01_rev_entry")),
            "chart_freeze_only": bool(disp.get("chart_freeze_only")) or only_book == "D",
            "peak_stall_min": float(disp.get("peak_stall_min") or 0),
            "peak_stall_cap": float(disp.get("peak_stall_cap") or 0),
            "skip_board_head": int(disp.get("skip_board_head") or 0),
            "board_rank_h": int(disp.get("board_rank_h") or 24),
            "top_n": disp["top_n"],
            "max_slots": disp["max_slots"],
            "anytime_board": disp["anytime_board"],
            "no_entry_window": disp["no_entry_window"],
            "entry_label": str(
                disp.get("entry_label")
                or ("补位" if disp["no_entry_window"] else "下一开窗")
            ),
            "max_margin_usdt": float(
                rec["max_margin_usdt"]
                if "max_margin_usdt" in rec
                else (rec.get("equity0") if rec.get("equity0") is not None else 0)
            ),
            "sizing": disp["sizing"],
            "min_disp": float(disp.get("min_disp") or g.get("min_disp") or 0.08),
            "min_abs_ret": float(disp.get("min_abs_ret") or 0.05),
            "max_abs_ret": float(disp.get("max_abs_ret") or 0.0),
            "board_freeze_hour": bool(disp.get("board_freeze_hour")),
            "board_rank_1h": bool(disp.get("board_rank_1h")),
            "board_displace_filter": bool(disp.get("board_displace_filter")),
            "deny_skip_enabled": bool(disp.get("deny_skip_enabled")),
            "deny_file": str(disp.get("deny_file") or ""),
            "deny_n": int(disp.get("deny_n") or 0),
            "deny_bases": list(disp.get("deny_bases") or []),
            "deny_instruments": list(disp.get("deny_instruments") or []),
            "bj_hours": g.get("bj_hour_allow") or list(range(24)),
            "recommend": rec,
            "low_spec": low,
            "chart_ticker_board": chart_use_ticker_board(),
            "rank_workers": rank_max_workers(),
            "ui_poll_live_ms": 4000 if low else 1500,
            "ui_poll_board_ms": 8000 if low else 2000,
            "ui_poll_candle_ms": 10000 if low else 3000,
            "confirm_live": (
                env.get("CONFIRM_LIVE") or os.getenv("CONFIRM_LIVE") or "no"
            ).strip().lower(),
            "mode": (
                env.get("OKX_MODE") or os.getenv("OKX_MODE") or "live"
            ).strip().lower(),
            "port": self.port,
            "url": self.url,
            "data_root": str(_root()),
            "runs_dir": str(_runs_dir()),
            "accounts": accounts,
            "books": [
                {
                    "id": b,
                    "label": BOOK_STAR[b]["label"],
                    "star": BOOK_STAR[b]["star"],
                    "n": sum(1 for a in accounts if a.get("book") == b),
                }
                for b in chart_books
                if b in BOOK_STAR
            ],
            "default_account": aid
            if any(a.get("id") == aid for a in accounts)
            else (accounts[0]["id"] if accounts else "default"),
            "note": note,
        }

    def _chart_ticker_board_raw(self) -> dict[str, Any]:
        """One public tickers call for chart — same client retries as live."""
        min_vol = 2e6
        try:
            min_vol = float(
                (self._load_board_recommend().get("gates") or {}).get("min_vol") or 2e6
            )
        except Exception:
            pass
        tickers: list[Any] = []
        last_err: Exception | None = None
        # Prefer OkxClient (retries + trust_env flip). Fallback: raw requests both proxy modes.
        try:
            c = self._get_client()
            old_to = getattr(c, "timeout", 30.0)
            try:
                c.timeout = 8.0
                data = c.request(
                    "GET",
                    "/api/v5/market/tickers",
                    {"instType": "SWAP"},
                    auth=False,
                    retries=3,
                )
                tickers = data.get("data") or []
            finally:
                try:
                    c.timeout = old_to
                except Exception:
                    pass
        except Exception as e:
            last_err = e
            import requests

            for trust in (False, True):
                try:
                    sess = requests.Session()
                    sess.trust_env = trust
                    r = sess.get(
                        "https://www.okx.com/api/v5/market/tickers",
                        params={"instType": "SWAP"},
                        timeout=8.0,
                    )
                    r.raise_for_status()
                    data = r.json()
                    if str(data.get("code")) != "0":
                        raise RuntimeError(str(data.get("msg") or data)[:200])
                    tickers = data.get("data") or []
                    last_err = None
                    break
                except Exception as e2:
                    last_err = e2
        if last_err is not None and not tickers:
            log.warning("chart ticker board: %s", last_err)
            return {
                "rets": {},
                "vols": {},
                "px": {},
                "day_open": {},
                "source": "tickers_error",
                "error": str(last_err)[:160],
            }
        rets: dict[str, float] = {}
        vols: dict[str, float] = {}
        px: dict[str, float] = {}
        day_open: dict[str, float] = {}
        for t in tickers:
            inst = str(t.get("instId") or "")
            if not inst.endswith("-USDT-SWAP"):
                continue
            base = inst.split("-")[0]
            if any(x in base for x in ("UP", "DOWN", "BULL", "BEAR", "3L", "3S")):
                continue
            try:
                last = float(t.get("last") or 0)
                open24 = float(t.get("open24h") or t.get("sodUtc0") or 0)
                # BJ calendar day open (UTC+8) — majors 日开涨跌用这个，不是 open24h
                sod8 = float(t.get("sodUtc8") or 0)
                # SWAP volCcy24h is base-coin; USDT ≈ volCcy24h × mid(open24h,last)
                # (last-only understates after dumps — live/BT min_vol mismatch).
                vol_ccy = float(t.get("volCcy24h") or 0)
                if last > 0 and open24 > 0:
                    px_vol = 0.5 * (last + open24)
                elif last > 0:
                    px_vol = last
                else:
                    px_vol = open24
                vol = vol_ccy * px_vol if px_vol > 0 else 0.0
            except Exception:
                continue
            # 「价」门控只要 last；勿因 min_vol 把现价丢掉（冻榜币当前量可能短暂掉线）
            if last > 0:
                px[inst] = last
            if last > 0 and sod8 > 0:
                day_open[inst] = sod8
            if last <= 0 or open24 <= 0:
                continue
            # 图表仍展示未过 min_vol 的币（量门控红），避免 MET 这类擦边直接从榜上消失
            rets[inst] = last / open24 - 1.0
            vols[inst] = vol
        # Sticky fill: missing this poll → reuse last-seen
        with self._lock:
            merged = dict(self._px_last)
            for k, v in px.items():
                if float(v or 0) > 0:
                    merged[k] = float(v)
                    self._px_last[k] = float(v)
            px = merged
            # sticky day_open within BJ day (avoid flicker if sodUtc8 briefly missing)
            from datetime import datetime, timedelta, timezone

            BJ = timezone(timedelta(hours=8))
            day_key = datetime.now(BJ).strftime("%Y-%m-%d")
            if getattr(self, "_day_open_day", "") != day_key:
                self._day_open_last = {}
                self._day_open_day = day_key
            day_merged = dict(getattr(self, "_day_open_last", {}) or {})
            for k, v in day_open.items():
                if float(v or 0) > 0:
                    day_merged[k] = float(v)
                    self._day_open_last[k] = float(v)
            day_open = day_merged
        return {
            "rets": rets,
            "vols": vols,
            "px": px,
            "day_open": day_open,
            "source": "tickers_chart_light",
        }

    def _merge_ticker_px_retry(
        self, px: dict[str, float], need: set[str], *, tries: int = 2
    ) -> dict[str, float]:
        """If freeze/Top candidates lack last, re-fetch tickers immediately and merge."""
        missing = {i for i in need if float(px.get(i) or 0) <= 0}
        if not missing:
            return px
        out = dict(px)
        for attempt in range(max(1, int(tries))):
            board2 = self._chart_ticker_board_raw()
            px2 = board2.get("px") or {}
            for inst in list(missing):
                try:
                    last = float(px2.get(inst) or 0)
                except Exception:
                    last = 0.0
                if last > 0:
                    out[inst] = last
                    missing.discard(inst)
            if not missing:
                break
            if attempt + 1 < tries:
                time.sleep(0.15)
        # Still missing → last-seen cache (may already be in px via _chart_ticker_board_raw)
        with self._lock:
            for inst in list(missing):
                try:
                    last = float(self._px_last.get(inst) or 0)
                except Exception:
                    last = 0.0
                if last > 0:
                    out[inst] = last
                    missing.discard(inst)
        if missing:
            log.info(
                "chart px retry still missing n=%s sample=%s",
                len(missing),
                sorted(missing)[:5],
            )
        return out

    def _chart_majors_day(
        self, px: dict[str, float], day_open: dict[str, float]
    ) -> dict[str, Any]:
        """BTC/ETH/SOL：现价 + BJ 日开涨跌（对齐实盘 day_open，非 24h）。"""
        from datetime import datetime, timedelta, timezone

        BJ = timezone(timedelta(hours=8))
        day = datetime.now(BJ).strftime("%Y-%m-%d")
        specs = (
            ("BTC", "BTC-USDT-SWAP"),
            ("ETH", "ETH-USDT-SWAP"),
            ("SOL", "SOL-USDT-SWAP"),
        )
        out: dict[str, Any] = {}
        for sym, inst in specs:
            last = float(px.get(inst) or 0) or None
            o0 = float(day_open.get(inst) or 0) or None
            ret = None
            if last and o0 and o0 > 0:
                ret = float(last) / float(o0) - 1.0
            out[sym] = {
                "inst": inst,
                "px": last,
                "open": o0,
                "ret": ret,
                "basis": "bj_day",
            }
        # Prefer live trader 1H BJ day-open for BTC/ETH (parity with hedge_day_open)
        try:
            with self._lock:
                traders = list(self._live_traders or [])
            tr = traders[0] if traders else None
            if tr is None and hasattr(self, "_get_board_crush"):
                try:
                    tr = self._get_board_crush()
                except Exception:
                    tr = None
            if tr is not None and hasattr(tr, "_majors_day_rets"):
                _mr = tr._majors_day_rets(day)
                btc_r, eth_r = _mr[0], _mr[1]
                if btc_r is not None:
                    out["BTC"]["ret"] = float(btc_r)
                    out["BTC"]["basis"] = "live_bj1h"
                    try:
                        o = float(getattr(tr.state, "btc_bj_day_open", 0) or 0)
                        if o > 0:
                            out["BTC"]["open"] = o
                    except Exception:
                        pass
                if eth_r is not None:
                    out["ETH"]["ret"] = float(eth_r)
                    out["ETH"]["basis"] = "live_bj1h"
                    try:
                        o = float(getattr(tr.state, "eth_bj_day_open", 0) or 0)
                        if o > 0:
                            out["ETH"]["open"] = o
                    except Exception:
                        pass
        except Exception as e:
            log.debug("chart majors live day-open: %s", e)
        return out

    def _build_board_snapshot_light(self) -> dict[str, Any]:
        """Chart board: live ticker 跌幅榜 + 冻榜 (ticker freeze or 1H open freeze)."""
        from datetime import datetime, timedelta, timezone

        BJ = timezone(timedelta(hours=8))
        now = datetime.now(BJ)
        rec = self._load_board_recommend()
        g = rec.get("gates") or {}
        top_n = max(1, int(rec.get("top_n") or 5))
        min_abs = float(g.get("min_abs_ret") or 0.05)
        # max_abs_ret=0 → 无上限（禁止 `or 0.30` 把 0 吃成 30%）
        if "max_abs_ret" in g and g.get("max_abs_ret") is not None:
            max_abs = float(g.get("max_abs_ret"))
        else:
            max_abs = 0.30
        min_disp = float(g.get("min_disp") or 0.08)
        min_vol = float(g.get("min_vol") or 2e6)
        max_slots = int(rec.get("max_slots") or 8)
        disp_meta = board_display_meta(rec)
        board = self._chart_ticker_board_raw()
        rets = board.get("rets") or {}
        px = dict(board.get("px") or {})
        vols = dict(board.get("vols") or {})
        day_open = dict(board.get("day_open") or {})
        # 冻榜/跌幅候选若缺 last：当场重拉 tickers 补价（避免 ×价 闪一下）
        flow = self._chart_day_flow_state(
            rec, max_slots=max_slots, day_str=now.strftime("%Y-%m-%d")
        )
        show_long = bool(flow.get("show_long_board"))
        active_long = str(flow.get("active_side") or "short") == "long"
        need_px: set[str] = {
            str(inst)
            for inst, _ in sorted(rets.items(), key=lambda x: x[1])[: max(80, top_n * 16)]
        }
        if show_long:
            need_px.update(
                str(inst)
                for inst, _ in sorted(
                    rets.items(), key=lambda x: x[1], reverse=True
                )[: max(80, top_n * 16)]
            )
        fr_early = self._resolve_live_freeze()
        if fr_early and isinstance(fr_early.get("rets"), dict):
            need_px.update(str(k) for k in fr_early["rets"].keys())
        px = self._merge_ticker_px_retry(px, need_px, tries=2)
        if board.get("error") and not rets:
            return {
                "ok": False,
                "error": board.get("error") or "ticker board failed",
                "source": board.get("source") or "tickers_error",
                "ts_bj": now.strftime("%Y-%m-%d %H:%M:%S"),
                "n_elig": 0,
                "dispersion": 0.0,
                "board_gates": {"ok": False},
                "losers": [],
                "frozen_losers": [],
                "ticker_frozen_losers": [],
                "gainers": [],
                "frozen_gainers": [],
                "picks": [],
                "picks_short": [],
                "picks_long": [],
                "pick_insts": [],
                "pick_short_insts": [],
                "pick_long_insts": [],
                "freeze_kind": "",
                "freeze_hour_key": "",
                "freeze_source": "",
                "ticker_freeze_n": 0,
                "ticker_freeze_source": "",
                "trend_dir_enabled": bool(flow.get("trend_dir_enabled")),
                "show_long_board": show_long,
                "active_side": str(flow.get("active_side") or "short"),
                "regime": str(flow.get("regime") or ""),
                "side_jobs": list(flow.get("side_jobs") or []),
                "day_flow_mode": str(flow.get("day_flow_mode") or "off"),
                "day_flow_btc_thr": float(flow.get("day_flow_btc_thr") or 0),
                "day_flow_btc_prior": flow.get("day_flow_btc_prior"),
                "gates": {},
                "low_spec": True,
                "deny_skip_enabled": bool(disp_meta.get("deny_skip_enabled")),
                "deny_n": int(disp_meta.get("deny_n") or 0),
                "deny_bases": list(disp_meta.get("deny_bases") or []),
                "deny_instruments": list(disp_meta.get("deny_instruments") or []),
                "obs_nh": [],
            }
        vals = list(rets.values())
        # board_gates / n_elig：只计过 min_vol 的（和实盘流动性宇宙一致）
        elig_rets = {
            k: float(v)
            for k, v in rets.items()
            if float(vols.get(k) or 0) >= min_vol
        }
        elig_vals = list(elig_rets.values())
        dispersion = (max(elig_vals) - min(elig_vals)) if elig_vals else 0.0
        board_gates = {
            "ok": len(elig_rets) >= 8 and dispersion >= min_disp,
            "elig": {"ok": len(elig_rets) >= 8, "value": len(elig_rets), "need": "≥8"},
            "dispersion": {
                "ok": dispersion >= min_disp,
                "value": dispersion,
                "need": f">={min_disp:.0%}",
            },
        }
        displace_on = bool(disp_meta.get("board_displace_filter"))
        prev_top: list[str] = []
        prev_rets: dict[str, float] = {}

        def _prev_pool_from_rets(
            prev_r: dict[str, float], *, long_board: bool = False
        ) -> list[str]:
            deny_set = set(deny_list_from_recommend(rec).get("instruments") or [])
            min_age_days = _min_list_age_days_from_recommend(rec)
            from .history import inst_too_young, load_inst_list_times

            list_times = load_inst_list_times() if min_age_days > 0 else {}
            now_ms = int(time.time() * 1000)
            out: list[str] = []
            for pinst, prr in sorted(
                prev_r.items(), key=lambda x: x[1], reverse=bool(long_board)
            ):
                if str(pinst) in deny_set:
                    continue
                if inst_too_young(
                    str(pinst),
                    now_ms,
                    min_list_age_days=min_age_days,
                    list_times=list_times,
                ):
                    continue
                try:
                    if abs(float(prr)) >= max_abs:
                        continue
                except Exception:
                    continue
                out.append(str(pinst))
                if len(out) >= top_n:
                    break
            return out

        prev_top_long: list[str] = []
        if displace_on:
            try:
                # Prefer prior-hour *open* freeze on disk (same as live entry).
                # Dry-trader hour_final / 1h_proxy often mis-labels 冻榜 假上榜.
                from .live_board_crush import (
                    HOUR_MS,
                    _bj_hour_key_from_ts,
                    _bj_hour_open_ms,
                    _load_entry_freeze_disk,
                )

                _hk, hour_ts = _bj_hour_open_ms()
                prev_key = _bj_hour_key_from_ts(int(hour_ts) - HOUR_MS)
                want_kind = (
                    "1h"
                    if bool(
                        _rec_board_rank_1h(rec)
                    )
                    else "ticker"
                )
                disk_prev = _load_entry_freeze_disk(prev_key, want_kind)
                if disk_prev and disk_prev.get("rets"):
                    prev_rets = {
                        str(k): float(v)
                        for k, v in dict(disk_prev.get("rets") or {}).items()
                    }
                    prev_top = _prev_pool_from_rets(prev_rets, long_board=False)
                    prev_top_long = _prev_pool_from_rets(prev_rets, long_board=True)
                else:
                    trader = self._get_board_crush()
                    board_like = {"rets": rets, "vols": vols, "px": px}
                    prev_top, prev_rets, _, _snap = trader._prepare_displace(
                        board_like, long_board=False
                    )
                    if prev_rets:
                        prev_top = _prev_pool_from_rets(prev_rets, long_board=False)
                        prev_top_long = _prev_pool_from_rets(
                            prev_rets, long_board=True
                        )
            except Exception as e:
                log.warning("chart displace prev: %s", e)
        losers, picks = self._board_loser_rows(
            rets,
            vols=vols,
            px=px,
            top_n=top_n,
            min_abs=min_abs,
            max_abs=max_abs,
            min_vol=min_vol,
            board_ok=bool(board_gates.get("ok")),
            displace_on=displace_on,
            prev_top=prev_top,
            prev_rets=prev_rets,
            long_board=False,
        )
        gainers: list[dict[str, Any]] = []
        picks_long: list[dict[str, Any]] = []
        if show_long:
            gainers, picks_long = self._board_loser_rows(
                rets,
                vols=vols,
                px=px,
                top_n=top_n,
                min_abs=min_abs,
                max_abs=max_abs,
                min_vol=min_vol,
                board_ok=bool(board_gates.get("ok")),
                displace_on=displace_on,
                prev_top=prev_top_long,
                prev_rets=prev_rets,
                long_board=True,
            )

        freeze = self._resolve_live_freeze()
        freeze_kind = ""
        freeze_hour = ""
        freeze_source = ""
        frozen_losers: list[dict[str, Any]] = []
        frozen_picks: list[dict[str, Any]] = []
        frozen_gainers: list[dict[str, Any]] = []
        frozen_picks_long: list[dict[str, Any]] = []
        rank_1h = _rec_board_rank_1h(rec)
        if freeze and freeze.get("rets"):
            freeze_kind = str(freeze.get("kind") or "")
            freeze_hour = str(freeze.get("hour_key") or "")
            freeze_source = str(freeze.get("source") or "")
            # 1H entry mode: only show real 1H freeze — no ticker provisional.
            if freeze_kind != "1h" and rank_1h:
                freeze = None
                freeze_kind = ""
                freeze_hour = ""
                freeze_source = ""
                frozen_losers = []
                frozen_picks = []
                frozen_gainers = []
                frozen_picks_long = []
            else:
                frets = {str(k): float(v) for k, v in dict(freeze.get("rets") or {}).items()}
                fvols = {str(k): float(v) for k, v in dict(freeze.get("vols") or {}).items()}
                # 冻榜价：1H=整点开盘；ticker=冻安装时 last。禁止回落现价（否则图表一直在变）。
                fpx = {
                    str(k): float(v)
                    for k, v in dict(freeze.get("px") or {}).items()
                    if float(v or 0) > 0
                }
                if not fpx and freeze_kind == "1h":
                    try:
                        from .live_board_crush import (
                            _bj_hour_open_ms,
                            _ensure_entry_freeze_px,
                        )

                        _hk, _hts = _bj_hour_open_ms()
                        fr_mut = dict(freeze)
                        fpx = _ensure_entry_freeze_px(
                            fr_mut,
                            hour_key=str(freeze_hour or _hk),
                            hour_ts=int(_hts),
                            kind="1h",
                        )
                        if fpx:
                            freeze = fr_mut
                    except Exception:
                        fpx = {}
                # Still empty → leave blank (0) rather than live last.
                fvals = list(frets.values())
                fdisp = (max(fvals) - min(fvals)) if fvals else 0.0
                freeze_ok = len(frets) >= 8 and fdisp >= min_disp
                frozen_losers, frozen_picks = self._board_loser_rows(
                    frets,
                    vols=fvols,
                    px=fpx,
                    top_n=top_n,
                    min_abs=min_abs,
                    max_abs=max_abs,
                    min_vol=min_vol,
                    board_ok=freeze_ok,
                    displace_on=displace_on,
                    prev_top=prev_top,
                    prev_rets=prev_rets,
                    long_board=False,
                )
                if show_long:
                    frozen_gainers, frozen_picks_long = self._board_loser_rows(
                        frets,
                        vols=fvols,
                        px=fpx,
                        top_n=top_n,
                        min_abs=min_abs,
                        max_abs=max_abs,
                        min_vol=min_vol,
                        board_ok=freeze_ok,
                        displace_on=displace_on,
                        prev_top=prev_top_long,
                        prev_rets=prev_rets,
                        long_board=True,
                    )
                # 冻榜「价」= 冻价；另挂 live last 给图表「现价」列
                live_last = {
                    str(k): float(v)
                    for k, v in dict(px or {}).items()
                    if float(v or 0) > 0
                }
                for row in list(frozen_losers) + list(frozen_gainers):
                    if not isinstance(row, dict):
                        continue
                    inst = str(row.get("inst") or "")
                    lv = live_last.get(inst)
                    row["live_px"] = lv
                    row["last"] = lv
                # 冻榜列只展示开仓冻；实时跌幅在右侧即时榜，勿再并入未冻近榜行

        # 打板：可开/可多按 bj01 定边+跳头+turn/swing 标注（禁止双侧同时亮）
        bj01_note = ""
        if bool(disp_meta.get("bj01_rev_entry")) and freeze and freeze.get("rets"):
            short_picks, long_picks_out, bj_side, bj01_note = (
                self._annotate_bj01_freeze_openable(
                    rec=rec,
                    freeze=freeze,
                    frozen_losers=frozen_losers,
                    frozen_gainers=frozen_gainers,
                )
            )
            if bj_side == "long":
                active_long = True
            elif bj_side == "short":
                active_long = False
            if bj01_note:
                flow = dict(flow)
                flow["regime"] = (
                    f"{flow.get('regime') or '打板'}·{bj01_note}"
                    if bj01_note
                    and not str(flow.get("regime") or "").endswith(bj01_note)
                    else flow.get("regime")
                )

        # No provisional ticker board (1H not ready → empty until 1H freeze exists).
        ticker_frozen_losers: list[dict[str, Any]] = []
        ticker_frozen_picks: list[dict[str, Any]] = []
        ticker_freeze_n = 0
        ticker_freeze_source = ""

        pick_insts = [p["inst"] for p in picks]
        short_picks = frozen_picks or picks
        long_picks_out = frozen_picks_long or picks_long
        if bool(disp_meta.get("bj01_rev_entry")):
            # 只认 annotate 后仍 openable 的冻榜行（定边+跳头+turn）
            short_picks = [
                {
                    "inst": r["inst"],
                    "px": r.get("px"),
                    "ret": r.get("ret"),
                    "pass": True,
                    "openable": True,
                    "side": "short",
                }
                for r in frozen_losers
                if isinstance(r, dict) and r.get("openable")
            ]
            long_picks_out = [
                {
                    "inst": r["inst"],
                    "px": r.get("px"),
                    "ret": r.get("ret"),
                    "pass": True,
                    "openable": True,
                    "side": "long",
                }
                for r in frozen_gainers
                if isinstance(r, dict) and r.get("openable")
            ]
        if active_long:
            entry_picks = long_picks_out
        else:
            entry_picks = short_picks
        majors = self._chart_majors_day(px, day_open)
        return {
            "ok": True,
            "ts_bj": now.strftime("%Y-%m-%d %H:%M:%S"),
            "source": board.get("source") or "tickers_chart_light",
            "n_elig": len(elig_rets),
            "dispersion": dispersion,
            "btc_ret": (majors.get("BTC") or {}).get("ret"),
            "obs_nh": [],
            "eth_ret": (majors.get("ETH") or {}).get("ret"),
            "sol_ret": (majors.get("SOL") or {}).get("ret"),
            "majors": majors,
            "board_gates": board_gates,
            "losers": losers,
            "frozen_losers": frozen_losers,
            "ticker_frozen_losers": ticker_frozen_losers,
            "gainers": gainers,
            "frozen_gainers": frozen_gainers,
            "picks": entry_picks,
            "picks_short": short_picks,
            "picks_long": long_picks_out,
            "pick_insts": [p["inst"] for p in entry_picks],
            "pick_short_insts": [p["inst"] for p in short_picks],
            "pick_long_insts": [p["inst"] for p in long_picks_out],
            "ticker_pick_insts": pick_insts,
            "ticker_freeze_pick_insts": [p["inst"] for p in ticker_frozen_picks],
            "freeze_kind": freeze_kind,
            "freeze_hour_key": freeze_hour,
            "freeze_source": freeze_source,
            "freeze_n": len((freeze or {}).get("rets") or {}) if freeze else 0,
            "ticker_freeze_n": ticker_freeze_n,
            "ticker_freeze_source": ticker_freeze_source,
            "trend_dir_enabled": bool(flow.get("trend_dir_enabled")),
            "show_long_board": show_long,
            "active_side": "long" if active_long else "short",
            "regime": str(flow.get("regime") or ""),
            "bj01_rev_entry": bool(disp_meta.get("bj01_rev_entry")),
            "bj01_note": bj01_note if bool(disp_meta.get("bj01_rev_entry")) else "",
            "side_jobs": list(flow.get("side_jobs") or []),
            "day_flow_mode": str(flow.get("day_flow_mode") or "off"),
            "day_flow_btc_thr": float(flow.get("day_flow_btc_thr") or 0),
            "day_flow_btc_prior": flow.get("day_flow_btc_prior"),
            "low_spec": True,
            "deny_skip_enabled": bool(disp_meta.get("deny_skip_enabled")),
            "deny_n": int(disp_meta.get("deny_n") or 0),
            "deny_bases": list(disp_meta.get("deny_bases") or []),
            "deny_instruments": list(disp_meta.get("deny_instruments") or []),
            "gates": {
                "top_n": top_n,
                "min_disp": min_disp,
                "min_vol": min_vol,
                "min_abs_ret": min_abs,
                "max_abs_ret": max_abs,
            },
        }

    def _build_board_snapshot(self) -> dict[str, Any]:
        """Chart board: always light ticker path (live process owns 1H rank)."""
        return self._build_board_snapshot_light()

    def _refresh_board_bg(self) -> None:
        with self._lock:
            if self._board_refreshing:
                return
            self._board_refreshing = True
        try:
            out = self._build_board_snapshot()
            with self._lock:
                self._board_cache = (time.time(), out)
        except Exception as e:
            log.warning("bg board refresh: %s", e)
            err = {
                "ok": False,
                "error": str(e)[:200],
                "source": "board_refresh_error",
                "n_elig": 0,
                "dispersion": 0.0,
                "board_gates": {"ok": False},
                "losers": [],
                "gainers": [],
                "picks": [],
                "picks_short": [],
                "picks_long": [],
                "pick_insts": [],
                "pick_short_insts": [],
                "pick_long_insts": [],
                "trend_dir_enabled": False,
                "regime": "",
                "side_jobs": [],
                "gates": {},
            }
            with self._lock:
                self._board_cache = (time.time(), err)
        finally:
            with self._lock:
                self._board_refreshing = False

    def _board_loop(self) -> None:
        from .runtime_limits import chart_board_interval_sec

        while not self._bg_stop.wait(float(chart_board_interval_sec())):
            try:
                self._refresh_board_bg()
            except Exception as e:
                log.warning("board loop: %s", e)

    def _watch_candle_loop(self) -> None:
        """Keep the selected chart tip warm so UI polls stay instant."""
        from .runtime_limits import chart_candle_interval_sec

        while not self._bg_stop.wait(float(chart_candle_interval_sec())):
            with self._lock:
                inst = self._watch_inst or "BTC-USDT-SWAP"
            try:
                self._fetch_candles(inst, "1H", 200, refresh_tip=True)
            except Exception as e:
                log.warning("watch candle loop: %s", e)

    def api_board(self, account_id: str = "") -> dict[str, Any]:
        """Live board snapshot; never block the UI on cold OKX/disk scans.

        Market ranks are shared; A/C account overlays day_flow / show_long / picks side.
        """
        from datetime import datetime, timedelta, timezone
        from .runtime_limits import chart_board_refresh_age_sec

        now_m = time.time()
        refresh_age = float(chart_board_refresh_age_sec())
        with self._lock:
            hit = self._board_cache
            refreshing = self._board_refreshing
            if hit and hit[1].get("ok"):
                age = now_m - hit[0]
                out = dict(hit[1])
                if age > refresh_age:
                    out["stale"] = age > refresh_age * 2.5
                    if not refreshing:
                        threading.Thread(
                            target=self._refresh_board_bg,
                            daemon=True,
                            name="board-refresh",
                        ).start()
                return self._board_overlay_account(out, account_id)
            # Prefer showing last error over eternal loading spinner.
            if hit and hit[1].get("ok") is False and hit[1].get("error"):
                out = dict(hit[1])
                if not refreshing:
                    threading.Thread(
                        target=self._refresh_board_bg,
                        daemon=True,
                        name="board-retry",
                    ).start()
                return self._board_overlay_account(out, account_id)
            if not refreshing:
                threading.Thread(
                    target=self._refresh_board_bg,
                    daemon=True,
                    name="board-warm-api",
                ).start()
        loading = {
            "ok": True,
            "loading": True,
            "ts_bj": "",
            "source": "loading",
            "n_elig": 0,
            "dispersion": 0.0,
            "board_gates": {"ok": False},
            "losers": [],
            "gainers": [],
            "picks": [],
            "picks_short": [],
            "picks_long": [],
            "pick_insts": [],
            "pick_short_insts": [],
            "pick_long_insts": [],
            "trend_dir_enabled": False,
            "regime": "",
            "side_jobs": [],
            "gates": {},
            "note": "榜单后台加载中…",
        }
        return self._board_overlay_account(loading, account_id)

    def _board_overlay_account(
        self, board: dict[str, Any], account_id: str = ""
    ) -> dict[str, Any]:
        """Stamp A/C book labels + day_flow onto shared market board."""
        out = dict(board or {})
        aid = _normalize_account_id(account_id)
        accounts = list_chart_accounts()
        if not account_id and accounts:
            aid = str(accounts[0].get("id") or aid)
        book = infer_book_from_account(aid)
        env = _load_env_map("" if aid == "default" else aid)
        bb = str(env.get("BOARD_BOOK") or "").strip().upper()
        if bb in BOOK_STAR:
            book = bb
        star_info = BOOK_STAR.get(book, {})
        out["account"] = aid
        out["book"] = book or "other"
        out["book_label"] = star_info.get("label") or (
            "其它" if not book else book
        )
        out["star"] = star_info.get("star") or ""
        try:
            from datetime import datetime, timedelta, timezone

            BJ = timezone(timedelta(hours=8))
            day_str = datetime.now(BJ).strftime("%Y-%m-%d")
            rec = self._load_board_recommend(aid)
            max_slots = int(rec.get("max_slots") or 8)
            flow = self._chart_day_flow_state(
                rec, max_slots=max_slots, day_str=day_str
            )
            # Prefer that account's persisted hedge side when present
            state_dir = _state_dir_for_account(aid)
            hedge_side = ""
            for name in (
                "live_board_crush_state.json",
                "live_board_crush_dry_state.json",
                "live_board_crush_latest.json",
                "live_board_crush_dry_latest.json",
            ):
                pth = state_dir / name
                if not pth.exists():
                    continue
                try:
                    st = json.loads(pth.read_text(encoding="utf-8"))
                    hedge_side = str(
                        st.get("hedge_flow_side")
                        or (st.get("latest") or {}).get("hedge_flow_side")
                        or ""
                    ).strip().lower()
                    if hedge_side in {"long", "short"}:
                        break
                except Exception:
                    continue
            show_long = bool(flow.get("show_long_board"))
            active = str(flow.get("active_side") or "short")
            if hedge_side in {"long", "short"}:
                active = hedge_side
                mode = str(flow.get("day_flow_mode") or "")
                if mode in {"hedge_day_open", "hedge_day_open_prior"}:
                    thr = float(flow.get("day_flow_btc_thr") or 0)
                    thr_pct = int(round(thr * 1000)) / 10.0
                    side_cn = "多" if active == "long" else "空"
                    flow = dict(flow)
                    flow["regime"] = f"日开对冲·现{side_cn}(±{thr_pct:g}%)"
                    show_long = True
            out["show_long_board"] = show_long
            out["active_side"] = active
            out["regime"] = str(flow.get("regime") or out.get("regime") or "")
            out["side_jobs"] = list(flow.get("side_jobs") or [])
            out["day_flow_mode"] = str(flow.get("day_flow_mode") or "off")
            out["day_flow_btc_thr"] = float(flow.get("day_flow_btc_thr") or 0)
            out["day_flow_btc_prior"] = flow.get("day_flow_btc_prior")
            out["trend_dir_enabled"] = bool(flow.get("trend_dir_enabled"))
            # Re-point entry picks to active side from shared short/long lists
            short_picks = list(out.get("picks_short") or [])
            long_picks = list(out.get("picks_long") or [])
            entry = long_picks if active == "long" else short_picks
            if entry:
                out["picks"] = entry
                out["pick_insts"] = [
                    p["inst"] if isinstance(p, dict) else p for p in entry
                ]
                if active == "long":
                    out["pick_long_insts"] = out["pick_insts"]
                else:
                    out["pick_short_insts"] = out["pick_insts"]
        except Exception as e:
            log.warning("board account overlay: %s", e)
        return out

    def api_live_board(self, account_id: str = "") -> dict[str, Any]:
        """Read live_board_crush state/latest + entry status (no-window or BJ window)."""
        from datetime import datetime, timedelta, timezone

        aid = _normalize_account_id(account_id)
        env = _load_env_map("" if aid == "default" else aid)
        state_dir = _state_dir_for_account(aid)

        BJ = timezone(timedelta(hours=8))
        now = datetime.now(BJ)
        rec = self._load_board_recommend(aid)
        book = infer_book_from_account(aid)
        bb = str(env.get("BOARD_BOOK") or "").strip().upper()
        if bb in BOOK_STAR:
            book = bb
        star_info = BOOK_STAR.get(book, {})
        g = rec.get("gates") or {}
        hours = tuple(int(h) for h in (g.get("bj_hour_allow") or [0, 1]))

        def next_bj_window(dt: datetime) -> tuple[str, bool]:
            for add in range(0, 36):
                cand = dt.replace(minute=0, second=0, microsecond=0) + timedelta(hours=add)
                if add == 0 and (dt.minute * 60 + dt.second) > 8 * 60:
                    continue
                if cand.hour in hours:
                    if add == 0 and dt.hour in hours and (dt.minute * 60 + dt.second) <= 8 * 60:
                        left = 8 * 60 - (dt.minute * 60 + dt.second)
                        return f"进行中 剩余{left // 60}分{left % 60}秒", True
                    delta = int((cand - dt).total_seconds())
                    if delta < 0:
                        continue
                    h, rem = divmod(delta, 3600)
                    m, s = divmod(rem, 60)
                    return f"{cand.strftime('%m-%d %H:%M')} (还有{h}h{m:02d}m)", False
            return "—", False

        nxt, in_win = next_bj_window(now)
        latest: dict[str, Any] = {}
        state: dict[str, Any] = {}
        latest_path = ""
        state_path = ""
        for name in (
            "live_board_crush_latest.json",
            "live_board_crush_dry_latest.json",
        ):
            pth = state_dir / name
            if pth.exists():
                try:
                    latest = json.loads(pth.read_text(encoding="utf-8"))
                    latest_path = str(pth)
                    break
                except Exception:
                    pass
        for name in (
            "live_board_crush_state.json",
            "live_board_crush_dry_state.json",
        ):
            pth = state_dir / name
            if pth.exists():
                try:
                    state = json.loads(pth.read_text(encoding="utf-8"))
                    state_path = str(pth)
                    break
                except Exception:
                    pass
        strategy_legs = list(
            state.get("open_legs") or latest.get("opened") or latest.get("legs") or []
        )

        def _norm_side(raw: Any) -> str:
            s = str(raw or "").strip().lower()
            return "long" if s == "long" else "short"

        for leg in strategy_legs:
            if not isinstance(leg, dict):
                continue
            if not leg.get("side") and leg.get("posSide"):
                leg["side"] = _norm_side(leg.get("posSide"))
            elif not leg.get("side"):
                leg["side"] = "short"

        account_legs: list[dict[str, Any]] = []
        equity = latest.get("equity")
        key_hint = _key_hint(env)
        legs_source = "local_state"
        try:
            from concurrent.futures import ThreadPoolExecutor

            with ThreadPoolExecutor(max_workers=1) as pool:
                fut = pool.submit(self.api_account, aid)
                try:
                    acc = fut.result(timeout=6.0)
                except Exception as e:
                    log.warning("api_live_board account timeout/fail %s: %s", aid, e)
                    acc = {"ok": False}
            if acc.get("ok"):
                if acc.get("totalEq") is not None:
                    try:
                        equity = float(acc["totalEq"])
                    except Exception:
                        pass
                by_key: dict[tuple[str, str], dict[str, Any]] = {}
                for x in strategy_legs:
                    inst = str(x.get("inst_id") or "")
                    if not inst:
                        continue
                    by_key[(inst, _norm_side(x.get("side") or x.get("posSide")))] = x
                for pos in acc.get("positions") or []:
                    inst = str(pos.get("instId") or "")
                    if not inst:
                        continue
                    ps = _norm_side(pos.get("posSide"))
                    if not str(pos.get("posSide") or "").strip():
                        try:
                            raw_pos = float(pos.get("pos") or 0)
                            ps = "long" if raw_pos > 0 else "short"
                        except Exception:
                            ps = "short"
                    avg = float(pos.get("avgPx") or 0) or None
                    matched = by_key.get((inst, ps)) or {}
                    mgn = None
                    for key in ("margin", "imr"):
                        raw = pos.get(key)
                        if raw in (None, ""):
                            continue
                        try:
                            mgn = float(raw)
                            if mgn > 0:
                                break
                        except Exception:
                            continue
                    # Fallback: notional / lever
                    if mgn is None or mgn <= 0:
                        try:
                            notion = float(pos.get("notionalUsd") or 0)
                            lev = float(pos.get("lever") or matched.get("lever") or 0)
                            if notion > 0 and lev > 0:
                                mgn = notion / lev
                        except Exception:
                            mgn = None
                    upl_v = None
                    try:
                        if pos.get("upl") not in (None, ""):
                            upl_v = float(pos.get("upl"))
                    except Exception:
                        upl_v = pos.get("upl")
                    upl_ratio = None
                    try:
                        if pos.get("uplRatio") not in (None, ""):
                            upl_ratio = float(pos.get("uplRatio"))
                    except Exception:
                        upl_ratio = None
                    account_legs.append(
                        {
                            "inst_id": inst,
                            "side": ps,
                            "posSide": pos.get("posSide") or ps,
                            "entry": avg if avg else matched.get("entry"),
                            "sl": matched.get("sl"),
                            "tp": matched.get("tp"),
                            "sz": pos.get("pos"),
                            "upl": upl_v,
                            "uplRatio": upl_ratio,
                            "lever": pos.get("lever"),
                            "margin": mgn,
                            "notionalUsd": pos.get("notionalUsd"),
                            "markPx": pos.get("markPx"),
                            "source": "okx",
                        }
                    )
                legs_source = "okx_account"
        except Exception as e:
            log.warning("api_live_board account=%s: %s", aid, e)

        open_legs = account_legs if legs_source == "okx_account" else strategy_legs
        margin_total = 0.0
        upl_total = 0.0
        upl_n = 0
        for leg in open_legs:
            try:
                m = float(leg.get("margin") or 0)
                if m > 0:
                    margin_total += m
            except Exception:
                pass
            try:
                if leg.get("upl") not in (None, ""):
                    upl_total += float(leg.get("upl"))
                    upl_n += 1
            except Exception:
                pass
        n_long = sum(
            1
            for leg in open_legs
            if _norm_side(leg.get("side") or leg.get("posSide")) == "long"
        )
        n_short = max(0, len(open_legs) - n_long)
        disp = board_display_meta(rec)
        live_slots = latest.get("max_slots") or state.get("max_slots")
        try:
            max_slots = int(live_slots) if live_slots is not None else int(disp["max_slots"])
        except (TypeError, ValueError):
            max_slots = int(disp["max_slots"])
        open_n = len(open_legs)
        if open_n <= 0:
            try:
                open_n = int(latest.get("open_legs") or 0)
            except (TypeError, ValueError):
                open_n = 0
        free_slots = max(0, max_slots - open_n)
        no_window = bool(disp.get("no_entry_window") or disp.get("anytime_board"))
        entry_label = "补位" if no_window else "下一开窗"
        try:
            block_last = int(
                disp.get("entry_block_last_sec")
                if disp.get("entry_block_last_sec") is not None
                else 0
            )
        except Exception:
            block_last = 0
        elapsed = int(now.minute) * 60 + int(now.second)
        in_block_last = bool(block_last > 0 and elapsed >= (3600 - block_last))
        if no_window:
            if bool(latest.get("consec_sl_cool_blocked")):
                nxt = "连损冷静 · 暂停进场"
                in_win = False
            elif bool(latest.get("loss_streak_blocked")):
                nxt = "连亏日冷静 · 暂停进场"
                in_win = False
            elif bool(latest.get("cool_blocked")):
                nxt = "past5冷静 · 跳过进场"
                in_win = False
            elif in_block_last:
                bm = max(1, int(round(block_last / 60.0)))
                start_m = 60 - bm
                nxt = f":{start_m:02d}–:59停开 · 持仓照管"
                in_win = False
            elif str(latest.get("action") or "") == "wait_freeze" or str(
                latest.get("reason") or ""
            ).startswith(("wait_1h", "no_hour_freeze", "startup_wait")):
                nxt = "等冻榜 · 暂不开仓"
                in_win = False
            elif free_slots > 0:
                nxt = f"无窗 · 空位 {free_slots}/{max_slots} · 30s轮询"
                in_win = True
            else:
                if float(disp.get("trail_arm") or 0) > 0:
                    nxt = f"无窗 · {max_slots}仓满 · 出场后补"
                else:
                    nxt = f"无窗 · {max_slots}仓满 · TP/SL后补"
                in_win = False
        return {
            "ok": True,
            "account": aid,
            "book": book or "other",
            "book_label": star_info.get("label")
            or ("其它" if not book else book),
            "star": star_info.get("star") or str(rec.get("name") or ""),
            "ts_bj": now.strftime("%Y-%m-%d %H:%M:%S"),
            "next_window": nxt,
            "entry_status": nxt,
            "entry_label": entry_label,
            "no_entry_window": no_window,
            "anytime_board": bool(disp.get("anytime_board")),
            "free_slots": free_slots,
            "in_entry_window": in_win,
            "can_enter": in_win,
            "max_slots": max_slots,
            "consec_sl_cool_blocked": bool(latest.get("consec_sl_cool_blocked")),
            "loss_streak_blocked": bool(latest.get("loss_streak_blocked")),
            "cool_blocked": bool(latest.get("cool_blocked")),
            "subtitle": disp["subtitle"],
            "day_flow_mode": str(disp.get("day_flow_mode") or "off"),
            "day_flow_btc_thr": float(disp.get("day_flow_btc_thr") or 0),
            "trail_arm": float(disp.get("trail_arm") or 0),
            "trail_gap": float(disp.get("trail_gap") or 0),
            "tp_kind": str(disp.get("tp_kind") or "tp"),
            "tp_label": str(disp.get("tp_label") or ""),
            "trend_dir_enabled": bool(
                latest.get("trend_dir_enabled")
                if latest.get("trend_dir_enabled") is not None
                else disp.get("trend_dir_enabled")
            ),
            "deny_skip_enabled": bool(disp.get("deny_skip_enabled")),
            "deny_n": int(disp.get("deny_n") or 0),
            "deny_bases": list(disp.get("deny_bases") or []),
            "deny_instruments": list(disp.get("deny_instruments") or []),
            "deny_file": str(disp.get("deny_file") or ""),
            "regime": latest.get("regime") or state.get("last_regime") or "",
            "hedge_flow_side": (
                latest.get("hedge_flow_side")
                or state.get("hedge_flow_side")
                or ""
            ),
            "loss_day_streak": latest.get("loss_day_streak", state.get("loss_day_streak")),
            "day_sl_count": latest.get("day_sl_count", state.get("day_sl_count")),
            "soft_armed": bool(latest.get("soft_armed")),
            "latest": latest,
            "action": latest.get("action") or state.get("last_action"),
            "equity": equity,
            "open_legs": open_legs,
            "n_long": n_long,
            "n_short": n_short,
            "strategy_legs": strategy_legs,
            "legs_source": legs_source,
            "margin_total": round(margin_total, 4) if margin_total > 0 else None,
            "upl_total": round(upl_total, 4) if upl_n > 0 else None,
            "state_path": state_path,
            "latest_path": latest_path,
            "data_root": str(_root()),
            "port": self.port,
            "key_hint": key_hint,
            "last_session_key": state.get("last_session_key"),
            "last_error": state.get("last_error"),
            "confirm_live": (env.get("CONFIRM_LIVE") or "no").strip().lower(),
        }

    def api_candles(self, inst_id: str, bar: str, limit: int) -> dict[str, Any]:
        rows = self._fetch_candles(inst_id, bar, limit)
        candles = _rows_to_chart(rows)
        return {
            "instId": inst_id,
            "bar": bar,
            "candles": candles,
            "n": len(candles),
            "ts": int(time.time()),
        }

    def api_box(
        self, inst_id: str, bar: str, limit: int = 800, version: str = "v1"
    ) -> dict[str, Any]:
        rec = _load_recommend().get("params") or {}
        lookback = int(rec.get("lookback") or 24)
        min_lookback = int(rec.get("min_lookback") or max(8, lookback // 2))
        max_width = float(rec.get("max_width_pct") or 2.5)
        max_atr = float(rec.get("max_atr_ratio") or 0.95)
        step = float(rec.get("step") or 1.0)
        tp = float(rec.get("take_profit") or 10.0)
        max_er = float(rec.get("max_er") or 0.45)
        min_mid_crosses = int(rec.get("min_mid_crosses") or 2)
        max_width_abs = float(rec.get("max_width") or 50.0)
        edge_frac = float(rec.get("edge_frac") or 0.35)
        min_box_width = float(rec.get("min_box_width") or 15.0)
        ver = (version or "v2").lower().strip()

        rows = self._fetch_candles(inst_id, bar, max(limit, lookback + 80))
        if ver == "mtf":
            boxes = scan_boxes_mtf(
                rows,
                htf_level_tol=float(rec.get("mtf_htf_level_tol") or 16.0),
                htf_min_tests=int(rec.get("mtf_htf_min_tests") or 2),
                htf_max_er=float(rec.get("mtf_htf_max_er") or 0.55),
                htf_max_width_pct=float(rec.get("mtf_htf_max_width_pct") or 2.5),
                htf_max_width=float(rec.get("mtf_htf_max_width") or 90.0),
                htf_require_reject=True,
                htf_min_reject=1,
                htf_min_edge_buf=0.10,
                ltf_refine=bool(rec.get("mtf_ltf_refine", False)),
                ltf_min_edge_buf=float(rec.get("v2_min_edge_buf") or 0.18),
                ltf_require_reject=bool(rec.get("v2_require_reject", True)),
            )
            edge_frac = float(rec.get("mtf_edge_frac") or rec.get("edge_frac") or 0.25)
        elif ver in ("channel", "chan", "up_channel"):
            kinds = tuple(
                k.strip()
                for k in str(rec.get("channel_kinds") or "up").split(",")
                if k.strip() in ("up", "down")
            ) or ("up",)
            boxes = scan_boxes_channel(
                rows,
                kinds=kinds,
                min_width=max(12.0, min_box_width * 0.6),
                max_width=max(max_width_abs, 70.0),
            )
        elif ver == "v2":
            boxes = scan_boxes_v2(
                rows,
                max_width_pct=max_width,
                max_width=max_width_abs,
                max_er=float(rec.get("v2_max_er") or 0.40),
                level_tol=float(rec.get("v2_level_tol") or 8.0),
                min_tests_each=int(rec.get("v2_min_tests") or 2),
                break_buffer_pct=0.02,
                min_box_bars=8,
                require_reject=bool(rec.get("v2_require_reject", True)),
                min_reject_each=int(rec.get("v2_min_reject") or 1),
                observe_bars=int(rec.get("v2_observe_bars") or 0),
                min_edge_buf=float(rec.get("v2_min_edge_buf") or 0.18),
                max_box_atr_ratio=float(rec.get("v2_max_box_atr_ratio") or 99.0),
                max_recent_range_frac=float(rec.get("v2_max_recent_range_frac") or 99.0),
            )
        else:
            boxes = scan_boxes(
                rows,
                lookback=lookback,
                min_lookback=min_lookback,
                max_width_pct=max_width,
                max_atr_ratio=max_atr,
                break_buffer_pct=0.02,
                min_box_bars=8,
                cooldown_bars=4,
                max_er=max_er,
                min_mid_crosses=min_mid_crosses,
                max_width=max_width_abs,
            )
        bias = str(rec.get("box_bias") or "none")
        boxes = apply_box_bias(rows, boxes, bias)
        if min_box_width > 0 and ver != "channel":
            boxes = [b for b in boxes if b.width >= min_box_width]
        boxes = prune_overlapping_boxes(boxes)

        overlay_on = bool(rec.get("overlay_enabled", True))
        sma_n = int(rec.get("sma_n") or 48)
        min_slope = float(rec.get("min_slope") or 0.01)
        trend_entry_frac = float(rec.get("trend_entry_frac") or 0.25)
        trend_tp_frac = float(rec.get("trend_tp_frac") or 0.55)
        trend_scale = float(rec.get("trend_scale") or 0.5)
        rail_buffer = float(rec.get("rail_buffer") or 1.0)

        # Ascending/descending channels (true sloping "趋势通道") — shown alongside flat boxes on v2
        channel_boxes: list[Any] = []
        if ver in ("v2", "v1", "mtf"):
            try:
                channel_boxes = scan_boxes_channel(
                    rows,
                    kinds=("up", "down"),
                    min_width=max(12.0, min_box_width * 0.6),
                    max_width=max(max_width_abs, 90.0),
                    max_slope=1.0,
                    min_pivots_each=2,
                    min_box_bars=10,
                    max_fit_rms=10.0,
                )
            except Exception:
                channel_boxes = []
            channel_boxes = prune_overlapping_boxes(channel_boxes)
            # don't paint a channel that sits on top of an existing flat box span
            flats = boxes
            channel_boxes = [
                c
                for c in channel_boxes
                if not any(
                    min(c.end_i, f.end_i) - max(c.start_i, f.start_i) >= 4 for f in flats
                )
            ]

        def _pack(b: Any, *, box_type: str, trend: str = "") -> dict[str, Any]:
            t0 = int(rows[b.start_i][0]) // 1000 if b.start_i < len(rows) else 0
            end_i = min(b.end_i, len(rows) - 1)
            t1 = int(rows[end_i][0]) // 1000 if end_i >= 0 else t0
            d = {
                **b.to_dict(),
                "time_start": t0,
                "time_end": t1,
                "box_type": box_type,
                "trend": trend,
            }
            # sample sloping rails for chart trapezoid
            if abs(float(getattr(b, "slope_low", 0) or 0)) > 1e-12 or abs(
                float(getattr(b, "slope_high", 0) or 0)
            ) > 1e-12:
                lo0, hi0 = b.bounds_at(b.start_i)
                lo1, hi1 = b.bounds_at(end_i)
                d["rail_start"] = [round(lo0, 1), round(hi0, 1)]
                d["rail_end"] = [round(lo1, 1), round(hi1, 1)]
            return d

        chart_boxes = []
        n_trend = 0
        for b in boxes[-24:]:
            trend = ""
            if overlay_on and ver in ("v2", "v1", "mtf"):
                trend = trend_of_box(rows, b, sma_n=sma_n, min_slope=min_slope) or ""
            if trend:
                n_trend += 1
            chart_boxes.append(_pack(b, box_type="flat", trend=trend))

        chart_channels = []
        for b in channel_boxes[-16:]:
            tr = b.kind if b.kind in ("up", "down") else ""
            chart_channels.append(_pack(b, box_type="channel", trend=tr))

        # impulse overlay removed (was mislabeled as non-channel); use structure kinds instead
        impulses: list[dict[str, Any]] = []

        active = None
        plan = None
        trend_plan_out = None
        active_trend = ""
        for b in reversed(boxes):
            if not b.broken:
                active = b
                break
        last = boxes[-1] if boxes else None
        status = "flat"
        if active is not None:
            status = "in_box"
            plan = dense_ladder_plan(active, step=step, take_profit=tp, edge_frac=edge_frac)
            if overlay_on and ver in ("v2", "v1", "mtf"):
                active_trend = trend_of_box(rows, active, sma_n=sma_n, min_slope=min_slope) or ""
                if active_trend:
                    tagged = active
                    tagged.kind = active_trend
                    trend_plan_out = trend_plan(
                        tagged,
                        entry_frac=trend_entry_frac,
                        tp_frac=trend_tp_frac,
                        rail_buffer=rail_buffer,
                    )
                    status = f"in_box_trend_{active_trend}"
        elif last is not None and last.broken:
            status = f"broken_{last.break_side or 'unknown'}"

        last_px = float(rows[-1][4]) if rows else None
        active_dict = active.to_dict() if active else None
        if active_dict is not None:
            active_dict["trend"] = active_trend
            active_dict["box_type"] = "flat"
        return {
            "instId": inst_id,
            "bar": bar,
            "status": status,
            "last": last_px,
            "params": {
                "version": ver,
                "lookback": lookback,
                "min_lookback": min_lookback,
                "max_width_pct": max_width,
                "max_atr_ratio": max_atr,
                "step": step,
                "take_profit": tp,
                "edge_frac": edge_frac,
                "min_box_width": min_box_width,
                "max_er": max_er,
                "min_mid_crosses": min_mid_crosses,
                "max_width": max_width_abs,
                "overlay_enabled": overlay_on,
                "sma_n": sma_n,
                "min_slope": min_slope,
                "trend_entry_frac": trend_entry_frac,
                "trend_tp_frac": trend_tp_frac,
                "trend_scale": trend_scale,
            },
            "active": active_dict,
            "plan": plan,
            "trend_plan": trend_plan_out,
            "boxes": chart_boxes,
            "channels": chart_channels,
            "impulses": impulses,
            "n_boxes": len(boxes),
            "n_trend_boxes": n_trend,
            "n_channels": len(channel_boxes),
            "note": "遗留箱视图；主路径请用 version=structure（一分型一策略）。overlay 默认关。",
        }

    def api_structure(self, inst_id: str, bar: str = "1H", limit: int = 800) -> dict[str, Any]:
        """Predicted structure snapshot aligned with live_structure trader."""
        t0_wall = time.time()
        rec = _load_structure_recommend().get("params") or {}
        set_dense_thresholds(
            tight_max=float(rec["tight_max"]) if rec.get("tight_max") is not None else None,
            mid_max=float(rec["mid_max"]) if rec.get("mid_max") is not None else None,
        )
        use_15m = bool(rec.get("use_15m_assist", True))
        # chart walk: keep enough history for overlay without 100s recompute
        walk_limit = min(int(limit), 520)
        rows = self._fetch_candles(inst_id, bar, max(walk_limit, 200))
        tip_ts = int(rows[-1][0]) if rows else 0
        # Include tip OHLC so forming-bar moves invalidate cache (same tip_ts).
        tip_sig = (
            (rows[-1][2], rows[-1][3], rows[-1][4]) if rows else ("", "", "")
        )
        cache_key = (inst_id, bar, tip_ts, tip_sig[0], tip_sig[1], tip_sig[2])
        with self._lock:
            hit = self._structure_cache.get(cache_key)
            if hit and time.time() - hit[0] < 10.0:
                return hit[1]

        rows_15m = None
        if use_15m and bar in ("1H", "1h"):
            try:
                rows_15m = self._fetch_candles(inst_id, "15m", 120, refresh_tip=False)
            except Exception as e:
                log.warning("15m assist fetch: %s", e)

        # walk segments for chart (dashed pred history) — light + coarse step
        segments: list[dict[str, Any]] = []
        gaps: list[dict[str, Any]] = []
        st = StructureState(kind=StructureKind.TRANSITION, use_15m_assist=use_15m)
        step = 4
        cur: Optional[dict[str, Any]] = None
        for i in range(60, len(rows), step):
            window = rows[: i + 1]
            st = update_structure(
                st, window, candles_15m=None, break_confirm_bars=0, light=True
            )
            # step>1 skips bars — force dense envelope to wrap the whole formation
            if st.kind.is_dense:
                st = contain_or_split_dense(st, window, i)
            t0 = int(rows[max(0, st.start_i if st.start_i >= 0 else i)][0]) // 1000
            t1 = int(rows[i][0]) // 1000
            entry = {
                "kind": st.kind.value,
                "label": label_detail(st) if st.kind.is_tradable else st.kind.label_zh,
                "subkind": st.subkind,
                "curve": st.curve,
                "low": st.pred_low,
                "high": st.pred_high,
                "mid": st.pred_mid,
                "start_i": st.start_i,
                "detect_i": st.detect_i,
                "end_i": i + 1,
                "time_start": t0,
                "time_end": t1,
                # 历史上拟合出的包络 = 已有结构；向前延伸才是预测（见 active.forecast_*）
                "confirmed": not bool(st.pending_break_side),
                "structure_id": st.structure_id,
                "tradable": st.kind.is_tradable,
                "note": st.note or "",
            }
            # rails span the formation window (start_i → now) so K-lines sit inside
            i0 = max(0, st.start_i if st.start_i >= 0 else i)
            i0 = min(i0, i)
            if st.kind.is_channel and st.anchor_i >= 0:
                lo0, hi0 = st.bounds_at(i0)
                lo1, hi1 = st.bounds_at(i)
                entry["rail_start"] = [round(lo0, 1), round(hi0, 1)]
                entry["rail_end"] = [round(lo1, 1), round(hi1, 1)]
                entry["slope_low"] = st.slope_low
                entry["slope_high"] = st.slope_high
                entry["anchor_i"] = st.anchor_i
                entry["init_low"] = st.init_low
                entry["init_high"] = st.init_high
            elif st.kind.is_dense:
                entry["rail_start"] = [round(st.pred_low, 1), round(st.pred_high, 1)]
                entry["rail_end"] = [round(st.pred_low, 1), round(st.pred_high, 1)]
            if not st.kind.is_tradable:
                if cur and cur.get("kind") not in ("transition", "halt"):
                    segments.append(cur)
                    cur = None
                # correctness-first: leave blank — do not invent soft segments for chart
                continue
            if cur is None:
                # paint from this bar (not lookback start_i) so no gap after a break
                entry["time_start"] = t1
                cur = dict(entry)
            elif cur.get("structure_id") == st.structure_id and cur.get("kind") == st.kind.value:
                # if price already left the living envelope, end segment
                outside = False
                cpx = float(rows[i][4])
                chi = float(rows[i][2])
                clo = float(rows[i][3])
                if st.kind.is_channel and st.anchor_i >= 0:
                    blo, bhi = st.bounds_at(i)
                    pad = max((bhi - blo) * 0.10, 5.0)
                    outside = cpx > bhi + pad or cpx < blo - pad
                elif st.kind.is_dense:
                    pad = max(float(st.width()) * 0.05, 2.0)
                    outside = (
                        chi > float(st.pred_high) + pad
                        or clo < float(st.pred_low) - pad
                    )
                if outside:
                    segments.append(cur)
                    cur = None
                    st = contain_or_split_dense(st, window, i) if st.kind.is_dense else st
                    if not st.kind.is_tradable or st.kind.is_channel:
                        st = discover(window, allow_soft=False, use_15m_assist=use_15m)
                    if st.kind.is_dense:
                        st = contain_or_split_dense(st, window, i)
                    if st.kind.is_tradable:
                        entry = {
                            "kind": st.kind.value,
                            "label": label_detail(st),
                            "subkind": st.subkind,
                            "curve": st.curve,
                            "low": st.pred_low,
                            "high": st.pred_high,
                            "mid": st.pred_mid,
                            "start_i": st.start_i,
                            "detect_i": st.detect_i,
                            "end_i": i + 1,
                            "time_start": t1,
                            "time_end": t1,
                            "confirmed": True,
                            "structure_id": st.structure_id,
                            "tradable": True,
                        }
                        if st.kind.is_channel and st.anchor_i >= 0:
                            lo1, hi1 = st.bounds_at(i)
                            entry["rail_start"] = [round(lo1, 1), round(hi1, 1)]
                            entry["rail_end"] = [round(lo1, 1), round(hi1, 1)]
                            entry["slope_low"] = st.slope_low
                            entry["slope_high"] = st.slope_high
                            entry["low"] = round(lo1, 1)
                            entry["high"] = round(hi1, 1)
                        elif st.kind.is_dense:
                            entry["rail_start"] = [round(st.pred_low, 1), round(st.pred_high, 1)]
                            entry["rail_end"] = [round(st.pred_low, 1), round(st.pred_high, 1)]
                        cur = dict(entry)
                    continue
                cur["low"] = st.pred_low
                cur["high"] = st.pred_high
                cur["mid"] = st.pred_mid
                cur["end_i"] = i + 1
                cur["time_end"] = t1
                cur["confirmed"] = entry["confirmed"]
                cur["label"] = entry.get("label") or cur.get("label")
                # dense rails track expanded bounds
                if st.kind.is_dense:
                    cur["rail_start"] = [round(st.pred_low, 1), round(st.pred_high, 1)]
                    cur["rail_end"] = [round(st.pred_low, 1), round(st.pred_high, 1)]
                # NEVER rewrite channel rail_start with new slopes
                elif "rail_end" in entry:
                    cur["rail_end"] = entry["rail_end"]
                    cur["slope_low"] = entry.get("slope_low", cur.get("slope_low"))
                    cur["slope_high"] = entry.get("slope_high", cur.get("slope_high"))
            else:
                segments.append(cur)
                entry["time_start"] = t1
                cur = dict(entry)
        if cur:
            segments.append(cur)
        # correctness-first: no holefill/covfill — blank gaps over fake patches
        segments, gaps = finalize_chart_segments(
            segments, rows, walk_start_i=60, min_bars=4
        )

        # Tip rails authoritative: walk light-mode often mislabels tip grind as dense.
        # Overlay tip_provisional geometry for the tip formation window — single live band.
        tip_i = len(rows) - 1
        tip_paint = _tip_provisional(rows, tip_i, use_15m=False)
        if tip_paint.kind.is_tradable and tip_paint.start_i >= 0:
            tip_t0 = int(rows[max(0, tip_paint.start_i)][0]) // 1000
            tip_t1 = int(rows[tip_i][0]) // 1000
            kept: list[dict[str, Any]] = []
            for s in segments:
                try:
                    s0 = int(s.get("time_start") or 0)
                    s1 = int(s.get("time_end") or 0)
                except Exception:
                    continue
                # anything that touches tip window is owned by tip_paint
                if s1 >= tip_t0:
                    if s0 < tip_t0 - 1:
                        clipped = dict(s)
                        clipped["time_end"] = tip_t0 - 1
                        if int(clipped["time_end"]) > int(clipped["time_start"]):
                            # also drop if clipped fragment is tiny
                            if int(clipped["time_end"]) - int(clipped["time_start"]) >= 3 * 3600:
                                kept.append(clipped)
                    continue
                kept.append(s)
            tip_seg = _segment_dict_from_state(
                tip_paint, rows, tip_i, time_start=tip_t0, time_end=tip_t1
            )
            tip_seg["structure_id"] = tip_paint.structure_id or f"tip:{tip_paint.kind.value}:{tip_i}"
            tip_seg["note"] = (tip_paint.note or "") + "|chart_tip_overlay"
            tip_seg["tradable"] = True
            kept.append(tip_seg)
            # finalize history only — tip overlay must survive (no second strip)
            hist_only = [s for s in kept if "chart_tip_overlay" not in str(s.get("note") or "")]
            tip_only = [s for s in kept if "chart_tip_overlay" in str(s.get("note") or "")]
            hist_only, gaps = finalize_chart_segments(
                hist_only, rows, walk_start_i=60, min_bars=4
            )
            segments = hist_only + tip_only
            gaps = collect_time_gaps(segments, rows, walk_start_i=60)

        # Tip continuity: use walked state (not cold discover which often → empty transition
        # while history segments look full). Then refresh once with 15m / gates.
        live_st = st
        if not live_st.kind.is_tradable:
            live_st = discover(rows, candles_15m=rows_15m, use_15m_assist=use_15m)
        # chart tip band = tip_paint (single geometry); walk may disagree on dense↔channel
        if tip_paint.kind.is_tradable:
            tip_paint.session = live_st.session
            tip_paint.dxy_bias = live_st.dxy_bias
            tip_paint.news_halt = live_st.news_halt
            live_st = tip_paint

        gate = self._get_gate_cached(rec)
        # chart: do not let update_structure rewrite tip geometry into a second band
        live_st.session = classify_session(int(rows[-1][0]) // 1000) if rows else live_st.session
        if gate:
            live_st.dxy_bias = gate.dxy_bias or live_st.dxy_bias
            live_st.news_halt = bool(gate.news_halt)
        # still empty → force tip provisional lock
        if not live_st.kind.is_tradable:
            tip = discover(rows, candles_15m=rows_15m, use_15m_assist=use_15m, allow_soft=True)
            if tip.kind.is_tradable:
                tip.session = live_st.session
                tip.dxy_bias = live_st.dxy_bias
                live_st = tip
        router = StrategyRouter(
            {
                k: dict(rec.get(k) or {})
                for k in ("dense_wide", "dense_mid", "dense_tight", "channel_up", "channel_down")
            }
        )
        last_px = float(rows[-1][4]) if rows else 0.0
        plan = router.plan(live_st, last=last_px)
        # coverage from walked segments (no second full walk)
        kind_counts: dict[str, int] = {}
        tradable_n = 0
        for seg in segments:
            k = str(seg.get("kind") or "")
            kind_counts[k] = kind_counts.get(k, 0) + 1
            if seg.get("tradable"):
                tradable_n += 1
        n_seg = max(len(segments), 1)
        cov = {
            "n": len(segments),
            "n_gaps": len(gaps),
            "tradable_pct": tradable_n / n_seg,
            "transition_pct": kind_counts.get("transition", 0) / n_seg,
            "kinds": kind_counts,
            "approx": True,
            "correctness_first": True,
            "walk_ms": int((time.time() - t0_wall) * 1000),
        }

        live_snap = None
        snap_path = _runs_dir() / "live_structure_latest.json"
        if snap_path.exists():
            try:
                live_snap = json.loads(snap_path.read_text(encoding="utf-8"))
            except Exception:
                live_snap = None

        status = live_st.kind.value
        if live_st.news_halt:
            status = f"halt_{live_st.kind.value}"
        elif live_st.kind == StructureKind.TRANSITION:
            status = "transition"
        elif live_st.kind.is_tradable:
            status = f"in_{live_st.kind.value}"

        active = live_st.to_dict()
        n = len(rows)
        i_end = max(0, n - 1)
        i_start = live_st.start_i if live_st.start_i >= 0 else max(0, i_end - 16)
        i_start = max(0, min(i_start, i_end))
        i_det = live_st.detect_i if live_st.detect_i >= 0 else i_start
        i_det = max(i_start, min(i_det, i_end))
        note = live_st.note or ""
        is_soft = ("tip_lock" in note) or ("soft_" in note)
        active["time_start"] = int(rows[i_start][0]) // 1000
        active["time_end"] = int(rows[i_end][0]) // 1000
        active["time_detect"] = int(rows[i_det][0]) // 1000
        active["formation_start_i"] = i_start
        active["is_soft"] = is_soft
        # 历史段实线；只有 last 之后的延伸虚线才叫预测
        active["confirmed"] = not bool(live_st.pending_break_side)
        active["is_prediction"] = False
        # formation → tip rails (must cover the K-lines used to fit)
        tip_rails: list[dict[str, Any]] = []
        # only paint recent formation window — long steep wedges look like 扎针
        draw_from = i_start
        if live_st.kind.is_channel and live_st.anchor_i >= 0:
            span = max(1, i_end - i_start)
            mid0, _ = live_st.bounds_at(i_start)
            mid1, _ = live_st.bounds_at(i_end)
            # if mid drifts too far vs width, clip draw start nearer to tip
            w_now = max(float(live_st.width()), 1.0)
            if abs(mid1 - mid0) > max(w_now * 1.2, 12.0):
                draw_from = max(i_start, i_end - 18)
        for j in range(draw_from, i_end + 1):
            if live_st.kind.is_channel and live_st.anchor_i >= 0:
                lo_j, hi_j = live_st.bounds_at(j)
            else:
                lo_j, hi_j = live_st.pred_low, live_st.pred_high
            tip_rails.append(
                {
                    "time": int(rows[j][0]) // 1000,
                    "low": round(lo_j, 1),
                    "high": round(hi_j, 1),
                    "mid": round((lo_j + hi_j) / 2.0, 1),
                }
            )
        active["rail_tip"] = tip_rails
        if tip_rails:
            active["rail_start"] = [tip_rails[0]["low"], tip_rails[0]["high"]]
            active["rail_end"] = [tip_rails[-1]["low"], tip_rails[-1]["high"]]
            active["low"] = tip_rails[-1]["low"]
            active["high"] = tip_rails[-1]["high"]
            active["mid"] = tip_rails[-1]["mid"]
            # chart polygon time span follows clipped rails
            active["time_start"] = tip_rails[0]["time"]
            active["formation_start_i"] = draw_from
        # forward prediction: short leash, no vertical 扎针
        from .structure_pred_calib import calibrated_bounds_at, load_calib

        raw_slope = abs(float(live_st.slope_low or 0.0)) if live_st.kind.is_channel else 0.0
        forecast_n = 3 if raw_slope > 0.35 else 6
        bar_sec = 3600
        if n >= 2:
            try:
                bar_sec = max(60, (int(rows[-1][0]) - int(rows[-2][0])) // 1000)
            except Exception:
                bar_sec = 3600
        forecast_rails: list[dict[str, Any]] = []
        t_last = int(rows[i_end][0]) // 1000
        tip_lo = float(live_st.pred_low)
        tip_hi = float(live_st.pred_high)
        tip_mid = (tip_lo + tip_hi) / 2.0
        tip_w = max(tip_hi - tip_lo, 1.0)
        for k in range(1, forecast_n + 1):
            j = i_end + k
            lo_j, hi_j = calibrated_bounds_at(
                live_st, j, now_i=i_end, last_px=last_px or tip_mid
            )
            # final guard: stay near tip envelope
            mid_j = (lo_j + hi_j) / 2.0
            half_j = (hi_j - lo_j) / 2.0
            max_drift = max(tip_w * 0.45, 8.0)
            if abs(mid_j - tip_mid) > max_drift:
                mid_j = tip_mid + max_drift if mid_j > tip_mid else tip_mid - max_drift
            half_j = min(half_j, tip_w * 0.65 + 3.0)
            lo_j, hi_j = mid_j - half_j, mid_j + half_j
            forecast_rails.append(
                {
                    "time": t_last + k * bar_sec,
                    "low": round(lo_j, 1),
                    "high": round(hi_j, 1),
                    "mid": round(mid_j, 1),
                }
            )
        active["forecast_rails"] = forecast_rails
        try:
            cal = load_calib()
            active["pred_calib"] = {
                "pad_scale": cal.pad_scale,
                "slope_shrink": cal.slope_shrink,
                "notes": cal.notes,
            }
        except Exception:
            pass
        if forecast_rails:
            active["forecast_time_end"] = forecast_rails[-1]["time"]
            active["forecast_rail_end"] = [
                forecast_rails[-1]["low"],
                forecast_rails[-1]["high"],
            ]

        if live_st.kind.is_channel:
            cu = (
                rec.get("channel_up")
                if live_st.kind == StructureKind.CHANNEL_UP
                else rec.get("channel_down")
            ) or {}
            split = float(cu.get("curve_split") or 0.35)
            active["curve"] = (plan.detail or {}).get("curve") or curve_band(live_st, split=split)
            active["curve_split"] = split
            active["curve_params"] = {
                "edge_frac": (plan.detail or {}).get("edge_frac"),
                "tp_frac": (plan.detail or {}).get("tp_frac"),
                "take_profit": (plan.detail or {}).get("take_profit"),
                "max_lots": (plan.detail or {}).get("max_lots"),
            }

        out = {
            "instId": inst_id,
            "bar": bar,
            "mode": "structure",
            "status": status,
            "last": last_px,
            "active": active,
            "plan": plan.to_dict(),
            "segments": segments[-120:],
            "gaps": gaps[-20:],
            "coverage": cov,
            "live_snapshot": live_snap,
            "gates": gate.to_dict() if gate else {},
            "assist_15m": {
                "enabled": use_15m,
                "confirmed": live_st.assist_confirmed,
            },
            "params": rec,
            "note": "正确优先：只画合格窗体/通道；碎片空窗留白不补假框。延伸虚线=预测。",
            "elapsed_ms": int((time.time() - t0_wall) * 1000),
        }
        with self._lock:
            self._structure_cache[cache_key] = (time.time(), out)
            # keep cache small
            if len(self._structure_cache) > 12:
                oldest = sorted(self._structure_cache.items(), key=lambda kv: kv[1][0])
                for k, _ in oldest[: len(oldest) - 8]:
                    self._structure_cache.pop(k, None)
        return out

    def api_live_structure(self) -> dict[str, Any]:
        path = _runs_dir() / "live_structure_latest.json"
        state_path = _runs_dir() / "live_structure_state.json"
        out: dict[str, Any] = {"ok": False}
        if path.exists():
            try:
                out["latest"] = json.loads(path.read_text(encoding="utf-8"))
                out["ok"] = True
            except Exception as e:
                out["error"] = str(e)[:200]
        if state_path.exists():
            try:
                out["state"] = json.loads(state_path.read_text(encoding="utf-8"))
            except Exception:
                pass
        return out

    def api_grid(self, inst_id: str, bar: str = "1H", limit: int = 120) -> dict[str, Any]:
        """Dense grid band for chart: live snapshot preferred, else compute from candles."""
        from .xau_grid import build_band, effective_tp, intent_book, base_contracts

        live_path = _runs_dir() / "live_xau_grid_latest.json"
        rec_path = _runs_dir() / "recommend_xau_grid.json"
        params: dict[str, Any] = {
            "lever": 10.0,
            "grid_num_side": 10,
            "lookback": 48,
            "band_atr_mult": 1.2,
            "band_pct": 0.004,
            "breakout_atr_mult": 1.8,
            "take_profit": 3.0,
            "maker_fee": 0.0002,
            "martingale_mult": 1.4,
            "max_layers": 4,
            "risk_frac": 0.012,
            "margin_cap_frac": 0.40,
            "seed_equity": 242.0,
        }
        if rec_path.exists():
            try:
                params.update(json.loads(rec_path.read_text(encoding="utf-8")).get("params") or {})
            except Exception:
                pass

        live: Optional[dict[str, Any]] = None
        if live_path.exists():
            try:
                live = json.loads(live_path.read_text(encoding="utf-8"))
            except Exception:
                live = None

        rows = self._fetch_candles(inst_id, bar, max(limit, int(params.get("lookback") or 48) + 20))
        last = float(rows[-1][4]) if rows else 0.0
        if live and live.get("last"):
            try:
                last = float(live["last"])
            except Exception:
                pass
        band = build_band(
            rows,
            last,
            lookback=int(params.get("lookback") or 48),
            band_atr_mult=float(params.get("band_atr_mult") or 1.2),
            band_pct=float(params.get("band_pct") or 0.004),
            grid_num_side=int(params.get("grid_num_side") or 10),
            tick=0.1,
            breakout_atr_mult=float(params.get("breakout_atr_mult") or 1.8),
        )
        tp = effective_tp(
            last,
            float(params.get("take_profit") or 3.0),
            maker_fee=float(params.get("maker_fee") or 0.0002),
        )
        eq = float((live or {}).get("equity") or params.get("seed_equity") or 242)
        margin_cap = eq * float(params.get("margin_cap_frac") or 0.40)
        base_sz = int(
            (live or {}).get("base_sz")
            or base_contracts(
                equity=eq,
                last=last or 1.0,
                lever=float(params.get("lever") or 10),
                risk_frac=float(params.get("risk_frac") or 0.012),
                tp_points=tp,
                ct_val=0.001,
                min_sz=1.0,
                margin_cap=margin_cap,
                max_layers=int(params.get("max_layers") or 4),
            )
        )
        intents = (live or {}).get("intents") or intent_book(
            band,
            last=last,
            base_sz=base_sz,
            tp=tp,
            long_pos=float((live or {}).get("long_sz") or 0),
            short_pos=float((live or {}).get("short_sz") or 0),
            mart_mult=min(float(params.get("martingale_mult") or 1.4), 1.5),
            max_layers=min(int(params.get("max_layers") or 4), 4),
            allow_add=not band.paused_breakout,
        )
        status = "in_grid"
        if live and live.get("action") in ("halt", "pause_breakout"):
            status = str(live.get("action"))
        elif band.paused_breakout:
            status = "pause_breakout"
        return {
            "mode": "grid",
            "status": status,
            "instId": inst_id,
            "bar": bar,
            "last": last,
            "active": {
                "high": band.hi,
                "low": band.lo,
                "mid": band.mid,
                "step": band.step,
                "atr": round(band.atr, 2),
                "paused_breakout": band.paused_breakout,
                "kind": "dense_grid",
                "label": "密集网格",
            },
            "band": {
                "lo": band.lo,
                "hi": band.hi,
                "mid": band.mid,
                "step": band.step,
                "atr": round(band.atr, 2),
                "paused_breakout": band.paused_breakout,
                "levels_buy": band.levels_buy,
                "levels_sell": band.levels_sell,
            },
            "plan": {
                "action": (live or {}).get("action") or "grid",
                "summary": (
                    f"网格±{len(band.levels_buy)}档 TP={tp} 底仓={base_sz}张 "
                    f"马丁≤{min(float(params.get('martingale_mult') or 1.4), 1.5)}x/"
                    f"{min(int(params.get('max_layers') or 4), 4)}层"
                ),
                "take_profit": tp,
                "base_sz": base_sz,
                "n_buy_orders": sum(1 for i in intents if i.get("side") == "buy"),
                "n_sell_orders": sum(1 for i in intents if i.get("side") == "sell"),
                "orders": [
                    {
                        "px": o.get("px"),
                        "side": o.get("side"),
                        "sz": o.get("sz"),
                        "tag": o.get("role") or "grid",
                        "tp": o.get("tp"),
                        "layer": o.get("layer"),
                    }
                    for o in intents
                ],
            },
            "params": {
                "lever": params.get("lever"),
                "martingale_mult": min(float(params.get("martingale_mult") or 1.4), 1.5),
                "max_layers": min(int(params.get("max_layers") or 4), 4),
                "margin_cap_frac": params.get("margin_cap_frac"),
                "daily_loss_frac": params.get("daily_loss_frac"),
                "cooldown_sec": params.get("cooldown_sec"),
            },
            "live": live,
            "n_boxes": 1 if band.hi > band.lo else 0,
            "n_channels": 0,
        }

    def api_scalp(self, inst_id: str, bar: str = "1m", limit: int = 200) -> dict[str, Any]:
        """Directional scalp overlay: EMA direction + last signal / live snapshot."""
        from .live_common import closed_candles_only
        from .xau_scalp import detect_scalp, signal_to_dict

        live_path = _runs_dir() / "live_xau_scalp_latest.json"
        rec_path = _runs_dir() / "recommend_xau_scalp.json"
        params: dict[str, Any] = {
            "lever": 10.0,
            "bar": "1m",
            "ema_fast": 8,
            "ema_slow": 21,
            "pullback_atr_frac": 0.35,
            "take_profit": 3.0,
            "sl_atr_mult": 0.9,
            "maker_fee": 0.0002,
            "max_trades_day": 20,
            "cooldown_sec": 480,
            "daily_loss_frac": 0.04,
            "margin_cap_frac": 0.25,
            "risk_frac": 0.008,
        }
        if rec_path.exists():
            try:
                params.update(json.loads(rec_path.read_text(encoding="utf-8")).get("params") or {})
            except Exception:
                pass
        use_bar = bar or str(params.get("bar") or "1m")
        live: Optional[dict[str, Any]] = None
        if live_path.exists():
            try:
                live = json.loads(live_path.read_text(encoding="utf-8"))
            except Exception:
                live = None

        rows = self._fetch_candles(inst_id, use_bar, max(limit, 120))
        closed = closed_candles_only(rows, use_bar)
        last = float(rows[-1][4]) if rows else 0.0
        if live and live.get("last"):
            try:
                last = float(live["last"])
            except Exception:
                pass
        sig = detect_scalp(
            closed if closed else rows,
            last=last,
            ema_fast_n=int(params.get("ema_fast") or 8),
            ema_slow_n=int(params.get("ema_slow") or 21),
            pullback_atr_frac=float(params.get("pullback_atr_frac") or 0.35),
            take_profit=float(params.get("take_profit") or 3.0),
            sl_atr_mult=float(params.get("sl_atr_mult") or 0.9),
            maker_fee=float(params.get("maker_fee") or 0.0002),
        )
        live_sig = (live or {}).get("signal") or signal_to_dict(sig)
        status = str((live or {}).get("action") or ("in_scalp" if sig.side != "flat" else sig.reason))
        orders = []
        if sig.side != "flat":
            orders.append(
                {
                    "px": sig.entry,
                    "side": sig.side,
                    "sz": (live or {}).get("sz") or 1,
                    "tag": "entry",
                    "tp": sig.tp,
                    "sl": sig.sl,
                }
            )
            orders.append({"px": sig.tp, "side": "tp", "tag": "tp"})
            orders.append({"px": sig.sl, "side": "sl", "tag": "sl"})
        return {
            "mode": "scalp",
            "status": status,
            "instId": inst_id,
            "bar": use_bar,
            "last": last,
            "signal": live_sig,
            "active": {
                "high": max(sig.entry, sig.tp, sig.sl),
                "low": min(sig.entry, sig.tp, sig.sl),
                "mid": sig.ema_fast,
                "ema_fast": sig.ema_fast,
                "ema_slow": sig.ema_slow,
                "kind": "directional_scalp",
                "label": "短线舔一口",
            },
            "plan": {
                "action": (live or {}).get("action") or sig.side,
                "summary": (
                    f"{sig.reason} · EMA{params.get('ema_fast')}/{params.get('ema_slow')} "
                    f"TP={sig.tp} SL={sig.sl} · 日≤{params.get('max_trades_day')}单"
                ),
                "take_profit": sig.tp,
                "stop_loss": sig.sl,
                "n_buy_orders": 1 if sig.side == "buy" else 0,
                "n_sell_orders": 1 if sig.side == "sell" else 0,
                "orders": orders,
            },
            "params": params,
            "live": live,
            "n_boxes": 0,
            "n_channels": 0,
        }

    def api_account(self, account_id: str = "") -> dict[str, Any]:
        aid = _normalize_account_id(account_id)
        env = _load_env_map("" if aid == "default" else aid)
        try:
            c = self._get_client(aid)
            if not c.api_key or c.api_key == "x":
                return {"ok": False, "error": "missing credentials", "account": aid}
            bal = c.get_balance()
            total_eq = None
            usdt = None
            details = []
            if bal.get("data"):
                total_eq = bal["data"][0].get("totalEq")
                for d in bal["data"][0].get("details") or []:
                    if float(d.get("eq") or 0) == 0 and float(d.get("cashBal") or 0) == 0:
                        continue
                    details.append(
                        {
                            "ccy": d.get("ccy"),
                            "eq": d.get("eq"),
                            "availEq": d.get("availEq") or d.get("availBal"),
                            "upl": d.get("upl"),
                            "frozenBal": d.get("frozenBal"),
                        }
                    )
                    if d.get("ccy") == "USDT":
                        usdt = details[-1]
            pos_payload = c.request("GET", "/api/v5/account/positions")
            positions = []
            for pos in pos_payload.get("data") or []:
                if float(pos.get("pos") or 0) == 0:
                    continue
                positions.append(
                    {
                        "instId": pos.get("instId"),
                        "posSide": pos.get("posSide"),
                        "pos": pos.get("pos"),
                        "avgPx": pos.get("avgPx"),
                        "upl": pos.get("upl"),
                        "lever": pos.get("lever"),
                        "mgnMode": pos.get("mgnMode"),
                        "markPx": pos.get("markPx"),
                        # margin / imr = occupied margin (USDT); notionalUsd = position notional
                        "margin": pos.get("margin") or pos.get("imr"),
                        "imr": pos.get("imr"),
                        "notionalUsd": pos.get("notionalUsd"),
                        "mgnRatio": pos.get("mgnRatio"),
                    }
                )
            return {
                "ok": True,
                "account": aid,
                "totalEq": total_eq,
                "usdt": usdt,
                "details": details,
                "positions": positions,
                "mode": (env.get("OKX_MODE") or "live"),
                "confirm_live": (env.get("CONFIRM_LIVE") or "no"),
                "key_hint": _key_hint(env),
            }
        except Exception as e:
            return {"ok": False, "error": str(e)[:300], "account": aid}

    def start(self, *, open_browser: bool = True) -> None:
        from .runtime_limits import log_runtime_profile, open_browser_on_chart_start

        outer = self
        self._bg_stop.clear()
        log_runtime_profile("chart")
        want_browser = bool(open_browser) and open_browser_on_chart_start()
        # Warm board + watched candles so first UI paints don't block on OKX.
        threading.Thread(target=self._refresh_board_bg, daemon=True, name="board-warm").start()
        for fn, name in (
            (self._board_loop, "board-loop"),
            (self._watch_candle_loop, "candle-loop"),
        ):
            t = threading.Thread(target=fn, daemon=True, name=name)
            t.start()
            self._bg_threads.append(t)

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: Any) -> None:
                log.debug("%s - %s", self.address_string(), fmt % args)

            def _send(self, code: int, body: bytes, ctype: str) -> None:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _json(self, payload: Any, code: int = 200) -> None:
                data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self._send(code, data, "application/json; charset=utf-8")

            def do_GET(self) -> None:  # noqa: N802
                u = urlparse(self.path)
                path = u.path
                qs = parse_qs(u.query)
                try:
                    if path in ("/", "/index.html", "/chart.html"):
                        html = _web_dir() / "chart.html"
                        if not html.exists():
                            self._json({"error": f"missing {html}"}, 404)
                            return
                        self._send(200, html.read_bytes(), "text/html; charset=utf-8")
                        return
                    if path.startswith("/vendor/"):
                        name = path[len("/vendor/") :].lstrip("/").replace("\\", "/")
                        if ".." in name or name.startswith("/"):
                            self._json({"error": "bad path"}, 400)
                            return
                        fp = _web_dir() / "vendor" / name
                        if not fp.is_file():
                            self._json({"error": f"missing {name}"}, 404)
                            return
                        ctype = (
                            "application/javascript; charset=utf-8"
                            if name.endswith(".js")
                            else "application/octet-stream"
                        )
                        self._send(200, fp.read_bytes(), ctype)
                        return
                    if path == "/api/meta":
                        acc = (qs.get("account") or [""])[0]
                        self._json(outer.api_meta(acc))
                        return
                    if path == "/api/board":
                        acc = (qs.get("account") or [""])[0]
                        self._json(outer.api_board(acc))
                        return
                    if path == "/api/live_board":
                        acc = (qs.get("account") or [""])[0]
                        self._json(outer.api_live_board(acc))
                        return
                    if path == "/api/candles":
                        inst = (qs.get("instId") or ["BTC-USDT-SWAP"])[0]
                        bar = (qs.get("bar") or ["1H"])[0]
                        limit = int((qs.get("limit") or ["200"])[0])
                        self._json(outer.api_candles(inst, bar, limit))
                        return
                    if path == "/api/account":
                        acc = (qs.get("account") or [""])[0]
                        self._json(outer.api_account(acc))
                        return
                    # legacy XAU endpoints removed from UI; keep minimal stubs if old clients hit them
                    if path in (
                        "/api/box",
                        "/api/structure",
                        "/api/live_structure",
                        "/api/grid",
                        "/api/scalp",
                    ):
                        self._json(
                            {
                                "ok": False,
                                "error": "deprecated",
                                "hint": "use /api/board + /api/live_board (board crush F)",
                            },
                            410,
                        )
                        return
                    self._json({"error": "not found", "path": path}, 404)
                except Exception as e:
                    log.exception("handler error")
                    self._json({"error": str(e)[:400]}, 500)

        self._httpd = ThreadingHTTPServer((self.host, self.port), Handler)
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        log.info("chart server at %s", self.url)
        if want_browser:
            try:
                webbrowser.open(self.url)
            except Exception:
                pass

    def stop(self) -> None:
        self._bg_stop.set()
        if self._httpd:
            self._httpd.shutdown()
            self._httpd = None


def run_forever(host: str = "127.0.0.1", port: int = 8766, open_browser: bool = True) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    data_dir().mkdir(parents=True, exist_ok=True)
    _runs_dir().mkdir(parents=True, exist_ok=True)
    server = ChartServer(host=host, port=port)
    server.start(open_browser=open_browser)
    print(f"OKXUAI Charts → {server.url}")
    print("Ctrl+C to stop")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nstopping…")
        server.stop()
