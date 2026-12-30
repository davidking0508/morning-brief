from datetime import datetime
import time
from market_data import get_market_dashboard
from news import get_hard_news, get_opportunity_radar
from telegram_bot import send_telegram_message


def run_morning_brief() -> None:
    today = datetime.now().strftime("%a, %d %b %Y")

    print("1/4: Scanning macro vital signs, sector rotation & 28-stock movers...", flush=True)
    market_dashboard, notable_movers = get_market_dashboard()

    print("2/4: Gathering breaking world, SA, macro, AI & mover intelligence...", flush=True)
    hard_news = get_hard_news(
        market_snapshot=market_dashboard,
        notable_movers=notable_movers,
    )

    print("3/4: Scouting & verifying today's Opportunity Radar pick...", flush=True)
    opportunity = get_opportunity_radar()

    print("4/4: Delivering 3-part briefing to Telegram...", flush=True)

    msg_1 = f"**☀️ MARKET PULSE · {today}**\n\n{market_dashboard}"
    send_telegram_message(msg_1)
    time.sleep(1)

    msg_2 = f"**📰 WORLD, MACRO & FRONTIER AI · {today}**\n\n{hard_news}"
    send_telegram_message(msg_2)
    time.sleep(1)

    msg_3 = f"**🎯 OPPORTUNITY RADAR · {today}**\n\n{opportunity}"
    send_telegram_message(msg_3)

    print("Done! Check Telegram.")


if __name__ == "__main__":
    run_morning_brief()