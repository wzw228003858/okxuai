import requests

s = requests.Session()
s.trust_env = False
inst = s.get(
    "https://www.okx.com/api/v5/public/instruments",
    params={"instType": "SWAP", "instId": "XAU-USDT-SWAP"},
    timeout=30,
).json()["data"][0]
print("lever_max", inst.get("lever"), "ctVal", inst.get("ctVal"))

tiers = s.get(
    "https://www.okx.com/api/v5/public/position-tiers",
    params={"instType": "SWAP", "uly": "XAU-USDT", "tradeMode": "cross"},
    timeout=30,
).json()
print("tiers", tiers.get("code"), "n", len(tiers.get("data") or []))
for t in (tiers.get("data") or [])[:8]:
    print(
        "tier",
        t.get("tier"),
        "minSz",
        t.get("minSz"),
        "maxSz",
        t.get("maxSz"),
        "mmr",
        t.get("mmr"),
        "imr",
        t.get("imr"),
        "maxLever",
        t.get("maxLever"),
    )

margin, lever, max_lots, px = 300.0, 10.0, 10, 4100.0
ct = float(inst.get("ctVal") or 0.001)
notional = margin * lever
qty_per = (notional / max_lots) / (px * ct)
print(
    f"notional={notional} qty/lot={qty_per:.2f} full10lot_notional={qty_per*max_lots*px*ct:.1f}"
)
print(f"approx_wipe_if_one_way_full ~{100/lever:.1f}% adverse (ignoring MMR)")

# isolated-ish liq distance approx: 1/lever - mmr
mmr = 0.01
for mmr in (0.005, 0.01, 0.02):
    dist = (1 / lever - mmr) * 100
    print(f"mmr={mmr:.3f} approx_liq_distance_one_way≈{dist:.2f}%")

for adv in (0.5, 1.0, 1.25, 2.5, 5.0, 8.0, 10.0):
    loss = notional * (adv / 100)
    eq = margin - loss
    flag = "NEAR_LIQ" if eq <= margin * 0.1 else ("WIPED" if eq <= 0 else "alive")
    print(f"adverse {adv:4.2f}% full one-way: loss={loss:7.1f}U equity={eq:7.1f}U {flag}")
