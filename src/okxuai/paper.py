"""Local paper grid simulator — no exchange orders; uses real public candles."""
from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Any

from .params import GridParams


class PaperGridStore:
    def __init__(self, runs_dir: Path) -> None:
        self.runs_dir = runs_dir
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self.active_path = self.runs_dir / "paper_active.json"

    def _load_active(self) -> dict[str, Any]:
        if not self.active_path.exists():
            return {"bots": {}}
        return json.loads(self.active_path.read_text(encoding="utf-8"))

    def _save_active(self, data: dict[str, Any]) -> None:
        self.active_path.write_text(json.dumps(data, indent=2), encoding="utf-8")

    def create(self, params: GridParams) -> dict[str, Any]:
        algo_id = str(int(time.time() * 1000)) + str(uuid.uuid4().int)[:6]
        min_px = float(params.min_px)
        max_px = float(params.max_px)
        n = int(params.grid_num)
        step = (max_px - min_px) / n
        levels = [round(min_px + step * i, 1) for i in range(n + 1)]
        bot = {
            "algoId": algo_id,
            "algoOrdType": "contract_grid",
            "state": "running_paper",
            "params": params.to_dict(),
            "levels": levels,
            "fills": [],
            "realizedPnl": 0.0,
            "createdAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        data = self._load_active()
        data["bots"][algo_id] = bot
        self._save_active(data)
        out = self.runs_dir / f"paper_{algo_id}.json"
        out.write_text(json.dumps(bot, indent=2), encoding="utf-8")
        return {"code": "0", "data": [{"algoId": algo_id, "sCode": "0", "sMsg": "paper_created"}]}

    def list_pending(self) -> dict[str, Any]:
        data = self._load_active()
        rows = [b for b in data["bots"].values() if b.get("state") == "running_paper"]
        return {"code": "0", "data": rows}

    def details(self, algo_id: str) -> dict[str, Any]:
        data = self._load_active()
        bot = data["bots"].get(algo_id)
        if not bot:
            raise RuntimeError(f"paper algoId not found: {algo_id}")
        return {"code": "0", "data": [bot]}

    def simulate_fills_from_candles(self, algo_id: str, candles: list[list]) -> dict[str, Any]:
        """Walk candles low/high to count grid crossings (friction proxy)."""
        data = self._load_active()
        bot = data["bots"].get(algo_id)
        if not bot:
            raise RuntimeError(f"paper algoId not found: {algo_id}")
        levels = bot["levels"]
        fills = list(bot.get("fills") or [])
        pnl = float(bot.get("realizedPnl") or 0.0)
        # Rough per-grid edge: half step * contract notionals simplified as 0.02 USDT * sz_factor
        step = (levels[-1] - levels[0]) / max(len(levels) - 1, 1)
        edge = step * 0.001  # symbolic friction unit in quote
        for c in reversed(candles):  # oldest first
            lo, hi = float(c[3]), float(c[2])
            for i in range(len(levels) - 1):
                a, b = levels[i], levels[i + 1]
                if lo <= a <= hi or lo <= b <= hi:
                    fills.append(
                        {
                            "px": round((a + b) / 2, 1),
                            "ts": c[0],
                            "pnl": round(edge, 6),
                        }
                    )
                    pnl += edge
        bot["fills"] = fills[-200:]
        bot["realizedPnl"] = round(pnl, 6)
        data["bots"][algo_id] = bot
        self._save_active(data)
        (self.runs_dir / f"paper_{algo_id}.json").write_text(
            json.dumps(bot, indent=2), encoding="utf-8"
        )
        return {"code": "0", "data": [bot]}

    def stop(self, algo_id: str) -> dict[str, Any]:
        data = self._load_active()
        bot = data["bots"].get(algo_id)
        if not bot:
            raise RuntimeError(f"paper algoId not found: {algo_id}")
        bot["state"] = "stopped_paper"
        bot["stoppedAt"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        data["bots"][algo_id] = bot
        self._save_active(data)
        (self.runs_dir / f"paper_{algo_id}.json").write_text(
            json.dumps(bot, indent=2), encoding="utf-8"
        )
        return {"code": "0", "data": [{"algoId": algo_id, "sCode": "0", "sMsg": "paper_stopped"}]}
