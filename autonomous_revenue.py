#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Ghost Publisher - Autonomous Instagram Affiliate Bot
Runs on GitHub Actions (Ubuntu). Dependencies: instagrapi, google-genai, requests, Pillow, huggingface-hub.
"""

import io
import json
import os
import random
import re
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Optional, Tuple

import requests
from PIL import Image
from google import genai
from google.genai import types
from huggingface_hub import InferenceClient
from instagrapi import Client
from instagrapi.types import StoryLink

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

# Chrome-like headers to avoid 403 on Pixabay / Amazon
BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "de-DE,de;q=0.9,en;q=0.8",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
    "Upgrade-Insecure-Requests": "1",
}

# Ästhetische Pixabay-Suchbegriffe pro Nische (Fallback)
NICHE_PIXABAY_QUERIES = {
    "smart home": "smart home technology",
    "technik-gadgets": "technology gadgets desk",
    "gaming-zubehör": "gaming setup neon",
    "gaming-zubehoer": "rgb desk setup",
}


# ---------------------------------------------------------------------------
# Step 1: Product discovery via Gemini (UNVERÄNDERT)
# ---------------------------------------------------------------------------
def discover_product(client: genai.Client) -> dict:
    """Ask Gemini to pick a random product from the three niches."""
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
    data = json.loads(text)
    return data


# ---------------------------------------------------------------------------
# Step 2: Amazon ASIN + image analysis (UNVERÄNDERT)
# ---------------------------------------------------------------------------
def find_amazon_asin(search_query: str) -> Optional[str]:
    """Scrape amazon.de search results for the first ASIN. Returns None on failure."""
    try:
        url = "https://www.amazon.de/s"
        params = {"k": search_query}
        resp = requests.get(url, params=params, headers=BROWSER_HEADERS, timeout=20)
        if resp.status_code != 200:
            return None
        asins = re.findall(r"/dp/([A-Z0-9]{10})", resp.text)
        if asins:
            return asins[0]
        asins = re.findall(r'data-asin="([A-Z0-9]{10})"', resp.text)
        if asins:
            return asins[0]
        return None
    except Exception:
        return None


def get_amazon_product_image(asin: str) -> Optional[bytes]:
    """Fetch the main product image from the Amazon product page."""
    try:
        url = f"https://www.amazon.de/dp/{asin}"
        resp = requests.get(url, headers=BROWSER_HEADERS, timeout=20)
        if resp.status_code != 200:
            return None
        patterns = [
            r'"hiRes":"(https://[^"]+)"',
            r'"large":"(https://[^"]+)"',
            r'<img[^>]+id="landingImage"[^>]+src="(https://[^"]+)"',
        ]
        for pat in patterns:
            m = re.search(pat, resp.text)
            if m:
                img_url = m.group(1).replace("\\/", "/")
                img_resp = requests.get(img_url, headers=BROWSER_HEADERS, timeout=20)
                if img_resp.status_code == 200:
                    return img_resp.content
        return None
    except Exception:
        return None


def describe_product_image(client: genai.Client, image_bytes: bytes) -> str:
    """Use Gemini Vision to describe the product appearance in English."""
    try:
        image_part = types.Part.from_bytes(data=image_bytes, mime_type="image/jpeg")
        response = client.models.generate_content(
            model=GEMINI_MODEL,
            contents=[
                image_part,
                (
                    "Describe this product's appearance in extreme detail for an image "
                    "generation prompt. Focus on: shape, color, materials, surface finish, "
                    "size proportions, distinctive features, and any visible branding. "
                    "Write in English, 2-3 sentences, no marketing fluff."
                ),
            ],
        )
        return response.text.strip()
    except Exception:
        return ""


# ---------------------------------------------------------------------------
# Step 3: Image generation (HuggingFace SDK -> Pixabay fallback)
# ---------------------------------------------------------------------------
def build_flux_prompt_gemini(
    client: genai.Client,
    product_name: str,
    niche: str,
    vision_description: str,
) -> str:
    """Lass Gemini einen extrem detaillierten englischen FLUX.1-Prompt schreiben."""
    desc_block = (
        f"Verified visual description of the actual product: {vision_description}"
        if vision_description.strip()
        else "No reference image available; infer a realistic look from the product name."
    )
    instruction = (
        "You are an expert prompt engineer for the FLUX.1 image model. "
        "Write ONE single English image-generation prompt (max 90 words) for a photorealistic "
        "commercial product photo. Requirements:\n"
        f"- Product: {product_name}\n"
        f"- Niche: {niche}\n"
        f"- {desc_block}\n"
        "- Scene: the product placed centrally on a dark modern gaming desk or smart-home desk, "
        "matte black surface, subtle RGB accent lighting in the background, shallow depth of field, "
        "bokeh, dark moody atmosphere.\n"
        "- Lighting: soft studio key light, gentle rim light, realistic reflections.\n"
        "- Camera: 50mm lens, f/2.8, sharp focus on the product, 1:1 square composition.\n"
        "- Strictly NO text, NO logos, NO watermarks, NO people, NO hands, NO extra products.\n"
        "Return ONLY the prompt text, no quotes, no explanation."
    )
    try:
        response = client.models.generate_content(
            model=GEMINI_MODEL,
            contents=instruction,
            config=types.GenerateContentConfig(
                temperature=0.8,
                max_output_tokens=300,
            ),
        )
        prompt = response.text.strip().strip('"').strip("'")
        if prompt:
            return prompt
    except Exception as e:
        print(f"Gemini Prompt-Fehler: {e}")

    # Fallback-Prompt, falls Gemini nicht antwortet
    desc = vision_description.strip() or product_name
    return (
        f"Photorealistic commercial product photo of {desc}, placed centrally on a dark matte "
        f"gaming desk, subtle RGB accent lighting in the blurred background, shallow depth of field, "
        f"soft studio key light, gentle rim light, 50mm lens, f/2.8, sharp focus on the product, "
        f"1:1 square composition, no text, no logos, no watermarks, no people, no hands."
    )


def generate_image_hf(prompt: str) -> Optional[Image.Image]:
    """Nutze das offizielle huggingface_hub SDK mit FLUX.1-schnell."""
    if not HUGGINGFACE_API_KEY:
        print("HF Fehler: HUGGINGFACE_API_KEY ist nicht gesetzt.")
        return None
    try:
        client = InferenceClient(
            provider="auto",
            api_key=HUGGINGFACE_API_KEY,
        )
        image = client.text_to_image(prompt, model=FLUX_MODEL)
        if isinstance(image, Image.Image):
            return image
        print(f"HF Fehler: Unerwarteter Rückgabetyp {type(image)}")
        return None
    except Exception as e:
        print(f"HF Fehler: {e}")
        return None


def search_pixabay_image(niche: str) -> Optional[bytes]:
    """Ästhetischer Pixabay-Fallback nach Nische (keine weißen Stockfotos)."""
    if not PIXABAY_API_KEY:
        print("Pixabay Fehler: PIXABAY_API_KEY ist nicht gesetzt.")
        return None

    key = (niche or "").strip().lower()
    query = NICHE_PIXABAY_QUERIES.get(key, "gaming setup neon")
    print(f"Pixabay Fallback-Suche: '{query}'")

    params = {
        "key": PIXABAY_API_KEY,
        "q": query,
        "image_type": "photo",
        "per_page": 10,
        "safesearch": "true",
        "orientation": "horizontal",
    }
    try:
        resp = requests.get(
            PIXABAY_URL, params=params, headers=BROWSER_HEADERS, timeout=20
        )
        if resp.status_code != 200:
            print(f"Pixabay Fehler: HTTP {resp.status_code}")
            return None
        data = resp.json()
        hits = data.get("hits", [])
        if not hits:
            return None
        # Bevorzuge dunkle / ästhetische Treffer
        hits.sort(key=lambda h: h.get("likes", 0), reverse=True)
        for hit in hits:
            tags = (hit.get("tags") or "").lower()
            if any(bad in tags for bad in ["white background", "isolated", "car", "vehicle"]):
                continue
            img_url = hit.get("largeImageURL") or hit.get("webformatURL")
            if not img_url:
                continue
            img_resp = requests.get(img_url, headers=BROWSER_HEADERS, timeout=20)
            if img_resp.status_code == 200:
                return img_resp.content
        return None
    except Exception as e:
        print(f"Pixabay Fehler: {e}")
        return None


# ---------------------------------------------------------------------------
# Step 4: Instagram upload (UNVERÄNDERT)
# ---------------------------------------------------------------------------
def build_caption(product_name: str, features: list) -> str:
    """Build a German caption under 320 chars with emojis, CTA, hashtags."""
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


def upload_to_instagram(
    image_path: str,
    caption: str,
    amazon_link: str,
) -> bool:
    """Login via sessionid and post feed + story with link sticker."""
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
        cl.photo_upload_to_story(
            image_path,
            links=[StoryLink(webUri=amazon_link)],
        )
        print("Story uploaded with link sticker.")
    except Exception as e:
        print(f"ERROR: Story upload failed: {e}", file=sys.stderr)
        return True

    return True


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main() -> int:
    missing = []
    for name, val in [
        ("GEMINI_API_KEY", GEMINI_API_KEY),
        ("INSTAGRAM_SESSION_ID", INSTAGRAM_SESSION_ID),
        ("AMAZON_AFFILIATE_ID", AMAZON_AFFILIATE_ID),
    ]:
        if not val:
            missing.append(name)
    if missing:
        print(f"ERROR: Missing required env vars: {', '.join(missing)}", file=sys.stderr)
        return 1

    client = genai.Client(api_key=GEMINI_API_KEY)

    # --- Step 1: Discover product ---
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

    # --- Step 2: Amazon ASIN + image analysis ---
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
        print(f"Vision description: {description[:120]}...")

    # --- Step 3: Image generation ---
    flux_prompt = build_flux_prompt_gemini(client, product_name, niche, description)
    print(f"FLUX Prompt: {flux_prompt[:200]}...")

    image_bytes: Optional[bytes] = None
    hf_image = generate_image_hf(flux_prompt)
    if hf_image is not None:
        buf = io.BytesIO()
        hf_image.convert("RGB").save(buf, format="JPEG", quality=92)
        image_bytes = buf.getvalue()
        print("HuggingFace FLUX image generated.")
    else:
        print("HuggingFace failed; trying Pixabay fallback...")
        image_bytes = search_pixabay_image(niche)

    if image_bytes is None:
        print(
            "ERROR: No suitable image could be generated or found. Aborting to avoid bad post.",
            file=sys.stderr,
        )
        return 1

    # Save image as JPEG (1080x1080 center crop)
    image_path = Path("ghost_publisher_post.jpg")
    try:
        img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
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

    # --- Step 4: Instagram upload ---
    caption = build_caption(product_name, features)
    print(f"Caption ({len(caption)} chars): {caption}")

    success = upload_to_instagram(str(image_path), caption, amazon_link)
    return 0 if success else 1


if __name__ == "__main__":
    sys.exit(main())
