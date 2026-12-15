#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Gaming Deals DE - V3 Production Edition
- Ignoriert alte vergiftete seen_deals.json (Prefix mdv3_)
- Funktionierende MyDealz-Feeds (gaming, computer, elektronik, multimedia)
- Breite Tech-/Gaming-Keywords, harte Blacklist (keine Camping-/Küchenwaren)
- Direkte Amazon-ASIN (/dp/ASIN?tag=...) inkl. Awin-ued-Auflösung
- Live-Amazon-Preis wird übernommen; bei >15% Abweichung verworfen
- Temporäre Amazon-Fehler (503/Captcha) blockieren Deals nicht dauerhaft
Dependencies: requests, Pillow, google-genai, instagrapi, curl_cffi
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

try:
    from curl_cffi import requests as cffi_requests
except ImportError:
    cffi_requests = None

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
MAX_FEEDS_WORKERS = 6
MAX_CANDIDATES_PER_RUN = 12
SEEN_PREFIX = "mdv3_"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "de-DE,de;q=0.9,en;q=0.8",
}

# Funktionierende Feeds (neueste-deals war 404)
MYDEALZ_FEEDS = [
    ("https://www.mydealz.de/rss/gruppe/gaming", False),
    ("https://www.mydealz.de/rss/gruppe/computer", True),
    ("https://www.mydealz.de/rss/gruppe/elektronik", True),
    ("https://www.mydealz.de/rss/gruppe/multimedia", True),
]

# Breite Tech-/Gaming-Begriffe (auch ohne "Gaming"-Präfix)
STRONG_TECH_KEYWORDS = [
    "gaming", "controller", "gamepad", "headset", "kopfhörer", "headphone",
    "maus", "mouse", "tastatur", "keyboard", "monitor", "bildschirm",
    "mauspad", "mousepad", "mikrofon", "microphone", "webcam", "capture",
    "docking", "dock", "ladestation", "stuhl", "chair", "tisch", "desk",
    "gaming pc", "grafikkarte", "gpu", "cpu", "prozessor", "mainboard",
    "ssd", "nvme", "festplatte", "hdd", "ram", "arbeitsspeicher", "netzteil",
    "gehäuse", "rgb", "led strip", "konsole", "console", "ps5", "ps4",
    "playstation", "xbox", "nintendo", "switch", "lenkrad", "racing wheel",
    "joystick", "lüfter", "wasserkühlung", "aio", "router", "wlan", "mesh",
    "repeater", "powerbank", "ladegerät", "usb-c", "usb c", "hub",
    "laptop", "notebook", "pc", "tablet", "smartphone", "handy", "tv",
    "fernseher", "beamer", "soundbar", "lautsprecher", "speaker",
    "earbuds", "tws", "in-ear", "over-ear", "bluetooth",
    "logitech", "razer", "steelseries", "corsair", "hyperx", "kingston",
    "crucial", "sandisk", "seagate", "asus", "msi", "gigabyte", "zotac",
    "be quiet", "bequiet", "arctic", "noctua", "nzxt", "cooler master",
    "lian li", "thermaltake", "elgato", "anker", "baseus", "ugreen",
    "samsung", "philips hue", "smart home", "steam key", "dlc", "remaster",
    "trilogy", "bundle", "edition",
]

# Harte Blacklist – fliegt sofort raus
BLOCK_KEYWORDS = [
    "stirnlampe", "kopflampe", "taschenlampe", "camping", "outdoor", "wander",
    "fahrrad", "bike", "bikelicht", "scooter", "angel", "sportlampe", "küche",
    "backen", "kochen", "haushalt", "rasenmäher", "werkzeug", "bohrmaschine",
    "garten", "matratze", "kissen", "decke", "ventilator", "heizung",
    "kaffeemaschine", "staubsauger", "waschmaschine", "kühlschrank", "backofen",
    "pfanne", "topf", "messer", "schuhe", "kleidung", "jacke", "hose", "parfum",
    "kosmetik", "shampoo", "zahnbürste", "lebensmittel", "getränk", "baby",
    "haustier", "tier", "hund", "katze", "fitness", "yoga", "hantel",
    "trinkflasche", "rucksack", "reise", "koffer", "regenschirm", "schmuck",
    "brille", "sonnenbrille", "auto", "kfz", "motorrad", "wohnwagen",
]

GAME_KEYWORDS = [
    "steam", "epic games", "gog", "key", "spiel", "game", "edition", "dlc",
    "season pass", "abo", "psn", "playstation store", "xbox game pass",
    "nintendo eshop", "bundle", "remaster", "trilogy", "collection",
]

RESAMPLE = getattr(Image, "Resampling", Image).LANCZOS


# ---------------------------------------------------------------------------
# HTTP-Helper
# ---------------------------------------------------------------------------
def http_get(
    url: str,
    params: Optional[dict] = None,
    timeout: int = 20,
    referer: str = "",
    allow_redirects: bool = True,
    impersonate: str = "chrome120",
):
    headers = dict(HEADERS)
    if referer:
        headers["Referer"] = referer
    if cffi_requests is not None:
        try:
            return cffi_requests.get(
                url, params=params, headers=headers,
                impersonate=impersonate, timeout=timeout,
                allow_redirects=allow_redirects,
            )
        except Exception:
            pass
    return requests.get(
        url, params=params, headers=headers, timeout=timeout,
        allow_redirects=allow_redirects,
    )


# ---------------------------------------------------------------------------
# Persistenz (nur mdv3_ IDs zählen -> alte vergiftete Einträge ignoriert)
# ---------------------------------------------------------------------------
def stable_hash(text: str) -> str:
    return hashlib.md5(text.encode("utf-8", errors="ignore")).hexdigest()[:14]


def load_seen() -> List[str]:
    if SEEN_FILE.exists():
        try:
            data = json.loads(SEEN_FILE.read_text(encoding="utf-8"))
            if isinstance(data, list):
                # Nur neue IDs akzeptieren; alte md_... verwerfen
                return [x for x in data if isinstance(x, str) and x.startswith(SEEN_PREFIX)]
        except Exception:
            pass
    return []


def save_seen(seen: List[str]) -> None:
    try:
        SEEN_FILE.write_text(
            json.dumps(seen[-2500:], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception as e:
        print(f"save_seen Fehler: {e}")


# ---------------------------------------------------------------------------
# Formatierung & Filter
# ---------------------------------------------------------------------------
def format_eur(value: float) -> str:
    return f"{value:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".") + " €"


def parse_german_price(text: str) -> Optional[float]:
    t = (text or "").replace(",-", ".00")
    m = re.search(r"(\d{1,4}(?:[.,]\d{2})?)\s*€", t)
    if not m:
        return None
    raw = m.group(1)
    if "," in raw:
        raw = raw.replace(".", "").replace(",", ".")
    try:
        val = float(raw)
        if 0.5 <= val <= 5000:
            return val
    except ValueError:
        pass
    return None


def extract_discount(text: str) -> Optional[int]:
    m = re.search(r"(-?\d{1,2})\s*%", text or "")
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


def is_relevant_gaming_deal(title: str, desc: str, strict_tech: bool) -> bool:
    text = f"{title} {desc}".lower()
    if any(bad in text for bad in BLOCK_KEYWORDS):
        return False
    if strict_tech:
        if not any(kw in text for kw in STRONG_TECH_KEYWORDS):
            return False
    return True


def classify_deal(title: str, desc: str) -> str:
    text = f"{title} {desc}".lower()
    if any(kw in text for kw in GAME_KEYWORDS):
        return "GAME"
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
# MyDealz Feeds
# ---------------------------------------------------------------------------
def parse_mydealz_feed(rss_url: str, require_tech_filter: bool) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    try:
        resp = http_get(rss_url, timeout=20)
        if resp.status_code != 200:
            print(f"Mydealz Feed HTTP {resp.status_code}: {rss_url}")
            return out
        root = ET.fromstring(resp.content)
        items = root.findall(".//item")[:30]
        for item in items:
            raw_title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            desc = item.findtext("description") or ""
            guid = (item.findtext("guid") or link or raw_title).strip()

            if not is_relevant_gaming_deal(raw_title, desc, require_tech_filter):
                continue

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
                raw_title + " " + desc, re.I,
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
                "id": f"{SEEN_PREFIX}{stable_hash(guid)}",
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
        futures = {
            ex.submit(parse_mydealz_feed, u, flt): u
            for (u, flt) in MYDEALZ_FEEDS
        }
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
# ASIN-Auflösung (inkl. Awin ued + Amazon-Suche)
# ---------------------------------------------------------------------------
def extract_amazon_asin_from_text(text: str) -> Optional[str]:
    if not text:
        return None
    patterns = (
        r"amazon\.de/(?:[^\"'\s<>]*?/)?(?:dp|gp/product|gp/aw/d)/([A-Z0-9]{10})",
        r"amazon\.de/dp/([A-Z0-9]{10})",
        r"amazon\.de/gp/product/([A-Z0-9]{10})",
        r"/dp/([A-Z0-9]{10})",
        r"ASIN[\"'=:\s]+([A-Z0-9]{10})",
        r'data-asin="([A-Z0-9]{10})"',
    )
    for pat in patterns:
        m = re.search(pat, text, flags=re.I)
        if m:
            c = m.group(1).upper()
            if len(c) == 10 and c != "0000000000":
                return c
    return None


def extract_awin_ued_targets(page_html: str) -> List[str]:
    targets = []
    for m in re.findall(r"ued=([^&\"'\s<>]+)", page_html or "", flags=re.I):
        try:
            decoded = urllib.parse.unquote(m)
            if "amazon." in decoded.lower():
                targets.append(decoded)
        except Exception:
            continue
    return targets


def fetch_asin_via_amazon_search(title: str) -> Optional[str]:
    clean = clean_deal_title(title)
    if not clean:
        return None
    q = urllib.parse.quote_plus(clean)
    url = f"https://www.amazon.de/s?k={q}&language=de_DE"
    headers = dict(HEADERS)
    headers["Accept-Language"] = "de-DE,de;q=0.9"
    try:
        if cffi_requests is not None:
            resp = cffi_requests.get(
                url, headers=headers, impersonate="safari17_0", timeout=20
            )
        else:
            resp = requests.get(url, headers=headers, timeout=20)
        if resp.status_code != 200:
            print(f"Amazon Suche HTTP {resp.status_code}")
            return None
        page = html.unescape(resp.text).replace("\\/", "/")
        page_clean = re.sub(
            r'data-component-type="s-sponsored-result".*?(?=data-component-type="s-search-result"|$)',
            "", page, flags=re.S,
        )
        for m in re.findall(r'data-asin="([A-Z0-9]{10})"', page_clean):
            if m and m != "0000000000":
                return m.upper()
        for m in re.findall(r'/dp/([A-Z0-9]{10})', page_clean):
            return m.upper()
    except Exception as e:
        print(f"Amazon Suche Fehler: {e}")
    return None


def parse_amazon_price(page_html: str) -> Optional[float]:
    if not page_html:
        return None
    m = re.search(
        r'<span class="a-price-whole">\s*([\d.]+)\s*(?:<span class="a-price-decimal">[.,]</span>\s*<span class="a-price-fraction">\s*(\d{2})</span>)?',
        page_html,
    )
    if m:
        whole = m.group(1).replace(".", "").replace(",", "")
        frac = m.group(2) or "00"
        try:
            return float(f"{whole}.{frac}")
        except ValueError:
            pass
    m = re.search(r'"priceAmount"\s*:\s*([\d.]+)', page_html)
    if m:
        try:
            return float(m.group(1))
        except ValueError:
            pass
    m = re.search(r'<span class="a-offscreen">\s*([\d.,]+)\s*€', page_html)
    if m:
        raw = m.group(1).replace(".", "").replace(",", ".")
        try:
            return float(raw)
        except ValueError:
            pass
    return None


def verify_amazon_asin(asin: str) -> Tuple[str, Optional[float]]:
    """
    Rückgabe: ("ok", preis), ("temp_error", None), ("expired", None)
    """
    url = f"https://www.amazon.de/dp/{asin}?language=de_DE"
    headers = dict(HEADERS)
    headers["Accept-Language"] = "de-DE,de;q=0.9"
    try:
        if cffi_requests is not None:
            resp = cffi_requests.get(
                url, headers=headers, impersonate="chrome120", timeout=20
            )
        else:
            resp = requests.get(url, headers=headers, timeout=20)
        print(f"Amazon Verify HTTP {resp.status_code} für ASIN {asin}")
        if resp.status_code in (404, 410):
            return "expired", None
        if resp.status_code != 200:
            return "temp_error", None
        page = resp.text.replace("\\/", "/")
        low = page.lower()
        if "captcha" in low or "robot check" in low:
            print("Amazon Captcha erkannt -> temp_error.")
            return "temp_error", None
        if "derzeit nicht verfügbar" in low and parse_amazon_price(page) is None:
            return "expired", None
        price = parse_amazon_price(page)
        print(f"Amazon aktueller Preis für {asin}: {price}")
        return "ok", price
    except Exception as e:
        print(f"Amazon Verify Fehler: {e}")
        return "temp_error", None


def resolve_amazon_asin(deal: Dict[str, Any]) -> Tuple[Optional[str], bool]:
    page_url = deal.get("link", "")
    asin: Optional[str] = None

    if "amazon." in page_url.lower():
        asin = extract_amazon_asin_from_text(page_url)
        if asin:
            return asin, True

    if "mydealz.de" in page_url:
        try:
            resp = http_get(page_url, timeout=15)
            if resp.status_code == 200:
                page = html.unescape(resp.text).replace("\\/", "/")

                asin = extract_amazon_asin_from_text(page)
                if asin:
                    return asin, True

                for target in extract_awin_ued_targets(page):
                    asin = extract_amazon_asin_from_text(target)
                    if asin:
                        return asin, True

                visit_urls = re.findall(
                    r'(?:https?://www\.mydealz\.de)?/visit/[^"\'<>\s]+', page
                )
                for vu in visit_urls[:5]:
                    if vu.startswith("/"):
                        vu = "https://www.mydealz.de" + vu
                    try:
                        vresp = http_get(vu, timeout=15, referer=page_url, allow_redirects=True)
                        final_url = getattr(vresp, "url", "") or ""
                        asin = extract_amazon_asin_from_text(final_url)
                        if not asin and getattr(vresp, "status_code", 0) == 200:
                            vpage = html.unescape(vresp.text).replace("\\/", "/")
                            asin = extract_amazon_asin_from_text(vpage)
                            if not asin:
                                for target in extract_awin_ued_targets(vpage):
                                    asin = extract_amazon_asin_from_text(target)
                                    if asin:
                                        break
                        if asin:
                            return asin, True
                    except Exception:
                        continue
        except Exception as e:
            print(f"MyDealz Seite Fehler: {e}")

    asin = fetch_asin_via_amazon_search(deal.get("title", ""))
    if asin:
        return asin, False
    return None, False


def validate_deal_on_amazon(deal: Dict[str, Any]) -> Tuple[str, Optional[str], Optional[str]]:
    """
    Rückgabe: (status, amazon_link, asin)
    status: "ok", "expired", "not_amazon", "temp_error"
    """
    asin, from_direct = resolve_amazon_asin(deal)
    if not asin:
        print("Kein ASIN gefunden -> not_amazon.")
        return "not_amazon", None, None

    status, amz_price = verify_amazon_asin(asin)
    if status == "temp_error":
        print("Amazon temporär nicht erreichbar -> wird nicht als gesehen markiert.")
        return "temp_error", None, None
    if status == "expired":
        print(f"ASIN {asin} existiert nicht mehr -> expired.")
        return "expired", None, None

    my_price = deal.get("price")
    if my_price and amz_price is not None:
        if amz_price > my_price * 1.15:
            print(
                f"Preis-Check fehlgeschlagen: MyDealz {my_price} € vs. Amazon {amz_price} € "
                "-> abgelaufen, verworfen."
            )
            return "expired", None, None
        old_price = deal.get("old_price")
        deal["price"] = amz_price
        if old_price and old_price > amz_price:
            deal["discount"] = int(round((1 - amz_price / old_price) * 100))
        print(f"Preis-Check OK -> Kartenpreis auf Amazon-Preis {amz_price} € gesetzt.")
    elif amz_price is None:
        # ASIN existiert (HTTP 200), aber kein Preis erkennbar:
        # Nur bei direktem Amazon-Link durchlassen (mit MyDealz-Preis)
        if from_direct and my_price:
            print("Amazon-Preis nicht lesbar, aber Direktlink -> nutze MyDealz-Preis.")
        else:
            print("Kein Amazon-Preis bestätigt -> temp_error.")
            return "temp_error", None, None

    return "ok", f"https://www.amazon.de/dp/{asin}?tag={AMAZON_AFFILIATE_ID}", asin


# ---------------------------------------------------------------------------
# Hochauflösende Originalbilder
# ---------------------------------------------------------------------------
def download_single_image(url: str) -> Optional[Image.Image]:
    if not url:
        return None
    headers = dict(HEADERS)
    headers["Accept"] = "image/avif,image/webp,image/apng,image/*,*/*;q=0.8"
    if "amazon" in url.lower():
        headers["Referer"] = "https://www.amazon.de/"
    if "steamstatic.com" in url:
        headers["Referer"] = "https://store.steampowered.com/"
    try:
        if cffi_requests is not None:
            resp = cffi_requests.get(url, headers=headers, impersonate="chrome", timeout=20)
        else:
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
        r = http_get(
            "https://store.steampowered.com/api/storesearch/",
            params={"term": search_term, "l": "german", "cc": "DE"},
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


def fetch_amazon_highres_image(asin: Optional[str]) -> Optional[Image.Image]:
    if not asin:
        return None
    candidates = [
        (
            "https://ws-eu.amazon-adsystem.com/widgets/q?_encoding=UTF8"
            f"&ASIN={asin}&Format=_SL1000_&ID=AsinImage"
            f"&MarketPlace=DE&ServiceVersion=20070822&WS=1&tag={AMAZON_AFFILIATE_ID}"
        ),
        f"https://m.media-amazon.com/images/P/{asin}.01._SL1500_.jpg",
        f"https://images-eu.ssl-images-amazon.com/images/P/{asin}.01._SL1500_.jpg",
    ]
    for img_url in candidates:
        img = download_single_image(img_url)
        if img and img.width >= 300:
            print(f"Amazon Originalbild geladen: {img.width}x{img.height}")
            return img

    url = f"https://www.amazon.de/dp/{asin}"
    try:
        resp = http_get(url, timeout=20, referer="https://www.amazon.de/")
        if resp.status_code == 200:
            page = html.unescape(resp.text).replace("\\/", "/")
            for pat in (
                r'"hiRes"\s*:\s*"(https://[^"]+)"',
                r'"large"\s*:\s*"(https://[^"]+)"',
                r'data-old-hires="(https://[^"]+)"',
                r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']',
                r'<img[^>]+id="landingImage"[^>]+src="(https://[^"]+)"',
            ):
                m = re.search(pat, page, flags=re.I)
                if m:
                    raw = m.group(1)
                    for candidate in (upgrade_amazon_image_url(raw), raw):
                        img = download_single_image(candidate)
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
        resp = http_get(page_url, timeout=15)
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
            if img and img.width >= 450:
                print(f"Mydealz Originalbild geladen: {img.width}x{img.height}")
                return img
    except Exception as e:
        print(f"Mydealz Bild Fehler: {e}")
    return None


def download_original_image(deal: Dict[str, Any], asin: Optional[str]) -> Optional[Image.Image]:
    if deal.get("category") == "GAME":
        img = fetch_steam_hero_image(deal.get("title", ""))
        if img:
            return img

    img = fetch_amazon_highres_image(asin)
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
# Gemini Caption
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
    fallback_lines.append("⚡ Direkt bei Amazon sichern, solange der Preis hält!")
    fallback = "\n".join(fallback_lines)

    if client is None:
        return fallback

    prompt = (
        "Du bist ein Top-Conversion Copywriter für einen deutschen Gaming-Deal-Kanal auf Telegram.\n"
        "Schreibe eine extrem knackige, hochkonvertierende deutsche Caption (max. 4 Zeilen, max. 360 Zeichen).\n"
        f"Produkt: {title}\n"
        f"Preis: {price_str}\n"
        f"Alter Preis: {old_str or 'unbekannt'}\n"
        f"Du sparst: {savings or 'unbekannt'}\n"
        f"Rabatt: {discount or '?'}%\n"
        "WICHTIG:\n"
        "- Der Button unter dem Post führt direkt zur Amazon-Produktseite.\n"
        "- Erwähne NIEMALS andere Shops (kein MediaMarkt, Saturn, eShop, Steam Store als Kaufort).\n"
        "- Keine Hashtags, keine URLs, kein Markdown (** oder __), keine erfundenen Fakten.\n"
        "- 1 starke Hook-Zeile mit Emoji + Preis/Ersparnis, 1 Zeile Mehrwert, 1 Zeile CTA.\n"
        "Gib nur den reinen Caption-Text zurück."
    )
    try:
        resp = client.models.generate_content(
            model=GEMINI_MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(temperature=0.6, max_output_tokens=150),
        )
        text = (resp.text or "").strip()
        text = re.sub(r"\*\*|__", "", text)
        if text:
            return text[:400]
    except Exception as e:
        print(f"Gemini Caption Fehler: {e}")
    return fallback


# ---------------------------------------------------------------------------
# Deal-Card Rendering (1080x1080)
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
        sdraw.rounded_rectangle(
            (px - 10, py + 10, px + new_w + 10, py + new_h + 24),
            radius=26, fill=(0, 0, 0, 170),
        )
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
    cta = "↓ JETZT UNTEN SICHERN"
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
# Main
# ---------------------------------------------------------------------------
def main() -> int:
    if not AMAZON_AFFILIATE_ID:
        print("ERROR: AMAZON_AFFILIATE_ID fehlt.", file=sys.stderr)
        return 1

    seen = load_seen()
    gemini_client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None

    deals = fetch_mydealz_feeds(seen)
    if not deals:
        print("Keine neuen Gaming-/Zubehör-Deals gefunden.")
        return 0

    accessories = [d for d in deals if d["category"] == "ACCESSORY"]
    games = [d for d in deals if d["category"] == "GAME"]
    print(f"Gefunden: {len(accessories)} Zubehör-Deals, {len(games)} Spiele-Deals")

    pool: List[Dict[str, Any]] = []
    for d in accessories:
        pool.extend([d, d, d])
    for d in games:
        weight = 3 if (d.get("discount") or 0) >= 50 else 2
        pool.extend([d] * weight)
    if not pool:
        pool = deals
    random.shuffle(pool)

    checked = 0
    temp_errors = 0

    for deal in pool:
        if checked >= MAX_CANDIDATES_PER_RUN:
            break
        if temp_errors >= 3:
            print("3 temporäre Amazon-Fehler -> breche für diesen Lauf ab (nichts als gesehen markiert).")
            break
        checked += 1

        print(f"Prüfe Kandidat: {deal['title']} ({deal.get('price')} €)")
        status, amazon_link, asin = validate_deal_on_amazon(deal)

        if status == "temp_error":
            temp_errors += 1
            print("-> Temporärer Fehler, nicht als gesehen markiert.")
            continue

        if status in ("expired", "not_amazon"):
            print(f"-> {status}, wird als gesehen markiert.")
            seen.append(deal["id"])
            continue

        if status != "ok" or not amazon_link or not asin:
            print("-> Unbekannter Status, überspringe.")
            continue

        print(f"VALIDIERT: {deal['title']} | ASIN={asin} | Link={amazon_link} | Preis={deal.get('price')} €")

        product_img = download_original_image(deal, asin)
        card = render_deal_card(deal, product_img)
        card.save(OUTPUT_IMAGE, "JPEG", quality=94)
        print(f"Deal-Karte gespeichert: {OUTPUT_IMAGE}")

        caption_base = generate_deal_caption(gemini_client, deal)
        tg_caption = f"{caption_base}\n\n#Anzeige #GamingDeal"

        posted_tg = post_to_telegram(OUTPUT_IMAGE, tg_caption, amazon_link, deal)

        posted_ig = False
        if INSTAGRAM_SESSION_ID:
            ig_caption = (
                f"{caption_base}\n\n"
                "👉 Direktlink zum Deal findest du jetzt in der Story!\n"
                "#Anzeige #Gaming #Deal"
            )[:2200]
            posted_ig = post_to_instagram(OUTPUT_IMAGE, ig_caption, amazon_link)

        if posted_tg or posted_ig:
            seen.append(deal["id"])
            save_seen(seen)
            print("Deal erfolgreich gepostet und als gesehen markiert.")
            return 0

        print("Post fehlgeschlagen, versuche nächsten Kandidaten.")

    save_seen(seen)
    print("Lauf beendet ohne Post (alle Kandidaten verworfen oder temporär blockiert).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
