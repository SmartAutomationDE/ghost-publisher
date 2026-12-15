#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Gaming Deals DE - CEO Always-On Edition
- Startet über GitHub-Cron alle 20 Minuten
- Postet intern alle 3 Minuten einen Deal (18-Minuten-Fenster)
- Deckt Gaming, PC, Konsolen, Zubehör, RGB, Stühle, Monitore, GPUs etc. ab
- Nur echte Amazon-Deals mit Partner-ID
- Deterministischer Dedup + CEO-Design
Dependencies: requests, Pillow, google-genai, instagrapi
"""

import hashlib
import html
import io
import json
import os
import random
import re
import sys
import textwrap
import time
import urllib.parse
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Optional, Dict, Any, List, Tuple

import requests
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps
from google import genai
from google.genai import types
from instagrapi import Client
from instagrapi.types import StoryLink

# ---------------------------------------------------------------------------
# Konfiguration
# ---------------------------------------------------------------------------
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
INSTAGRAM_SESSION_ID = os.environ.get("INSTAGRAM_SESSION_ID", "")
AMAZON_AFFILIATE_ID = os.environ.get("AMAZON_AFFILIATE_ID", "").strip()
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")

GEMINI_MODEL = "gemini-3.5-flash-lite"
SEEN_FILE = Path("seen_deals.json")
OUTPUT_IMAGE = Path("gaming_deal_card.jpg")
CHANNEL_HANDLE = "@Gaming_Deals_DE"

# Scheduler-Parameter
POST_INTERVAL_SEC = 180       # alle 3 Minuten posten
RUN_WINDOW_MIN = 18           # 18-Minuten-Fenster pro Workflow-Lauf
REFETCH_INTERVAL_SEC = 300    # Feeds alle 5 Minuten neu ziehen
MAX_FEEDS_WORKERS = 6
MAX_EMPTY_REFETCHES = 3

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "de-DE,de;q=0.9,en;q=0.8",
}

# 22 Feeds: Gaming, PC, Konsolen, Zubehör, RGB, Stühle, Monitore, GPUs, Amazon-Suchen
MYDEALZ_FEEDS = [
    "https://www.mydealz.de/rss/gruppe/gaming",
    "https://www.mydealz.de/rss/search?q=gaming+zubeh%C3%B6r",
    "https://www.mydealz.de/rss/search?q=gaming+stuhl",
    "https://www.mydealz.de/rss/search?q=gaming+tisch",
    "https://www.mydealz.de/rss/search?q=gaming+monitor",
    "https://www.mydealz.de/rss/search?q=gaming+headset",
    "https://www.mydealz.de/rss/search?q=gaming+maus",
    "https://www.mydealz.de/rss/search?q=gaming+tastatur",
    "https://www.mydealz.de/rss/search?q=gaming+controller",
    "https://www.mydealz.de/rss/search?q=gaming+pc",
    "https://www.mydealz.de/rss/search?q=gaming+laptop",
    "https://www.mydealz.de/rss/search?q=konsole",
    "https://www.mydealz.de/rss/search?q=playstation+5",
    "https://www.mydealz.de/rss/search?q=xbox+series",
    "https://www.mydealz.de/rss/search?q=nintendo+switch",
    "https://www.mydealz.de/rss/search?q=grafikkarte",
    "https://www.mydealz.de/rss/search?q=ssd",
    "https://www.mydealz.de/rss/search?q=rgb",
    "https://www.mydealz.de/rss/search?q=gaming+amazon",
    "https://www.mydealz.de/rss/search?q=pc+amazon",
    "https://www.mydealz.de/rss/search?q=konsole+amazon",
    "https://www.mydealz.de/rss/search?q=ps5+spiel+amazon",
]

ACCESSORY_KEYWORDS = [
    "controller", "gamepad", "headset", "kopfhörer", "headphone", "maus", "mouse",
    "tastatur", "keyboard", "monitor", "bildschirm", "mauspad", "mousepad",
    "mikrofon", "microphone", "webcam", "capture", "docking", "dock", "ladestation",
    "stuhl", "chair", "tisch", "desk", "zubehör", "tasche", "hülle", "case",
    "skin", "kabel", "hub", "soundbar", "lautsprecher", "speaker", "ring light",
    "halterung", "arm", "gaming pc", "grafikkarte", "gpu", "ssd", "ram", "netzteil",
    "gehäuse", "rgb", "led", "strip", "konsole", "console", "ps5", "xbox", "switch",
    "playstation", "nintendo", "lenkrad", "wheel", "stick", "lüfter", "aio", "router",
]

GAME_KEYWORDS = [
    "steam", "epic games", "gog", "key", "spiel", "game", "edition", "dlc",
    "season pass", "abo", "psn", "playstation store", "xbox game pass",
    "nintendo eshop", "bundle", "remaster", "trilogy", "collection",
]

RESAMPLE = getattr(Image, "Resampling", Image).LANCZOS


# ---------------------------------------------------------------------------
# Persistenz & IDs
# ---------------------------------------------------------------------------
def stable_hash(text: str) -> str:
    return hashlib.md5(text.encode("utf-8", errors="ignore")).hexdigest()[:14]


def load_seen() -> List[str]:
    if SEEN_FILE.exists():
        try:
            data = json.loads(SEEN_FILE.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data
        except Exception:
            pass
    return []


def save_seen(seen: List[str]) -> None:
    try:
        SEEN_FILE.write_text(
            json.dumps(seen[-1200:], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception as e:
        print(f"save_seen Fehler: {e}")


# ---------------------------------------------------------------------------
# Formatierung
# ---------------------------------------------------------------------------
def format_eur(value: float) -> str:
    return f"{value:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".") + " €"


def parse_german_price(text: str) -> Optional[float]:
    m = re.search(r"(\d{1,4}(?:[.,]\d{2}))\s*€", text)
    if not m:
        return None
    try:
        return float(m.group(1).replace(".", "").replace(",", "."))
    except ValueError:
        return None


def extract_discount(text: str) -> Optional[int]:
    m = re.search(r"(-?\d{1,2})\s*%", text)
    if m:
        val = abs(int(m.group(1)))
        if 5 <= val <= 95:
            return val
    return None


def clean_deal_title(title: str) -> str:
    t = (title or "").strip()
    t = re.sub(r"^\s*\[[^\]]{2,25}\]\s*", "", t)
    t = re.sub(
        r"^\s*(?:Amazon|MediaMarkt|Media Markt|Saturn|Otto|Steam|Epic|GOG|"
        r"Keyforsteam|MmoGA|Instant Gaming)\s*[:\-–]\s*",
        "", t, flags=re.I,
    )
    cut_patterns = [
        r"\s*[►➤▶]\s*",
        r"\s*\|\s*",
        r"\s+für\s+\d",
        r"\s+ab\s+\d",
        r"\s+statt\s+\d",
        r"\s*[-–—]\s*(?:nur\s+)?\d+(?:[.,]\d{2})?\s*€",
        r"\s*\(\s*(?:statt|nur|ab)\s+\d",
        r"\s*\(\s*\d+[.,]\d{2}\s*€\s*\)?",
        r"\s+\d+[.,]\d{2}\s*€",
        r"\s+DE\s*/\s*.*$",
    ]
    for pat in cut_patterns:
        m = re.search(pat, t, flags=re.I)
        if m and m.start() >= 4:
            t = t[:m.start()]
            break
    t = re.sub(r"\s{2,}", " ", t).strip(" -–—|:,")
    return t if len(t) >= 3 else (title or "").strip()[:80]


def classify_deal(title: str, desc: str) -> str:
    text = f"{title} {desc}".lower()
    if any(kw in text for kw in GAME_KEYWORDS):
        return "GAME"
    if any(kw in text for kw in ACCESSORY_KEYWORDS):
        return "ACCESSORY"
    return "ACCESSORY"


def upgrade_mydealz_image_url(url: str) -> str:
    if "static.mydealz.de" not in url:
        return url
    u = url.replace("thread_medium", "thread_large").replace("thread_small", "thread_large")
    u = u.replace("/medium/", "/large/")
    u = re.sub(r"([?&])(?:width|w|height|h|resize)=\d+", r"\1", u)
    return u.replace("?&", "?").rstrip("?&")


def upgrade_amazon_image_url(url: str) -> str:
    return re.sub(r"\._[A-Z0-9_,]+_\.(jpg|jpeg|png)", r"._SL1500_.\1", url, flags=re.I)


# ---------------------------------------------------------------------------
# MyDealz Feed-Parser (parallel)
# ---------------------------------------------------------------------------
def parse_mydealz_feed(rss_url: str) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    try:
        resp = requests.get(rss_url, headers=HEADERS, timeout=20)
        if resp.status_code != 200:
            print(f"Mydealz Feed HTTP {resp.status_code}: {rss_url}")
            return out
        root = ET.fromstring(resp.content)
        items = root.findall(".//item")[:20]
        for item in items:
            raw_title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            desc = item.findtext("description") or ""
            guid = (item.findtext("guid") or link or raw_title).strip()

            title_clean = clean_deal_title(raw_title)
            if not title_clean or len(title_clean) < 3:
                continue

            price = parse_german_price(raw_title) or parse_german_price(desc)
            discount = extract_discount(raw_title) or extract_discount(desc)
            if price is None and discount is None:
                continue

            img_url = ""
            enc = item.find("enclosure")
            if enc is not None and enc.attrib.get("url"):
                img_url = enc.attrib["url"]
            if not img_url:
                m = re.search(r'<img[^>]+src="([^"]+)"', desc)
                if m:
                    img_url = m.group(1)

            old_price = None
            m_old = re.search(
                r"(?:statt|vorher|UV\.?P\.?)[^\d]{0,10}(\d{1,4}(?:[.,]\d{2}))\s*€",
                desc, re.I,
            )
            if m_old:
                try:
                    old_price = float(m_old.group(1).replace(".", "").replace(",", "."))
                except ValueError:
                    old_price = None
            elif price and discount:
                old_price = round(price / (1 - discount / 100.0), 2)

            if not discount and price and old_price and old_price > price:
                discount = int(round((1 - price / old_price) * 100))

            image_candidates = []
            if img_url:
                up = upgrade_mydealz_image_url(img_url)
                if up != img_url:
                    image_candidates.append(up)
                image_candidates.append(img_url)

            category = classify_deal(raw_title, desc)

            out.append({
                "id": f"md_{stable_hash(guid)}",
                "title": title_clean,
                "category": category,
                "price": price,
                "old_price": old_price,
                "discount": discount,
                "image_url": image_candidates[0] if image_candidates else "",
                "image_candidates": image_candidates,
                "link": link,
                "source": "mydealz",
            })
    except Exception as e:
        print(f"Mydealz Feed Fehler ({rss_url}): {e}")
    return out


def fetch_mydealz_feeds(seen: List[str]) -> List[Dict[str, Any]]:
    deals: List[Dict[str, Any]] = []
    run_ids = set()
    run_titles = set()

    with ThreadPoolExecutor(max_workers=MAX_FEEDS_WORKERS) as ex:
        futures = {ex.submit(parse_mydealz_feed, u): u for u in MYDEALZ_FEEDS}
        for fut in as_completed(futures):
            url = futures[fut]
            try:
                items = fut.result()
            except Exception as e:
                print(f"Feed Future Fehler ({url}): {e}")
                continue
            print(f"Feed {url}: {len(items)} Items")
            for it in items:
                title_norm = re.sub(r"[^a-z0-9]+", "", it["title"].lower())[:50]
                if it["id"] in seen or it["id"] in run_ids:
                    continue
                if title_norm in run_titles:
                    continue
                deals.append(it)
                run_ids.add(it["id"])
                run_titles.add(title_norm)
    return deals


# ---------------------------------------------------------------------------
# Amazon-Link-Auflösung (nur echte Amazon-Links, kein Suchlink-Fallback)
# ---------------------------------------------------------------------------
def extract_amazon_asin_from_text(text: str) -> Optional[str]:
    for pat in (
        r"amazon\.de/(?:[^\"'\s]*?/)?(?:dp|gp/product)/([A-Z0-9]{10})",
        r"amazon\.de/dp/([A-Z0-9]{10})",
        r"/dp/([A-Z0-9]{10})",
        r"ASIN[\"'=:\s]+([A-Z0-9]{10})",
    ):
        m = re.search(pat, text, flags=re.I)
        if m:
            return m.group(1).upper()
    return None


def resolve_amazon_link(deal: Dict[str, Any]) -> Tuple[Optional[str], Optional[str]]:
    """Gibt (affiliate_link, asin) zurück. Kein Link => Deal wird verworfen."""
    page_url = deal.get("link", "")
    direct_amazon: Optional[str] = None

    if "amazon." in page_url.lower():
        direct_amazon = page_url
    elif "mydealz.de" in page_url:
        try:
            resp = requests.get(page_url, headers=HEADERS, timeout=15)
            if resp.status_code == 200:
                page_html = html.unescape(resp.text).replace("\\/", "/")
                m = re.search(r'https?://(?:www\.)?amazon\.de/[^"\'<>\s]+', page_html, re.I)
                if m:
                    direct_amazon = m.group(0)
                if not direct_amazon:
                    asin_found = extract_amazon_asin_from_text(page_html)
                    if asin_found:
                        direct_amazon = f"https://www.amazon.de/dp/{asin_found}"
        except Exception as e:
            print(f"Mydealz Seite Fehler: {e}")

    if direct_amazon:
        asin = extract_amazon_asin_from_text(direct_amazon)
        if asin:
            return f"https://www.amazon.de/dp/{asin}?tag={AMAZON_AFFILIATE_ID}", asin
        base = direct_amazon.split("?")[0]
        return f"{base}?tag={AMAZON_AFFILIATE_ID}", None

    return None, None


# ---------------------------------------------------------------------------
# Originalbilder
# ---------------------------------------------------------------------------
def download_single_image(url: str) -> Optional[Image.Image]:
    if not url:
        return None
    headers = dict(HEADERS)
    headers["Accept"] = "image/avif,image/webp,image/apng,image/*,*/*;q=0.8"
    if "media-amazon.com" in url or "ssl-images-amazon.com" in url or "amazon-adsystem.com" in url:
        headers["Referer"] = "https://www.amazon.de/"
    if "steamstatic.com" in url:
        headers["Referer"] = "https://store.steampowered.com/"
    try:
        resp = requests.get(url, headers=headers, timeout=20)
        if resp.status_code == 200 and len(resp.content) > 2000:
            img = Image.open(io.BytesIO(resp.content)).convert("RGB")
            if img.width >= 120 and img.height >= 80:
                return img
    except Exception as e:
        print(f"Bild-Download Fehler ({url[:70]}): {e}")
    return None


def fetch_steam_hero_image(title: str) -> Optional[Image.Image]:
    clean = clean_deal_title(title)
    search_term = re.sub(
        r"(?i)\b(definitive|deluxe|gold|ultimate|complete|premium|standard)\s+edition\b",
        "", clean,
    ).strip() or clean
    try:
        r = requests.get(
            "https://store.steampowered.com/api/storesearch/",
            params={"term": search_term, "l": "german", "cc": "DE"},
            headers=HEADERS, timeout=15,
        )
        if r.status_code != 200:
            return None
        items = r.json().get("items", [])
        if not items:
            return None
        appid = items[0].get("id")
        if not appid:
            return None
        urls = [
            f"https://shared.fastly.steamstatic.com/store_item_assets/steam/apps/{appid}/library_hero.jpg",
            f"https://cdn.cloudflare.steamstatic.com/steam/apps/{appid}/library_hero.jpg",
            f"https://shared.fastly.steamstatic.com/store_item_assets/steam/apps/{appid}/capsule_616x353.jpg",
            f"https://cdn.cloudflare.steamstatic.com/steam/apps/{appid}/capsule_616x353.jpg",
        ]
        for u in urls:
            img = download_single_image(u)
            if img:
                print(f"Steam Originalbild geladen: {img.width}x{img.height}")
                return img
    except Exception as e:
        print(f"Steam Bildsuche Fehler: {e}")
    return None


def fetch_amazon_highres_image(asin: Optional[str], amazon_link: str) -> Optional[Image.Image]:
    candidates: List[str] = []

    if asin:
        candidates.extend([
            (
                "https://ws-eu.amazon-adsystem.com/widgets/q?_encoding=UTF8"
                f"&ASIN={asin}&Format=_SL1000_&ID=AsinImage"
                f"&MarketPlace=DE&ServiceVersion=20070822&WS=1&tag={AMAZON_AFFILIATE_ID}"
            ),
            f"https://m.media-amazon.com/images/P/{asin}.01._SL1500_.jpg",
            f"https://images-eu.ssl-images-amazon.com/images/P/{asin}.01._SL1500_.jpg",
        ])

    for img_url in candidates:
        img = download_single_image(img_url)
        if img and img.width >= 400:
            print(f"Amazon Originalbild geladen: {img.width}x{img.height}")
            return img

    url = f"https://www.amazon.de/dp/{asin}" if asin else amazon_link
    try:
        resp = requests.get(url, headers=HEADERS, timeout=20)
        if resp.status_code == 200:
            text = resp.text.replace("\\/", "/")
            page_candidates: List[str] = []
            for pat in (
                r'"hiRes"\s*:\s*"(https://[^"]+)"',
                r'"large"\s*:\s*"(https://[^"]+)"',
                r'data-old-hires="(https://[^"]+)"',
                r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']',
                r'<img[^>]+id="landingImage"[^>]+src="(https://[^"]+)"',
            ):
                m = re.search(pat, text, flags=re.I)
                if m:
                    raw = html.unescape(m.group(1))
                    page_candidates.append(upgrade_amazon_image_url(raw))
                    page_candidates.append(raw)
            for img_url in list(dict.fromkeys(page_candidates))[:6]:
                img = download_single_image(img_url)
                if img:
                    print(f"Amazon Originalbild geladen (Page): {img.width}x{img.height}")
                    return img
    except Exception as e:
        print(f"Amazon Bild Fehler: {e}")
    return None


def fetch_mydealz_highres_image(page_url: str) -> Optional[Image.Image]:
    if not page_url or "mydealz.de" not in page_url:
        return None
    try:
        resp = requests.get(page_url, headers=HEADERS, timeout=15)
        if resp.status_code != 200:
            return None
        text = resp.text.replace("\\/", "/")
        candidates: List[str] = []

        for srcset in re.findall(r'srcset="([^"]+)"', text, flags=re.I):
            for part in srcset.split(","):
                p = part.strip().split(" ")[0]
                if p.startswith("http"):
                    candidates.append(upgrade_mydealz_image_url(p))

        for pat in (
            r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']',
            r'<meta[^>]+name=["\']twitter:image["\'][^>]+content=["\']([^"\']+)["\']',
            r'"image"\s*:\s*"(https://[^"]+)"',
        ):
            m = re.search(pat, text, flags=re.I)
            if m:
                u = html.unescape(m.group(1))
                candidates.append(upgrade_mydealz_image_url(u))
                candidates.append(u)

        for img_url in list(dict.fromkeys(candidates))[:8]:
            img = download_single_image(img_url)
            if img and img.width >= 500:
                print(f"Mydealz Originalbild geladen: {img.width}x{img.height}")
                return img
    except Exception as e:
        print(f"Mydealz Bild Fehler: {e}")
    return None


def download_original_image(deal: Dict[str, Any], amazon_link: str, asin: Optional[str]) -> Optional[Image.Image]:
    if deal.get("category") == "GAME":
        img = fetch_steam_hero_image(deal.get("title", ""))
        if img:
            return img

    img = fetch_amazon_highres_image(asin, amazon_link)
    if img:
        return img

    img = fetch_mydealz_highres_image(deal.get("link", ""))
    if img:
        return img

    best_img: Optional[Image.Image] = None
    best_width = 0
    for url in deal.get("image_candidates", []):
        img = download_single_image(url)
        if img and img.width > best_width:
            best_img = img
            best_width = img.width
    return best_img


# ---------------------------------------------------------------------------
# Gemini Caption (streng Amazon als Ziel)
# ---------------------------------------------------------------------------
def generate_deal_caption(client: Optional[genai.Client], deal: Dict[str, Any]) -> str:
    price = deal.get("price")
    old_price = deal.get("old_price")
    discount = deal.get("discount")
    title = clean_deal_title(deal.get("title", "Gaming Deal"))

    price_str = format_eur(price) if price else "Top-Preis"
    old_str = format_eur(old_price) if old_price else ""
    savings = ""
    if price and old_price and old_price > price:
        savings = format_eur(old_price - price)

    fallback_lines = [f"🎮 {title}"]
    if price:
        line = f"🔥 Jetzt nur {price_str}"
        if old_str:
            line += f" statt {old_str}"
        if discount:
            line += f" (-{discount}%)"
        fallback_lines.append(line)
    if savings:
        fallback_lines.append(f"💰 Du sparst {savings}!")
    fallback_lines.append("⚡ Deal bei Amazon sichern, solange er läuft!")
    fallback = "\n".join(fallback_lines)

    if client is None:
        return fallback

    prompt = (
        "Du bist ein Top-Conversion Copywriter für einen deutschen Gaming-Deal-Kanal auf Telegram.\n"
        "Schreibe eine extrem knackige, hochkonvertierende deutsche Caption (max. 4 Zeilen, max. 380 Zeichen).\n"
        f"Produkt: {title}\n"
        f"Preis: {price_str}\n"
        f"Alter Preis: {old_str or 'unbekannt'}\n"
        f"Du sparst: {savings or 'unbekannt'}\n"
        f"Rabatt: {discount or '?'}%\n"
        "WICHTIG:\n"
        "- Der Button unter dem Post führt zu AMAZON.\n"
        "- Erwähne NIEMALS andere Shops wie Nintendo eShop, PlayStation Store, MediaMarkt oder Steam als Kaufort!\n"
        "- Keine Hashtags, keine URL im Text, keine erfundenen Fakten.\n"
        "- Aufbau: 1 starke Hook-Zeile mit Emoji + Preis/Ersparnis, 1-2 Zeilen Mehrwert/Genre, 1 Zeile Dringlichkeit/CTA.\n"
        "Gib nur den Caption-Text zurück."
    )
    try:
        resp = client.models.generate_content(
            model=GEMINI_MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(temperature=0.65, max_output_tokens=160),
        )
        text = (resp.text or "").strip()
        if text:
            return text[:420]
    except Exception as e:
        print(f"Gemini Caption Fehler: {e}")
    return fallback


# ---------------------------------------------------------------------------
# CEO-Deal-Card Rendering
# ---------------------------------------------------------------------------
def get_font(size: int, bold: bool = True) -> ImageFont.FreeTypeFont:
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "arialbd.ttf" if bold else "arial.ttf",
    ]
    for path in candidates:
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            continue
    return ImageFont.load_default()


def make_ambient_background(size: int, product_img: Optional[Image.Image]) -> Image.Image:
    bg = Image.new("RGB", (size, size), (6, 8, 14))
    draw = ImageDraw.Draw(bg)
    for y in range(size):
        t = y / size
        draw.line([(0, y), (size, y)], fill=(int(6 + 10 * t), int(8 + 12 * t), int(14 + 24 * t)))

    if product_img is not None:
        try:
            amb = ImageOps.fit(product_img, (size, size), method=RESAMPLE)
            amb = amb.filter(ImageFilter.GaussianBlur(90))
            bg = Image.blend(bg, amb, alpha=0.32)
        except Exception:
            pass

    glow = Image.new("RGB", (size, size), (0, 0, 0))
    gdraw = ImageDraw.Draw(glow)
    gdraw.ellipse((-260, -260, 420, 420), fill=(0, 145, 255))
    gdraw.ellipse((660, 560, 1360, 1260), fill=(155, 0, 255))
    gdraw.ellipse((320, -280, 880, 280), fill=(0, 240, 175))
    glow = glow.filter(ImageFilter.GaussianBlur(185))
    return Image.blend(bg, glow, alpha=0.30)


def draw_pill(
    draw: ImageDraw.ImageDraw,
    xy: Tuple[int, int],
    text: str,
    font: ImageFont.FreeTypeFont,
    bg_rgba: Tuple[int, int, int, int],
    text_fill: Tuple[int, int, int],
    pad_x: int = 24,
    pad_y: int = 12,
    radius: int = 18,
) -> Tuple[int, int, int, int]:
    x, y = xy
    bbox = draw.textbbox((0, 0), text, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    rect = (x, y, x + tw + pad_x * 2, y + th + pad_y * 2)
    draw.rounded_rectangle(rect, radius=radius, fill=bg_rgba)
    draw.text((x + pad_x, y + pad_y - bbox[1] // 4), text, font=font, fill=text_fill)
    return rect


def paste_hero_ambient(
    canvas: Image.Image,
    img: Image.Image,
    box: Tuple[int, int, int, int],
    radius: int = 42,
) -> None:
    x1, y1, x2, y2 = box
    target_w, target_h = x2 - x1, y2 - y1
    target_ratio = target_w / target_h
    img_ratio = img.width / img.height

    ambient = ImageOps.fit(img, (target_w, target_h), method=RESAMPLE)
    ambient = ambient.filter(ImageFilter.GaussianBlur(28))
    ambient = Image.blend(ambient, Image.new("RGB", (target_w, target_h), (8, 10, 16)), alpha=0.35)

    if 1.45 <= img_ratio <= 2.15:
        fg = ImageOps.fit(img, (target_w, target_h), method=RESAMPLE)
        try:
            fg = fg.filter(ImageFilter.UnsharpMask(radius=1.2, percent=95, threshold=2))
        except Exception:
            pass
        combined = fg
    else:
        max_w = target_w - 40
        max_h = target_h - 36
        scale = min(max_w / img.width, max_h / img.height)
        new_w = max(1, int(img.width * scale))
        new_h = max(1, int(img.height * scale))
        fg = img.resize((new_w, new_h), RESAMPLE)
        if new_w > img.width:
            try:
                fg = fg.filter(ImageFilter.UnsharpMask(radius=1.4, percent=100, threshold=2))
            except Exception:
                pass
        combined = ambient.copy()
        shadow = Image.new("RGBA", (target_w, target_h), (0, 0, 0, 0))
        sdraw = ImageDraw.Draw(shadow)
        px = (target_w - new_w) // 2
        py = (target_h - new_h) // 2
        sdraw.rounded_rectangle((px - 10, py + 10, px + new_w + 10, py + new_h + 24), radius=26, fill=(0, 0, 0, 170))
        shadow = shadow.filter(ImageFilter.GaussianBlur(22))
        combined = Image.alpha_composite(combined.convert("RGBA"), shadow).convert("RGB")
        combined.paste(fg, (px, py))

    mask = Image.new("L", (target_w, target_h), 0)
    mdraw = ImageDraw.Draw(mask)
    mdraw.rounded_rectangle((0, 0, target_w, target_h), radius=radius, fill=255)

    shadow_layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    shdraw = ImageDraw.Draw(shadow_layer)
    shdraw.rounded_rectangle((x1 + 6, y1 + 18, x2 + 6, y2 + 22), radius=radius, fill=(0, 0, 0, 185))
    shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(26))
    canvas.alpha_composite(shadow_layer)

    canvas.paste(combined, (x1, y1), mask)

    draw = ImageDraw.Draw(canvas)
    draw.rounded_rectangle(box, radius=radius, outline=(55, 195, 255, 150), width=3)
    draw.rounded_rectangle((x1 + 2, y1 + 2, x2 - 2, y2 - 2), radius=radius - 2, outline=(255, 255, 255, 30), width=1)


def render_deal_card(deal: Dict[str, Any], product_img: Optional[Image.Image]) -> Image.Image:
    W = H = 1080
    bg = make_ambient_background(W, product_img).convert("RGBA")
    draw = ImageDraw.Draw(bg)

    badge_font = get_font(30, bold=True)
    draw_pill(
        draw, (56, 44), "DEAL", badge_font,
        bg_rgba=(0, 215, 255, 235), text_fill=(6, 10, 16),
        pad_x=24, pad_y=12, radius=16,
    )

    discount = deal.get("discount")
    if discount:
        disc_font = get_font(32, bold=True)
        disc_text = f"-{discount}%"
        db = draw.textbbox((0, 0), disc_text, font=disc_font)
        dw, dh = db[2] - db[0], db[3] - db[1]
        pill_w = dw + 44
        x2 = W - 56
        x1 = x2 - pill_w
        draw.rounded_rectangle((x1, 44, x2, 44 + dh + 26), radius=16, fill=(255, 42, 105, 240))
        draw.text((x1 + 22, 44 + 12 - db[1] // 4), disc_text, font=disc_font, fill=(255, 255, 255))

    hero_box = (56, 132, W - 56, 640)
    if product_img is not None:
        paste_hero_ambient(bg, product_img, hero_box, radius=42)
        draw = ImageDraw.Draw(bg)
    else:
        draw.rounded_rectangle(hero_box, radius=42, fill=(18, 22, 34), outline=(55, 65, 95), width=3)
        ph_font = get_font(40, bold=False)
        ph = "Gaming Deal"
        pb = draw.textbbox((0, 0), ph, font=ph_font)
        draw.text(((W - (pb[2] - pb[0])) // 2, 360), ph, font=ph_font, fill=(140, 150, 180))

    title = clean_deal_title(deal.get("title", "Gaming Deal"))
    title_font = get_font(46, bold=True)
    wrapped_all = textwrap.wrap(title, width=31)
    if len(wrapped_all) > 2:
        wrapped = wrapped_all[:2]
        wrapped[1] = wrapped[1][:27].rstrip() + "…"
    else:
        wrapped = wrapped_all

    ty = 668
    for line in wrapped:
        draw.text((60, ty + 3), line, font=title_font, fill=(0, 0, 0))
        draw.text((58, ty), line, font=title_font, fill=(248, 250, 255))
        ty += 56

    price = deal.get("price")
    old_price = deal.get("old_price")

    if price is not None:
        price_text = format_eur(price)
        price_font = get_font(94, bold=True)
        pb = draw.textbbox((0, 0), price_text, font=price_font)
        pw, ph = pb[2] - pb[0], pb[3] - pb[1]

        bx1, by1 = 56, 852
        bx2, by2 = bx1 + pw + 56, by1 + ph + 34

        glow_layer = Image.new("RGBA", bg.size, (0, 0, 0, 0))
        gdraw = ImageDraw.Draw(glow_layer)
        gdraw.rounded_rectangle((bx1, by1, bx2, by2), radius=28, fill=(0, 255, 170, 130))
        glow_layer = glow_layer.filter(ImageFilter.GaussianBlur(22))
        bg.alpha_composite(glow_layer)
        draw = ImageDraw.Draw(bg)

        draw.rounded_rectangle((bx1, by1, bx2, by2), radius=28, fill=(0, 238, 160, 250))
        draw.text((bx1 + 28, by1 + 8 - pb[1] // 4), price_text, font=price_font, fill=(4, 14, 10))

        info_x = bx2 + 26
        info_y = by1 + 8
        if old_price and old_price > price:
            old_text = format_eur(old_price)
            old_font = get_font(38, bold=False)
            ob = draw.textbbox((info_x, info_y), old_text, font=old_font)
            draw.text((info_x, info_y), old_text, font=old_font, fill=(165, 175, 195))
            mid_y = (ob[1] + ob[3]) // 2
            draw.line((ob[0], mid_y, ob[2], mid_y), fill=(255, 70, 95), width=5)

            savings_val = old_price - price
            save_text = f"Du sparst {format_eur(savings_val)}"
            save_font = get_font(30, bold=True)
            draw.text((info_x, info_y + 54), save_text, font=save_font, fill=(0, 240, 170))

    brand_font = get_font(24, bold=True)
    draw.text((58, H - 52), CHANNEL_HANDLE, font=brand_font, fill=(145, 165, 200))

    cta_font = get_font(27, bold=True)
    cta = "👇 JETZT UNTEN SICHERN"
    cb = draw.textbbox((0, 0), cta, font=cta_font)
    draw.text((W - (cb[2] - cb[0]) - 56, H - 54), cta, font=cta_font, fill=(0, 225, 255))

    return bg.convert("RGB")


# ---------------------------------------------------------------------------
# Telegram & optional Instagram
# ---------------------------------------------------------------------------
def post_to_telegram(image_path: Path, caption: str, deal_link: str, deal: Dict[str, Any]) -> bool:
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("Telegram übersprungen (keine Zugangsdaten).")
        return False

    price = deal.get("price")
    if price:
        btn_text = f"🛒 Jetzt für {format_eur(price)} bei Amazon sichern"
    else:
        btn_text = "🛒 Jetzt bei Amazon ansehen"

    if len(btn_text) > 64:
        btn_text = "🛒 Jetzt bei Amazon sichern"

    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendPhoto"
    reply_markup = json.dumps({
        "inline_keyboard": [[{"text": btn_text, "url": deal_link}]]
    })
    try:
        with image_path.open("rb") as f:
            files = {"photo": f}
            data = {
                "chat_id": TELEGRAM_CHAT_ID,
                "caption": caption[:1024],
                "reply_markup": reply_markup,
            }
            resp = requests.post(url, data=data, files=files, timeout=30)
        if resp.status_code == 200:
            print("Telegram Deal gepostet.")
            return True
        print(f"Telegram Fehler HTTP {resp.status_code}: {resp.text[:200]}")
        return False
    except Exception as e:
        print(f"Telegram Fehler: {e}")
        return False


def post_to_instagram(image_path: Path, caption: str, deal_link: str) -> bool:
    if not INSTAGRAM_SESSION_ID:
        print("Instagram übersprungen (keine Session-ID).")
        return False
    session_id = urllib.parse.unquote(INSTAGRAM_SESSION_ID.strip())
    cl = Client()
    try:
        cl.login_by_sessionid(session_id)
    except Exception as e:
        print(f"Instagram Login Fehler: {e}")
        return False
    try:
        cl.photo_upload(str(image_path), caption[:2200])
        print("Instagram Feed gepostet.")
    except Exception as e:
        print(f"Instagram Feed Fehler: {e}")
        return False
    try:
        cl.photo_upload_to_story(str(image_path), links=[StoryLink(webUri=deal_link)])
        print("Instagram Story gepostet.")
    except Exception as e:
        print(f"Instagram Story Fehler: {e}")
    return True


# ---------------------------------------------------------------------------
# Hauptschleife: 18 Minuten Fenster, alle 3 Minuten posten
# ---------------------------------------------------------------------------
def main() -> int:
    if not AMAZON_AFFILIATE_ID:
        print("ERROR: AMAZON_AFFILIATE_ID fehlt.", file=sys.stderr)
        return 1

    seen = load_seen()
    start = time.time()
    window_end = start + RUN_WINDOW_MIN * 60
    last_post = 0.0
    last_fetch = 0.0
    empty_refetches = 0
    posts = 0
    pool: List[Dict[str, Any]] = []

    gemini_client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None

    while time.time() < window_end:
        now = time.time()

        # 1) Feeds laden / nachladen
        if not pool or (now - last_fetch) >= REFETCH_INTERVAL_SEC:
            new_deals = fetch_mydealz_feeds(seen)
            existing_ids = {d["id"] for d in pool}
            added = 0
            for d in new_deals:
                if d["id"] in seen or d["id"] in existing_ids:
                    continue
                pool.append(d)
                existing_ids.add(d["id"])
                added += 1
            random.shuffle(pool)
            last_fetch = now
            print(f"Refetch: {len(new_deals)} roh, {added} neu -> Pool {len(pool)}")
            if added == 0 and not pool:
                empty_refetches += 1
            else:
                empty_refetches = 0

        if not pool:
            if empty_refetches >= MAX_EMPTY_REFETCHES:
                print("Zu viele leere Refetches -> beende Lauf früh.")
                break
            sleep_for = min(60, window_end - time.time())
            if sleep_for <= 0:
                break
            time.sleep(sleep_for)
            continue

        # 2) Warten bis zum nächsten 3-Minuten-Tick
        if last_post > 0:
            wait_for = POST_INTERVAL_SEC - (time.time() - last_post)
            if wait_for > 0:
                if time.time() + wait_for > window_end:
                    print("Fenster endet vor nächstem Post -> Abbruch.")
                    break
                time.sleep(wait_for)

        # 3) Nächsten Deal nehmen
        deal = pool.pop(0)
        if deal["id"] in seen:
            continue

        link, asin = resolve_amazon_link(deal)
        if not link:
            print(f"Skip (kein Amazon-Link): {deal['title']}")
            seen.append(deal["id"])
            save_seen(seen)
            time.sleep(1)
            continue

        print(f"Poste: {deal['title']} | {deal.get('price')} € | ASIN={asin}")

        product_img = download_original_image(deal, link, asin)
        card = render_deal_card(deal, product_img)
        card.save(OUTPUT_IMAGE, "JPEG", quality=94)

        caption_base = generate_deal_caption(gemini_client, deal)
        tg_caption = f"{caption_base}\n\n#Anzeige #GamingDeal"

        ok = post_to_telegram(OUTPUT_IMAGE, tg_caption, link, deal)
        if ok:
            seen.append(deal["id"])
            save_seen(seen)
            last_post = time.time()
            posts += 1
            print(f"Erfolgreich gepostet ({posts} in diesem Lauf).")
        else:
            print("Telegram-Post fehlgeschlagen -> 60s Pause.")
            time.sleep(60)

    print(f"Lauf beendet. Insgesamt {posts} Deals in diesem Fenster gepostet.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
