"""Ежедневный IT-дайджест в Telegram: только самое популярное за сутки.

Источники и как меряется популярность:
  Хабр        — лента «Лучшие публикации за сутки» (уже отсортирована по рейтингу)
  Hacker News — баллы (points) за последние 24 часа
  GitHub      — звёзды у репозиториев, созданных за последнюю неделю
  Lobsters    — баллы (score) за последние 24 часа
  dev.to      — реакции за последние сутки

Из каждого источника берётся самое популярное, что ещё не отправлялось.
Ссылки, которые уже были, хранятся в sent.json (GitHub Actions коммитит его в репозиторий).

Переменные окружения:
  TELEGRAM_BOT_TOKEN  — токен бота от @BotFather (не нужен при DRY_RUN)
  TELEGRAM_CHAT_ID    — ваш chat id (не нужен при DRY_RUN)
  GITHUB_TOKEN        — необязательно; в GitHub Actions подставляется сам
  ITEMS_PER_DAY       — сколько новостей присылать (по умолчанию 5)
  DRY_RUN=1           — только напечатать сообщение, ничего не отправлять и не сохранять
"""

import html
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

SENT_FILE = Path(__file__).with_name("sent.json")
SENT_LIMIT = 2000  # сколько последних ссылок помнить
UA = "it-digest-telegram-bot/1.0"
DAY = 24 * 60 * 60

# Минимальная популярность, чтобы новость вообще рассматривалась
MIN_HN_POINTS = 100
MIN_LOBSTERS_SCORE = 15
MIN_DEVTO_REACTIONS = 20
MIN_GITHUB_STARS = 100


# ---------- загрузка ----------

def get(url: str, headers: dict | None = None) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.read()


def get_json(url: str, headers: dict | None = None):
    return json.loads(get(url, headers))


def item(source, title, link, score=None, extra="", comments=None):
    return {"source": source, "title": title.strip(), "link": link.strip(),
            "score": score, "extra": extra, "comments": comments}


# ---------- источники (каждый возвращает список, отсортированный по популярности) ----------

def habr() -> list[dict]:
    root = ET.fromstring(get("https://habr.com/ru/rss/articles/top/daily/?fl=ru"))
    out = []
    for it in root.iter("item"):
        title, link = it.findtext("title") or "", it.findtext("link") or ""
        if title and link:
            out.append(item("Хабр", title, link.split("?")[0]))
    return out


def hacker_news() -> list[dict]:
    since = int(time.time()) - DAY
    q = urllib.parse.urlencode({
        "tags": "story",
        "numericFilters": f"created_at_i>{since},points>{MIN_HN_POINTS}",
        "hitsPerPage": 100,
    })
    hits = get_json(f"https://hn.algolia.com/api/v1/search?{q}")["hits"]
    hits.sort(key=lambda h: h.get("points") or 0, reverse=True)
    out = []
    for h in hits:
        discuss = f"https://news.ycombinator.com/item?id={h['objectID']}"
        out.append(item("Hacker News", h.get("title") or "", h.get("url") or discuss,
                        score=f"▲ {h.get('points')} · 💬 {h.get('num_comments') or 0}",
                        comments=discuss))
    return out


def github() -> list[dict]:
    since = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")
    q = urllib.parse.urlencode({
        "q": f"created:>{since} stars:>={MIN_GITHUB_STARS}",
        "sort": "stars", "order": "desc", "per_page": 30,
    })
    headers = {"Accept": "application/vnd.github+json"}
    if os.getenv("GITHUB_TOKEN"):
        headers["Authorization"] = f"Bearer {os.environ['GITHUB_TOKEN']}"
    repos = get_json(f"https://api.github.com/search/repositories?{q}", headers)["items"]
    out = []
    for r in repos:
        desc = (r.get("description") or "").strip()
        if len(desc) > 200:
            desc = desc[:200].rstrip() + "…"
        lang = r.get("language")
        out.append(item("GitHub", r["full_name"], r["html_url"],
                        score=f"⭐ {r['stargazers_count']}" + (f" · {lang}" if lang else ""),
                        extra=desc))
    return out


def lobsters() -> list[dict]:
    since = datetime.now(timezone.utc) - timedelta(days=1)
    stories = get_json("https://lobste.rs/hottest.json")
    stories = [s for s in stories
               if datetime.fromisoformat(s["created_at"]) >= since
               and s.get("score", 0) >= MIN_LOBSTERS_SCORE]
    stories.sort(key=lambda s: s["score"], reverse=True)
    return [item("Lobsters", s["title"], s.get("url") or s["comments_url"],
                 score=f"▲ {s['score']} · 💬 {s.get('comment_count', 0)}",
                 extra=" ".join(f"#{t}" for t in s.get("tags", [])),
                 comments=s["comments_url"])
            for s in stories]


def devto() -> list[dict]:
    arts = get_json("https://dev.to/api/articles?top=1&per_page=30")
    skip_tags = {"discuss", "watercooler", "weeklyretro", "meta", "jokes"}  # болталки, не новости
    arts = [a for a in arts
            if a.get("public_reactions_count", 0) >= MIN_DEVTO_REACTIONS
            and not skip_tags & set(a.get("tag_list", []))]
    arts.sort(key=lambda a: a["public_reactions_count"], reverse=True)
    return [item("dev.to", a["title"], a["url"],
                 score=f"❤️ {a['public_reactions_count']} · 💬 {a.get('comments_count', 0)}",
                 extra=" ".join(f"#{t}" for t in a.get("tag_list", [])))
            for a in arts]


# Порядок важен: он же порядок в сообщении и приоритет при добивке до ITEMS_PER_DAY
SOURCES = [habr, hacker_news, github, lobsters, devto]
ICONS = {"Хабр": "🇷🇺", "Hacker News": "🟧", "GitHub": "🐙", "Lobsters": "🦞", "dev.to": "👩‍💻"}


# ---------- отбор и отправка ----------

def collect() -> list[list[dict]]:
    result = []
    for fn in SOURCES:
        try:
            result.append(fn())
        except Exception as e:  # одна упавшая лента не должна ломать весь дайджест
            print(f"[warn] {fn.__name__}: {e}", file=sys.stderr)
    return result


def pick(per_source: list[list[dict]], sent: set[str], n: int) -> list[dict]:
    """По кругу берём лучшее из каждого источника, пока не наберём n."""
    queues = [[i for i in items if i["link"] not in sent] for items in per_source]
    chosen = []
    while len(chosen) < n and any(queues):
        for q in queues:
            if q and len(chosen) < n:
                chosen.append(q.pop(0))
    order = {fn: idx for idx, fn in enumerate(ICONS)}
    chosen.sort(key=lambda i: order.get(i["source"], 99))
    return chosen


def format_message(items: list[dict]) -> str:
    date = datetime.now(timezone(timedelta(hours=3))).strftime("%d.%m.%Y")
    parts = [f"<b>🔥 Самое популярное в IT за сутки</b> · {date}"]
    for it in items:
        e = html.escape
        block = [f"{ICONS.get(it['source'], '•')} <b>{e(it['source'])}</b>",
                 f"<a href=\"{e(it['link'], quote=True)}\">{e(it['title'])}</a>"]
        if it["extra"]:
            block.append(f"<i>{e(it['extra'])}</i>")
        meta = it["score"] or ""
        if it["comments"] and it["comments"] != it["link"]:
            meta += f" · <a href=\"{e(it['comments'], quote=True)}\">обсуждение</a>"
        if meta:
            block.append(meta)
        parts.append("\n".join(block))
    return "\n\n".join(parts)


def send(token: str, chat_id: str, text: str) -> None:
    body = urllib.parse.urlencode({
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "link_preview_options": json.dumps({"is_disabled": True}),
    }).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=body)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            json.load(resp)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Telegram ответил ошибкой: {e.read().decode()}") from None


def main() -> None:
    dry_run = os.getenv("DRY_RUN") == "1"
    n = int(os.getenv("ITEMS_PER_DAY", "5"))
    sent_list = json.loads(SENT_FILE.read_text()) if SENT_FILE.exists() else []

    items = pick(collect(), set(sent_list), n)
    if not items:
        print("Новых популярных материалов нет — ничего не отправляю.")
        return

    text = format_message(items)
    if dry_run:
        print(text)
        return

    send(os.environ["TELEGRAM_BOT_TOKEN"], os.environ["TELEGRAM_CHAT_ID"], text)
    sent_list = (sent_list + [i["link"] for i in items])[-SENT_LIMIT:]
    SENT_FILE.write_text(json.dumps(sent_list, ensure_ascii=False, indent=1) + "\n")
    print(f"Отправлено новостей: {len(items)}")


if __name__ == "__main__":
    main()
