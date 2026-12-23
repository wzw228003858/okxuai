#!/usr/bin/env python3
"""Live F board-crush dual-hour + 10% SL (CONFIRM_LIVE=yes)."""
from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.client import OkxClient  # noqa: E402
from okxuai.live_board_crush import LiveBoardCrushTrader, config_from_recommend  # noqa: E402
from okxuai.lockfile import acquire_board_live_lock  # noqa: E402
from okxuai.paths import app_root  # noqa: E402


def load_env() -> None:
    load_dotenv(app_root() / ".env", override=True)


def make_live_client() -> OkxClient:
    load_env()
    if (os.getenv("CONFIRM_LIVE") or "").strip().lower() not in {"yes", "1", "true"}:
        raise SystemExit("拒绝实盘：请在 .env 设置 CONFIRM_LIVE=yes")
    key = os.getenv("OKX_LIVE_API_KEY") or os.getenv("OKX_API_KEY")
    secret = os.getenv("OKX_LIVE_API_SECRET") or os.getenv("OKX_API_SECRET")
    phrase = os.getenv("OKX_LIVE_API_PASSPHRASE") or os.getenv("OKX_API_PASSPHRASE")
    if not (key and secret and phrase):
        raise SystemExit("缺少实盘 API 密钥")
    return OkxClient(
        key,
        secret,
        phrase,
        base_url=os.getenv("OKX_BASE_URL") or "https://www.okx.com",
        demo=False,
    )


def main() -> int:
    ap = argparse.ArgumentParser(description="OKXUAI live board crush F+SL10%")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--poll", type=float, default=None)
    ap.add_argument("--no-lock", action="store_true")
    ap.add_argument("--skip-preflight", action="store_true")
    args = ap.parse_args()

    root = app_root()
    (root / "runs").mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        handlers=[
            logging.StreamHandler(sys.stdout),
            logging.FileHandler(root / "runs" / "live_board_crush.log", encoding="utf-8"),
        ],
    )
    load_env()
    ov: dict = {"dry_run": bool(args.dry_run)}
    if args.poll is not None:
        ov["poll_sec"] = float(args.poll)
    # BOARD_MAX_MARGIN_USDT: 0 / unset → compound on live equity; >0 = hard ceiling
    if os.getenv("BOARD_MAX_MARGIN_USDT") is not None:
        try:
            ov["max_margin_usdt"] = float(os.getenv("BOARD_MAX_MARGIN_USDT") or 0)
        except Exception:
            ov["max_margin_usdt"] = 0.0
    elif (os.getenv("OKXUAI_STRATEGY") or "").strip().lower() == "board_crush":
        # do not inherit unrelated MAX_MARGIN_USDT from other strategies
        ov["max_margin_usdt"] = 0.0
    # Do NOT inherit global LEVER=20 from XAU .env — board F is 2x unless BOARD_LEVER set
    lever = os.getenv("BOARD_LEVER")
    if lever and float(lever) > 0:
        ov["lever"] = float(lever)
    # BOARD_TP: price take-profit fraction (0.03=3%); 0 disables
    if os.getenv("BOARD_TP") is not None:
        try:
            ov["tp_pct"] = float(os.getenv("BOARD_TP") or 0)
        except Exception:
            pass
    if os.getenv("BOARD_ANYTIME") is not None:
        v = (os.getenv("BOARD_ANYTIME") or "").strip().lower()
        ov["anytime_board"] = v in {"1", "true", "yes", "on"}
    if os.getenv("BOARD_MAX_SLOTS"):
        try:
            ov["max_slots"] = int(float(os.getenv("BOARD_MAX_SLOTS") or 8))
        except Exception:
            pass
    # BOARD_MAX_HOLD_H: hard flatten after N hours (default 18)
    if os.getenv("BOARD_MAX_HOLD_H") is not None:
        try:
            h = float(os.getenv("BOARD_MAX_HOLD_H") or 18)
            if h > 0:
                ov["max_hold_h"] = h
                ov["max_hold_sec"] = h * 3600.0
        except Exception:
            pass
    elif os.getenv("BOARD_MAX_HOLD_SEC") is not None:
        try:
            sec = float(os.getenv("BOARD_MAX_HOLD_SEC") or 0)
            if sec > 0:
                ov["max_hold_sec"] = sec
        except Exception:
            pass
    if os.getenv("BOARD_DENY") is not None:
        v = (os.getenv("BOARD_DENY") or "").strip().lower()
        ov["deny_skip_enabled"] = v in {"1", "true", "yes", "on"}
    # BOARD_COOL=0: disable past5 SL coolskip; =1 re-enable
    if os.getenv("BOARD_COOL") is not None:
        v = (os.getenv("BOARD_COOL") or "").strip().lower()
        ov["cool_enabled"] = v in {"1", "true", "yes", "on"}
    # BOARD_FUNDING=0: disable funding rate entry filter; =1 re-enable
    if os.getenv("BOARD_FUNDING") is not None:
        v = (os.getenv("BOARD_FUNDING") or "").strip().lower()
        ov["funding_filter_enabled"] = v in {"1", "true", "yes", "on"}
    if os.getenv("BOARD_FUND_HEDGE") is not None:
        v = (os.getenv("BOARD_FUND_HEDGE") or "").strip().lower()
        ov["funding_hedge_enabled"] = v in {"1", "true", "yes", "on"}
    # BOARD_SL_COOL_SEC: per-inst cooldown after SL (seconds). 0 disables.
    if os.getenv("BOARD_SL_COOL_SEC") is not None:
        try:
            sec = float(os.getenv("BOARD_SL_COOL_SEC") or 0)
            ov["sl_inst_cool_sec"] = sec
            ov["sl_inst_cool_enabled"] = sec > 0
        except Exception:
            pass
    # BOARD_CONSEC_SL*: consecutive SL (no TP between) -> entry cool + optional flat
    if os.getenv("BOARD_CONSEC_SL") is not None:
        v = (os.getenv("BOARD_CONSEC_SL") or "").strip().lower()
        ov["consec_sl_enabled"] = v in {"1", "true", "yes", "on"}
    if os.getenv("BOARD_CONSEC_SL_CAP") is not None:
        try:
            ov["consec_sl_cap"] = int(float(os.getenv("BOARD_CONSEC_SL_CAP") or 3))
        except Exception:
            pass
    if os.getenv("BOARD_CONSEC_SL_COOL_H") is not None:
        try:
            ov["consec_sl_cool_sec"] = float(os.getenv("BOARD_CONSEC_SL_COOL_H") or 12) * 3600.0
        except Exception:
            pass
    if os.getenv("BOARD_CONSEC_SL_FLAT") is not None:
        v = (os.getenv("BOARD_CONSEC_SL_FLAT") or "").strip().lower()
        ov["consec_sl_flat"] = v in {"1", "true", "yes", "on"}
    if os.getenv("BOARD_DAY_MELT") is not None:
        v = (os.getenv("BOARD_DAY_MELT") or "").strip().lower()
        if v in {"", "0", "off", "false", "no"}:
            ov["daily_loss_enabled"] = False
            ov["daily_loss_frac"] = 0.0
        else:
            try:
                ov["daily_loss_frac"] = float(v)
                ov["daily_loss_enabled"] = float(v) > 0
            except Exception:
                pass
    if os.getenv("BOARD_DAY_MELT_CROSS_DAY") is not None:
        v = (os.getenv("BOARD_DAY_MELT_CROSS_DAY") or "").strip().lower()
        ov["daily_loss_cross_day"] = v in {"1", "true", "yes", "on"}
    if os.getenv("BOARD_TREND_DIR") is not None:
        v = (os.getenv("BOARD_TREND_DIR") or "").strip().lower()
        ov["trend_dir_enabled"] = v in {"1", "true", "yes", "on"}
    if os.getenv("BOARD_TREND_INST"):
        ov["trend_inst"] = (os.getenv("BOARD_TREND_INST") or "").strip()
    if os.getenv("BOARD_TREND_BULL_MODE"):
        ov["trend_bull_mode"] = (
            os.getenv("BOARD_TREND_BULL_MODE") or ""
        ).strip().lower()
    if os.getenv("BOARD_TREND_RULE"):
        ov["trend_regime_rule"] = (
            os.getenv("BOARD_TREND_RULE") or ""
        ).strip().lower()
    if os.getenv("BOARD_TOP_N_ALL_ABS") is not None:
        v = (os.getenv("BOARD_TOP_N_ALL_ABS") or "").strip().lower()
        ov["require_top_n_all_abs"] = v in {"1", "true", "yes", "on"}
    if os.getenv("BOARD_DISPLACE") is not None:
        v = (os.getenv("BOARD_DISPLACE") or "").strip().lower()
        ov["board_displace_filter"] = v in {"1", "true", "yes", "on"}
    if os.getenv("BOARD_FREEZE_HOUR") is not None:
        v = (os.getenv("BOARD_FREEZE_HOUR") or "").strip().lower()
        ov["board_freeze_hour"] = v in {"1", "true", "yes", "on"}
    if os.getenv("BOARD_RANK_1H") is not None:
        v = (os.getenv("BOARD_RANK_1H") or "").strip().lower()
        ov["board_rank_1h"] = v in {"1", "true", "yes", "on"}
    if os.getenv("BOARD_FULLBOOK_LOSS") is not None:
        v = (os.getenv("BOARD_FULLBOOK_LOSS") or "").strip().lower()
        if v in {"", "0", "off", "false", "no"}:
            ov["fullbook_loss_enabled"] = False
        else:
            try:
                ov["fullbook_loss_frac"] = float(v)
                ov["fullbook_loss_enabled"] = float(v) > 0
            except Exception:
                ov["fullbook_loss_enabled"] = v in {"1", "true", "yes", "on"}
    if os.getenv("BOARD_FULLBOOK_LOSS_FLAT") is not None:
        v = (os.getenv("BOARD_FULLBOOK_LOSS_FLAT") or "").strip().lower()
        ov["fullbook_loss_flat"] = v in {"1", "true", "yes", "on"}
    if os.getenv("BOARD_FULLBOOK_LOSS_HOLD_SEC") is not None:
        try:
            ov["fullbook_loss_hold_sec"] = float(
                os.getenv("BOARD_FULLBOOK_LOSS_HOLD_SEC") or 3600
            )
        except Exception:
            pass
    streak_raw = os.getenv("BOARD_LOSS_STREAK")
    if streak_raw is None:
        streak_raw = os.getenv("BOARD_LS_STREAK")
    if streak_raw is not None:
        try:
            cap = int(float(streak_raw or 0))
            ov["loss_day_streak_cap"] = cap
            ov["loss_day_streak_enabled"] = cap > 0
        except Exception:
            pass
    if os.getenv("BOARD_LOSS_STREAK_FLAT") is not None:
        v = (os.getenv("BOARD_LOSS_STREAK_FLAT") or "").strip().lower()
        ov["loss_day_streak_flat"] = v in {"1", "true", "yes", "on"}
    if os.getenv("BOARD_SL_SOFT_CAP") is not None:
        try:
            cap = int(float(os.getenv("BOARD_SL_SOFT_CAP") or 0))
            ov["daily_sl_soft_cap"] = cap
            ov["daily_sl_soft_enabled"] = cap > 0
        except Exception:
            pass
    if os.getenv("BOARD_SL_SOFT_MULT") is not None:
        try:
            ov["daily_sl_soft_mult"] = float(os.getenv("BOARD_SL_SOFT_MULT") or 0.5)
        except Exception:
            pass
    # BOARD_NO_WINDOW=1: full-hour entry + refill free slots after TP (no 8min / session_done lock)
    if os.getenv("BOARD_NO_WINDOW") is not None:
        v = (os.getenv("BOARD_NO_WINDOW") or "").strip().lower()
        ov["no_entry_window"] = v in {"1", "true", "yes", "on"}
    elif os.getenv("BOARD_ENTRY_WINDOW_SEC") is not None:
        try:
            ov["entry_window_sec"] = int(float(os.getenv("BOARD_ENTRY_WINDOW_SEC") or 480))
        except Exception:
            pass
    cfg = config_from_recommend(**ov)

    lock = None
    if not args.no_lock and not args.dry_run:
        lock = acquire_board_live_lock(root)
        logging.info("lock acquired pid=%s once=%s", os.getpid(), args.once)

    if args.dry_run:
        key = os.getenv("OKX_LIVE_API_KEY") or os.getenv("OKX_API_KEY") or "x"
        secret = os.getenv("OKX_LIVE_API_SECRET") or os.getenv("OKX_API_SECRET") or "y"
        phrase = os.getenv("OKX_LIVE_API_PASSPHRASE") or os.getenv("OKX_API_PASSPHRASE") or "z"
        client = OkxClient(key, secret, phrase, demo=False)
    else:
        client = make_live_client()

    trader = LiveBoardCrushTrader(client, cfg)
    logging.info(
        "config anytime=%s no_window=%s entry_win=%ss hours=%s slots=%s hold_h=%.1f "
        "top_n=%s lever=%s sl=%s%% tp=%s%% deny=%s margin_cap=%s (0=compound equity*0.95) dry=%s",
        cfg.anytime_board,
        cfg.no_entry_window,
        cfg.entry_window_sec,
        cfg.bj_hours if not cfg.anytime_board else "0-23",
        cfg.max_slots,
        float(cfg.max_hold_sec or 0) / 3600.0,
        cfg.top_n,
        cfg.lever,
        cfg.sl_pct * 100,
        (cfg.tp_pct or 0) * 100,
        cfg.deny_skip_enabled,
        cfg.max_margin_usdt,
        cfg.dry_run,
    )

    if not args.skip_preflight and not args.dry_run:
        try:
            checks = trader.preflight()
            eq = next((c for c in checks if c["name"] == "equity"), None)
            if eq and not eq.get("ok"):
                logging.error("preflight equity too low (%.4f). 请充值后再开。", float(eq.get("detail") or 0))
                if lock:
                    lock.release()
                return 3
            pos = next((c for c in checks if c["name"] == "pos_mode"), None)
            if pos and not pos.get("ok"):
                logging.error("需要双向持仓模式 long_short_mode，当前=%s", pos.get("detail"))
                if lock:
                    lock.release()
                return 4
        except Exception as e:
            logging.error("preflight failed: %s", e)
            if lock:
                lock.release()
            return 2

    stop = {"flag": False}

    def _sig(signum, _f):  # noqa: ANN001
        logging.warning("signal %s", signum)
        stop["flag"] = True

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _sig)
        except Exception:
            pass

    try:
        # Wait for hour freeze before new entries (ticker or 1H, per recommend).
        if bool(trader.cfg.board_freeze_hour):
            want_1h = bool(getattr(trader.cfg, "board_rank_1h", False))
            want_kind = "1h" if want_1h else "ticker"
            trader._entries_armed = False
            if want_1h:
                logging.info("BOARD 1H history ensure (need last 24 closed bars)…")
                er = trader.ensure_1h_history_for_board(need_bars=24)
                logging.info(
                    "BOARD 1H history ensure ok=%s/%s filled=%s fail=%s sec=%s",
                    er.get("ok_n"),
                    er.get("n"),
                    er.get("filled_n"),
                    er.get("fail_n"),
                    er.get("sec"),
                )
            logging.info(
                "BOARD warmup: waiting for %s freeze before entries…", want_kind
            )
            wr = trader.warmup_entry_freeze(
                stop_flag=lambda: stop["flag"],
                arm=False,
            )
            fr = trader._rank_freeze or {}
            if (
                not wr.get("ok")
                or not fr.get("rets")
                or str(fr.get("kind") or "") != want_kind
            ):
                logging.error(
                    "freeze warmup failed (need %s): %s fr_kind=%s",
                    want_kind,
                    wr,
                    fr.get("kind"),
                )
                return 5
            trader._entries_armed = True
            logging.info(
                "BOARD warmup done kind=%s n=%s sec=%s",
                want_kind,
                wr.get("n_rets"),
                wr.get("sec"),
            )
        if args.once:
            print(trader.tick())
            return 0
        use_1h = bool(getattr(trader.cfg, "board_rank_1h", False))
        if use_1h:
            trader.start_1h_board_prewarm(stop_flag=lambda: stop["flag"])
        try:
            trader.run_forever(stop_flag=lambda: stop["flag"])
            return 0
        finally:
            if use_1h:
                trader.stop_1h_board_prewarm()
    finally:
        if lock:
            lock.release()


if __name__ == "__main__":
    raise SystemExit(main())
