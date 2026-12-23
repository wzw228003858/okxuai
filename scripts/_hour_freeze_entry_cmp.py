# -*- coding: utf-8 -*-
"""每个整点对一次：实盘冻榜时刻/开仓时刻 vs 回测 open(H)/open(H-6)。

只读日志和本地 K。缺开盘才补拉并落盘。不改实盘、不下单。
"""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

BJ = timezone(timedelta(hours=8))
ROOT = Path(__file__).resolve().parents[1]
LOG = ROOT / "runs" / "live_board_D.log"
FREEZE = ROOT / "runs" / "board_freeze_cache"
OUT = ROOT / "runs" / "bt_flows" / "hour_freeze_entry_cmp.jsonl"


def _opens(inst: str, h_ms: int, h6_ms: int):
    from okxuai.history import load_stored_candles

    rows = load_stored_candles(inst, "1H") or []
    by = {}
    for r in rows:
        try:
            by[int(float(r[0]))] = float(r[1])
        except Exception:
            pass
    return by.get(h_ms), by.get(h6_ms)


def _book_accounts() -> list[str]:
    acc = ROOT / "accounts"
    found = []
    if not acc.is_dir():
        return found
    for p in sorted(acc.glob("D*.env")):
        stem = p.stem.strip()
        if not stem or stem.startswith("_") or stem.endswith(".example"):
            continue
        if stem.upper() == "D" or (len(stem) >= 2 and stem[0].upper() == "D" and stem[1] in "0123456789_-."):
            found.append(stem)
    return found


def _order_body(line: str) -> str:
    body = line.split("INFO] ", 1)[-1].strip()
    if body.startswith("WARNING] "):
        body = line.split("WARNING] ", 1)[-1].strip()
    return body


def _is_order_line(line: str) -> bool:
    if "SIM ORDER" in line:
        return True
    if "foreign" in line:
        return False
    return " LONG " in line or " SHORT " in line


def _in_open_window(line: str, hour: datetime) -> bool:
    """First 8 minutes of the clock hour. Later restarts in the same hour stay out."""
    try:
        ts = datetime.strptime(line[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=BJ)
    except Exception:
        return False
    return ts >= hour and ts < hour + timedelta(minutes=8)


def _group_orders(text: list[str], hour: datetime) -> dict[str, list[str]]:
    """Split the hour's sim orders across accounts.

    Parallel ticks interleave lines. Each account's size (margin/leg) is monotone
    with contract size, so the same coin is zipped small-to-large onto accounts.
    Lines that already carry account= are used as-is.
    """
    cur = ""
    plans: list[dict] = []
    tagged: dict[str, list[str]] = {}
    loose: list[tuple[str, float, str]] = []
    for line in text:
        if not _in_open_window(line, hour):
            continue
        if "shared entry use account=" in line:
            cur = line.split("shared entry use account=", 1)[1].split()[0].strip()
            continue
        if "size plan session=" in line and "margin/leg=" in line and cur:
            try:
                margin = float(line.split("margin/leg=", 1)[1].split()[0])
            except Exception:
                margin = 0.0
            try:
                pending = int(line.split("pending=", 1)[1].split()[0])
            except Exception:
                pending = 0
            held_s = ""
            if "held=" in line:
                held_s = line.split("held=", 1)[1].strip()
            plans.append(
                {
                    "account": cur,
                    "margin": margin,
                    "pending": pending,
                    "held": held_s,
                    "orders": [],
                }
            )
            continue
        if not _is_order_line(line):
            continue
        body = f"{line[:23]} {_order_body(line)}"
        acct = ""
        sz = 0.0
        inst = ""
        for part in body.replace(",", " ").split():
            if part.startswith("account="):
                acct = part.split("=", 1)[1]
            elif part.startswith("sz="):
                try:
                    sz = float(part.split("=", 1)[1])
                except Exception:
                    sz = 0.0
            elif part.startswith("inst="):
                inst = part.split("=", 1)[1]
        if acct:
            tagged.setdefault(acct, []).append(body)
            continue
        loose.append((inst, sz, body))

    if loose and plans:
        by_inst: dict[str, list[tuple[float, str]]] = {}
        for inst, sz, body in loose:
            by_inst.setdefault(inst, []).append((sz, body))
        for inst, rows in by_inst.items():
            rows.sort(key=lambda x: x[0])
            cands = [
                p
                for p in plans
                if p["pending"] > 0 and inst not in p["held"] and len(p["orders"]) < p["pending"]
            ]
            cands.sort(key=lambda p: float(p["margin"]))
            for (sz, body), plan in zip(rows, cands):
                plan["orders"].append(body)
                _ = sz

    out: dict[str, list[str]] = {}
    for name in _book_accounts():
        out[name] = list(tagged.get(name) or [])
    for plan in plans:
        name = str(plan["account"])
        out.setdefault(name, [])
        if name not in tagged:
            out[name].extend(plan["orders"])
    for name, rows in tagged.items():
        out.setdefault(name, [])
        if name not in {p["account"] for p in plans}:
            out[name] = rows
    return out


def _cmp(hour: datetime) -> dict:
    from okxuai.history import ensure_candles

    key = hour.strftime("%Y-%m-%dT%H")
    fp = FREEZE / f"{key}_1h.json"
    h_ms = int(hour.timestamp() * 1000)
    h6 = h_ms - 6 * 3600 * 1000
    text = LOG.read_text(encoding="utf-8", errors="replace").splitlines()
    day = hour.strftime("%Y-%m-%d")
    hh = hour.strftime("%H")
    stamp = f"{day} {hh}:"
    rank_t = disk_t = t59_t = order_t = None
    src = ""
    by_acct = _group_orders(text, hour)
    for name in _book_accounts():
        by_acct.setdefault(name, [])
    orders = [o for name in by_acct for o in by_acct[name]]
    order_t = None
    for o in orders:
        ts = o[:23]
        if order_t is None or ts < order_t:
            order_t = ts
    for line in text:
        if stamp not in line and f"hour={key}" not in line and f"hour_ts=" not in line:
            continue
        if f"stage+boundary hour={key}" in line:
            rank_t = line[:23]
            if "open_src=" in line:
                src = line.split("open_src=", 1)[-1].strip()
        elif f"FREEZE disk save hour={key}" in line:
            disk_t = line[:23]
        elif "t59 win" in line and (stamp in line or f"hour_ts={h_ms}" in line):
            t59_t = line[:23]
        elif f"open-Nh rank hour={key}" in line and "open_src=" in line:
            src = line.split("open_src=", 1)[-1].strip()
            if rank_t is None:
                rank_t = line[:23]
    row = {
        "hour": key,
        "rank_bj": rank_t,
        "t59_bj": t59_t,
        "disk_bj": disk_t,
        "first_order_bj": order_t,
        "orders": orders,
        "orders_by_account": by_acct,
        "open_src": src,
        "entry_hour": hour.hour in (0, 1),
    }
    if not fp.is_file():
        row["error"] = "no freeze file"
        return row
    fr = json.loads(fp.read_text(encoding="utf-8"))
    rets = {str(k): float(v) for k, v in (fr.get("rets") or {}).items()}
    have = {}
    missing = []
    for inst in rets:
        o, o6 = _opens(inst, h_ms, h6)
        if o and o6 and o > 0 and o6 > 0:
            have[inst] = (o, o6)
        else:
            missing.append(inst)
    for inst in missing:
        try:
            ensure_candles(
                inst, "1H", limit=48, refresh_tip=True, tip_limit=12, min_bars=8, seed_months=0
            )
        except Exception:
            pass
        o, o6 = _opens(inst, h_ms, h6)
        if o and o6 and o > 0 and o6 > 0:
            have[inst] = (o, o6)
    diffs = []
    for inst, (o, o6) in have.items():
        bt = o / o6 - 1.0
        bp = (rets[inst] - bt) * 10000.0
        diffs.append((abs(bp), bp, inst))
    diffs.sort(reverse=True)
    n = len(diffs)

    def order(pairs):
        return [k for k, _ in sorted(pairs, key=lambda kv: kv[1], reverse=True)]

    live_order = order(list(rets.items()))
    bt_order = order([(i, have[i][0] / have[i][1] - 1) for i in have])
    row.update(
        {
            "n": n,
            "n_live": len(rets),
            "le1": sum(a <= 1 for a, *_ in diffs),
            "le5": sum(a <= 5 for a, *_ in diffs),
            "le10": sum(a <= 10 for a, *_ in diffs),
            "med_bp": round(diffs[n // 2][0], 2) if diffs else None,
            "worst": (
                f"{diffs[0][2].split('-')[0]} {diffs[0][1]:+.2f}bp" if diffs else ""
            ),
            "top10_same": live_order[:10] == bt_order[:10],
            "top10_live": [x.split("-")[0] for x in live_order[:10]],
            "top10_bt": [x.split("-")[0] for x in bt_order[:10]],
            "saved_bj": fr.get("saved_bj"),
        }
    )
    return row


def _line(row: dict) -> str:
    if row.get("error"):
        return f"HOUR {row['hour']} 冻榜文件缺失 单数={len(row.get('orders') or [])}"
    live10 = row.get("top10_live") or []
    bt10 = row.get("top10_bt") or []
    same_set = set(live10) == set(bt10) and bool(live10)
    lines = [
        f"HOUR {row['hour']}",
        f"  冻榜 {row.get('rank_bj') or '-'}",
        f"  t59 {row.get('t59_bj') or '-'}",
        f"  落盘 {row.get('disk_bj') or '-'}",
        f"  首单 {row.get('first_order_bj') or '无'}",
    ]
    by_acct = row.get("orders_by_account") or {}
    if not by_acct:
        lines.append("  单 无")
    for name in by_acct:
        got = by_acct[name]
        lines.append(f"  账号 {name} {len(got)}笔" if got else f"  账号 {name} 没开")
        lines.extend(f"    {o}" for o in got)
    lines.append(
        f"  涨跌幅榜 实盘/回测前10{'一致' if row.get('top10_same') else '顺序不同'}"
        f"{' 名单相同' if same_set and not row.get('top10_same') else ''}"
        f" n={row.get('n')}/{row.get('n_live')} med={row.get('med_bp')}bp worst={row.get('worst')}"
    )
    lines.append(f"  实盘前10 {' '.join(live10)}")
    lines.append(f"  回测前10 {' '.join(bt10)}")
    lines.append(f"  open_src {row.get('open_src') or '-'}")
    return "\n".join(lines)


def _live_legs(orders: list[str]) -> list[tuple[str, str]]:
    legs = []
    for raw in orders:
        side = inst = ""
        for part in raw.replace(",", " ").split():
            if part.startswith("side="):
                side = part.split("=", 1)[1]
            elif part.startswith("inst="):
                inst = part.split("=", 1)[1]
        if side and inst:
            legs.append((side, inst))
    return legs


def _bt_order_lines(text: str) -> list[str]:
    out = []
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("long ") or line.startswith("short "):
            out.append(line)
    return out


def _bt_legs(lines: list[str]) -> list[tuple[str, str]]:
    legs = []
    for line in lines:
        bits = line.split()
        if len(bits) >= 2 and bits[0] in {"long", "short"}:
            legs.append((bits[0], bits[1]))
    return legs


def _brief(legs: list[tuple[str, str]]) -> str:
    return " ".join(f"{s}:{i.split('-')[0]}" for s, i in legs) or "无"


def _bt_print(row: dict, bt_text: str) -> str:
    orders = _bt_order_lines(bt_text)
    bt = _bt_legs(orders)
    lines = [f"HOUR {row['hour']} 回测单"]
    if orders:
        lines.extend(f"  {o}" for o in orders)
    else:
        lines.append("  无")
    by_acct = row.get("orders_by_account") or {"": row.get("orders") or []}
    if not by_acct:
        lines.append("  实盘没开")
    for name, raw in by_acct.items():
        live = _live_legs(raw)
        label = name or "实盘"
        if live == bt and live:
            lines.append(f"  {label} 与回测一致")
        elif not live and not bt:
            lines.append(f"  {label} 都没开")
        elif not live:
            lines.append(f"  {label} 没开  回测 {_brief(bt)}")
        elif live == bt:
            lines.append(f"  {label} 与回测一致")
        else:
            lines.append(f"  {label} 不一致  实盘 {_brief(live)}  回测 {_brief(bt)}")
    return "\n".join(lines)


def _emit(text: str) -> None:
    """Console is often GBK. A bad byte must not kill the hourly loop."""
    enc = getattr(sys.stdout, "encoding", None) or "utf-8"
    data = text.encode(enc, errors="replace")
    buf = getattr(sys.stdout, "buffer", None)
    if buf is not None:
        buf.write(data)
        buf.flush()
        return
    sys.stdout.write(data.decode(enc, errors="replace"))
    sys.stdout.flush()


def main() -> None:
    now = datetime.now(BJ)
    # Next whole hour. 10:00 is already reported.
    nxt = (now + timedelta(hours=1)).replace(minute=0, second=20, microsecond=0)
    if now.minute == 0 and now.second < 20:
        nxt = now.replace(second=20, microsecond=0)
    print(f"next {nxt.strftime('%Y-%m-%d %H:%M:%S')}", flush=True)
    while True:
        wait = (nxt - datetime.now(BJ)).total_seconds()
        if wait > 0:
            time.sleep(wait)
        hour = nxt.replace(second=0, microsecond=0)
        row = None
        for _ in range(8):
            row = _cmp(hour)
            if not row.get("error"):
                break
            time.sleep(20)
        assert row is not None
        OUT.parent.mkdir(parents=True, exist_ok=True)
        with OUT.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        _emit(_line(row) + "\n")
        import subprocess

        proc = subprocess.Popen(
            [
                sys.executable,
                str(ROOT / "scripts" / "_bt_hour_as_open0.py"),
                hour.strftime("%Y-%m-%dT%H"),
                "144.5992",
            ],
            cwd=str(ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        chunks: list[str] = []
        assert proc.stdout is not None
        for line in proc.stdout:
            chunks.append(line)
            _emit(line)
        proc.wait()
        _emit(_bt_print(row, "".join(chunks)) + "\n")
        nxt = (hour + timedelta(hours=1)).replace(second=20, microsecond=0)


if __name__ == "__main__":
    main()
