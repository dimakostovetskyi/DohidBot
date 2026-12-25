import asyncio
import logging
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import aiohttp

logger = logging.getLogger(__name__)

KYIV_TZ = ZoneInfo("Europe/Kyiv")
HTTP_TIMEOUT = aiohttp.ClientTimeout(total=12)


async def _fetch_json(session: aiohttp.ClientSession, url: str) -> Any:
    async with session.get(url, timeout=HTTP_TIMEOUT) as resp:
        resp.raise_for_status()
        return await resp.json()


async def fetch_okx_earn_rates(session: aiohttp.ClientSession) -> dict[str, float]:
    """
    Читає публічні ставки OKX Simple Earn (Flexible Lending) для USDT і USDC без API-ключів.
    Повертає словник {"USDT": apy_pct, "USDC": apy_pct}.
    """
    rates: dict[str, float] = {}
    for ccy in ("USDT", "USDC"):
        url = f"https://www.okx.com/api/v5/finance/savings/lending-rate-summary?ccy={ccy}"
        try:
            payload = await _fetch_json(session, url)
            rows = payload.get("data") or []
            if rows:
                # estRate або avgRate — річна ставка у десятковому вигляді (0.05 -> 5.0%)
                raw_rate = rows[0].get("estRate") or rows[0].get("avgRate") or rows[0].get("preRate") or "0"
                val = float(raw_rate)
                # OKX повертає як частку (наприклад 0.05 = 5%)
                pct = val * 100.0 if val <= 2.0 else val
                rates[ccy] = round(max(0.0, pct), 2)
        except Exception as e:
            logger.warning("OKX earn rate fetch failed for %s: %s", ccy, e)
    return rates


async def fetch_okx_funding_apr(session: aiohttp.ClientSession) -> dict[str, float]:
    """
    Довідкова річна ставка дельта-нейтрального фандингу (Spot + Short 1x) для BTC і ETH (3 виплати/день).
    """
    out: dict[str, float] = {}
    for inst, label in (("BTC-USDT-SWAP", "BTC"), ("ETH-USDT-SWAP", "ETH")):
        url = f"https://www.okx.com/api/v5/public/funding-rate?instId={inst}"
        try:
            payload = await _fetch_json(session, url)
            rows = payload.get("data") or []
            if rows:
                fr = float(rows[0].get("fundingRate") or 0.0)
                # 3 виплати/доба * 365 днів * 100%
                apr = round(fr * 3.0 * 365.0 * 100.0, 2)
                out[label] = apr
        except Exception as e:
            logger.warning("OKX funding fetch failed for %s: %s", inst, e)
    return out


async def fetch_stablecoin_pegs(session: aiohttp.ClientSession) -> dict[str, float]:
    """
    Перевіряє актуальний курс прив'язки USDC/USDT на OKX та Binance (захист від depeg).
    """
    pegs: dict[str, float] = {}
    # 1. OKX USDC-USDT
    try:
        payload = await _fetch_json(session, "https://www.okx.com/api/v5/market/ticker?instId=USDC-USDT")
        rows = payload.get("data") or []
        if rows:
            pegs["USDC/USDT"] = round(float(rows[0].get("last") or 1.0), 5)
    except Exception as e:
        logger.warning("OKX peg fetch failed: %s", e)

    # 2. Fallback Binance USDCUSDT
    if "USDC/USDT" not in pegs:
        try:
            payload = await _fetch_json(session, "https://api.binance.com/api/v3/ticker/price?symbol=USDCUSDT")
            if payload.get("price"):
                pegs["USDC/USDT"] = round(float(payload["price"]), 5)
        except Exception as e:
            logger.warning("Binance peg fetch failed: %s", e)

    return pegs


async def fetch_live_market_snapshot() -> dict[str, Any]:
    """Паралельно завантажує всі живі публічні ринкові дані без API-ключів."""
    async with aiohttp.ClientSession() as session:
        earn_res, fund_res, peg_res = await asyncio.gather(
            fetch_okx_earn_rates(session),
            fetch_okx_funding_apr(session),
            fetch_stablecoin_pegs(session),
            return_exceptions=True,
        )

    earn = earn_res if isinstance(earn_res, dict) else {}
    funding = fund_res if isinstance(fund_res, dict) else {}
    pegs = peg_res if isinstance(peg_res, dict) else {}

    usdc_usdt = float(pegs.get("USDC/USDT", 1.0))
    peg_deviation_pct = round(abs(usdc_usdt - 1.0) * 100.0, 3)

    return {
        "timestamp": datetime.now(KYIV_TZ).strftime("%d.%m.%Y %H:%M"),
        "earn_apy": earn,
        "funding_apr": funding,
        "pegs": pegs,
        "usdc_usdt": usdc_usdt,
        "peg_deviation_pct": peg_deviation_pct,
        "depeg_alert": peg_deviation_pct >= 0.5,
    }
