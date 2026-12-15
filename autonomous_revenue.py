#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Ghost Publisher - Autonomous Instagram Affiliate Bot
Runs on GitHub Actions (Ubuntu).
Dependencies: instagrapi, google-genai, requests, Pillow, huggingface-hub, curl_cffi.
"""

import io
import json
import os
import random
import re
import sys
import time
import urllib.parse
from collections import deque
from pathlib import Path
from typing import Optional

import requests
from PIL import Image, ImageDraw, ImageFilter, ImageStat
from google import genai
from google.genai import types
from huggingface_hub import InferenceClient
from instagrapi import Client
from instagrapi.types import StoryLink

try:
    from curl_cffi import requests as cffi_requests
except ImportError:
    cffi_requests = None

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
INSTAGRAM_SESSION_ID = os.environ.get("INSTAGRAM_SESSION_ID", "")
AMAZON_AFFILIATE_ID = os.environ.get("AMAZON_AFFILIATE_ID", "")
HUGGINGFACE_API_KEY = os.environ.get("HUGGINGFACE_API_KEY", "")
PIXABAY_API_KEY = os.environ.get("PIXABAY_API_KEY", "")

GEMINI_MODEL = "gemini-3.5-flash-lite"
FLUX_MODEL = "black-forest-labs/FLUX.1-schnell"
PIXABAY_URL = "https://pixabay.com/api/"

BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "de-DE,de;q=0.9,en;q=0.8",
}

FORBIDDEN_PROMPT_WORDS = (
    "woman", "women", "man", "men", "girl", "boy", "person", "people",
    "portrait", "face", "human", "model", "character", "anime", "manga",
    "illustration", "drawing", "painting", "cartoon", "selfie", "headshot",
    "avatar", "cyborg", "android"
)


# ---------------------------------------------------------------------------
# Helper: Amazon request with browser TLS fingerprint + retries
# ---------------------------------------------------------------------------
def amazon_get(url: str, params: Optional[dict] = None, timeout: int = 25):
    # Erst curl_cffi mit verschiedenen Impersonations
    if cffi_requests is not None:
        for imp in ("chrome", "chrome120", "safari17_0"):
            for attempt in range(2):
                try:
                    resp = cffi_requests.get(
                        url,
                        params=params,
                        impersonate=imp,
                        timeout=timeout,
                    )
                    if resp.status_code == 200:
                        return resp
                    print(f"curl_cffi ({imp}, Versuch {attempt+1}) HTTP {resp.status_code}")
                    if resp.status_code in (503, 429):
                        time.sleep(2 + attempt * 2)
                    else:
                        break
                except Exception as e:
                    print(f"curl_cffi ({imp}) Fehler: {e}")

    # Fallback: normale requests-Session mit Cookies
    try:
        s = requests.Session()
        s.headers.update(BROWSER_HEADERS)
        s.get("https://www.amazon.de/", timeout=15)  # Cookie-Priming
        resp = s.get(url, params=params, timeout=timeout)
        return resp
    except Exception as e:
        print(f"requests Fallback Fehler: {e}")
        class Dummy:
            status_code = 500
            text = ""
        return Dummy()


# ---------------------------------------------------------------------------
# Step 1: Product discovery via Gemini (unverändert)
# ---------------------------------------------------------------------------
def discover_product(client: genai.Client) -> dict:
    prompt = (
        "You are an affiliate marketer. Pick ONE random, specific, currently sellable "
        "product from these niches: Smart Home, Technik-Gadgets, Gaming-Zubehör. "
        "Return ONLY valid JSON with these keys: "
        "niche (one of the three), product_name (German, specific), "
        "search_query (short English search term for Amazon/Pixabay), "
        "key_features (3 short bullet points in German). "
        "Do not include markdown fences or any other text."
    )
    response = client.models.generate_content(
        model=GEMINI_MODEL,
        contents=prompt,
        config=types.GenerateContentConfig(
            temperature=0.95,
            max_output_tokens=500,
        ),
    )
    text = response.text.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    return json.loads(text)


# ---------------------------------------------------------------------------
# Step 2: Amazon ASIN + echtes Produktbild
# ---------------------------------------------------------------------------
def find_amazon_asin(search_query: str) -> Optional[str]:
    try:
        resp = amazon_get("https://www.amazon.de/s", params={"k": search_query})
        if resp.status_code != 200:
            print(f"Amazon Suche HTTP {resp.status_code}")
            return None
        for pat in (
            r"/dp/([A-Z0-9]{10})",
            r'data-asin="([A-Z0-9]{10})"',
            r"ASIN=([A-Z0-9]{10})",
        ):
            asins = re.findall(pat, resp.text)
            if asins:
                return asins[0]
        print("Amazon: Keine ASIN im HTML gefunden.")
        return None
    except Exception as e:
        print(f"Amazon ASIN Fehler: {e}")
        return None


def get_amazon_product_image(asin: str) -> Optional[bytes]:
    try:
        resp = amazon_get(f"https://www.amazon.de/dp/{asin}")
        if resp.status_code != 200:
            print(f"Amazon Produktseite HTTP {resp.status_code}")
            return None
        patterns = [
            r'"hiRes":"(https://[^"]+)"',
            r'"large":"(https://[^"]+)"',
            r'"displayUrl":"(https://[^"]+)"',
            r'<img[^>]+id="landingImage"[^>]+src="(https://[^"]+)"',
            r'<meta[^>]+property="og:image"[^>]+content="(https://[^"]+)"',
            r'<img[^>]+class="s-image"[^>]+src="(https://[^"]+)"',
        ]
        for pat in patterns:
            m = re.search(pat, resp.text)
            if m:
                img_url = m.group(1).replace("\\/", "/")
                img_resp = requests.get(img_url, headers=BROWSER_HEADERS, timeout=20)
                if img_resp.status_code == 200 and len(img_resp.content) > 5000:
                    print(f"Amazon Produktbild geladen ({len(img_resp.content)//1024} KB)")
                    return img_resp.content
        print("Amazon: Kein Produktbild in der Seite gefunden.")
        return None
    except Exception as e:
        print(f"Amazon Bild Fehler: {e}")
        return None


def describe_product_image(client: genai.Client, image_bytes: bytes) -> str:
    try:
        image_part = types.Part.from_bytes(data=image_bytes, mime_type="image/jpeg")
        response = client.models.generate_content(
            model=GEMINI_MODEL,
            contents=[
                image_part,
                (
                    "Describe this exact product's physical appearance in extreme detail "
                    "for an image generation prompt. Focus on: exact shape, color, materials, "
                    "surface finish, ports/buttons, size proportions, distinctive features. "
                    "Describe ONLY the product itself, ignore the background. "
                    "Write in English, 2-3 sentences, no marketing fluff. "
                    "Never mention people, hands or humans."
                ),
            ],
        )
        return response.text.strip()
    except Exception as e:
        print(f"Gemini Vision Fehler: {e}")
        return ""


# ---------------------------------------------------------------------------
# Step 3a: Gemini schreibt VISUELLEN FLUX-Prompt (kein Markenname!)
# ---------------------------------------------------------------------------
def build_visual_flux_prompt(
    client: genai.Client,
    product_name: str,
    search_query: str,
    niche: str,
    vision_description: str,
) -> str:
    """
    Erzeugt einen rein visuellen Prompt (Form, Farbe, Material) OHNE Markennamen.
    FLUX kennt keine Marken – es malt nur, was physisch beschrieben wird.
    """
    desc_block = (
        f"Verified visual description from reference image: {vision_description}"
        if vision_description.strip()
        else f"Product category: {search_query}"
    )
    instruction = (
        "You are an expert prompt engineer for FLUX.1. Write ONE single English "
        "image-generation prompt (max 80 words) for a photorealistic commercial product photo.\n"
        f"- Product category: {search_query}\n"
        f"- Niche: {niche}\n"
        f"- {desc_block}\n"
        "IMPORTANT: Do NOT mention brand names. Describe ONLY the physical appearance "
        "(shape, color, material, visible ports/buttons/features) of a typical product "
        "in this exact category so the image model paints the right object.\n"
        "Composition:\n"
        "- The single inanimate product is LARGE, SHARP, CENTERED and occupies 65-75% of frame.\n"
        "- Background: heavily blurred dark matte gaming desk with subtle cyan/purple RGB glow, "
        "strong bokeh.\n"
        "- Soft studio key light, gentle rim light, realistic reflections.\n"
        "- 50mm macro lens, f/2.8, razor sharp focus, 1:1 square composition.\n"
        "- STRICTLY NO humans, NO faces, NO portraits, NO anime, NO illustration, NO hands, "
        "NO monitors, NO keyboards, NO text, NO logos, NO watermarks, NO notebooks, NO pens, "
        "NO cups, NO lamps, NO random objects.\n"
        "Return ONLY the prompt text."
    )
    try:
        response = client.models.generate_content(
            model=GEMINI_MODEL,
            contents=instruction,
            config=types.GenerateContentConfig(
                temperature=0.65,
                max_output_tokens=260,
            ),
        )
        prompt = response.text.strip().strip('"').strip("'")
        if prompt:
            low = prompt.lower()
            if any(bad in re.findall(r"[a-z]+", low) for bad in FORBIDDEN_PROMPT_WORDS):
                print("Gemini-Prompt enthielt verbotenes Motiv -> Standard-Prompt wird genutzt.")
            else:
                return prompt
    except Exception as e:
        print(f"Gemini Prompt-Fehler: {e}")

    # Kategorie-basierter Fallback ohne Markennamen
    base = vision_description.strip() or f"a compact modern electronic device ({search_query})"
    return (
        f"Commercial studio product photograph of a single inanimate electronic device: {base}. "
        f"The device is large, centered, razor sharp, occupying 70% of the frame on a dark matte "
        f"gaming desk with heavily blurred cyan and purple RGB glow in the far background, strong "
        f"bokeh, soft studio key light, gentle rim light, 50mm macro lens, f/2.8, 1:1 square. "
        f"Strictly no humans, no faces, no portraits, no anime, no illustration, no text, no logos, "
        f"no monitors, no keyboards, no hands, no lamps, no random objects."
    )


# ---------------------------------------------------------------------------
# Step 3b: Lokale Prüfung + Caption/Bild-Abgleich durch Gemini Vision
# ---------------------------------------------------------------------------
def is_usable_product_image_local(img: Image.Image) -> bool:
    try:
        gray = img.convert("L")
        w, h = gray.size
        center = gray.crop((w // 4, h // 4, 3 * w // 4, 3 * h // 4))
        stat = ImageStat.Stat(center)
        stddev = stat.stddev[0]
        mean = stat.mean[0]
        print(f"Lokale Bildprüfung: mean={mean:.1f}, stddev={stddev:.1f}")
        if mean < 15:
            print("Bildprüfung: Bild ist fast schwarz -> unbrauchbar.")
            return False
        if stddev < 18:
            print("Bildprüfung: Zu wenig Kontrast/Details -> unbrauchbar.")
            return False

        rgb = img.convert("RGB")
        cw, ch = rgb.size
        center_rgb = rgb.crop((cw // 3, ch // 4, 2 * cw // 3, 3 * ch // 4)).resize((64, 64))
        pixels = list(center_rgb.getdata())
        skin_like = 0
        for r, g, b in pixels:
            if r > 95 and g > 40 and b > 20 and (r > g > b) and (r - g) > 15 and (r - b) > 30:
                skin_like += 1
        skin_ratio = skin_like / max(1, len(pixels))
        print(f"Hautton-Anteil im Zentrum: {skin_ratio:.2f}")
        if skin_ratio > 0.28:
            print("Bildprüfung: Zu viele Hauttöne -> vermutlich Person/Porträt, verworfen.")
            return False
        return True
    except Exception as e:
        print(f"Lokale Bildprüfung Fehler: {e}")
        return True


def verify_image_matches_caption(
    client: genai.Client,
    img: Image.Image,
    caption: str,
    product_name: str,
    search_query: str,
) -> bool:
    try:
        buf = io.BytesIO()
        img.convert("RGB").resize((640, 640)).save(buf, format="JPEG", quality=85)
        image_part = types.Part.from_bytes(data=buf.getvalue(), mime_type="image/jpeg")

        check_prompt = (
            "You are a strict quality gate for an Instagram affiliate post.\n"
            "Below you see an image and the EXACT caption that will be posted with it.\n\n"
            f"CAPTION:\n{caption}\n\n"
            f"PRODUCT NAME: {product_name}\n"
            f"SEARCH TERM: {search_query}\n\n"
            "Check carefully:\n"
            "1. Does the image show the SAME product category that the caption advertises "
            "(matching product type, shape and purpose)?\n"
            "2. Does the image show a single inanimate electronic/tech product as the main subject?\n"
            "3. Is there NO person, NO human face, NO portrait, NO anime/illustration character?\n"
            "4. Is the image NOT a generic stock scene (notebook, coffee cup, empty desk, monitor, lamp)?\n\n"
            "Answer in EXACTLY this format (two lines):\n"
            "MATCH: YES or NO\n"
            "REASON: <short explanation in English, max 15 words>"
        )

        response = client.models.generate_content(
            model=GEMINI_MODEL,
            contents=[image_part, check_prompt],
            config=types.GenerateContentConfig(
                temperature=0.0,
                max_output_tokens=60,
            ),
        )
        text = (response.text or "").strip()
        print(f"Gemini Caption-Bild-Abgleich:\n{text}")

        m = re.search(r"MATCH:\s*(YES|NO)", text, re.IGNORECASE)
        if not m:
            print("Abgleich: Kein klares MATCH-Feld -> sicherheitshalber verworfen.")
            return False
        return m.group(1).upper() == "YES"
    except Exception as e:
        print(f"Gemini Abgleich Fehler: {e}")
        return False


def strip_pollinations_watermark(img: Image.Image) -> Image.Image:
    rgb = img.convert("RGB")
    w, h = rgb.size

    cut = max(48, int(h * 0.095))
    rgb = rgb.crop((0, 0, w, h - cut))
    print(f"Pollinations-Wasserzeichen: {cut}px unten abgeschnitten.")

    overlay = Image.new("RGBA", rgb.size, (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)
    ow, oh = rgb.size
    odraw.rectangle((int(ow * 0.72), int(oh * 0.90), ow, oh), fill=(6, 8, 12, 200))
    overlay = overlay.filter(ImageFilter.GaussianBlur(40))
    rgb = Image.alpha_composite(rgb.convert("RGBA"), overlay).convert("RGB")

    nw, nh = rgb.size
    side = min(nw, nh)
    left = (nw - side) // 2
    top = (nh - side) // 2
    rgb = rgb.crop((left, top, left + side, top + side))
    if side != 1080:
        rgb = rgb.resize((1080, 1080), Image.LANCZOS)
    return rgb


# ---------------------------------------------------------------------------
# Step 3c: HuggingFace FLUX + Pollinations Backup (mehrere Versuche)
# ---------------------------------------------------------------------------
def generate_image_hf(prompt: str) -> Optional[Image.Image]:
    if not HUGGINGFACE_API_KEY:
        print("HF Fehler: HUGGINGFACE_API_KEY ist nicht gesetzt.")
        return None
    try:
        client = InferenceClient(provider="auto", api_key=HUGGINGFACE_API_KEY)
        image = client.text_to_image(prompt, model=FLUX_MODEL)
        if isinstance(image, Image.Image):
            print("HuggingFace FLUX erfolgreich.")
            return image
        print(f"HF Fehler: Unerwarteter Rückgabetyp {type(image)}")
        return None
    except Exception as e:
        print(f"HF Fehler: {e}")
        return None


def generate_image_pollinations_flux(prompt: str, seed: Optional[int] = None) -> Optional[Image.Image]:
    encoded = urllib.parse.quote(prompt[:1500], safe="")
    if seed is None:
        seed = random.randint(1, 9999999)
    url = (
        f"https://image.pollinations.ai/prompt/{encoded}"
        f"?width=1080&height=1080&model=flux&nologo=true&enhance=false&seed={seed}"
    )
    try:
        resp = requests.get(url, headers=BROWSER_HEADERS, timeout=90)
        if resp.status_code == 200 and resp.headers.get("content-type", "").startswith("image"):
            img = Image.open(io.BytesIO(resp.content)).convert("RGB")
            print(f"Pollinations FLUX Backup erfolgreich (seed={seed}).")
            return strip_pollinations_watermark(img)
        print(f"Pollinations FLUX Fehler: HTTP {resp.status_code}")
        return None
    except Exception as e:
        print(f"Pollinations FLUX Fehler: {e}")
        return None


# ---------------------------------------------------------------------------
# Step 3d: Echtes Amazon-Produktbild auf dunklen RGB-Desk komponieren
# ---------------------------------------------------------------------------
def _remove_white_background_floodfill(img: Image.Image) -> Image.Image:
    rgba = img.convert("RGBA")
    w, h = rgba.size
    pixels = rgba.load()
    visited = [[False] * w for _ in range(h)]
    q = deque()

    def is_bg(r, g, b):
        return r > 236 and g > 236 and b > 236

    for x in range(w):
        for y in (0, h - 1):
            r, g, b, a = pixels[x, y]
            if is_bg(r, g, b) and not visited[y][x]:
                visited[y][x] = True
                q.append((x, y))
    for y in range(h):
        for x in (0, w - 1):
            r, g, b, a = pixels[x, y]
            if is_bg(r, g, b) and not visited[y][x]:
                visited[y][x] = True
                q.append((x, y))

    while q:
        x, y = q.popleft()
        r, g, b, a = pixels[x, y]
        pixels[x, y] = (r, g, b, 0)
        for nx, ny in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
            if 0 <= nx < w and 0 <= ny < h and not visited[ny][nx]:
                nr, ng, nb, na = pixels[nx, ny]
                if is_bg(nr, ng, nb):
                    visited[ny][nx] = True
                    q.append((nx, ny))
    return rgba


def _make_dark_rgb_background(size: int = 1080) -> Image.Image:
    bg = Image.new("RGB", (size, size), (8, 10, 16))
    draw = ImageDraw.Draw(bg)
    for y in range(size):
        t = y / size
        draw.line(
            [(0, y), (size, y)],
            fill=(int(8 + 10 * t), int(10 + 12 * t), int(16 + 24 * t)),
        )

    glow = Image.new("RGB", (size, size), (0, 0, 0))
    gdraw = ImageDraw.Draw(glow)
    gdraw.ellipse((-300, -300, 400, 400), fill=(0, 140, 255))
    gdraw.ellipse((680, 580, 1380, 1280), fill=(170, 0, 255))
    gdraw.ellipse((350, -320, 950, 280), fill=(0, 255, 190))
    glow = glow.filter(ImageFilter.GaussianBlur(190))
    return Image.blend(bg, glow, alpha=0.30)


def composite_real_product_on_dark_desk(product_image_bytes: bytes) -> Optional[Image.Image]:
    try:
        prod = Image.open(io.BytesIO(product_image_bytes)).convert("RGB")
        w, h = prod.size

        max_dim = 820
        scale = min(max_dim / w, max_dim / h)
        if scale != 1:
            prod = prod.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.LANCZOS)

        prod_rgba = _remove_white_background_floodfill(prod)
        pw, ph = prod_rgba.size

        canvas = _make_dark_rgb_background(1080).convert("RGBA")
        px = (1080 - pw) // 2
        py = (1080 - ph) // 2

        shadow = Image.new("RGBA", (1080, 1080), (0, 0, 0, 0))
        sdraw = ImageDraw.Draw(shadow)
        sdraw.rounded_rectangle(
            (px + 30, py + ph - 40, px + pw - 30, py + ph + 50),
            radius=60,
            fill=(0, 0, 0, 200),
        )
        shadow = shadow.filter(ImageFilter.GaussianBlur(40))
        canvas = Image.alpha_composite(canvas, shadow)

        canvas.alpha_composite(prod_rgba, (px, py))

        vignette = Image.new("L", (1080, 1080), 0)
        vdraw = ImageDraw.Draw(vignette)
        vdraw.ellipse((-180, -180, 1260, 1260), fill=255)
        vignette = vignette.filter(ImageFilter.GaussianBlur(130))
        dark = Image.new("RGBA", (1080, 1080), (0, 0, 0, 80))
        canvas = Image.composite(canvas, Image.alpha_composite(canvas, dark), vignette)

        print("Echtes Amazon-Produktbild auf dunklen RGB-Desk komponiert.")
        return canvas.convert("RGB")
    except Exception as e:
        print(f"Composite Fehler: {e}")
        return None


# ---------------------------------------------------------------------------
# Step 3e: Strenger Pixabay-Fallback
# ---------------------------------------------------------------------------
def search_pixabay_product_strict(search_query: str) -> Optional[bytes]:
    if not PIXABAY_API_KEY:
        print("Pixabay Fehler: PIXABAY_API_KEY ist nicht gesetzt.")
        return None

    query = search_query.strip()
    if len(query.split()) < 2:
        query = f"{query} device"

    params = {
        "key": PIXABAY_API_KEY,
        "q": query,
        "image_type": "photo",
        "per_page": 10,
        "safesearch": "true",
    }
    try:
        resp = requests.get(PIXABAY_URL, params=params, headers=BROWSER_HEADERS, timeout=20)
        if resp.status_code != 200:
            print(f"Pixabay HTTP {resp.status_code}")
            return None
        hits = resp.json().get("hits", [])
        if not hits:
            return None

        query_words = [
            w.lower() for w in re.findall(r"[a-zA-Z0-9]+", search_query) if len(w) > 2
        ]

        for hit in hits:
            tags = (hit.get("tags") or "").lower()
            if any(
                bad in tags
                for bad in [
                    "woman", "man", "girl", "boy", "person", "people", "portrait",
                    "face", "model", "notebook", "pen", "pencil", "coffee", "cup",
                    "stationery", "paper", "office desk", "white background", "isolated",
                    "car", "vehicle", "electric vehicle", "charging station",
                    "monitor", "keyboard", "laptop screen", "silhouette", "anime", "lamp",
                ]
            ):
                continue
            if query_words and not any(qw in tags for qw in query_words):
                continue

            img_url = hit.get("largeImageURL") or hit.get("webformatURL")
            if not img_url:
                continue
            img_resp = requests.get(img_url, headers=BROWSER_HEADERS, timeout=20)
            if img_resp.status_code == 200:
                return img_resp.content
        print("Pixabay: Kein passendes Produktbild gefunden (Müll vermieden).")
        return None
    except Exception as e:
        print(f"Pixabay Fehler: {e}")
        return None


# ---------------------------------------------------------------------------
# Step 4: Instagram upload (unverändert)
# ---------------------------------------------------------------------------
def build_caption(product_name: str, features: list) -> str:
    feature_line = " | ".join(features[:2]) if features else ""
    base = (
        f"🔥 {product_name}\n"
        f"{feature_line}\n\n"
        f"Was meinst du – lohnt sich das Upgrade? 🤔\n"
        f"👉 Direktlink zum Produkt findest du jetzt in der Story!\n\n"
        f"#Anzeige #SmartHome #Gadgets #Gaming"
    )
    if len(base) > 320:
        base = (
            f"🔥 {product_name}\n"
            f"Was meinst du – lohnt sich das? 🤔\n"
            f"👉 Link in der Story!\n\n"
            f"#Anzeige #Gadgets"
        )
    return base[:320]


def upload_to_instagram(image_path: str, caption: str, amazon_link: str) -> bool:
    if not INSTAGRAM_SESSION_ID:
        print("ERROR: INSTAGRAM_SESSION_ID not set", file=sys.stderr)
        return False

    session_id = urllib.parse.unquote(INSTAGRAM_SESSION_ID.strip())
    cl = Client()
    try:
        cl.login_by_sessionid(session_id)
    except Exception as e:
        print(f"ERROR: Instagram login failed: {e}", file=sys.stderr)
        return False

    try:
        cl.photo_upload(image_path, caption)
        print("Feed post uploaded.")
    except Exception as e:
        print(f"ERROR: Feed upload failed: {e}", file=sys.stderr)
        return False

    try:
        cl.photo_upload_to_story(image_path, links=[StoryLink(webUri=amazon_link)])
        print("Story uploaded with link sticker.")
    except Exception as e:
        print(f"ERROR: Story upload failed: {e}", file=sys.stderr)
        return True

    return True


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main() -> int:
    missing = [
        n for n, v in [
            ("GEMINI_API_KEY", GEMINI_API_KEY),
            ("INSTAGRAM_SESSION_ID", INSTAGRAM_SESSION_ID),
            ("AMAZON_AFFILIATE_ID", AMAZON_AFFILIATE_ID),
        ] if not v
    ]
    if missing:
        print(f"ERROR: Missing required env vars: {', '.join(missing)}", file=sys.stderr)
        return 1

    client = genai.Client(api_key=GEMINI_API_KEY)

    # --- Step 1: Produkt finden ---
    try:
        product = discover_product(client)
    except Exception as e:
        print(f"ERROR: Product discovery failed: {e}", file=sys.stderr)
        return 1

    product_name = product.get("product_name", "Produkt")
    search_query = product.get("search_query", product_name)
    niche = product.get("niche", "Gaming-Zubehör")
    features = product.get("key_features", [])
    print(f"Product: {product_name} | Niche: {niche} | Query: {search_query}")

    # --- Step 2: Amazon ASIN + echtes Produktbild ---
    asin = find_amazon_asin(search_query)
    if asin:
        amazon_link = f"https://www.amazon.de/dp/{asin}?tag={AMAZON_AFFILIATE_ID}"
        print(f"ASIN found: {asin}")
        product_image_bytes = get_amazon_product_image(asin)
    else:
        encoded_query = urllib.parse.quote(search_query)
        amazon_link = f"https://www.amazon.de/s?k={encoded_query}&tag={AMAZON_AFFILIATE_ID}"
        print("No ASIN found; using search link.")
        product_image_bytes = None

    description = ""
    if product_image_bytes:
        description = describe_product_image(client, product_image_bytes)
        print(f"Vision description: {description[:160]}...")

    caption = build_caption(product_name, features)

    # --- Step 3: Bildgenerierung mit Caption/Bild-Gate ---
    final_image: Optional[Image.Image] = None

    # PRIORITÄT 1: Echtes Amazon-Produktbild auf dunklen RGB-Desk komponieren
    if product_image_bytes is not None:
        candidate = composite_real_product_on_dark_desk(product_image_bytes)
        if candidate is not None:
            if verify_image_matches_caption(client, candidate, caption, product_name, search_query):
                final_image = candidate
            else:
                print("Amazon-Composite hat Caption-Abgleich nicht bestanden -> verworfen.")

    # PRIORITÄT 2: HuggingFace FLUX
    if final_image is None:
        flux_prompt = build_visual_flux_prompt(
            client, product_name, search_query, niche, description
        )
        print(f"FLUX Prompt: {flux_prompt[:220]}...")
        candidate = generate_image_hf(flux_prompt)
        if candidate is not None and is_usable_product_image_local(candidate):
            if verify_image_matches_caption(client, candidate, caption, product_name, search_query):
                final_image = candidate
            else:
                print("HF-Bild hat Caption-Abgleich nicht bestanden -> verworfen.")
        elif candidate is not None:
            print("HF-Bild war lokal unbrauchbar -> verworfen.")

    # PRIORITÄT 3: Pollinations FLUX Backup mit bis zu 2 Versuchen
    if final_image is None:
        flux_prompt = build_visual_flux_prompt(
            client, product_name, search_query, niche, description
        )
        for attempt in range(1, 3):
            print(f"Versuche Pollinations FLUX Backup (Versuch {attempt}/2)...")
            candidate = generate_image_pollinations_flux(flux_prompt)
            if candidate is None:
                continue
            if not is_usable_product_image_local(candidate):
                print("Pollinations-Bild war lokal unbrauchbar -> verworfen.")
                continue
            if verify_image_matches_caption(client, candidate, caption, product_name, search_query):
                final_image = candidate
                break
            else:
                print(f"Pollinations-Bild Versuch {attempt} hat Caption-Abgleich nicht bestanden.")
                if attempt < 2:
                    # Prompt leicht umformulieren für zweiten Versuch
                    flux_prompt = "Ultra close-up macro studio photo focusing ONLY on " + flux_prompt

    # PRIORITÄT 4: Strenger Pixabay-Fallback
    if final_image is None:
        print("Versuche strengen Pixabay-Fallback...")
        pix_bytes = search_pixabay_product_strict(search_query)
        if pix_bytes is not None:
            candidate = Image.open(io.BytesIO(pix_bytes)).convert("RGB")
            if is_usable_product_image_local(candidate) and verify_image_matches_caption(
                client, candidate, caption, product_name, search_query
            ):
                final_image = candidate

    if final_image is None:
        print(
            "ERROR: Kein Bild hat den Gemini-Caption/Bild-Abgleich bestanden. "
            "Abbruch, damit kein unpassendes Bild gepostet wird.",
            file=sys.stderr,
        )
        return 1

    # --- Bild auf 1080x1080 zuschneiden und speichern ---
    image_path = Path("ghost_publisher_post.jpg")
    try:
        img = final_image.convert("RGB")
        w, h = img.size
        side = min(w, h)
        left = (w - side) // 2
        top = (h - side) // 2
        img = img.crop((left, top, left + side, top + side))
        if side != 1080:
            img = img.resize((1080, 1080), Image.LANCZOS)
        img.save(image_path, "JPEG", quality=92)
        print(f"Image saved: {image_path} ({img.size})")
    except Exception as e:
        print(f"ERROR: Image processing failed: {e}", file=sys.stderr)
        return 1

    # --- Step 4: Instagram Upload ---
    print(f"Caption ({len(caption)} chars): {caption}")
    success = upload_to_instagram(str(image_path), caption, amazon_link)
    return 0 if success else 1


if __name__ == "__main__":
    sys.exit(main())
