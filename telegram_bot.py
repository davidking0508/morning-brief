import html
import os
import re
import time
import requests
from dotenv import load_dotenv

load_dotenv()

MAX_MSG_LENGTH = 3900


def _get_credentials() -> tuple[str, str]:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token:
        raise ValueError("Missing TELEGRAM_BOT_TOKEN in .env")
    return token, chat_id


def find_chat_id() -> None:
    """Helper to fetch your personal chat_id after you send 'hi' to your bot."""
    token, _ = _get_credentials()
    url = f"https://api.telegram.org/bot{token}/getUpdates"
    data = requests.get(url, timeout=15).json()
    results = data.get("result", [])

    if not results:
        print("No messages found yet. Open your bot on Telegram, send 'hi', and run this again.")
        return

    chat_id = results[-1]["message"]["chat"]["id"]
    print(f"\nFound your Chat ID! Add this line to your .env file:\n\nTELEGRAM_CHAT_ID={chat_id}\n")


def markdown_to_telegram_html(text: str) -> str:
    """Converts Markdown headings, bold, italics, code, dividers, and links into safe Telegram HTML."""
    # Escape <, >, & first (keep quotes intact for normal prose)
    safe = html.escape(text, quote=False)

    # Protect Markdown links [Label](https://...) so underscores/asterisks inside URLs aren't altered
    links: list[str] = []

    def _stash_link(match: re.Match) -> str:
        label, url = match.group(1), match.group(2)
        idx = len(links)
        links.append(f'<a href="{url}">{label}</a>')
        return f"@@LINK{idx}@@"

    safe = re.sub(r"\[([^\]]+)\]\((https?://[^\s)]+)\)", _stash_link, safe)

    # Headings -> bold
    safe = re.sub(r"^#{1,6}\s+(.+)$", r"<b>\1</b>", safe, flags=re.MULTILINE)
    # Inline code `NVDA` -> <code>NVDA</code>
    safe = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", safe)
    # Bold **text** -> <b>text</b>
    safe = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", safe)
    # Italics *text* -> <i>text</i> (won't accidentally match bullet lines starting with '* ')
    safe = re.sub(r"(?<!\*)\*(?!\s)([^*\n]+?)(?<!\s)\*(?!\*)", r"<i>\1</i>", safe)
    # Horizontal rules '---' -> clean divider
    safe = re.sub(r"^-{3,}$", "───────────────", safe, flags=re.MULTILINE)

    # Restore clickable HTML links
    for idx, anchor in enumerate(links):
        safe = safe.replace(f"@@LINK{idx}@@", anchor)

    return safe


def split_message(text: str, max_len: int = MAX_MSG_LENGTH) -> list[str]:
    """Splits long text cleanly on paragraph breaks so Telegram never rejects it."""
    if len(text) <= max_len:
        return [text]

    chunks = []
    current = ""
    for para in text.split("\n\n"):
        candidate = f"{current}\n\n{para}" if current else para
        if len(candidate) <= max_len:
            current = candidate
        else:
            if current:
                chunks.append(current)
            if len(para) > max_len:
                for i in range(0, len(para), max_len):
                    chunks.append(para[i : i + max_len])
                current = ""
            else:
                current = para

    if current:
        chunks.append(current)
    return chunks


def send_telegram_message(text: str) -> None:
    """Sends a formatted message (auto-chunked) to your Telegram chat."""
    token, chat_id = _get_credentials()
    if not chat_id:
        raise ValueError("Missing TELEGRAM_CHAT_ID in .env — run `python telegram_bot.py` first.")

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    chunks = split_message(text)

    for chunk in chunks:
        html_chunk = markdown_to_telegram_html(chunk)
        resp = requests.post(
            url,
            json={
                "chat_id": chat_id,
                "text": html_chunk,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
            timeout=15,
        )

        if not resp.ok:
            print(f"HTML parse fallback triggered ({resp.status_code}); sending plain text...")
            fallback = requests.post(
                url,
                json={"chat_id": chat_id, "text": chunk, "disable_web_page_preview": True},
                timeout=15,
            )
            fallback.raise_for_status()

        time.sleep(0.5)


if __name__ == "__main__":
    _, chat_id = _get_credentials()
    if not chat_id:
        find_chat_id()
    else:
        send_telegram_message("**Test Successful** — *Italics*, `NVDA`, and [Google](https://google.com) all work.")
        print("Test message sent! Check your phone.")