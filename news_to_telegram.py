import html
import json
import os
import re
import sys
import time
from pathlib import Path
from urllib.parse import quote_plus, urlparse

import feedparser
import requests

TOKEN = os.environ.get("BOT_TOKEN")
CHAT_ID = os.environ.get("CHAT_ID")
if not TOKEN or not CHAT_ID:
    sys.exit("Set BOT_TOKEN and CHAT_ID environment variables first.")
API = f"https://api.telegram.org/bot{TOKEN}"
STATE_FILE = Path(__file__).with_name("state.json")
MAX_PER_SECTION = 5
SUMMARY_CHARS = 350
RUN_SECONDS = int(os.environ.get("RUN_SECONDS", "0"))
NEWS_EVERY = int(os.environ.get("NEWS_EVERY", "300"))
UA = {"User-Agent": "Mozilla/5.0 (news-digest-bot)"}


def gnews(query):
    return (f"https://news.google.com/rss/search?q={quote_plus(query)}+when:1d"
            "&hl=en-US&gl=US&ceid=US:en")


SECTIONS = {
    "TECH NEWS": [
        "https://techcrunch.com/feed/",
        "https://www.theverge.com/rss/index.xml",
        "https://feeds.arstechnica.com/arstechnica/index",
        "https://www.wired.com/feed/rss",
        "https://feeds.bbci.co.uk/news/technology/rss.xml",
        gnews("technology news"),
    ],
    "CEO SPEECH / STATEMENT": [
        gnews('CEO speech OR keynote OR "said in an interview" tech'),
        gnews("Satya Nadella OR Sundar Pichai OR Tim Cook OR Jensen Huang OR Sam Altman OR Elon Musk"),
        gnews("CEO keynote conference announcement"),
    ],
    "NETWORKING": [
        "https://www.networkworld.com/feed/",
        "https://www.lightreading.com/rss.xml",
        "https://www.theregister.com/networks/headlines.atom",
        gnews("networking Cisco OR Juniper OR Arista OR 5G OR Wi-Fi OR SD-WAN OR telecom"),
    ],
    "DATA CENTER": [
        "https://www.datacenterdynamics.com/en/rss/",
        "https://www.datacenterknowledge.com/rss.xml",
        gnews('"data center" OR "data centre" OR hyperscale OR "AI datacenter"'),
    ],
}


def load_state():
    s = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}
    s.setdefault("seen", [])
    s.setdefault("offset", 0)
    s.setdefault("paused", False)
    return s


def save_state(s):
    s["seen"] = s["seen"][-3000:]
    STATE_FILE.write_text(json.dumps(s, indent=1))


def send(text, preview=True):
    for _ in range(3):
        r = requests.post(
            f"{API}/sendMessage",
            data={"chat_id": CHAT_ID, "text": text, "parse_mode": "HTML",
                  "disable_web_page_preview": "false" if preview else "true"},
            timeout=30,
        )
        if r.ok:
            return True
        if r.status_code == 429:
            time.sleep(r.json().get("parameters", {}).get("retry_after", 5))
            continue
        print("Send failed:", r.text)
        return False
    return False


def handle_commands(state, wait=0):
    try:
        r = requests.get(f"{API}/getUpdates",
                         params={"offset": state["offset"], "timeout": wait},
                         timeout=wait + 15).json()
    except requests.RequestException as e:
        print("getUpdates error:", e)
        time.sleep(3)
        return
    for u in r.get("result", []):
        state["offset"] = u["update_id"] + 1
        msg = u.get("message") or {}
        if str(msg.get("chat", {}).get("id")) != str(CHAT_ID):
            continue
        cmd = (msg.get("text") or "").strip().lower().split("@")[0]
        if cmd == "/stop":
            state["paused"] = True
            send("Stopped. I won't send news until you send /start.", preview=False)
        elif cmd == "/start":
            state["paused"] = False
            send("Started. You'll get new tech, CEO, networking and data center news. "
                 "Send /stop to pause.", preview=False)
        elif cmd == "/status":
            send("Paused." if state["paused"] else "Running.", preview=False)


def clean(text):
    text = re.sub(r"<[^>]+>", " ", text or "")
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def shorten(text, n=SUMMARY_CHARS):
    return text if len(text) <= n else text[:n].rsplit(" ", 1)[0] + "..."


def page_description(link):
    try:
        r = requests.get(link, headers=UA, timeout=8)
        m = (re.search(r'<meta[^>]+property=["\']og:description["\'][^>]+content=["\']([^"\']+)', r.text)
             or re.search(r'<meta[^>]+name=["\']description["\'][^>]+content=["\']([^"\']+)', r.text))
        return clean(m.group(1)) if m else ""
    except Exception:
        return ""


def get_summary(entry, title, link):
    s = clean(entry.get("summary") or entry.get("description"))
    if s and not s.lower().startswith(title.lower()[:40]) and len(s) > 40:
        return shorten(s)
    if "news.google.com" not in urlparse(link).netloc:
        d = page_description(link)
        if d:
            return shorten(d)
    return ""


def collect(urls, seen):
    items = []
    for url in urls:
        try:
            feed = feedparser.parse(url, agent=UA["User-Agent"])
        except Exception as e:
            print("Feed error", url, e)
            continue
        for e in feed.entries[:15]:
            link, title = e.get("link"), clean(e.get("title"))
            if not link or link in seen or not title:
                continue
            src = (e.get("source") or {}).get("title") or feed.feed.get("title", "")
            items.append((e.get("published_parsed") or time.gmtime(0), title, link, e, src))
    items.sort(key=lambda x: x[0], reverse=True)
    out, titles = [], set()
    for _, title, link, e, src in items:
        if title in titles:
            continue
        titles.add(title)
        out.append((title, link, e, src))
    return out[:MAX_PER_SECTION]


def send_news(state):
    seen = set(state["seen"])
    count = 0
    for section, urls in SECTIONS.items():
        for title, link, entry, src in collect(urls, seen):
            summary = get_summary(entry, title, link)
            parts = [f"<b>{html.escape(section)}</b>", f"<b>{html.escape(title)}</b>"]
            if summary:
                parts.append(html.escape(summary))
            if src:
                parts.append(f"<i>Source: {html.escape(src)}</i>")
            parts.append(f'<a href="{html.escape(link)}">Read full story</a>')
            if send("\n\n".join(parts)):
                seen.add(link)
                state["seen"].append(link)
                count += 1
            time.sleep(1.2)
    print(f"Sent {count} stories." if count else "Nothing new.")


def main():
    state = load_state()
    end = time.time() + RUN_SECONDS
    next_news = 0
    try:
        while True:
            handle_commands(state, wait=25 if RUN_SECONDS else 0)
            if time.time() >= next_news:
                if state["paused"]:
                    print("Paused (send /start to resume).")
                else:
                    send_news(state)
                next_news = time.time() + NEWS_EVERY
                save_state(state)
            if time.time() + 30 >= end:
                break
    finally:
        save_state(state)


if __name__ == "__main__":
    main()
