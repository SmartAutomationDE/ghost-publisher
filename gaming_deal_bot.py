#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Gaming Deal Bot - Originalbild + DEAL-Badge
Holt echte hochauflösende Originalbilder (Steam Hero / Amazon hiRes / Mydealz srcset)
und postet eine scharfe 1080x1080-Deal-Karte mit Amazon-Partnerlink.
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
    "stuhl", "chair", "zubehör", "tasche", "hülle", "case", "skin", "kabel",
    "hub", "soundbar", "lautsprecher", "speaker", "ring light", "halterung", "arm",
    "gaming pc", "grafikkarte", "gpu", "ssd", "ram", "netzteil", "gehäuse",
]

GAME_KEYWORDS = [
    "steam", "epic games", "gog", "key", "spiel", "game", "edition", "dlc",
    "season pass", "abo", "psn", "playstation store", "xbox game pass",
    "nintendo eshop", "bundle", "remaster", "trilogy", "collection",
    "tomb raider", "cyberpunk", "fifa", "fc 25", "fc 26", "elden ring",
    "call of duty", "gta", "red dead", "witcher", "resident evil",
]

RESAMPLE = getattr(Image, "Resampling", Image).LANCZOS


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


def classify_deal(title: str, desc: str) -> str:
    text = f"{title} {desc}".lower()
    # Erst auf Spiel prüfen, damit "Xbox-Spiel" nicht als Zubehör gilt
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


# ---------------------------------------------------------------------------
# Mydealz Feeds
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
                    "category": category,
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

    title = clean_deal_title(deal.get("title", ""))
    if title:
        q = urllib.parse.quote_plus(title)
        return f"https://www.amazon.de/s?k={q}&tag={AMAZON_AFFILIATE_ID}"
    return None


# ---------------------------------------------------------------------------
# Original-Bild in hoher Auflösung holen
# ---------------------------------------------------------------------------
def download_single_image(url: str) -> Optional[Image.Image]:
    if not url:
        return None
    headers = dict(HEADERS)
    headers["Accept"] = "image/avif,image/webp,image/apng,image/*,*/*;q=0.8"
    if "media-amazon.com" in url or "ssl-images-amazon.com" in url:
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


def upgrade_amazon_image_url(url: str) -> str:
    """Amazon-Bild-URL auf hohe Auflösung (SL1500) umschreiben."""
    # Beispiel: .../I/71abc._AC_SX425_.jpg -> .../I/71abc._SL1500_.jpg
    return re.sub(r"\._[A-Z0-9_,]+_\.(jpg|jpeg|png)", r"._SL1500_.\1", url, flags=re.I)


def fetch_steam_hero_image(title: str) -> Optional[Image.Image]:
    """Holt das offizielle hochauflösende Steam-Artwork (bis 3840px) für Spiele."""
    clean = clean_deal_title(title)
    search_term = re.sub(
        r"(?i)\b(definitive|deluxe|gold|ultimate|complete|premium|standard)\s+edition\b",
        "",
        clean,
    ).strip()
    if not search_term:
        search_term = clean
    try:
        r = requests.get(
            "https://store.steampowered.com/api/storesearch/",
            params={"term": search_term, "l": "german", "cc": "DE"},
            headers=HEADERS,
            timeout=15,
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
            f"https://cdn.cloudflare.steamstatic.com/steam/apps/{appid}/header.jpg",
        ]
        for u in urls:
            img = download_single_image(u)
            if img:
                print(f"Steam Originalbild geladen: {img.width}x{img.height}")
                return img
    except Exception as e:
        print(f"Steam Bildsuche Fehler: {e}")
    return None


def fetch_amazon_highres_image(amazon_link: str) -> Optional[Image.Image]:
    """Holt das echte hochauflösende Amazon-Produktbild (hiRes / SL1500)."""
    asin = extract_amazon_asin_from_text(amazon_link)
    url = f"https://www.amazon.de/dp/{asin}" if asin else amazon_link
    try:
        resp = requests.get(url, headers=HEADERS, timeout=20)
        if resp.status_code != 200:
            return None
        text = resp.text.replace("\\/", "/")
        candidates: List[str] = []

        for pat in (
            r'"hiRes"\s*:\s*"(https://[^"]+)"',
            r'"large"\s*:\s*"(https://[^"]+)"',
            r'data-old-hires="(https://[^"]+)"',
            r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']',
            r'<img[^>]+id="landingImage"[^>]+src="(https://[^"]+)"',
        ):
            m = re.search(pat, text, flags=re.I)
            if m:
                raw_url = html.unescape(m.group(1))
                candidates.append(upgrade_amazon_image_url(raw_url))
                candidates.append(raw_url)

        for img_url in candidates:
            img = download_single_image(img_url)
            if img:
                print(f"Amazon Originalbild geladen: {img.width}x{img.height}")
                return img
    except Exception as e:
        print(f"Amazon Bild Fehler: {e}")
    return None


def fetch_mydealz_highres_image(page_url: str) -> Optional[Image.Image]:
    """Holt das größte verfügbare Bild von der Mydealz-Deal-Seite (srcset / og:image)."""
    if not page_url or "mydealz.de" not in page_url:
        return None
    try:
        resp = requests.get(page_url, headers=HEADERS, timeout=15)
        if resp.status_code != 200:
            return None
        text = resp.text.replace("\\/", "/")

        candidates: List[str] = []

        # srcset auswerten und größte URL nehmen
        for srcset in re.findall(r'srcset="([^"]+)"', text, flags=re.I):
            parts = [p.strip().split(" ")[0] for p in srcset.split(",") if p.strip()]
            for p in parts:
                if p.startswith("http"):
                    candidates.append(upgrade_mydealz_image_url(p))

        # og:image / twitter:image / JSON image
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

        # Deduplizieren und absteigend nach URL-Hinweisen sortieren
        unique = list(dict.fromkeys([c for c in candidates if c]))
        for img_url in unique[:8]:
            img = download_single_image(img_url)
            if img:
                print(f"Mydealz Originalbild geladen: {img.width}x{img.height}")
                return img
    except Exception as e:
        print(f"Mydealz Bild Fehler: {e}")
    return None


def download_original_image(deal: Dict[str, Any], amazon_link: str) -> Optional[Image.Image]:
    """Reihenfolge: Steam Hero -> Amazon hiRes -> Mydealz srcset -> RSS-Fallback."""
    if deal.get("category") == "GAME":
        img = fetch_steam_hero_image(deal.get("title", ""))
        if img:
            return img

    if amazon_link:
        img = fetch_amazon_highres_image(amazon_link)
        if img:
            return img

    img = fetch_mydealz_highres_image(deal.get("link", ""))
    if img:
        return img

    # Fallback: RSS-Kandidaten
    best_img: Optional[Image.Image] = None
    best_width = 0
    for url in deal.get("image_candidates", []):
        img = download_single_image(url)
        if img and img.width > best_width:
            best_img = img
            best_width = img.width
    return best_img


# ---------------------------------------------------------------------------
# Gemini Caption
# ---------------------------------------------------------------------------
def generate_deal_caption(client: Optional[genai.Client], deal: Dict[str, Any]) -> str:
    price_str = format_eur(deal["price"]) if deal.get("price") else "Top-Preis"
    old_str = format_eur(deal["old_price"]) if deal.get("old_price") else ""
    discount = deal.get("discount")
    title = clean_deal_title(deal.get("title", "Gaming Deal"))

    fallback = (
        f"🎮 {title}\n"
        f"🔥 Jetzt nur {price_str}"
        + (f" statt {old_str}" if old_str else "")
        + (f" (-{discount}%)" if discount else "")
        + "\n👉 Jetzt zuschlagen, solange der Deal läuft!"
    )
    if client is None:
        return fallback

    prompt = (
        "Schreibe eine kurze, packende deutsche Deal-Beschreibung für Telegram (max 3 Zeilen).\n"
        f"Produkt: {title}\n"
        f"Preis: {price_str}\n"
        f"Alter Preis: {old_str or 'unbekannt'}\n"
        f"Rabatt: {discount or '?'}%\n"
        "Regeln: Keine Hashtags, kein Link im Text, 1-2 Emojis, knackiger Call-to-Action am Ende."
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
# Karte rendern (wieder schlicht mit DEAL-Badge)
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

    # Wenn Originalbild größer ist -> sauberes Downscaling (bleibt scharf)
    resized = img.resize((new_w, new_h), RESAMPLE)

    # Nur bei echten Upscales (kleines Bild) leicht nachschärfen
    if img.width < target_w:
        try:
            resized = resized.filter(ImageFilter.UnsharpMask(radius=1.5, percent=110, threshold=2))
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

    # Nur ein schlichtes DEAL-Badge oben links (wie im ersten Screenshot)
    badge_font = get_font(34, bold=True)
    badge_text = "DEAL"
    bb = draw.textbbox((0, 0), badge_text, font=badge_font)
    bw, bh = bb[2] - bb[0], bb[3] - bb[1]
    draw.rounded_rectangle((48, 44, 48 + bw + 44, 44 + bh + 28), radius=18, fill=(0, 190, 255, 230))
    draw.text((48 + 22, 44 + 10), badge_text, font=badge_font, fill=(8, 10, 16))

    # Rabatt-Badge oben rechts (falls vorhanden)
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

    # Produktbild groß
    img_box = (70, 170, W - 70, 700)
    if product_img is not None:
        paste_rounded(card, product_img, img_box, radius=40)
    else:
        draw.rounded_rectangle(img_box, radius=40, fill=(20, 24, 36), outline=(60, 70, 100), width=3)
        ph_font = get_font(40, bold=False)
        ph = "Gaming Deal"
        pb = draw.textbbox((0, 0), ph, font=ph_font)
        draw.text(((W - (pb[2] - pb[0])) // 2, 410), ph, font=ph_font, fill=(140, 150, 180))

    # Titel (max 2 Zeilen)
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

    # Preis-Badge + alter Preis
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

    # Unten rechts wieder wie im ersten Screenshot
    cta_font = get_font(28, bold=True)
    cta = "LINK IN BIO / STORY"
    cb = draw.textbbox((0, 0), cta, font=cta_font)
    draw.text((W - (cb[2] - cb[0]) - 60, H - 52), cta, font=cta_font, fill=(130, 220, 255))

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
        "inline_keyboard": [[{"text": "🛒 Jetzt zum Deal", "url": deal_link}]]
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

    product_img = download_original_image(selected_deal, amazon_link)
    card = render_deal_card(selected_deal, product_img)
    card.save(OUTPUT_IMAGE, "JPEG", quality=92)
    print(f"Deal-Karte gespeichert: {OUTPUT_IMAGE}")

    gemini_client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None
    caption_base = generate_deal_caption(gemini_client, selected_deal)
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
