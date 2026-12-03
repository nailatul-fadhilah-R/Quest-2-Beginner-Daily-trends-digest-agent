import argparse
import html
import json
import os
import re
import sys
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

FEEDS = {
    "TechCrunch": "https://techcrunch.com/feed/",
    "The Verge": "https://www.theverge.com/rss/index.xml",
    "Ars Technica": "https://feeds.arstechnica.com/arstechnica/index",
    "Wired": "https://www.wired.com/feed/rss",
    "Engadget": "https://www.engadget.com/rss.xml",
}

MODEL = os.environ.get("DIGEST_MODEL", "claude-sonnet-5-5")
API_URL = "https://api.anthropic.com/v1/messages"
PER_FEED_LIMIT = 6
DIGEST_SIZE = 5


def local(tag):
    return tag.rsplit("}", 1)[-1]


def clean(text):
    text = re.sub(r"<[^>]+>", " ", text or "")
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def child_text(el, *names):
    for child in el:
        if local(child.tag) in names and (child.text or "").strip():
            return child.text.strip()
    return ""


def atom_link(el):
    for child in el:
        if local(child.tag) == "link" and child.get("href"):
            if child.get("rel", "alternate") == "alternate":
                return child.get("href")
    return ""


def parse_date(value):
    if not value:
        return None
    try:
        date = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        try:
            date = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if date.tzinfo is None:
        date = date.replace(tzinfo=timezone.utc)
    return date


def parse_feed(raw, source):
    root = ET.fromstring(raw)
    articles = []
    for el in root.iter():
        if local(el.tag) not in ("item", "entry"):
            continue
        title = clean(child_text(el, "title"))
        link = child_text(el, "link") or atom_link(el)
        if not title or not link:
            continue
        articles.append({
            "source": source,
            "title": title,
            "link": link,
            "snippet": clean(child_text(el, "description", "summary", "encoded", "content"))[:400],
            "published": parse_date(child_text(el, "pubDate", "published", "updated", "date")),
        })
    return articles


def fetch_feed(item):
    name, url = item
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "DailyDigestAgent/1.0"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            return parse_feed(resp.read(), name)
    except Exception as exc:
        print(f"[warn] {name}: {exc}", file=sys.stderr)
        return []


def collect(feeds, hours):
    with ThreadPoolExecutor(max_workers=len(feeds)) as pool:
        results = list(pool.map(fetch_feed, feeds.items()))

    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    floor = datetime.min.replace(tzinfo=timezone.utc)
    seen, candidates = set(), []
    for articles in results:
        articles.sort(key=lambda a: a["published"] or floor, reverse=True)
        recent = [a for a in articles if a["published"] and a["published"] >= cutoff]
        chosen = recent if recent else articles[:3]
        for art in chosen[:PER_FEED_LIMIT]:
            key = art["title"].lower()
            if key not in seen:
                seen.add(key)
                candidates.append(art)
    return candidates


def fallback_digest(candidates):
    by_source = {}
    for art in candidates:
        by_source.setdefault(art["source"], []).append(art)
    picked = []
    while len(picked) < DIGEST_SIZE and any(by_source.values()):
        for source in list(by_source):
            if by_source[source] and len(picked) < DIGEST_SIZE:
                picked.append(by_source[source].pop(0))
    items = []
    for art in picked:
        summary = art["snippet"].split(". ")[0].strip()[:220] or art["title"]
        items.append({
            "article": art,
            "summary": summary,
            "post_ideas": [
                f"Explainer carousel: what \"{art['title']}\" means for everyday users.",
                "Poll or story: ask followers if they would use this, then share our take.",
            ],
        })
    return items


def build_prompt(candidates, brand):
    lines = [
        f"{i}. [{a['source']}] {a['title']}\n   {a['snippet']}"
        for i, a in enumerate(candidates, 1)
    ]
    return (
        f"You are a social media strategist for the brand \"{brand}\" in the tech industry.\n"
        f"From the numbered articles below, choose the {DIGEST_SIZE} most relevant and "
        "diverse trends for a brand to post about today.\n"
        "Return ONLY a JSON array with exactly "
        f"{DIGEST_SIZE} objects, each with keys: \"id\" (article number), "
        "\"summary\" (one clear sentence), \"post_ideas\" (array of 2 concrete social post ideas).\n\n"
        + "\n".join(lines)
    )


def extract_json(text):
    match = re.search(r"\[.*\]", text, re.DOTALL)
    if not match:
        raise ValueError("no JSON array in model response")
    return json.loads(match.group(0))


def map_llm_items(data, candidates):
    items = []
    for entry in data:
        idx = int(entry["id"]) - 1
        if not 0 <= idx < len(candidates):
            continue
        ideas = [str(x) for x in entry.get("post_ideas", [])][:3]
        items.append({
            "article": candidates[idx],
            "summary": str(entry["summary"]).strip(),
            "post_ideas": ideas,
        })
    if len(items) < DIGEST_SIZE:
        raise ValueError(f"model returned {len(items)} valid items")
    return items[:DIGEST_SIZE]


def llm_digest(candidates, brand, api_key):
    body = json.dumps({
        "model": MODEL,
        "max_tokens": 1500,
        "messages": [{"role": "user", "content": build_prompt(candidates, brand)}],
    }).encode()
    req = urllib.request.Request(API_URL, data=body, headers={
        "content-type": "application/json",
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01",
    })
    with urllib.request.urlopen(req, timeout=60) as resp:
        payload = json.loads(resp.read())
    text = "".join(b.get("text", "") for b in payload["content"] if b.get("type") == "text")
    return map_llm_items(extract_json(text), candidates)


def render(items, brand, mode):
    today = datetime.now().strftime("%Y-%m-%d")
    out = [f"# Daily Tech Trends Digest for {brand} ({today})", f"_Mode: {mode}_", ""]
    for i, item in enumerate(items, 1):
        art = item["article"]
        out.append(f"{i}. **{art['title']}**")
        out.append(f"   - Summary: {item['summary']}")
        out.append(f"   - Source: [{art['source']}]({art['link']})")
        out.append("   - Post ideas:")
        out.extend(f"     - {idea}" for idea in item["post_ideas"])
        out.append("")
    return "\n".join(out)


def parse_args():
    p = argparse.ArgumentParser(description="Daily tech trends digest agent")
    p.add_argument("--brand", default="Your Brand")
    p.add_argument("--hours", type=int, default=24)
    p.add_argument("--offline", action="store_true", help="skip LLM, use rule-based digest")
    p.add_argument("--feed", action="append", metavar="NAME=URL", help="override default feeds")
    p.add_argument("--out-dir", default="digests")
    return p.parse_args()


def main():
    args = parse_args()
    feeds = dict(f.split("=", 1) for f in args.feed) if args.feed else FEEDS

    candidates = collect(feeds, args.hours)
    if not candidates:
        sys.exit("No articles could be fetched from any feed.")

    api_key = os.environ.get("ANTHROPIC_API_KEY")
    items, mode = None, "rule-based"
    if api_key and not args.offline:
        try:
            items, mode = llm_digest(candidates, args.brand, api_key), f"LLM ({MODEL})"
        except Exception as exc:
            print(f"[warn] LLM step failed, using rule-based fallback: {exc}", file=sys.stderr)
    if items is None:
        items = fallback_digest(candidates)

    digest = render(items, args.brand, mode)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"digest-{datetime.now().strftime('%Y-%m-%d')}.md"
    path.write_text(digest, encoding="utf-8")
    print(digest)
    print(f"\nSaved to {path}")


if __name__ == "__main__":
    main()
