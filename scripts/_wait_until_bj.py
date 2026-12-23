"""Wait until BJ wall clock YYYY-MM-DDTHH:MM:SS then print GATE."""
from __future__ import annotations

import sys
import time
from datetime import datetime, timedelta, timezone

BJ = timezone(timedelta(hours=8))


def main() -> None:
    if len(sys.argv) < 2:
        raise SystemExit("usage: _wait_until_bj.py YYYY-MM-DDTHH:MM:SS")
    target = datetime.fromisoformat(sys.argv[1]).replace(tzinfo=BJ)
    while datetime.now(BJ) < target:
        time.sleep(2)
    print("GATE", datetime.now(BJ).isoformat(), flush=True)


if __name__ == "__main__":
    main()
