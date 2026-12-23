#!/usr/bin/env python3
"""Emit canvas for ls3f ETH intrabar 2021→now daily equity."""
from __future__ import annotations

import json
from pathlib import Path

DATA = Path(__file__).resolve().parents[1] / "runs" / "bt_flows" / "_canvas_cats.json"
OUT = Path.home() / ".cursor" / "projects" / "d-okxuai" / "canvases" / "ls3f-eth-intrabar-2021.canvas.tsx"

d = json.loads(DATA.read_text(encoding="utf-8"))
cats = json.dumps(d["categories"])
mtm = json.dumps(d["mtm"])
dd = json.dumps(d["dd"])

src = f"""import {{
  Callout,
  Card,
  CardBody,
  CardHeader,
  Divider,
  Grid,
  H1,
  H2,
  LineChart,
  Stack,
  Stat,
  Table,
  Text,
}} from "cursor/canvas";

const CATEGORIES = {cats} as const;
const MTM = {mtm} as const;
const DD = {dd} as const;

export default function Ls3fEthIntrabar2021() {{
  return (
    <Stack gap={{24}}>
      <Stack gap={{8}}>
        <H1>ls3f + ETH trend · intrabar · 2021→now</H1>
        <Text tone="secondary" size="small">
          Source: live_ls3f_eth_2021now_intrabar_eq500 · compound eq*0.95/8 · seed 500 · BJ days
        </Text>
      </Stack>

      <Grid columns={{4}} gap={{16}}>
        <Stat value="-453.9" label="PnL (USDT)" tone="danger" />
        <Stat value="46.12" label="End MTM" tone="danger" />
        <Stat value="96.87%" label="Max DD" tone="danger" />
        <Stat value="1,322" label="Peak MTM (2021-02-09)" />
      </Grid>

      <Callout tone="warning" title="Parity">
        Aligned: full universe, ls3f pack, ETH MA stack, compound, dual-touch path
        requested. Approx: no hist Top250 ticker; all 1904 dual-touch cases used 1H
        conservative fallback (offline fine bars missing). Path died 2021-05-28 and
        stayed flat (loss-day streak / melt / undersized). Not deploy proof.
      </Callout>

      <Card>
        <CardHeader
          title="Mark equity (MTM)"
          subtitle="Daily through 2021 H1, then month-start samples to 2026-08-28"
        />
        <CardBody>
          <LineChart
            categories={{[...CATEGORIES]}}
            series={{[{{ name: "MTM equity", data: [...MTM], tone: "danger" }}]}}
            height={{280}}
            beginAtZero
            referenceLines={{[{{ value: 500, label: "seed 500", tone: "neutral" }}]}}
          />
          <Text tone="secondary" size="small">
            Y: mark equity (USDT) · X: BJ calendar day (sampled after 2021-06)
          </Text>
        </CardBody>
      </Card>

      <Card>
        <CardHeader title="Cumulative drawdown %" subtitle="Same sample dates" />
        <CardBody>
          <LineChart
            categories={{[...CATEGORIES]}}
            series={{[{{ name: "Max DD %", data: [...DD], tone: "warning" }}]}}
            height={{220}}
            beginAtZero
            yMax={{100}}
          />
        </CardBody>
      </Card>

      <H2>Milestones</H2>
      <Table
        headers={{["Date", "MTM", "DD%"]}}
        rows={{[
          ["2021-01-01", "491", "16.9"],
          ["2021-02-09 peak", "1,322", "43.5"],
          ["2021-03-01", "478", "67.5"],
          ["2021-05-18 last >100", "107", "92.9"],
          ["2021-05-28 ruin floor", "46.12", "96.9"],
          ["2022–2026", "46.12 flat", "96.9"],
        ]}}
      />

      <Divider />
      <Text tone="secondary" size="small">
        Full daily CSV: runs/bt_flows/live_ls3f_eth_2021now_intrabar_eq500_daily.csv
        (2066 rows). Coarse paper millions do not apply under this path.
      </Text>
    </Stack>
  );
}}
"""

OUT.parent.mkdir(parents=True, exist_ok=True)
OUT.write_text(src, encoding="utf-8")
print(f"wrote {OUT} bytes={OUT.stat().st_size}")
