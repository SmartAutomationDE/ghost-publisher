#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Gaming Deal Bot - Amazon First + Gaming Zubehör & Spiele
Zieht Deals von Mydealz (Gaming + Zubehör), löst Amazon-Links mit Partner-ID auf
und postet Deal-Karten nach Telegram (optional Instagram).
Dependencies: requests, Pillow, google-genai, instagrapi
"""

import html
import io
import json
import os
import random
import re
import sys
import textwrap
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Optional, Dict, Any, List

import requests
from PIL import Image, ImageDraw, ImageFilter, ImageFont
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

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "de-DE,de;q=0.9,en;q=0.8",
}

# Mehrere Mydealz-Feeds: Gaming-Gruppe + gezielte Zubehör-Suchen
MYDEALZ_FEEDS = [
    "https://www.mydealz.de/rss/gruppe/gaming",
    "https://www.mydealz.de/rss/search?q=gaming+zubeh%C3%B6r",
    "https://www.mydealz.de/rss/search?q=gaming+headset",
    "https://www.mydealz.de/rss/search?q=gaming+maus",
    "https://www.mydealz.de/rss/search?q=gaming+controller",
]

ACCESSORY_KEYWORDS = [
    "controller", "gamepad", "headset", "kopfhörer", "headphone", "maus", "mouse",
    "tastatur", "keyboard", "monitor", "bildschirm", "mauspad", "mousepad",
    "mikrofon", "microphone", "webcam", "capture", "docking", "dock", "ladestation",
    "stuhl", "chair", "konsole", "console", "ps5", "playstation 5", "xbox series",
    "nintendo switch", "zubehör", "tasche", "hülle", "case", "skin", "kabel",
    "hub", "soundbar", "lautsprecher", "speaker", "ring light", "halterung", "arm",
    "gaming pc", "grafikkarte", "gpu", "ssd", "ram", "netzteil", "gehäuse",
]

GAME_KEYWORDS = [
    "steam", "epic games", "gog", "key", "spiel", "game", "edition", "dlc",
    "season pass", "abo", "psn", "playstation store", "xbox game pass",
    "nintendo eshop", "bundle", "remaster", "trilogy", "collection",
]


# ---------------------------------------------------------------------------
# Hilfsfunktionen
# ---------------------------------------------------------------------------
def load_seen() -> List[str]:
    if SEEN_FILE.exists():
        try:
            return json.loads(SEEN_FILE.read_text(encoding="utf-8"))
        except Exception:
            return []
    return []


def save_seen(seen: List[str]) -> None:
    SEEN_FILE.write_text(
        json.dumps(seen[-500:], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def format_eur(value: float) -> str:
    return f"{value:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".") + " €"


def parse_german_price(text: str) -> Optional[float]:
    m = re.search(r"(\d{1,4}(?:[.,]\d{2}))\s*€", text)
    if not m:
        return None
    return float(m.group(1).replace(".", "").replace(",", "."))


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


def upgrade_mydealz_image_url(url: str) -> str:
    if "static.mydealz.de" not in url:
        return url
    u = url.replace("thread_medium", "thread_large").replace("thread_small", "thread_large")
    u = u.replace("/medium/", "/large/")
    u = re.sub(r"([?&])(?:width|w|height|h|resize)=\d+", r"\1", u)
    return u.replace("?&", "?").rstrip("?&")


def classify_deal(title: str, desc: str) -> str:
    """Erkennt, ob ein Deal eher Zubehör/Hardware oder ein Spiel ist."""
    text = f"{title} {desc}".lower()
    # Zubehör/Hardware hat Vorrang, da höhere Provision und spezifischere Begriffe
    for kw in ACCESSORY_KEYWORDS:
        if kw in text:
            return "ACCESSORY"
    for kw in GAME_KEYWORDS:
        if kw in text:
            return "GAME"
    # Default: Mydealz Gaming-Gruppe enthält sehr viel Hardware/Zubehör
    return "ACCESSORY"


# ---------------------------------------------------------------------------
# Mydealz Feeds einlesen
# ---------------------------------------------------------------------------
def fetch_mydealz_feeds(seen: List[str]) -> List[Dict[str, Any]]:
    deals: List[Dict[str, Any]] = []
    seen_ids_run = set()

    for rss_url in MYDEALZ_FEEDS:
        try:
            resp = requests.get(rss_url, headers=HEADERS, timeout=20)
            if resp.status_code != 200:
                print(f"Mydealz Feed HTTP {resp.status_code}: {rss_url}")
                continue
            root = ET.fromstring(resp.content)
            items = root.findall(".//item")[:20]
            print(f"Feed {rss_url}: {len(items)} Items")
            for item in items:
                raw_title = (item.findtext("title") or "").strip()
                link = (item.findtext("link") or "").strip()
                desc = item.findtext("description") or ""
                guid = (item.findtext("guid") or link or raw_title).strip()
                deal_id = f"md_{abs(hash(guid))}"
                if deal_id in seen or deal_id in seen_ids_run:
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
                    old_price = float(m_old.group(1).replace(".", "").replace(",", "."))
                elif price and discount:
                    old_price = round(price / (1 - discount / 100.0), 2)

                image_candidates = []
                if img_url:
                    up = upgrade_mydealz_image_url(img_url)
                    if up != img_url:
                        image_candidates.append(up)
                    image_candidates.append(img_url)

                category = classify_deal(raw_title, desc)

                deals.append({
                    "id": deal_id,
                    "title": clean_deal_title(raw_title),
                    "category": category,  # "ACCESSORY" oder "GAME"
                    "price": price,
                    "old_price": old_price,
                    "discount": discount,
                    "image_url": image_candidates[0] if image_candidates else "",
                    "image_candidates": image_candidates,
                    "link": link,
                })
                seen_ids_run.add(deal_id)
        except Exception as e:
            print(f"Mydealz Feed Fehler ({rss_url}): {e}")
    return deals


# ---------------------------------------------------------------------------
# Amazon-Link auflösen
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


def resolve_amazon_link(deal: Dict[str, Any]) -> Optional[str]:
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
                    asin = extract_amazon_asin_from_text(page_html)
                    if asin:
                        direct_amazon = f"https://www.amazon.de/dp/{asin}"
        except Exception as e:
            print(f"Mydealz Seite Fehler: {e}")

    if direct_amazon:
        asin = extract_amazon_asin_from_text(direct_amazon)
        if asin:
            return f"https://www.amazon.de/dp/{asin}?tag={AMAZON_AFFILIATE_ID}"
        base = direct_amazon.split("?")[0]
        return f"{base}?tag={AMAZON_AFFILIATE_ID}"

    # Fallback: Amazon-Suchlink mit bereinigtem Titel + Tag
    title = clean_deal_title(deal.get("title", ""))
    if title:
        q = urllib.parse.quote_plus(title)
        return f"https://www.amazon.de/s?k={q}&tag={AMAZON_AFFILIATE_ID}"
    return None


# ---------------------------------------------------------------------------
# Bilder laden
# ---------------------------------------------------------------------------
def fetch_og_image(page_url: str) -> Optional[str]:
    if not page_url or "mydealz.de" not in page_url:
        return None
    try:
        resp = requests.get(page_url, headers=HEADERS, timeout=15)
        if resp.status_code != 200:
            return None
        text = resp.text
        patterns = [
            r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']',
            r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image["\']',
            r'<meta[^>]+name=["\']twitter:image["\'][^>]+content=["\']([^"\']+)["\']',
        ]
        for pat in patterns:
            m = re.search(pat, text, flags=re.I)
            if m:
                url = html.unescape(m.group(1)).replace("\\/", "/")
                if url.startswith("http"):
                    return url
    except Exception as e:
        print(f"og:image Fehler: {e}")
    return None


def download_single_image(url: str) -> Optional[Image.Image]:
    if not url:
        return None
    headers = dict(HEADERS)
    headers["Accept"] = "image/avif,image/webp,image/apng,image/*,*/*;q=0.8"
    if "media-amazon.com" in url or "ssl-images-amazon.com" in url:
        headers["Referer"] = "https://www.amazon.de/"
    try:
        resp = requests.get(url, headers=headers, timeout=20)
        if resp.status_code == 200 and len(resp.content) > 3000:
            img = Image.open(io.BytesIO(resp.content)).convert("RGB")
            if img.width >= 150 and img.height >= 100:
                return img
    except Exception as e:
        print(f"Bild-Download Fehler ({url[:60]}): {e}")
    return None


def download_best_image(deal: Dict[str, Any]) -> Optional[Image.Image]:
    candidates: List[str] = []
    og = fetch_og_image(deal.get("link", ""))
    if og:
        candidates.append(og)
    for u in deal.get("image_candidates", []):
        if u:
            candidates.append(u)

    unique_candidates: List[str] = []
    seen_urls = set()
    for u in candidates:
        if u and u not in seen_urls:
            seen_urls.add(u)
            unique_candidates.append(u)

    best_img: Optional[Image.Image] = None
    best_width = 0
    for url in unique_candidates:
        img = download_single_image(url)
        if img is None:
            continue
        if img.width > best_width:
            best_img = img
            best_width = img.width
            print(f"Bildkandidat gewählt: {img.width}x{img.height}")
        if best_width >= 1000:
            break
    return best_img


# ---------------------------------------------------------------------------
# Gemini Caption (kategorieabhängig)
# ---------------------------------------------------------------------------
def generate_deal_caption(client: Optional[genai.Client], deal: Dict[str, Any], amazon_link: str) -> str:
    price_str = format_eur(deal["price"]) if deal.get("price") else "Top-Preis"
    old_str = format_eur(deal["old_price"]) if deal.get("old_price") else ""
    discount = deal.get("discount")
    title = clean_deal_title(deal.get("title", "Gaming Deal"))
    category = deal.get("category", "ACCESSORY")

    category_text = "Gaming-Zubehör / Hardware" if category == "ACCESSORY" else "Gaming-Spiel"

    fallback = (
        f"🎮 {title}\n"
        f"🔥 Jetzt nur {price_str}"
        + (f" statt {old_str}" if old_str else "")
        + (f" (-{discount}%)" if discount else "")
        + ("\n⚡ Upgrade für dein Setup – bei Amazon sichern!" if category == "ACCESSORY"
           else "\n🕹️ Schnapp dir das Spiel bei Amazon!")
    )
    if client is None:
        return fallback

    prompt = (
        "Schreibe eine kurze, packende deutsche Deal-Beschreibung für Telegram (max 3 Zeilen).\n"
        f"Produkt: {title}\n"
        f"Kategorie: {category_text}\n"
        f"Preis: {price_str}\n"
        f"Alter Preis: {old_str or 'unbekannt'}\n"
        f"Rabatt: {discount or '?'}%\n"
        "Store: Amazon\n"
        "Regeln: Keine Hashtags, kein Link im Text, 1-2 Emojis, "
        "Call-to-Action passend zur Kategorie, knackig."
    )
    try:
        resp = client.models.generate_content(
            model=GEMINI_MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(temperature=0.7, max_output_tokens=120),
        )
        text = (resp.text or "").strip()
        return text if text else fallback
    except Exception as e:
        print(f"Gemini Caption Fehler: {e}")
        return fallback


# ---------------------------------------------------------------------------
# Karte rendern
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


def make_rgb_background(size: int = 1080) -> Image.Image:
    bg = Image.new("RGB", (size, size), (8, 10, 16))
    draw = ImageDraw.Draw(bg)
    for y in range(size):
        t = y / size
        draw.line([(0, y), (size, y)], fill=(int(8 + 8 * t), int(10 + 10 * t), int(16 + 22 * t)))

    glow = Image.new("RGB", (size, size), (0, 0, 0))
    gdraw = ImageDraw.Draw(glow)
    gdraw.ellipse((-260, -260, 420, 420), fill=(0, 150, 255))
    gdraw.ellipse((660, 560, 1360, 1260), fill=(160, 0, 255))
    gdraw.ellipse((300, -300, 900, 300), fill=(0, 255, 190))
    glow = glow.filter(ImageFilter.GaussianBlur(180))
    return Image.blend(bg, glow, alpha=0.32)


def paste_rounded(canvas: Image.Image, img: Image.Image, box: tuple, radius: int = 36) -> None:
    x1, y1, x2, y2 = box
    target_w, target_h = x2 - x1, y2 - y1
    img_ratio = img.width / img.height
    target_ratio = target_w / target_h

    if img_ratio > target_ratio:
        new_h = target_h
        new_w = int(target_h * img_ratio)
    else:
        new_w = target_w
        new_h = int(target_w / img_ratio)

    resized = img.resize((new_w, new_h), Image.LANCZOS)
    try:
        resized = resized.filter(ImageFilter.UnsharpMask(radius=2.0, percent=135, threshold=2))
    except Exception:
        pass

    left = (new_w - target_w) // 2
    top = (new_h - target_h) // 2
    cropped = resized.crop((left, top, left + target_w, top + target_h))

    mask = Image.new("L", (target_w, target_h), 0)
    mdraw = ImageDraw.Draw(mask)
    mdraw.rounded_rectangle((0, 0, target_w, target_h), radius=radius, fill=255)

    canvas.paste(cropped, (x1, y1), mask)
    draw = ImageDraw.Draw(canvas)
    draw.rounded_rectangle(box, radius=radius, outline=(45, 55, 80), width=4)


def render_deal_card(deal: Dict[str, Any], product_img: Optional[Image.Image]) -> Image.Image:
    W = H = 1080
    card = make_rgb_background(W).convert("RGBA")
    draw = ImageDraw.Draw(card)

    # Amazon-Badge oben links
    store_font = get_font(32, bold=True)
    store_text = "AMAZON"
    sb = draw.textbbox((0, 0), store_text, font=store_font)
    sw, sh = sb[2] - sb[0], sb[3] - sb[1]
    x = 48
    draw.rounded_rectangle((x, 44, x + sw + 40, 44 + sh + 26), radius=16, fill=(255, 153, 0, 240))
    draw.text((x + 20, 44 + 10), store_text, font=store_font, fill=(10, 10, 10))
    x += sw + 40 + 14

    # Kategorie-Badge daneben
    cat = deal.get("category", "ACCESSORY")
    cat_text = "ZUBEHÖR" if cat == "ACCESSORY" else "GAME"
    cat_fill = (165, 70, 255, 235) if cat == "ACCESSORY" else (0, 210, 140, 235)
    cb = draw.textbbox((0, 0), cat_text, font=store_font)
    cw, ch = cb[2] - cb[0], cb[3] - cb[1]
    draw.rounded_rectangle((x, 44, x + cw + 40, 44 + ch + 26), radius=16, fill=cat_fill)
    draw.text((x + 20, 44 + 10), cat_text, font=store_font, fill=(255, 255, 255))

    # Rabatt-Badge oben rechts
    discount = deal.get("discount")
    if discount:
        disc_text = f"-{discount}%"
        dfont = get_font(38, bold=True)
        db = draw.textbbox((0, 0), disc_text, font=dfont)
        dw, dh = db[2] - db[0], db[3] - db[1]
        x2 = W - 48
        x1 = x2 - (dw + 48)
        draw.rounded_rectangle((x1, 44, x2, 44 + dh + 30), radius=18, fill=(255, 45, 110, 235))
        draw.text((x1 + 24, 44 + 10), disc_text, font=dfont, fill=(255, 255, 255))

    # Produktbild
    img_box = (70, 170, W - 70, 700)
    if product_img is not None:
        paste_rounded(card, product_img, img_box, radius=40)
    else:
        draw.rounded_rectangle(img_box, radius=40, fill=(20, 24, 36), outline=(60, 70, 100), width=3)
        ph_font = get_font(40, bold=False)
        ph = "Gaming Zubehör Deal" if cat == "ACCESSORY" else "Gaming Deal"
        pb = draw.textbbox((0, 0), ph, font=ph_font)
        draw.text(((W - (pb[2] - pb[0])) // 2, 410), ph, font=ph_font, fill=(140, 150, 180))

    # Titel
    title = clean_deal_title(deal.get("title", "Gaming Deal"))
    title_font = get_font(44, bold=True)
    wrapped_all = textwrap.wrap(title, width=32)
    if len(wrapped_all) > 2:
        wrapped = wrapped_all[:2]
        wrapped[1] = wrapped[1][:29].rstrip() + "…"
    else:
        wrapped = wrapped_all
    ty = 730
    for line in wrapped:
        draw.text((70, ty), line, font=title_font, fill=(255, 255, 255))
        ty += 56

    # Preis
    price = deal.get("price")
    old_price = deal.get("old_price")
    if price is not None:
        price_text = format_eur(price)
        price_font = get_font(96, bold=True)
        pb = draw.textbbox((0, 0), price_text, font=price_font)
        pw, ph = pb[2] - pb[0], pb[3] - pb[1]

        bx1, by1 = 60, 870
        bx2, by2 = bx1 + pw + 56, by1 + ph + 36
        draw.rounded_rectangle((bx1, by1, bx2, by2), radius=28, fill=(0, 235, 160, 240))
        draw.text((bx1 + 28, by1 + 6), price_text, font=price_font, fill=(6, 12, 10))

        if old_price and old_price > price:
            old_text = format_eur(old_price)
            old_font = get_font(42, bold=False)
            ox = bx2 + 28
            oy = by1 + 28
            draw.text((ox, oy), old_text, font=old_font, fill=(170, 180, 200))
            ob = draw.textbbox((ox, oy), old_text, font=old_font)
            draw.line((ob[0], (ob[1] + ob[3]) // 2, ob[2], (ob[1] + ob[3]) // 2), fill=(255, 70, 90), width=5)

    cta_font = get_font(28, bold=True)
    cta = "JETZT BEI AMAZON"
    cb = draw.textbbox((0, 0), cta, font=cta_font)
    draw.text((W - (cb[2] - cb[0]) - 60, H - 52), cta, font=cta_font, fill=(255, 190, 80))

    return card.convert("RGB")


# ---------------------------------------------------------------------------
# Telegram / Instagram
# ---------------------------------------------------------------------------
def post_to_telegram(image_path: Path, caption: str, deal_link: str) -> bool:
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("Telegram übersprungen (keine Zugangsdaten).")
        return False
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendPhoto"
    reply_markup = json.dumps({
        "inline_keyboard": [[{"text": "🛒 Jetzt bei Amazon kaufen", "url": deal_link}]]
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
# Main
# ---------------------------------------------------------------------------
def main() -> int:
    if not AMAZON_AFFILIATE_ID:
        print("ERROR: AMAZON_AFFILIATE_ID fehlt.", file=sys.stderr)
        return 1

    seen = load_seen()
    deals = fetch_mydealz_feeds(seen)
    if not deals:
        print("Keine neuen Gaming-/Zubehör-Deals gefunden.")
        return 0

    accessories = [d for d in deals if d["category"] == "ACCESSORY"]
    games = [d for d in deals if d["category"] == "GAME"]
    print(f"Gefunden: {len(accessories)} Zubehör-Deals, {len(games)} Spiele-Deals")

    # Gewichtung: Zubehör 60%, Spiele 40% (Zubehör bringt mehr Provision)
    pool: List[Dict[str, Any]] = []
    for _ in range(3):
        pool.extend(accessories)
    for _ in range(2):
        pool.extend(games)
    if not pool:
        pool = deals
    random.shuffle(pool)

    selected_deal = None
    amazon_link = None
    for deal in pool[:12]:
        link = resolve_amazon_link(deal)
        if link:
            selected_deal = deal
            amazon_link = link
            break

    if not selected_deal or not amazon_link:
        print("Kein Deal mit Amazon-Link auflösbar.")
        return 0

    print(f"Ausgewählter Deal: {selected_deal['title']} | {selected_deal['price']} € | {selected_deal['category']}")
    print(f"Amazon-Link: {amazon_link}")

    product_img = download_best_image(selected_deal)
    card = render_deal_card(selected_deal, product_img)
    card.save(OUTPUT_IMAGE, "JPEG", quality=92)
    print(f"Deal-Karte gespeichert: {OUTPUT_IMAGE}")

    gemini_client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None
    caption_base = generate_deal_caption(gemini_client, selected_deal, amazon_link)
    tg_caption = f"{caption_base}\n\n#Anzeige #GamingDeal"

    posted_tg = post_to_telegram(OUTPUT_IMAGE, tg_caption, amazon_link)
    if posted_tg:
        seen.append(selected_deal["id"])
        save_seen(seen)
        print("Deal als gesehen markiert.")
        return 0

    print("ERROR: Telegram konnte nicht posten.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
