#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Gaming Deal Bot - Automatische Gaming-Deal-Karten für Telegram & Instagram
Läuft kostenlos auf GitHub Actions.
Dependencies: requests, Pillow, google-genai, instagrapi
"""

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
# Konfiguration (Umgebungsvariablen)
# ---------------------------------------------------------------------------
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
INSTAGRAM_SESSION_ID = os.environ.get("INSTAGRAM_SESSION_ID", "")
AMAZON_AFFILIATE_ID = os.environ.get("AMAZON_AFFILIATE_ID", "")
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

# ---------------------------------------------------------------------------
# Hilfsfunktionen: Dateien & Preise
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


# ---------------------------------------------------------------------------
# Datenquellen: CheapShark (Steam) + Mydealz Gaming RSS
# ---------------------------------------------------------------------------
def fetch_cheapshark_deals(seen: List[str]) -> List[Dict[str, Any]]:
    """Kostenlose CheapShark-API für aktuelle Steam-Deals."""
    deals: List[Dict[str, Any]] = []
    url = "https://www.cheapshark.com/api/1.0/deals"
    params = {
        "storeID": "1",          # 1 = Steam
        "upperPrice": "45",
        "lowerPrice": "5",
        "sortBy": "Deal Rating",
        "pageSize": "20",
    }
    try:
        resp = requests.get(url, params=params, headers=HEADERS, timeout=20)
        if resp.status_code != 200:
            print(f"CheapShark HTTP {resp.status_code}")
            return deals
        for item in resp.json():
            deal_id = f"cs_{item.get('dealID')}"
            if deal_id in seen:
                continue
            try:
                savings = float(item.get("savings", 0))
                if savings < 25:
                    continue
                sale = float(item.get("salePrice", 0))
                normal = float(item.get("normalPrice", 0))
                if sale <= 0 or normal <= sale:
                    continue
                steam_app_id = item.get("steamAppID")
                if steam_app_id:
                    img_url = (
                        f"https://shared.fastly.steamstatic.com/store_item_assets/"
                        f"steam/apps/{steam_app_id}/header.jpg"
                    )
                else:
                    thumb = item.get("thumb", "")
                    img_url = f"https://www.cheapshark.com{thumb}" if thumb.startswith("/") else thumb

                deals.append({
                    "id": deal_id,
                    "title": item.get("title", "Steam Game"),
                    "store": "STEAM",
                    "price": sale,
                    "old_price": normal,
                    "discount": int(round(savings)),
                    "image_url": img_url,
                    "link": f"https://www.cheapshark.com/redirect?dealID={item.get('dealID')}",
                })
            except Exception as e:
                print(f"CheapShark Item Fehler: {e}")
    except Exception as e:
        print(f"CheapShark Fehler: {e}")
    return deals


def fetch_mydealz_gaming_rss(seen: List[str]) -> List[Dict[str, Any]]:
    """Mydealz Gaming-RSS für Hardware, Controller, Konsolen, Zubehör."""
    deals: List[Dict[str, Any]] = []
    rss_url = "https://www.mydealz.de/rss/gruppe/gaming"
    try:
        resp = requests.get(rss_url, headers=HEADERS, timeout=20)
        if resp.status_code != 200:
            print(f"Mydealz RSS HTTP {resp.status_code}")
            return deals
        root = ET.fromstring(resp.content)
        for item in root.findall(".//item")[:25]:
            title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            desc = (item.findtext("description") or "")
            guid = (item.findtext("guid") or link or title).strip()
            deal_id = f"md_{abs(hash(guid))}"
            if deal_id in seen:
                continue

            price = parse_german_price(title) or parse_german_price(desc)
            discount = extract_discount(title) or extract_discount(desc)

            # Nur echte Deals mit Preis oder Rabatt
            if price is None and discount is None:
                continue

            # Produktbild aus Enclosure oder Beschreibung
            img_url = ""
            enc = item.find("enclosure")
            if enc is not None and enc.attrib.get("url"):
                img_url = enc.attrib["url"]
            if not img_url:
                m = re.search(r'<img[^>]+src="([^"]+)"', desc)
                if m:
                    img_url = m.group(1)

            # Alten Preis aus Beschreibung raten (falls vorhanden)
            old_price = None
            m_old = re.search(r"(?:statt|vorher|UV\.?P\.?)[^\d]{0,10}(\d{1,4}(?:[.,]\d{2}))\s*€", desc, re.I)
            if m_old:
                old_price = float(m_old.group(1).replace(".", "").replace(",", "."))
            elif price and discount:
                old_price = round(price / (1 - discount / 100.0), 2)

            store = "AMAZON" if "amazon." in link.lower() else "DEAL"
            if "media-markt" in link.lower() or "mediamarkt" in link.lower():
                store = "MEDIAMARKT"
            elif "saturn" in link.lower():
                store = "SATURN"
            elif "otto" in link.lower():
                store = "OTTO"

            deals.append({
                "id": deal_id,
                "title": title[:90],
                "store": store,
                "price": price,
                "old_price": old_price,
                "discount": discount,
                "image_url": img_url,
                "link": link,
            })
    except Exception as e:
        print(f"Mydealz RSS Fehler: {e}")
    return deals


# ---------------------------------------------------------------------------
# Affiliate-Link-Aufbereitung
# ---------------------------------------------------------------------------
def apply_affiliate(link: str) -> str:
    if AMAZON_AFFILIATE_ID and "amazon." in link.lower():
        if "tag=" not in link:
            sep = "&" if "?" in link else "?"
            return f"{link}{sep}tag={AMAZON_AFFILIATE_ID}"
    return link


# ---------------------------------------------------------------------------
# Gemini: knackiger deutscher Deal-Text
# ---------------------------------------------------------------------------
def generate_deal_caption(client: Optional[genai.Client], deal: Dict[str, Any]) -> str:
    price_str = format_eur(deal["price"]) if deal.get("price") else "Top-Preis"
    old_str = format_eur(deal["old_price"]) if deal.get("old_price") else ""
    discount = deal.get("discount")

    fallback = (
        f"🎮 {deal['title']}\n"
        f"🔥 Jetzt nur {price_str}"
        + (f" statt {old_str}" if old_str else "")
        + (f" (-{discount}%)" if discount else "")
        + f"\n🛒 Store: {deal['store']}\n"
        + f"👉 Link: {apply_affiliate(deal['link'])}"
    )

    if client is None:
        return fallback

    prompt = (
        "Schreibe eine kurze, packende deutsche Deal-Beschreibung für Telegram/Instagram (max 3 Zeilen).\n"
        f"Produkt: {deal['title']}\n"
        f"Preis: {price_str}\n"
        f"Alter Preis: {old_str or 'unbekannt'}\n"
        f"Rabatt: {discount or '?'}%\n"
        f"Store: {deal['store']}\n"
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
# Bild laden (echtes Produktbild)
# ---------------------------------------------------------------------------
def download_image(url: str) -> Optional[Image.Image]:
    if not url:
        return None
    try:
        resp = requests.get(url, headers=HEADERS, timeout=20)
        if resp.status_code == 200 and len(resp.content) > 2000:
            return Image.open(io.BytesIO(resp.content)).convert("RGB")
    except Exception as e:
        print(f"Bild-Download Fehler: {e}")
    return None


# ---------------------------------------------------------------------------
# 1080x1080 Gaming-Deal-Karte mit Pillow rendern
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
    left = (new_w - target_w) // 2
    top = (new_h - target_h) // 2
    cropped = resized.crop((left, top, left + target_w, top + target_h))

    mask = Image.new("L", (target_w, target_h), 0)
    mdraw = ImageDraw.Draw(mask)
    mdraw.rounded_rectangle((0, 0, target_w, target_h), radius=radius, fill=255)

    canvas.paste(cropped, (x1, y1), mask)
    # Dezenter Rahmen
    draw = ImageDraw.Draw(canvas)
    draw.rounded_rectangle(box, radius=radius, outline=(45, 55, 80), width=4)


def render_deal_card(deal: Dict[str, Any], product_img: Optional[Image.Image]) -> Image.Image:
    W = H = 1080
    card = make_rgb_background(W).convert("RGBA")
    draw = ImageDraw.Draw(card)

    # Top-Badges: Store + Rabatt
    store_font = get_font(34, bold=True)
    store_text = deal.get("store", "DEAL")
    sb = draw.textbbox((0, 0), store_text, font=store_font)
    sw, sh = sb[2] - sb[0], sb[3] - sb[1]
    draw.rounded_rectangle((48, 44, 48 + sw + 44, 44 + sh + 28), radius=18, fill=(0, 190, 255, 230))
    draw.text((48 + 22, 44 + 10), store_text, font=store_font, fill=(8, 10, 16))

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

    # Produktbild-Bereich
    img_box = (70, 170, W - 70, 700)
    if product_img is not None:
        paste_rounded(card, product_img, img_box, radius=40)
    else:
        draw.rounded_rectangle(img_box, radius=40, fill=(20, 24, 36), outline=(60, 70, 100), width=3)
        ph_font = get_font(42, bold=False)
        ph = "🎮 Gaming Deal"
        pb = draw.textbbox((0, 0), ph, font=ph_font)
        draw.text(((W - (pb[2] - pb[0])) // 2, 410), ph, font=ph_font, fill=(140, 150, 180))

    # Titel (max 2 Zeilen, sauber gekürzt)
    title = deal.get("title", "Gaming Deal")
    title_font = get_font(46, bold=True)
    wrapped = textwrap.wrap(title, width=30)[:2]
    ty = 730
    for line in wrapped:
        draw.text((70, ty), line, font=title_font, fill=(255, 255, 255))
        ty += 58

    # Preis-Bereich unten
    price = deal.get("price")
    old_price = deal.get("old_price")

    if price is not None:
        price_text = format_eur(price)
        price_font = get_font(96, bold=True)
        pb = draw.textbbox((0, 0), price_text, font=price_font)
        pw, ph = pb[2] - pb[0], pb[3] - pb[1]

        # Neon-Preis-Badge
        bx1, by1 = 60, 870
        bx2, by2 = bx1 + pw + 56, by1 + ph + 36
        draw.rounded_rectangle((bx1, by1, bx2, by2), radius=28, fill=(0, 235, 160, 240))
        draw.text((bx1 + 28, by1 + 6), price_text, font=price_font, fill=(6, 12, 10))

        # Alter Preis durchgestrichen
        if old_price and old_price > price:
            old_text = format_eur(old_price)
            old_font = get_font(42, bold=False)
            ox = bx2 + 28
            oy = by1 + 28
            draw.text((ox, oy), old_text, font=old_font, fill=(170, 180, 200))
            ob = draw.textbbox((ox, oy), old_text, font=old_font)
            draw.line((ob[0], (ob[1] + ob[3]) // 2, ob[2], (ob[1] + ob[3]) // 2), fill=(255, 70, 90), width=5)

    # Kleiner Hinweis unten rechts
    cta_font = get_font(28, bold=True)
    cta = "LINK IN BIO / STORY"
    cb = draw.textbbox((0, 0), cta, font=cta_font)
    draw.text((W - (cb[2] - cb[0]) - 60, H - 52), cta, font=cta_font, fill=(130, 220, 255))

    return card.convert("RGB")


# ---------------------------------------------------------------------------
# Telegram-Versand (Bild + Caption + klickbarer Button)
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
                "parse_mode": "HTML",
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


# ---------------------------------------------------------------------------
# Instagram-Versand (optional, gleiche Karte + Link in Story)
# ---------------------------------------------------------------------------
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
        print("Instagram Story mit Link-Sticker gepostet.")
    except Exception as e:
        print(f"Instagram Story Fehler: {e}")
    return True


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main() -> int:
    seen = load_seen()

    # 1. Deals sammeln
    deals: List[Dict[str, Any]] = []
    deals.extend(fetch_cheapshark_deals(seen))
    deals.extend(fetch_mydealz_gaming_rss(seen))

    if not deals:
        print("Keine neuen Gaming-Deals gefunden.")
        return 0

    # Gewichte: Mydealz-Hardware + Steam-Games durchmischen
    random.shuffle(deals)
    deal = deals[0]
    print(f"Ausgewählter Deal: {deal['title']} | {deal['price']} € | Store: {deal['store']}")

    # 2. Echtes Produktbild laden
    product_img = download_image(deal.get("image_url", ""))
    if product_img is None:
        print("Warnung: Kein Produktbild verfügbar, nutze Platzhalter-Karte.")

    # 3. Deal-Karte rendern
    card = render_deal_card(deal, product_img)
    card.save(OUTPUT_IMAGE, "JPEG", quality=92)
    print(f"Deal-Karte gespeichert: {OUTPUT_IMAGE}")

    # 4. Affiliate-Link + Caption
    affiliate_link = apply_affiliate(deal["link"])
    gemini_client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None
    caption_base = generate_deal_caption(gemini_client, deal)

    # Telegram-Caption (Link als Button, kein langer Link im Text)
    tg_caption = f"{caption_base}\n\n#Anzeige #GamingDeal"

    # Instagram-Caption (Hinweis auf Story, keine URL im Feed)
    ig_caption = (
        f"{caption_base}\n\n"
        "👉 Direktlink zum Deal findest du jetzt in der Story!\n"
        "#Anzeige #Gaming #Deal"
    )[:2200]

    # 5. Posten
    posted_tg = post_to_telegram(OUTPUT_IMAGE, tg_caption, affiliate_link)
    posted_ig = post_to_instagram(OUTPUT_IMAGE, ig_caption, affiliate_link)

    if posted_tg or posted_ig:
        seen.append(deal["id"])
        save_seen(seen)
        print("Deal als gesehen markiert.")
        return 0

    print("ERROR: Weder Telegram noch Instagram konnten posten.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
