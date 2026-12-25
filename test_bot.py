import py_compile
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from paper_engine import PaperPortfolioEngine

KYIV_TZ = ZoneInfo("Europe/Kyiv")


def main() -> int:
    # 1. Syntax check
    for fname in ("market_data.py", "paper_engine.py", "bot.py", "test_bot.py"):
        py_compile.compile(fname, doraise=True)
    print("1. Syntax OK (4 files)")

    # 2. Paper accrual + 23% tax + rotation math
    with tempfile.TemporaryDirectory() as td:
        eng = PaperPortfolioEngine(Path(td) / "state.json")
        eng.reset(new_balance=10000.0, entry_fee_pct=0.5)
        start_dt = datetime.fromisoformat(eng.state["last_accrual_at"])

        # Simulate 30 days at 10% APY on USDC
        after_30d = start_dt + timedelta(days=30)
        earned = eng.accrue_interest({"USDC": 10.0, "USDT": 6.0}, now=after_30d)
        assert 80.0 < earned < 85.0, f"Unexpected 30d earned: {earned}"

        m = eng.get_summary_metrics()
        assert m["gross_profit_usd"] > 80.0
        assert abs(m["tax_23_usd"] - round(m["gross_profit_usd"] * 0.23, 2)) <= 0.02
        assert m["breakeven_days"] > 0

        # Evaluate rotation when USDT rises to 12.0% (+2.0% APY above USDC)
        plan = eng.evaluate_rotation({"USDC": 10.0, "USDT": 12.0})
        assert plan["should_rotate"] is True and plan["alt_asset"] == "USDT"
        res = eng.execute_rotation({"USDC": 10.0, "USDT": 12.0})
        assert res["rotated"] is True and eng.state["active_asset"] == "USDT"
        assert eng.state["rotations_count"] == 1

    print("2. Paper engine, 23% tax & rotation tests OK")
    print("\n✅ ALL YIELD-PAPER-BOT TESTS PASSED!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
