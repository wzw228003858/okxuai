from datetime import datetime,timezone,timedelta
from pathlib import Path
import json
BJ=timezone(timedelta(hours=8))
def path(inst,day):
 rows=json.loads(Path(rf"D:\okxuai\data\candles\{inst}.json").read_text(encoding="utf-8"))
 t0=int(datetime.strptime(day,"%Y-%m-%d").replace(tzinfo=BJ).timestamp()*1000)
 xs=[r for r in rows if t0<=int(r[0])<t0+86400000]
 o0=float(xs[0][1])
 print(inst, day, "close", f"{float(xs[-1][4])/o0-1:+.2%}", "max", f"{max(float(r[2]) for r in xs)/o0-1:+.2%}")
 for r in xs:
  o=float(r[1])
  if o/o0-1>=0.01:
   print("  first open>=1%", datetime.fromtimestamp(int(r[0])/1000,BJ).strftime("%H:%M"), f"{o/o0-1:+.2%}")
   break
 for r in xs:
  o=float(r[1])
  if o/o0-1>=0.01:
   pass
 # when both would clear for each hour
 btc=xs
 eth=[r for r in json.loads(Path(r"D:\okxuai\data\candles\ETH_USDT_SWAP_1H.json").read_text(encoding="utf-8")) if t0<=int(r[0])<t0+86400000]
 eo=float(eth[0][1]); bo=o0
 for br,er in zip(btc,eth):
  brt=float(br[1])/bo-1; ert=float(er[1])/eo-1
  if brt>=0.01 and ert>=0.01:
   print("  BOTH open>=1%", datetime.fromtimestamp(int(br[0])/1000,BJ).strftime("%H:%M"), f"btc={brt:+.2%} eth={ert:+.2%}")
   break
 else:
  print("  BOTH never both open>=1% on", day)
path("BTC_USDT_SWAP_1H","2026-01-05")
path("ETH_USDT_SWAP_1H","2026-01-05")
path("BTC_USDT_SWAP_1H","2026-01-14")
path("ETH_USDT_SWAP_1H","2026-01-14")
