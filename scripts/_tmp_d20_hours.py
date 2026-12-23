import json
from pathlib import Path

rec = Path(r"D:\okxuai\runs\recommend_F_D_bj01_ps60_h1div.json")
r = json.loads(rec.read_text(encoding="utf-8"))
print("bj01_entry_hours", r.get("bj01_entry_hours"))
print("note", (r.get("note") or "")[:80])

for aid in ["D_czd", "D_dl", "D_wzwzh", "D_wl", "D_ry"]:
    p = Path(rf"D:\okxuai\runs\accounts\{aid}\live_board_crush_latest.json")
    if not p.exists():
        print(aid, "no latest")
        continue
    j = json.loads(p.read_text(encoding="utf-8"))
    print(
        aid,
        "action=",
        j.get("last_action"),
        "reason=",
        j.get("last_reason") or j.get("reason"),
        "n_open=",
        len(j.get("open_legs") or {}),
        "waves=",
        (j.get("bj01_waves_done") or [])[-3:],
    )
