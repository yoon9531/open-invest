"""Yahoo Finance에서 과거 일봉을 받아 data/daily/종목.csv로 저장한다.

    python scripts/download_daily.py --universe universe/us_large.txt --start 1993-01-01

백테스트용이다. 받는 방식과 주의점은 `open_invest/data/yahoo.py`에 있다.
"""

from __future__ import annotations

import argparse

from open_invest.data.yahoo import read_universe, update


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--universe", default="universe/us_large.txt")
    ap.add_argument("--start", default="1993-01-01")
    ap.add_argument("--out", default="data/daily")
    args = ap.parse_args()
    failed = update(read_universe(args.universe), args.out, args.start)
    if failed:
        print("\n받지 못한 종목:")
        print("\n".join(failed))


if __name__ == "__main__":
    main()
