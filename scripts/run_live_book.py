#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Strategy D live book — one process, multi-account inside.

Discovery (accounts/):
  D → D.env, D1.env, D_xxx.env  (打板正手)
  另可挂 A.env / A_XX.env：同 D 推荐栈，自动 bj01_invert_entry（同币反手）

只启动 python scripts/run_live_D.py。不要再单独开 A 实盘进程。
Each account: own API keys + state under runs/accounts/<stem>/.
"""
from __future__ import annotations

import argparse
import logging
import os
import re
import signal
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from okxuai.client import OkxClient  # noqa: E402
from okxuai.live_board_crush import (  # noqa: E402
    BJ,
    LiveBoardCrushTrader,
    account_runs_dir,
    assert_unique_account_state_dirs,
    config_from_recommend,
)
from okxuai.lockfile import acquire_board_book_lock  # noqa: E402
from okxuai.paths import app_root  # noqa: E402

import run_live_board_multi as multi  # noqa: E402

BOOK_RECOMMEND = {
    "A": "recommend_F_A_a5g05_cs2_mfb10.json",
    "C": "recommend_F_C_t03_a7g15.json",
    "D": "recommend_F_D_bj01_ps60_h1div.json",
}

_STEM_TAIL = re.compile(r"^[ACD]([0-9_.\-].*)?$", re.IGNORECASE)
_log = logging.getLogger("okxuai.live_book")


def _trail_fast_one(tr: LiveBoardCrushTrader) -> None:
    """One account's closed-1m trail sample (safe to run beside peers)."""
    if not tr.state.open_legs or not tr._trail_on():
        return
    aid = str(tr.cfg.account_id or "?")
    try:
        if tr._trail_protect_tick():
            try:
                tr._save_state()
            except Exception as e:
                _log.warning("trail fast save %s: %s", aid, e)
    except Exception as e:
        _log.warning("trail fast %s: %s", aid, e)


def _trail_fast_all_parallel(traders: list[LiveBoardCrushTrader]) -> None:
    """Run trail protect for every account at once (no serial head-start)."""
    active = [tr for tr in traders if tr.state.open_legs and tr._trail_on()]
    if not active:
        return
    if len(active) == 1:
        _trail_fast_one(active[0])
        return
    workers = min(len(active), 8)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = [pool.submit(_trail_fast_one, tr) for tr in active]
        for fut in as_completed(futs):
            try:
                fut.result()
            except Exception as e:
                _log.warning("trail fast worker: %s", e)


def _stem_belongs(book: str, stem: str) -> bool:
    b = str(book or "").strip().upper()
    s = str(stem or "").strip()
    if not s or s.startswith("_"):
        return False
    if s.lower() in multi._RESERVED_ACCOUNT_STEMS:
        return False
    if s.upper() == b:
        return True
    if len(s) >= 2 and s[0].upper() == b and s[1] in "0123456789_-.":
        return True
    return False


def discover_book_envs(book: str, accounts_dir: Path) -> list[tuple[str, Path]]:
    """Return (account_id, path) for this book, sorted.

    Book D also attaches A_* accounts (invert fill on the shared D plan).
    """
    book = str(book).strip().upper()
    found: list[tuple[str, Path]] = []
    if not accounts_dir.is_dir():
        return found
    for p in sorted(accounts_dir.glob("*.env")):
        if p.name.endswith(".example") or ".example." in p.name:
            continue
        stem = p.stem.strip()
        belong = _stem_belongs(book, stem)
        # D process may also load A_* as reverse-fill peers (one live program).
        if not belong and book == "D" and _stem_belongs("A", stem):
            belong = True
        if not belong:
            continue
        # Optional: BOARD_BOOK override must match if set
        raw = dotenv_values(p)
        bb = str(raw.get("BOARD_BOOK") or "").strip().upper()
        if bb and bb != book and not (book == "D" and bb == "A"):
            logging.getLogger("okxuai.live_book").warning(
                "skip %s: BOARD_BOOK=%s != %s", p.name, bb, book
            )
            continue
        found.append((stem, p))
    return found


def _api_fp(env: dict[str, str]) -> str:
    return (env.get("OKX_LIVE_API_KEY") or env.get("OKX_API_KEY") or "").strip()


def _load_env_file(path: Path) -> dict[str, str]:
    raw = dotenv_values(path)
    return {str(k): str(v) for k, v in raw.items() if k and v is not None}


def _assert_cross_book_keys(
    book: str, my_fps: set[str], accounts_dir: Path
) -> None:
    # A↔D 允许同钥（打板基线可挂 A 号）；仍禁与 C 或其它书撞钥。
    allow_share = {"A", "D"}
    for other in BOOK_RECOMMEND:
        if other == book:
            continue
        if book in allow_share and other in allow_share:
            continue
        for aid, path in discover_book_envs(other, accounts_dir):
            fp = _api_fp(_load_env_file(path))
            if fp and fp in my_fps:
                raise SystemExit(
                    f"拒绝启动 {book}：账号与 {other} 书「{aid}」({path.name}) "
                    f"共用同一 OKX_API_KEY"
                )


def _build_book_trader(
    book: str,
    account_id: str,
    env_path: Path,
    *,
    dry: bool,
    recommend_path: Path,
) -> LiveBoardCrushTrader:
    env = _load_env_file(env_path)
    if not dry and str(env.get("CONFIRM_LIVE") or "").strip().lower() not in {
        "yes",
        "1",
        "true",
        "y",
        "on",
    }:
        raise SystemExit(f"[{account_id}] 请在 {env_path.name} 设置 CONFIRM_LIVE=yes")
    # Force book recommend (ignore flip05 default / wrong BOARD_RECOMMEND)
    os.environ["BOARD_RECOMMEND"] = str(recommend_path)
    ov = multi._ov_from_env(env)
    ov["dry_run"] = dry
    ov["account_id"] = account_id
    ov["book_id"] = book
    ov.setdefault("max_margin_usdt", 0.0)
    # A_* under D process: same D stack, reverse fill (unless env explicitly sets).
    if book == "D" and _stem_belongs("A", account_id) and "bj01_invert_entry" not in ov:
        ov["bj01_invert_entry"] = True
    cfg = config_from_recommend(**ov)
    client = multi._client_from_env(env, dry=dry)
    tr = LiveBoardCrushTrader(client, cfg)
    tr._env_overrides = {
        k: v
        for k, v in env.items()
        if k.startswith("BOARD_") or k in {"OKX_MAX_ORDER_SZ", "OKX_BASE_URL"}
    }
    tr._api_key_fp = _api_fp(env)  # type: ignore[attr-defined]
    return tr


# Live: only D process. A_* accounts attach to D as invert peers.
# C kicked 2026-10-01 — keep recommend path for BT only.
LIVE_BOOKS = ("D",)


def run_book(book: str, argv: list[str] | None = None) -> int:
    book = str(book or "").strip().upper()
    if book not in BOOK_RECOMMEND:
        raise SystemExit(f"unknown book={book!r}; expected A, C, or D")
    if book not in LIVE_BOOKS:
        raise SystemExit(
            f"实盘只跑 D：python scripts/run_live_D.py。"
            f"反手号放 accounts/A_XX.env（会挂进 D 进程并自动 invert）。"
            f"已踢出单独启动 {book}。"
        )

    ap = argparse.ArgumentParser(
        description=f"OKXUAI Strategy {book} live (multi-account)"
    )
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--poll", type=float, default=None)
    ap.add_argument("--no-lock", action="store_true")
    ap.add_argument("--skip-preflight", action="store_true")
    ap.add_argument("--workers", type=int, default=None)
    ap.add_argument("--accounts-dir", default="")
    ap.add_argument(
        "--env",
        default="",
        help="use this env file's API keys; book rules stay this book's recommend",
    )
    args = ap.parse_args(argv)

    root = app_root()
    accounts_dir = Path(args.accounts_dir) if args.accounts_dir else root / "accounts"
    (root / "runs").mkdir(parents=True, exist_ok=True)

    rec_name = BOOK_RECOMMEND[book]
    recommend_path = root / "runs" / rec_name
    if not recommend_path.exists():
        raise SystemExit(f"missing recommend {recommend_path}")

    log_path = root / "runs" / f"live_board_{book}.log"
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        handlers=[
            logging.StreamHandler(sys.stdout),
            logging.FileHandler(log_path, encoding="utf-8"),
        ],
        force=True,
    )
    log = logging.getLogger(f"okxuai.live_{book}")

    env_override = str(args.env or "").strip()
    if env_override:
        env_path = Path(env_override)
        if not env_path.is_file():
            raise SystemExit(f"missing env {env_path}")
        found = [(env_path.stem, env_path)]
        log.warning(
            "book=%s env override %s account=%s; shared-key check skipped",
            book,
            env_path.name,
            env_path.stem,
        )
    else:
        found = discover_book_envs(book, accounts_dir)
    if not found:
        raise SystemExit(
            f"未找到 {book} 账号。请放 accounts/{book}.env 或 "
            f"accounts/{book}1.env / {book}_xxx.env（stem 以 {book} 开头）"
        )
    if book == "D":
        d_ids = [aid for aid, _ in found if _stem_belongs("D", aid)]
        a_ids = [aid for aid, _ in found if _stem_belongs("A", aid)]
        log.info(
            "book=D discover accounts_dir=%s D=%s(%d) A_invert=%s(%d)",
            accounts_dir,
            d_ids,
            len(d_ids),
            a_ids,
            len(a_ids),
        )
        if not a_ids:
            log.warning(
                "book=D 未发现 A_*.env（反手未挂载）。请放 accounts/A_XX.env；"
                "文件名须 A 后接数字/下划线，且不要用 .example 后缀"
            )
    assert_unique_account_state_dirs([aid for aid, _ in found])

    lock = None
    if not args.no_lock and not args.dry_run:
        lock = acquire_board_book_lock(root, book)
        log.info("book=%s lock ok pid=%s n_accounts=%s", book, os.getpid(), len(found))

    traders: list[LiveBoardCrushTrader] = []
    skipped_aids: list[str] = []
    try:
        my_fps: set[str] = set()
        for account_id, env_path in found:
            tr = _build_book_trader(
                book,
                account_id,
                env_path,
                dry=bool(args.dry_run),
                recommend_path=recommend_path,
            )
            if args.poll is not None:
                tr.cfg.poll_sec = float(args.poll)
            account_runs_dir(account_id)
            fp = str(getattr(tr, "_api_key_fp", "") or "")
            if fp:
                my_fps.add(fp)
            if not args.skip_preflight and not args.dry_run:
                checks = tr.preflight()
                eq_row = next((c for c in checks if c.get("name") == "equity"), None)
                if eq_row and not eq_row.get("ok"):
                    # <50U: skip this account only; do not abort the whole book process.
                    log.warning(
                        "[%s] equity < 50U (%.4f), skip account — others continue",
                        account_id,
                        float(eq_row.get("detail") or 0),
                    )
                    skipped_aids.append(str(account_id))
                    continue
                block = tr.preflight_failed(checks)
                if block:
                    raise SystemExit(f"[{account_id}] preflight: {block}")
            traders.append(tr)
            log.info(
                "loaded book=%s account=%s env=%s invert=%s mode=%s thr=%s trail=%s/%s fast=%ss state=%s",
                book,
                account_id,
                env_path.name,
                bool(getattr(tr.cfg, "bj01_invert_entry", False)),
                tr.cfg.day_flow_mode,
                tr.cfg.day_flow_btc_thr,
                tr.cfg.trail_arm,
                tr.cfg.trail_gap,
                float(getattr(tr.cfg, "trail_fast_sec", 0) or 0),
                tr._state_path(),
            )

        if not traders:
            raise SystemExit(
                f"book={book}: 无可用账号（全部因权益<50U 被跳过或未通过 preflight）"
            )

        # Shared entry / 1H prewarm must be led by a D-sided account. Alphabetical
        # A_* before D_* made invert accounts the leader and flipped blag the wrong way.
        traders.sort(
            key=lambda tr: (
                1 if bool(getattr(tr.cfg, "bj01_invert_entry", False)) else 0,
                str(getattr(tr.cfg, "account_id", "") or ""),
            )
        )
        n_d_run = sum(
            1
            for tr in traders
            if not bool(getattr(tr.cfg, "bj01_invert_entry", False))
        )
        n_a_run = len(traders) - n_d_run
        log.info(
            "book=%s runtime loaded D=%d A_invert=%d leader=%s skipped_preflight=%s",
            book,
            n_d_run,
            n_a_run,
            traders[0].cfg.account_id or "default",
            ",".join(skipped_aids) if skipped_aids else "-",
        )
        if book == "D" and n_a_run <= 0:
            log.warning(
                "book=D 运行时无反手 A（文件有也不算）：检查是否 equity<50U 被跳过，"
                "或 A_*.env 未加载成功"
            )

        if not args.dry_run:
            multi.assert_unique_api_keys(traders)
            if not env_override:
                _assert_cross_book_keys(book, my_fps, accounts_dir)

        log.info(
            "book=%s start n=%d recommend=%s dry=%s",
            book,
            len(traders),
            rec_name,
            args.dry_run,
        )

        # Prefer cfg.board_rank_1h (canonical); board_rank_1h is legacy alias only.
        want_1h = bool(getattr(traders[0].cfg, "board_rank_1h", False))
        want_kind = traders[0]._want_freeze_kind()

        if want_1h:
            log.info("BOARD 1H history ensure…")
            er = traders[0].ensure_1h_history_for_board(need_bars=24)
            log.info(
                "1H ensure ok=%s/%s filled=%s fail=%s",
                er.get("ok_n"),
                er.get("n"),
                er.get("filled_n"),
                er.get("fail_n"),
            )

        for tr in traders:
            tr._entries_armed = False
        log.info("BOARD warmup: waiting for %s freeze…", want_kind)
        wr = traders[0].warmup_entry_freeze(
            stop_flag=lambda: False,
            arm=False,
        )
        fr = traders[0]._rank_freeze or {}
        hk = traders[0]._rank_freeze_key
        if (
            not wr.get("ok")
            or not fr.get("rets")
            or not hk
            or str(fr.get("kind") or "") != want_kind
        ):
            raise SystemExit(
                f"{want_kind}冻榜未就绪: wr={wr} kind={fr.get('kind')}"
            )
        for tr in traders:
            tr.apply_freeze_snapshot(
                hk,
                kind=str(fr.get("kind") or wr.get("kind") or ""),
                rets=dict(fr.get("rets") or {}),
                vols=dict(fr.get("vols") or {}),
            )
            tr._entries_armed = True
        log.info("BOARD warmup done kind=%s n=%s", wr.get("kind"), wr.get("n_rets"))

        if args.once:
            now = datetime.now(BJ)
            needers = [tr for tr in traders if multi._may_need_entry_board(tr, now)]
            for aid, out, err in multi.parallel_tick_round(
                traders, needers=needers, max_workers=args.workers
            ):
                if err is not None:
                    print({"book": book, "account": aid, "error": str(err)})
                else:
                    print(
                        {
                            "book": book,
                            "account": aid,
                            "action": (out or {}).get("action"),
                            "equity": (out or {}).get("equity"),
                            "open_legs": (out or {}).get("open_legs"),
                        }
                    )
            return 0

        stop = {"flag": False}
        if want_1h:
            # Every account must see the peer list. Tick wait_shared_entry only
            # when len(peers)>1; leader-only peers made followers solo-pick,
            # skip, and mark the wave done when freeze arrived late (CZD opened,
            # D_dl/D_wl/A_wl missed 2026-12-21 h00/h01).
            peer_list = list(traders)
            for tr in traders:
                tr._entry_prep_peers = peer_list
            traders[0].start_1h_board_prewarm(stop_flag=lambda: bool(stop["flag"]))

        def _sig(signum, _f):  # noqa: ANN001
            log.warning("signal %s", signum)
            stop["flag"] = True
            if want_1h:
                try:
                    traders[0].stop_1h_board_prewarm()
                except Exception:
                    pass

        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                signal.signal(sig, _sig)
            except Exception:
                pass

        poll = max(5.0, min(float(t.cfg.poll_sec) for t in traders))
        tick_w = (
            args.workers
            if args.workers and args.workers > 0
            else multi._default_tick_workers()
        )
        log.info(
            "parallel ticks book=%s workers=%s n_accounts=%s",
            book,
            min(tick_w, len(traders)),
            len(traders),
        )
        while not stop["flag"]:
            # Do not start a round in the last 1.5s of the hour — that round
            # skips shared freeze (prior hour still "ready") and each account
            # rebuilds alone after :00 (17:00 cost ~20s).
            multi.sleep_if_near_hour_boundary(
                guard_sec=8.0,
                pad_sec=0.05,
                stop_flag=lambda: bool(stop["flag"]),
            )
            if stop["flag"]:
                break
            t0 = time.time()
            now = datetime.now(BJ)
            if want_1h:
                try:
                    traders[0].ensure_next_hour_board_stage()
                except Exception as e:
                    log.warning("hour board stage: %s", e)
            needers = [tr for tr in traders if multi._may_need_entry_board(tr, now)]
            round_out: list = []
            for aid, out, err in multi.parallel_tick_round(
                traders, needers=needers, max_workers=args.workers
            ):
                round_out.append((aid, out, err))
                if stop["flag"]:
                    break
                if err is not None:
                    continue
                log.info(
                    "tick book=%s account=%s action=%s open=%s eq=%s",
                    book,
                    aid,
                    (out or {}).get("action"),
                    (out or {}).get("open_legs"),
                    (out or {}).get("equity"),
                )
            if multi.retry_immediately_for_hour_freeze(round_out, now=now):
                log.info("hour-open freeze not ready — retry tick now (skip 30s poll)")
                time.sleep(0.05)
                continue
            elapsed = time.time() - t0
            remain = max(0.0, float(poll) - elapsed)
            deadline = time.time() + remain
            try:
                until_h = float(multi.seconds_until_bj_hour_open(pad_sec=0.05))
                until_st = float(multi.seconds_until_bj_hour_stage())
                if until_st > 0:
                    deadline = min(deadline, time.time() + until_st)
                if until_h > 0:
                    deadline = min(deadline, time.time() + until_h)
            except Exception:
                pass
            fasts = [
                float(getattr(tr.cfg, "trail_fast_sec", 0) or 0)
                for tr in traders
                if tr._trail_on()
                and float(getattr(tr.cfg, "trail_fast_sec", 0) or 0) > 0
            ]
            fast = min(fasts) if fasts else 0.0
            if fast <= 0 or remain <= 0:
                multi.sleep_for_poll(poll, elapsed)
                continue
            while not stop["flag"]:
                # Leave the last ~3s for hour-open snap (16:00 trail held :00–:12).
                try:
                    until_open = float(
                        multi.seconds_until_bj_hour_open(pad_sec=0.0)
                    )
                except Exception:
                    until_open = 999.0
                if 0.0 < until_open <= 3.0:
                    time.sleep(max(0.0, until_open + 0.05))
                    break
                rem = deadline - time.time()
                if rem <= 0:
                    break
                time.sleep(min(fast, rem))
                if stop["flag"] or time.time() >= deadline - 1e-6:
                    break
                _trail_fast_all_parallel(traders)
        if want_1h:
            try:
                traders[0].stop_1h_board_prewarm()
            except Exception:
                pass
        return 0
    finally:
        if lock is not None:
            try:
                lock.release()
            except Exception:
                pass


if __name__ == "__main__":
    raise SystemExit(run_book(os.environ.get("BOARD_BOOK") or "A"))
