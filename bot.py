import asyncio
import html
import logging
import os
from datetime import datetime
from zoneinfo import ZoneInfo

from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import CommandStart
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)

from market_data import fetch_live_market_snapshot
from paper_engine import PaperPortfolioEngine

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

KYIV_TZ = ZoneInfo("Europe/Kyiv")
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()


def _parse_admin_ids() -> set[int]:
    raw = os.getenv("ADMIN_IDS", "").strip()
    out: set[int] = set()
    for part in raw.replace(";", ",").split(","):
        p = part.strip()
        if p.isdigit():
            out.add(int(p))
    return out


ADMIN_IDS = _parse_admin_ids()
engine = PaperPortfolioEngine()
router = Router()


def _is_allowed(user_id: int) -> bool:
    return (not ADMIN_IDS) or (user_id in ADMIN_IDS)


def main_reply_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="📊 Портфель (Paper)"), KeyboardButton(text="💹 Живі ставки")],
            [KeyboardButton(text="🔄 Перевірити ротацію"), KeyboardButton(text="⚙️ Налаштування")],
        ],
        resize_keyboard=True,
    )


def settings_kb() -> InlineKeyboardMarkup:
    st = engine.state
    d_badge = "✅" if st.get("daily_digest_enabled", True) else "❌"
    p_badge = "✅" if st.get("depeg_alerts_enabled", True) else "❌"
    r_badge = "✅" if st.get("auto_rotate_enabled", True) else "❌"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="💵 Баланс: $1 000 / $5 000 / $10 000 / $25 000", callback_data="set_bal_menu")],
            [InlineKeyboardButton(text=f"💳 Комісія входу/виходу: {st.get('entry_fee_pct', 0.5)}%", callback_data="set_fee_menu")],
            [InlineKeyboardButton(text=f"🤖 Авто-ротація USDT↔USDC: {r_badge}", callback_data="toggle:auto_rotate_enabled")],
            [InlineKeyboardButton(text=f"☀️ Ранковий звіт (09:00): {d_badge}", callback_data="toggle:daily_digest_enabled")],
            [InlineKeyboardButton(text=f"🚨 Depeg-алерти (< $0.995): {p_badge}", callback_data="toggle:depeg_alerts_enabled")],
            [InlineKeyboardButton(text="🔄 Скинути Paper-тест", callback_data="reset_confirm")],
        ]
    )


def _format_portfolio_html(snap: dict | None = None) -> str:
    m = engine.get_summary_metrics()
    lines = [
        "📊 <b>Paper-портфель «Кеш 360» (віртуальний тест)</b>",
        f"⏱ У роботі: <b>{m['days_running']} дн.</b> | Актив: <b>{m['active_asset']}</b> ({m['current_apy']:.2f}% APY)",
        "",
        f"• Стартовий баланс: <code>${m['initial_balance_usd']:,.2f}</code>",
        f"• Поточний баланс: <b>${m['current_balance_usd']:,.2f}</b>",
        f"• Нараховано (брутто): <b>+${m['gross_profit_usd']:,.2f}</b>",
        f"• Орієнтовний податок (23% з прибутку): <code>-${m['tax_23_usd']:,.2f}</code>",
        f"• Чистий результат після 23%: <b>+${m['net_after_tax_usd']:,.2f}</b>",
        "",
        "📈 <b>Прогноз за поточною ставкою:</b>",
        f"• За день: <code>+${m['est_daily_usd']:,.2f}</code> | За тиждень: <b>+${m['est_weekly_usd']:,.2f}</b>",
        f"• За місяць: <code>+${m['est_monthly_usd']:,.2f}</code> | За рік (чистими): <b>+${m['est_yearly_net_usd']:,.2f}</b>",
        "",
        f"💳 Комісія входу+виходу ({m['entry_fee_pct']}%×2 = ${m['roundtrip_fee_usd']:,.2f}): "
        f"відбивається за <b>~{m['breakeven_days']} дн.</b>",
        f"🔄 Ротацій виконано: <b>{m['rotations_count']}</b> (спред: ${m['total_rotation_fees_usd']:,.2f})",
    ]
    if snap:
        peg_ico = "🚨" if snap["depeg_alert"] else "✅"
        lines.append(f"{peg_ico} Прив'язка USDC/USDT: <code>{snap['usdc_usdt']:.5f}</code> (оновлено {snap['timestamp']})")
    return "\n".join(lines)


def _format_rates_html(snap: dict) -> str:
    earn = snap.get("earn_apy") or {}
    fund = snap.get("funding_apr") or {}
    peg_ico = "🚨 УВАГА DEPEG!" if snap["depeg_alert"] else "✅ Стабільна"
    lines = [
        f"💹 <b>Живі ринкові ставки ({html.escape(snap['timestamp'])})</b>",
        "",
        "🏦 <b>Flexible Earn (OKX, без блокування):</b>",
        f"• <b>USDC:</b> <code>{earn.get('USDC', 0.0):.2f}% APY</code>",
        f"• <b>USDT:</b> <code>{earn.get('USDT', 0.0):.2f}% APY</code>",
        "",
        "⚖️ <b>Довідково — Delta-Neutral Funding 1x (кожні 8 год):</b>",
        f"• <b>BTC Spot+Short:</b> <code>{fund.get('BTC', 0.0):.2f}% APR</code>",
        f"• <b>ETH Spot+Short:</b> <code>{fund.get('ETH', 0.0):.2f}% APR</code>",
        "",
        f"🛡 <b>Прив'язка USDC/USDT:</b> <code>{snap['usdc_usdt']:.5f}</code> ({peg_ico})",
    ]
    return "\n".join(lines)


@router.message(CommandStart())
async def on_start(message: Message):
    if not _is_allowed(message.from_user.id):
        await message.answer("⛔ Доступ лише для власника бота.")
        return
    await message.answer(
        "👋 <b>Вітаю у «Кеш 360» (Paper Trading)</b>\n\n"
        "Бот працює <b>без реальних грошей і без торгових API-ключів</b> — лише на живих публічних ставках біржі.\n"
        "Слідкує за ставками <code>USDT / USDC</code>, рахує складний відсоток, податок 23% та окупність комісій.",
        parse_mode="HTML",
        reply_markup=main_reply_kb(),
    )


@router.message(F.text == "📊 Портфель (Paper)")
async def on_portfolio(message: Message):
    if not _is_allowed(message.from_user.id):
        return
    snap = await fetch_live_market_snapshot()
    engine.accrue_interest(snap["earn_apy"])
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="🔄 Оновити дані", callback_data="refresh_portfolio")]]
    )
    await message.answer(_format_portfolio_html(snap), parse_mode="HTML", reply_markup=kb)


@router.callback_query(F.data == "refresh_portfolio")
async def on_refresh_portfolio(cb: CallbackQuery):
    if not _is_allowed(cb.from_user.id):
        await cb.answer()
        return
    await cb.answer("Оновлюю ставки...")
    snap = await fetch_live_market_snapshot()
    engine.accrue_interest(snap["earn_apy"])
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="🔄 Оновити дані", callback_data="refresh_portfolio")]]
    )
    try:
        await cb.message.edit_text(_format_portfolio_html(snap), parse_mode="HTML", reply_markup=kb)
    except Exception:
        await cb.message.answer(_format_portfolio_html(snap), parse_mode="HTML", reply_markup=kb)


@router.message(F.text == "💹 Живі ставки")
async def on_rates(message: Message):
    if not _is_allowed(message.from_user.id):
        return
    snap = await fetch_live_market_snapshot()
    engine.accrue_interest(snap["earn_apy"])
    await message.answer(_format_rates_html(snap), parse_mode="HTML")


@router.message(F.text == "🔄 Перевірити ротацію")
async def on_check_rotation(message: Message):
    if not _is_allowed(message.from_user.id):
        return
    snap = await fetch_live_market_snapshot()
    engine.accrue_interest(snap["earn_apy"])
    plan = engine.evaluate_rotation(snap["earn_apy"])
    verdict = "✅ <b>Вигідно перекластися!</b>" if plan["should_rotate"] else "⏸ <b>Перекладка зараз недоцільна.</b>"
    text = (
        f"🔄 <b>Аналіз ротації {plan['current_asset']} → {plan['alt_asset']}</b>\n\n"
        f"• Поточний актив ({plan['current_asset']}): <code>{plan['current_apy']:.2f}% APY</code>\n"
        f"• Альтернатива ({plan['alt_asset']}): <code>{plan['alt_apy']:.2f}% APY</code>\n"
        f"• Різниця: <b>{plan['diff_apy']:+.2f}%</b>\n"
        f"• Орієнтовний спред конвертації (0.05%): <code>${plan['fee_usd']:.2f}</code>\n"
        f"• Окупність перекладки: <b>{plan['breakeven_days']} дн.</b>\n\n"
        f"{verdict}"
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"⚡ Виконати віртуальну перекладку у {plan['alt_asset']}", callback_data="do_force_rotate")]
        ]
    )
    await message.answer(text, parse_mode="HTML", reply_markup=kb)


@router.callback_query(F.data == "do_force_rotate")
async def on_do_force_rotate(cb: CallbackQuery):
    if not _is_allowed(cb.from_user.id):
        await cb.answer()
        return
    snap = await fetch_live_market_snapshot()
    engine.accrue_interest(snap["earn_apy"])
    res = engine.execute_rotation(snap["earn_apy"], force=True)
    ev = res["event"]
    await cb.answer("Перекладку виконано!")
    await cb.message.edit_text(
        f"✅ <b>Віртуальну перекладку виконано</b>\n\n"
        f"• {ev['from']} ({ev['from_apy']:.2f}%) → <b>{ev['to']} ({ev['to_apy']:.2f}%)</b>\n"
        f"• Враховано спред: <code>-${ev['fee_usd']:.2f}</code>",
        parse_mode="HTML",
    )


@router.message(F.text == "⚙️ Налаштування")
async def on_settings(message: Message):
    if not _is_allowed(message.from_user.id):
        return
    await message.answer(
        "⚙️ <b>Налаштування Paper-бота «Кеш 360»</b>\n\n<i>Усі зміни застосовуються миттєво.</i>",
        parse_mode="HTML",
        reply_markup=settings_kb(),
    )


@router.callback_query(F.data == "set_bal_menu")
async def on_set_bal_menu(cb: CallbackQuery):
    if not _is_allowed(cb.from_user.id):
        await cb.answer()
        return
    await cb.answer()
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="💵 $1 000", callback_data="set_bal:1000")],
            [InlineKeyboardButton(text="💵 $5 000", callback_data="set_bal:5000")],
            [InlineKeyboardButton(text="💵 $10 000", callback_data="set_bal:10000")],
            [InlineKeyboardButton(text="💵 $25 000", callback_data="set_bal:25000")],
            [InlineKeyboardButton(text="⬅️ Назад", callback_data="back_settings")],
        ]
    )
    await cb.message.edit_text("💵 <b>Оберіть віртуальний стартовий баланс:</b>", parse_mode="HTML", reply_markup=kb)


@router.callback_query(F.data.startswith("set_bal:"))
async def on_set_bal(cb: CallbackQuery):
    if not _is_allowed(cb.from_user.id):
        await cb.answer()
        return
    bal = float(cb.data.split(":", 1)[1])
    engine.reset(new_balance=bal)
    await cb.answer(f"Новий Paper-баланс: ${bal:,.0f}")
    await cb.message.edit_text("⚙️ <b>Налаштування Paper-бота «Кеш 360»</b>", parse_mode="HTML", reply_markup=settings_kb())


@router.callback_query(F.data == "set_fee_menu")
async def on_set_fee_menu(cb: CallbackQuery):
    if not _is_allowed(cb.from_user.id):
        await cb.answer()
        return
    await cb.answer()
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="0% (без комісії)", callback_data="set_fee:0")],
            [InlineKeyboardButton(text="0.5% (в один бік)", callback_data="set_fee:0.5")],
            [InlineKeyboardButton(text="1.0% (в один бік)", callback_data="set_fee:1.0")],
            [InlineKeyboardButton(text="1.5% (в один бік)", callback_data="set_fee:1.5")],
            [InlineKeyboardButton(text="⬅️ Назад", callback_data="back_settings")],
        ]
    )
    await cb.message.edit_text("💳 <b>Оберіть комісію входу/виходу (в один бік):</b>", parse_mode="HTML", reply_markup=kb)


@router.callback_query(F.data.startswith("set_fee:"))
async def on_set_fee(cb: CallbackQuery):
    if not _is_allowed(cb.from_user.id):
        await cb.answer()
        return
    fee = float(cb.data.split(":", 1)[1])
    engine.set_entry_fee_pct(fee)
    await cb.answer(f"Комісія встановлена: {fee}%")
    await cb.message.edit_text("⚙️ <b>Налаштування Paper-бота «Кеш 360»</b>", parse_mode="HTML", reply_markup=settings_kb())


@router.callback_query(F.data.startswith("toggle:"))
async def on_toggle(cb: CallbackQuery):
    if not _is_allowed(cb.from_user.id):
        await cb.answer()
        return
    key = cb.data.split(":", 1)[1]
    val = engine.toggle_flag(key)
    await cb.answer("Увімкнено" if val else "Вимкнено")
    await cb.message.edit_text("⚙️ <b>Налаштування Paper-бота «Кеш 360»</b>", parse_mode="HTML", reply_markup=settings_kb())


@router.callback_query(F.data == "reset_confirm")
async def on_reset_confirm(cb: CallbackQuery):
    if not _is_allowed(cb.from_user.id):
        await cb.answer()
        return
    engine.reset()
    await cb.answer("Paper-тест скинуто до стартового балансу!")
    await cb.message.edit_text("⚙️ <b>Налаштування Paper-бота «Кеш 360»</b>", parse_mode="HTML", reply_markup=settings_kb())


@router.callback_query(F.data == "back_settings")
async def on_back_settings(cb: CallbackQuery):
    if not _is_allowed(cb.from_user.id):
        await cb.answer()
        return
    await cb.answer()
    await cb.message.edit_text("⚙️ <b>Налаштування Paper-бота «Кеш 360»</b>", parse_mode="HTML", reply_markup=settings_kb())


async def _background_monitor_loop(bot: Bot) -> None:
    """Фоновий цикл: щогодинне нарахування, авто-ротація, ранковий звіт о 09:00 та depeg-алерти."""
    last_digest_date = None
    last_depeg_alert_hour = None
    await asyncio.sleep(5)
    while True:
        try:
            now = datetime.now(KYIV_TZ)
            snap = await fetch_live_market_snapshot()
            engine.accrue_interest(snap["earn_apy"], now=now)

            if engine.state.get("auto_rotate_enabled", True):
                rot = engine.execute_rotation(snap["earn_apy"], force=False)
                if rot.get("rotated") and ADMIN_IDS:
                    ev = rot["event"]
                    msg = (
                        f"🔄 <b>Авто-ротація Paper-портфеля</b>\n"
                        f"• {ev['from']} ({ev['from_apy']:.2f}%) → <b>{ev['to']} ({ev['to_apy']:.2f}%)</b>\n"
                        f"• Враховано спред: <code>-${ev['fee_usd']:.2f}</code>"
                    )
                    for uid in ADMIN_IDS:
                        try:
                            await bot.send_message(uid, msg, parse_mode="HTML")
                        except Exception:
                            pass

            if snap["depeg_alert"] and engine.state.get("depeg_alerts_enabled", True) and ADMIN_IDS:
                cur_hour_key = now.strftime("%Y-%m-%d_%H")
                if last_depeg_alert_hour != cur_hour_key:
                    alert_txt = (
                        f"🚨 <b>DEPEG-АЛЕРТ!</b>\n"
                        f"Курс <code>USDC/USDT = {snap['usdc_usdt']:.5f}</code> "
                        f"(відхилення <b>{snap['peg_deviation_pct']:.2f}%</b>)."
                    )
                    for uid in ADMIN_IDS:
                        try:
                            await bot.send_message(uid, alert_txt, parse_mode="HTML")
                        except Exception:
                            pass
                    last_depeg_alert_hour = cur_hour_key

            if (
                engine.state.get("daily_digest_enabled", True)
                and now.hour == 9
                and now.minute < 15
                and last_digest_date != now.date()
                and ADMIN_IDS
            ):
                header = "☀️ <b>Ранковий звіт «Кеш 360» (Paper)</b>\n\n"
                if now.weekday() == 0:
                    header = "📅 <b>Тижневий звіт «Кеш 360» (Paper)</b>\n\n"
                body = header + _format_portfolio_html(snap)
                for uid in ADMIN_IDS:
                    try:
                        await bot.send_message(uid, body, parse_mode="HTML")
                    except Exception:
                        pass
                last_digest_date = now.date()
        except Exception as e:
            logger.warning("Background monitor loop error: %s", e)

        await asyncio.sleep(600)  # Перевірка кожні 10 хвилин


async def main() -> None:
    if not BOT_TOKEN:
        raise RuntimeError("Не задано BOT_TOKEN у Railway Variables.")
    bot = Bot(token=BOT_TOKEN)
    dp = Dispatcher()
    dp.include_router(router)
    bg = asyncio.create_task(_background_monitor_loop(bot))
    try:
        await dp.start_polling(bot)
    finally:
        bg.cancel()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
