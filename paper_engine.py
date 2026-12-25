import json
import math
import os
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

KYIV_TZ = ZoneInfo("Europe/Kyiv")
UA_CRYPTO_TAX_RATE = 0.23  # 18% ПДФО + 5% ВЗ (Закон № 5085-IX з 01.07.2027)
ROTATION_SPREAD_PCT = 0.05  # Реалістичний спред/комісія конвертації USDT <-> USDC (0.05%)
ROTATION_MIN_DIFF_APY = 0.50  # Мінімальна різниця APY для авто-перекладки (+0.5% річних)


def _default_state(start_balance: float = 10000.0, entry_fee_pct: float = 0.5) -> dict[str, Any]:
    now_iso = datetime.now(KYIV_TZ).isoformat()
    return {
        "started_at": now_iso,
        "last_accrual_at": now_iso,
        "initial_balance_usd": round(float(start_balance), 2),
        "current_balance_usd": round(float(start_balance), 2),
        "active_asset": "USDC",
        "current_apy": 0.0,
        "entry_fee_pct": round(float(entry_fee_pct), 2),
        "total_earned_usd": 0.0,
        "total_rotation_fees_usd": 0.0,
        "rotations_count": 0,
        "daily_digest_enabled": True,
        "depeg_alerts_enabled": True,
        "auto_rotate_enabled": True,
        "history": [],  # Останні 60 подій (нарахування та перекладки)
    }


class PaperPortfolioEngine:
    """
    Віртуальний рушій Paper Trading для стейблкоїн-ротації (USDT <-> USDC Flexible Earn).
    Без реальних грошей і без торгових API-ключів.
    """

    def __init__(self, state_path: str | Path = "data/paper_state.json"):
        self.state_path = Path(state_path)
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        default_bal = float(os.getenv("START_BALANCE_USD", "10000") or "10000")
        default_fee = float(os.getenv("ENTRY_FEE_PCT", "0.5") or "0.5")
        self.state = self._load(default_bal, default_fee)

    def _load(self, default_bal: float, default_fee: float) -> dict[str, Any]:
        if self.state_path.exists():
            try:
                data = json.loads(self.state_path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and "current_balance_usd" in data:
                    return data
            except Exception:
                pass
        st = _default_state(default_bal, default_fee)
        self._save(st)
        return st

    def _save(self, st: dict[str, Any] | None = None) -> None:
        target = st if st is not None else self.state
        self.state_path.write_text(json.dumps(target, ensure_ascii=False, indent=2), encoding="utf-8")

    def reset(self, new_balance: float | None = None, entry_fee_pct: float | None = None) -> dict[str, Any]:
        bal = float(new_balance) if new_balance is not None else float(self.state.get("initial_balance_usd", 10000.0))
        fee = float(entry_fee_pct) if entry_fee_pct is not None else float(self.state.get("entry_fee_pct", 0.5))
        self.state = _default_state(bal, fee)
        self._save()
        return self.state

    def set_entry_fee_pct(self, fee_pct: float) -> None:
        self.state["entry_fee_pct"] = round(max(0.0, float(fee_pct)), 2)
        self._save()

    def toggle_flag(self, key: str) -> bool:
        new_val = not bool(self.state.get(key, True))
        self.state[key] = new_val
        self._save()
        return new_val

    def accrue_interest(self, earn_apy: dict[str, float], now: datetime | None = None) -> float:
        """Нараховує складний відсоток за фактичний час із моменту останнього оновлення."""
        cur_now = now or datetime.now(KYIV_TZ)
        asset = self.state.get("active_asset", "USDC")
        apy = float(earn_apy.get(asset, self.state.get("current_apy", 0.0)) or 0.0)
        if apy > 0:
            self.state["current_apy"] = apy

        try:
            last_dt = datetime.fromisoformat(self.state["last_accrual_at"])
            if last_dt.tzinfo is None:
                last_dt = last_dt.replace(tzinfo=KYIV_TZ)
        except Exception:
            last_dt = cur_now

        elapsed_hours = max(0.0, (cur_now - last_dt).total_seconds() / 3600.0)
        if elapsed_hours <= 0.0001 or apy <= 0.0:
            self.state["last_accrual_at"] = cur_now.isoformat()
            self._save()
            return 0.0

        bal = float(self.state["current_balance_usd"])
        earned = bal * (apy / 100.0) * (elapsed_hours / (365.0 * 24.0))
        self.state["current_balance_usd"] = round(bal + earned, 6)
        self.state["total_earned_usd"] = round(float(self.state.get("total_earned_usd", 0.0)) + earned, 6)
        self.state["last_accrual_at"] = cur_now.isoformat()
        self._save()
        return earned

    def evaluate_rotation(self, earn_apy: dict[str, float]) -> dict[str, Any]:
        """Оцінює, чи вигідно перекластися між USDT та USDC з урахуванням спреду конвертації."""
        cur_asset = self.state.get("active_asset", "USDC")
        alt_asset = "USDT" if cur_asset == "USDC" else "USDC"
        cur_apy = float(earn_apy.get(cur_asset, self.state.get("current_apy", 0.0)) or 0.0)
        alt_apy = float(earn_apy.get(alt_asset, 0.0) or 0.0)
        diff_apy = round(alt_apy - cur_apy, 2)
        bal = float(self.state["current_balance_usd"])
        fee_usd = round(bal * (ROTATION_SPREAD_PCT / 100.0), 4)

        if diff_apy > 0:
            daily_extra = bal * (diff_apy / 100.0) / 365.0
            breakeven_days = math.ceil(fee_usd / daily_extra) if daily_extra > 0 else 999
        else:
            daily_extra = 0.0
            breakeven_days = 999

        should_rotate = (diff_apy >= ROTATION_MIN_DIFF_APY) and (breakeven_days <= 45)
        return {
            "current_asset": cur_asset,
            "current_apy": cur_apy,
            "alt_asset": alt_asset,
            "alt_apy": alt_apy,
            "diff_apy": diff_apy,
            "fee_usd": fee_usd,
            "daily_extra_usd": round(daily_extra, 4),
            "breakeven_days": breakeven_days,
            "should_rotate": should_rotate,
        }

    def execute_rotation(self, earn_apy: dict[str, float], force: bool = False) -> dict[str, Any]:
        """Виконує віртуальну перекладку USDT <-> USDC і фіксує подію в історії."""
        plan = self.evaluate_rotation(earn_apy)
        if not force and not plan["should_rotate"]:
            return {"rotated": False, "plan": plan}

        bal = float(self.state["current_balance_usd"])
        fee = plan["fee_usd"]
        self.state["current_balance_usd"] = round(max(0.0, bal - fee), 6)
        self.state["total_rotation_fees_usd"] = round(float(self.state.get("total_rotation_fees_usd", 0.0)) + fee, 6)
        self.state["active_asset"] = plan["alt_asset"]
        self.state["current_apy"] = plan["alt_apy"]
        self.state["rotations_count"] = int(self.state.get("rotations_count", 0)) + 1

        event = {
            "ts": datetime.now(KYIV_TZ).strftime("%d.%m.%Y %H:%M"),
            "type": "rotation",
            "from": plan["current_asset"],
            "to": plan["alt_asset"],
            "from_apy": plan["current_apy"],
            "to_apy": plan["alt_apy"],
            "fee_usd": fee,
        }
        hist = list(self.state.get("history") or [])
        hist.append(event)
        self.state["history"] = hist[-60:]
        self._save()
        return {"rotated": True, "plan": plan, "event": event}

    def get_summary_metrics(self) -> dict[str, Any]:
        """Розраховує чистий прибуток до/після українського податку 23% та окупність комісії входу."""
        init_bal = float(self.state["initial_balance_usd"])
        cur_bal = float(self.state["current_balance_usd"])
        apy = float(self.state.get("current_apy", 0.0))
        entry_fee_pct = float(self.state.get("entry_fee_pct", 0.5))

        gross_profit = round(cur_bal - init_bal, 4)
        tax_23 = round(max(0.0, gross_profit) * UA_CRYPTO_TAX_RATE, 4)
        net_after_tax = round(gross_profit - tax_23, 4)

        est_daily = round(cur_bal * (apy / 100.0) / 365.0, 4) if apy > 0 else 0.0
        est_weekly = round(est_daily * 7.0, 2)
        est_monthly = round(est_daily * 30.0, 2)
        est_yearly_net = round(cur_bal * (apy / 100.0) * (1.0 - UA_CRYPTO_TAX_RATE), 2) if apy > 0 else 0.0

        # Скільки днів потрібно, щоб відбити комісію входу+виходу (entry_fee_pct * 2) після податку
        roundtrip_fee_usd = round(init_bal * (entry_fee_pct * 2.0 / 100.0), 2)
        daily_net = est_daily * (1.0 - UA_CRYPTO_TAX_RATE)
        breakeven_days = math.ceil(roundtrip_fee_usd / daily_net) if daily_net > 0 else 0

        try:
            started_dt = datetime.fromisoformat(self.state["started_at"])
            days_running = max(0.0, (datetime.now(KYIV_TZ) - started_dt).total_seconds() / 86400.0)
        except Exception:
            days_running = 0.0

        return {
            "initial_balance_usd": init_bal,
            "current_balance_usd": round(cur_bal, 2),
            "active_asset": self.state.get("active_asset", "USDC"),
            "current_apy": apy,
            "gross_profit_usd": round(gross_profit, 2),
            "tax_23_usd": round(tax_23, 2),
            "net_after_tax_usd": round(net_after_tax, 2),
            "est_daily_usd": round(est_daily, 2),
            "est_weekly_usd": est_weekly,
            "est_monthly_usd": est_monthly,
            "est_yearly_net_usd": est_yearly_net,
            "entry_fee_pct": entry_fee_pct,
            "roundtrip_fee_usd": roundtrip_fee_usd,
            "breakeven_days": breakeven_days,
            "rotations_count": int(self.state.get("rotations_count", 0)),
            "total_rotation_fees_usd": round(float(self.state.get("total_rotation_fees_usd", 0.0)), 2),
            "days_running": round(days_running, 1),
        }
