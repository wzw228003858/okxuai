#!/usr/bin/env python3
"""XAU contract grid runner — demo / paper / live (gated)."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.client import OkxClient  # noqa: E402
from okxuai.params import compute_grid_params, pick_margin  # noqa: E402
from okxuai.paper import PaperGridStore  # noqa: E402

RUNS = ROOT / "runs"
SKILLS_NOTES = ROOT / "skills" / "PARAM_NOTES.md"


def load_env() -> None:
    load_dotenv(ROOT / ".env", override=True)


def mode() -> str:
    return (os.getenv("OKX_MODE") or "demo").strip().lower()


def make_client(force_live: bool = False) -> OkxClient:
    m = "live" if force_live else mode()
    if m == "live":
        if (os.getenv("CONFIRM_LIVE") or "").strip().lower() not in {"yes", "1", "true"}:
            raise SystemExit(
                "Refusing live mode: set CONFIRM_LIVE=yes in .env after explicit user approval."
            )
        key = os.getenv("OKX_LIVE_API_KEY") or os.getenv("OKX_API_KEY")
        secret = os.getenv("OKX_LIVE_API_SECRET") or os.getenv("OKX_API_SECRET")
        phrase = os.getenv("OKX_LIVE_API_PASSPHRASE") or os.getenv("OKX_API_PASSPHRASE")
        demo = False
    else:
        key = os.getenv("OKX_API_KEY")
        secret = os.getenv("OKX_API_SECRET")
        phrase = os.getenv("OKX_API_PASSPHRASE")
        demo = m == "demo"
    if not (key and secret and phrase):
        raise SystemExit(
            f"Missing API credentials for mode={m}. Fill OKX_API_* in .env "
            f"(demo keys required for OKX_MODE=demo)."
        )
    return OkxClient(
        key,
        secret,
        phrase,
        base_url=os.getenv("OKX_BASE_URL") or "https://www.okx.com",
        demo=demo,
    )


def public_client() -> OkxClient:
    # Public market calls ignore auth; dummy keys ok
    return OkxClient("x", "y", "z", demo=False)


def write_run(name: str, payload: dict) -> Path:
    RUNS.mkdir(parents=True, exist_ok=True)
    path = RUNS / name
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def cmd_verify(_: argparse.Namespace) -> int:
    m = mode()
    pub = public_client()
    inst = os.getenv("INST_ID") or "XAU-USDT-SWAP"
    ticker = pub.get_ticker(inst)
    last = ticker["data"][0]["last"]
    print(f"[market] {inst} last={last}")

    if m == "paper":
        store = PaperGridStore(RUNS)
        pending = store.list_pending()
        print(f"[paper] pending bots={len(pending['data'])}")
        write_run(
            "verify_paper.json",
            {"mode": "paper", "ticker": ticker["data"][0], "pending": pending["data"]},
        )
        print("[ok] paper verify passed")
        return 0

    # try demo/live auth
    try:
        client = make_client()
        bal = client.get_balance("USDT")
        details = bal["data"][0].get("details") or []
        usdt = next((d for d in details if d.get("ccy") == "USDT"), None)
        avail = float((usdt or {}).get("availBal") or (usdt or {}).get("eq") or 0)
        grids = client.grid_orders_pending("contract_grid", inst)
        print(f"[account] mode={m} demo={client.demo} USDT_avail≈{avail}")
        print(f"[grid] pending={len(grids.get('data') or [])}")
        write_run(
            f"verify_{m}.json",
            {
                "mode": m,
                "demo_header": client.demo,
                "avail_usdt": avail,
                "ticker": ticker["data"][0],
                "pending_grids": grids.get("data") or [],
            },
        )
        print(f"[ok] {m} verify passed")
        return 0
    except SystemExit as e:
        print(f"[warn] {m} credentials missing: {e}")
        if m == "demo":
            write_run(
                "verify_demo_failed.json",
                {
                    "error": str(e),
                    "hint": "Provide OKX demo API keys in OKX_API_* or set OKX_MODE=paper",
                },
            )
            return 2
        raise
    except Exception as e:
        print(f"[warn] {m} auth failed: {e}")
        if m == "demo":
            print("[fallback] demo auth failed → use OKX_MODE=paper for local loop")
            write_run(
                "verify_demo_failed.json",
                {"error": str(e), "hint": "Provide OKX demo API keys or set OKX_MODE=paper"},
            )
            return 2
        raise


def cmd_params(_: argparse.Namespace) -> int:
    inst = os.getenv("INST_ID") or "XAU-USDT-SWAP"
    pub = public_client()
    ticker = pub.get_ticker(inst)["data"][0]
    candles = pub.get_candles(inst, "1D", 7)["data"]
    last = float(ticker["last"])

    avail = 0.0
    m = mode()
    if m in {"demo", "live"}:
        try:
            client = make_client()
            bal = client.get_balance("USDT")
            details = bal["data"][0].get("details") or []
            usdt = next((d for d in details if d.get("ccy") == "USDT"), None)
            avail = float((usdt or {}).get("availBal") or (usdt or {}).get("eq") or 0)
        except Exception as e:
            print(f"[warn] balance unavailable ({e}); using default margin caps")
            avail = float(os.getenv("MAX_MARGIN_USDT") or 100)

    if m == "paper" and avail <= 0:
        avail = float(os.getenv("MAX_MARGIN_USDT") or 100)

    sz = pick_margin(
        avail,
        max_margin=float(os.getenv("MAX_MARGIN_USDT") or 100),
        pct=float(os.getenv("MARGIN_PCT") or 0.05),
    )
    gn = os.getenv("GRID_NUM")
    params = compute_grid_params(
        candles,
        last,
        inst_id=inst,
        direction=os.getenv("DIRECTION") or "neutral",
        lever=os.getenv("LEVER") or "2",
        sz=f"{sz:.2f}",
        grid_num=int(gn) if gn else None,
        range_band=float(os.getenv("RANGE_BAND") or 0.9),
        sl_ratio=os.getenv("SL_RATIO") or "0.1",
        mode=m,
    )
    path = write_run("params_latest.json", params.to_dict())
    print(json.dumps(params.to_dict(), indent=2))
    print(f"[ok] wrote {path}")
    return 0


def _load_params() -> dict:
    path = RUNS / "params_latest.json"
    if not path.exists():
        raise SystemExit("Run `python -m scripts.run_grid params` first")
    return json.loads(path.read_text(encoding="utf-8"))


def cmd_create(_: argparse.Namespace) -> int:
    m = mode()
    p = _load_params()
    from okxuai.params import GridParams

    params = GridParams(**{k: p[k] for k in GridParams.__dataclass_fields__})
    print("[confirm] creating contract_grid with:")
    print(json.dumps(params.to_create_payload(), indent=2))

    if m == "paper":
        store = PaperGridStore(RUNS)
        resp = store.create(params)
        write_run(
            "create_latest.json",
            {"mode": "paper", "params": params.to_dict(), "response": resp},
        )
        print(json.dumps(resp, indent=2))
        print("[ok] paper grid created")
        return 0

    if m == "live":
        make_client(force_live=True)  # gate check
    client = make_client()
    resp = client.grid_create(params.to_create_payload())
    write_run(
        f"create_{m}_{int(time.time())}.json",
        {"mode": m, "params": params.to_dict(), "response": resp},
    )
    write_run("create_latest.json", {"mode": m, "params": params.to_dict(), "response": resp})
    print(json.dumps(resp, indent=2))
    print(f"[ok] {m} grid created")
    return 0


def _algo_id_from_latest() -> str:
    latest = RUNS / "create_latest.json"
    if not latest.exists():
        raise SystemExit("No create_latest.json — create a grid first")
    data = json.loads(latest.read_text(encoding="utf-8"))
    rows = (data.get("response") or {}).get("data") or []
    if not rows:
        raise SystemExit(f"No algoId in create response: {data}")
    return str(rows[0]["algoId"])


def cmd_monitor(args: argparse.Namespace) -> int:
    m = mode()
    algo_id = args.algo_id or _algo_id_from_latest()
    inst = os.getenv("INST_ID") or "XAU-USDT-SWAP"
    if m == "paper":
        store = PaperGridStore(RUNS)
        pub = public_client()
        candles = pub.get_candles(inst, "1H", 48)["data"]
        store.simulate_fills_from_candles(algo_id, candles)
        details = store.details(algo_id)
        write_run("monitor_latest.json", {"mode": "paper", "details": details})
        print(json.dumps(details, indent=2)[:4000])
        print("[ok] paper monitor updated")
        return 0

    client = make_client()
    details = client.grid_order_details("contract_grid", algo_id)
    live = client.grid_sub_orders("contract_grid", algo_id, "live")
    filled = client.grid_sub_orders("contract_grid", algo_id, "filled")
    out = {
        "mode": m,
        "algoId": algo_id,
        "details": details.get("data"),
        "live_sub": live.get("data"),
        "filled_sub": filled.get("data"),
    }
    write_run("monitor_latest.json", out)
    print(json.dumps(out, indent=2)[:4000])
    print("[ok] monitor snapshot saved")
    return 0


def cmd_stop(args: argparse.Namespace) -> int:
    m = mode()
    algo_id = args.algo_id or _algo_id_from_latest()
    inst = os.getenv("INST_ID") or "XAU-USDT-SWAP"
    stop_type = args.stop_type or "1"
    if m == "paper":
        store = PaperGridStore(RUNS)
        resp = store.stop(algo_id)
        write_run("stop_latest.json", {"mode": "paper", "response": resp})
        print(json.dumps(resp, indent=2))
        print("[ok] paper grid stopped")
        return 0
    client = make_client()
    resp = client.grid_stop(algo_id, inst, "contract_grid", stop_type)
    write_run("stop_latest.json", {"mode": m, "response": resp})
    print(json.dumps(resp, indent=2))
    print(f"[ok] {m} grid stopped")
    return 0


def cmd_loop(_: argparse.Namespace) -> int:
    """Full stage-1 loop: verify → params → create → monitor → stop."""
    m = mode()
    print(f"=== stage-1 loop mode={m} ===")
    rc = cmd_verify(argparse.Namespace())
    if rc == 2 and m == "demo":
        print("[auto] demo unavailable → OKX_MODE=paper for stage-1 loop")
        os.environ["OKX_MODE"] = "paper"
        # Persist so subsequent CLI invocations match completed loop
        env_path = ROOT / ".env"
        text = env_path.read_text(encoding="utf-8-sig") if env_path.exists() else ""
        if "OKX_MODE=" in text:
            lines = []
            for line in text.splitlines():
                if line.startswith("OKX_MODE="):
                    lines.append("OKX_MODE=paper")
                else:
                    lines.append(line)
            env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        else:
            env_path.write_text(text + "\nOKX_MODE=paper\n", encoding="utf-8")
        rc = cmd_verify(argparse.Namespace())
    if rc != 0:
        return rc
    rc = cmd_params(argparse.Namespace())
    if rc != 0:
        return rc
    rc = cmd_create(argparse.Namespace())
    if rc != 0:
        return rc
    rc = cmd_monitor(argparse.Namespace(algo_id=None))
    if rc != 0:
        return rc
    rc = cmd_stop(argparse.Namespace(algo_id=None, stop_type="1"))
    write_run(
        "loop_complete.json",
        {
            "mode": mode(),
            "completed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "stage": "demo_or_paper_loop_ok",
            "promote_live": "set OKX_MODE=live and CONFIRM_LIVE=yes after user approval",
        },
    )
    print("[ok] stage-1 loop complete")
    return 0


def cmd_promote_check(_: argparse.Namespace) -> int:
    """Prepare live promotion checklist without placing live orders."""
    live_key = os.getenv("OKX_LIVE_API_KEY") or ""
    checklist = {
        "live_keys_present": bool(live_key),
        "confirm_live": os.getenv("CONFIRM_LIVE"),
        "required_steps": [
            "1. Fill OKX_LIVE_API_* with live keys",
            "2. User explicitly says 切实盘",
            "3. Set OKX_MODE=live and CONFIRM_LIVE=yes",
            "4. python -m scripts.run_grid params && create (small sz)",
        ],
        "blocked": (os.getenv("CONFIRM_LIVE") or "").lower() not in {"yes", "1", "true"},
    }
    path = write_run("promote_live_checklist.json", checklist)
    print(json.dumps(checklist, indent=2))
    print(f"[ok] wrote {path} (no live order placed)")
    return 0


def main() -> int:
    load_env()
    parser = argparse.ArgumentParser(description="OKX XAU contract grid runner")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("verify", help="Verify connectivity")
    sub.add_parser("params", help="Compute grid params from XAU market")
    sub.add_parser("create", help="Create contract_grid")
    p_mon = sub.add_parser("monitor", help="Monitor grid")
    p_mon.add_argument("--algo-id")
    p_stop = sub.add_parser("stop", help="Stop grid")
    p_stop.add_argument("--algo-id")
    p_stop.add_argument("--stop-type", default="1")
    sub.add_parser("loop", help="Run full stage-1 create→monitor→stop loop")
    sub.add_parser("promote-check", help="Live promotion checklist (no orders)")
    args = parser.parse_args()
    handlers = {
        "verify": cmd_verify,
        "params": cmd_params,
        "create": cmd_create,
        "monitor": cmd_monitor,
        "stop": cmd_stop,
        "loop": cmd_loop,
        "promote-check": cmd_promote_check,
    }
    return handlers[args.cmd](args)


if __name__ == "__main__":
    raise SystemExit(main())
