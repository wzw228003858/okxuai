#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import json
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
daily = json.loads((ROOT / "runs/bt_flows/_cool_daily_embed.json").read_text(encoding="utf-8"))
months = json.loads((ROOT / "runs/bt_flows/_cool_monthly_embed.json").read_text(encoding="utf-8"))

wk = []
for i, x in enumerate(daily):
    if i % 7 == 0 or i == len(daily) - 1:
        wk.append({"d": x["d"][5:], "log10": round(math.log10(max(x["c"], 1)), 3)})

tbl = []
for x in daily:
    tone = None
    if x["p"] < -1:
        tone = "danger"
    elif x["p"] > 1:
        tone = "success"
    if x["sk"] > 0 and x["tr"] == 0:
        tone = "warning"
    tbl.append(
        {
            "day": x["d"],
            "eq_open": f"{x['o']:,.2f}",
            "day_pnl": f"{x['p']:+,.2f}",
            "eq_close": f"{x['c']:,.2f}",
            "chg": f"{x['chg']:+.2f}%",
            "cum": f"{x['cum']:+,.1f}%",
            "dd": f"{x['dd']:.1f}%",
            "sl": str(x["sl"]),
            "tr": str(x["tr"]),
            "sk": str(x["sk"]),
            "tone": tone,
        }
    )

mtbl = []
for m in months:
    mtbl.append(
        {
            "month": m["month"],
            "open": f"{m['open']:,.2f}",
            "close": f"{m['close']:,.2f}",
            "pnl": f"{m['pnl']:+,.2f}",
            "ret": f"{m['ret_pct']:+.1f}%",
            "min": f"{m['min']:,.2f}",
            "max": f"{m['max']:,.2f}",
            "sl": str(m["sl"]),
            "tr": str(m["tr"]),
            "sk": str(m["sk"]),
            "tone": "danger" if m["pnl"] < 0 else "success",
        }
    )

template = r'''import {
  Callout,
  Card,
  CardBody,
  CardHeader,
  Divider,
  Grid,
  H1,
  H2,
  LineChart,
  Pill,
  Row,
  Stack,
  Stat,
  Table,
  Text,
} from "cursor/canvas";

const SUMMARY = {
  range: "2025-07-06 → 2026-08-09",
  days: 297,
  eq0: 500,
  end: 81426227.19,
  pnl: 81425727.19,
  ret: 16285145.4,
  dd: 90.4,
  minEq: 110.12,
  trade: 415,
  skip: 121,
  slRate: 16.6,
  win: 60.5,
};

const WEEKLY_CATS = __WEEKLY_CATS__;
const WEEKLY_LOG10 = __WEEKLY_LOG10__;
const MONTHS = __MONTHS__;
const DAILY = __DAILY__;

function fmtU(n: number): string {
  if (n >= 1e6) return (n / 1e6).toFixed(2) + "M U";
  if (n >= 1e3) return (n / 1e3).toFixed(1) + "K U";
  return n.toFixed(2) + " U";
}

export default function Cool1yEquityCanvas() {
  return (
    <Stack gap={20}>
      <Stack gap={6}>
        <H1>夜盘 5x + 冷却 past5SL≥40% · 近一年权益</H1>
        <Text tone="secondary" size="small">
          现网对齐：H00+H01 · Top3 空输家 · disp≥8% · vol≥20M · abs 3–30% · SL10% ·
          仓位 equity×0.95/2 · 起始 500U · {SUMMARY.range}（{SUMMARY.days} 个交易日）
        </Text>
      </Stack>

      <Grid columns={4} gap={12}>
        <Stat value={fmtU(SUMMARY.end)} label="终点权益" tone="success" />
        <Stat value={SUMMARY.ret.toLocaleString() + "%"} label="累计收益" tone="success" />
        <Stat value={SUMMARY.dd + "%"} label="最大回撤" tone="warning" />
        <Stat value={fmtU(SUMMARY.minEq)} label="最低权益" tone="danger" />
      </Grid>

      <Grid columns={4} gap={12}>
        <Stat value={String(SUMMARY.trade)} label="开仓场次" />
        <Stat value={String(SUMMARY.skip)} label="冷却跳过" />
        <Stat value={SUMMARY.slRate + "%"} label="腿 SL 率" />
        <Stat value={SUMMARY.win + "%"} label="场次胜率" />
      </Grid>

      <Callout tone="warning" title="纸面复利放大">
        长窗终点会被复利放大到千万级，实盘不可按此线性外推。重点看：12m 未爆仓、回撤与冷却跳过是否生效。
      </Callout>

      <Card>
        <CardHeader
          title="权益曲线（log10）"
          trailing={<Pill tone="info" size="small">每周采样 · 源: 本地K线回测</Pill>}
        />
        <CardBody>
          <LineChart
            categories={WEEKLY_CATS}
            series={[{ name: "log10(收盘权益)", data: WEEKLY_LOG10, tone: "info" }]}
            height={260}
            beginAtZero={false}
          />
          <Text tone="secondary" size="small">
            Y 轴为 log10(权益U)。例如 3≈1000U，5≈100,000U，7≈10,000,000U。
          </Text>
        </CardBody>
      </Card>

      <Stack gap={8}>
        <H2>按月汇总</H2>
        <Table
          headers={["月份", "月初", "月末", "月盈亏", "月收益", "最低", "最高", "SL腿", "开仓", "冷却"]}
          rows={MONTHS.map((m: any) => [
            m.month,
            m.open,
            m.close,
            m.pnl,
            m.ret,
            m.min,
            m.max,
            m.sl,
            m.tr,
            m.sk,
          ])}
          rowTone={MONTHS.map((m: any) => m.tone)}
          stickyHeader
        />
      </Stack>

      <Divider />

      <Stack gap={8}>
        <Row gap={8} align="center">
          <H2>每日账户权益</H2>
          <Pill size="small">{DAILY.length} 天</Pill>
        </Row>
        <Text tone="secondary" size="small">
          eq_open→day_pnl→eq_close；tr=当日开仓场次数，sk=冷却跳过场次数，sl=止损腿数。完整 CSV：
          runs/bt_flows/daily_equity_night5x_cool_12m.csv
        </Text>
        <Table
          headers={["日期", "开盘权益", "当日盈亏", "收盘权益", "日涨跌", "累计收益", "回撤", "SL", "开仓", "冷却"]}
          rows={DAILY.map((r: any) => [
            r.day,
            r.eq_open,
            r.day_pnl,
            r.eq_close,
            r.chg,
            r.cum,
            r.dd,
            r.sl,
            r.tr,
            r.sk,
          ])}
          rowTone={DAILY.map((r: any) => r.tone)}
          stickyHeader
        />
      </Stack>
    </Stack>
  );
}
'''

src = (
    template.replace("__WEEKLY_CATS__", json.dumps([w["d"] for w in wk], ensure_ascii=False))
    .replace("__WEEKLY_LOG10__", json.dumps([w["log10"] for w in wk]))
    .replace("__MONTHS__", json.dumps(mtbl, ensure_ascii=False))
    .replace("__DAILY__", json.dumps(tbl, ensure_ascii=False))
)

out = Path(r"C:/Users/Administrator/.cursor/projects/d-okxuai/canvases/night-5x-cool-1y-equity.canvas.tsx")
out.write_text(src, encoding="utf-8")
print("wrote", out, "bytes", out.stat().st_size)
