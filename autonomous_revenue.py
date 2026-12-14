#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Ghost Publisher - Autonomous Instagram Affiliate Bot
Runs on GitHub Actions (Ubuntu). Dependencies: instagrapi, google-genai, requests, Pillow.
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
HF_FLUX_URL = "https://router.huggingface.co/hf-inference/models/black-forest-labs/FLUX.1-schnell"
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

# ---------------------------------------------------------------------------
# Step 1: Product discovery via Gemini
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
    # Strip possible markdown fences
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    data = json.loads(text)
    return data


# ---------------------------------------------------------------------------
# Step 2: Amazon ASIN + image analysis
# ---------------------------------------------------------------------------
def find_amazon_asin(search_query: str) -> Optional[str]:
    """Scrape amazon.de search results for the first ASIN. Returns None on failure."""
    try:
        url = "https://www.amazon.de/s"
        params = {"k": search_query}
        resp = requests.get(url, params=params, headers=BROWSER_HEADERS, timeout=20)
        if resp.status_code != 200:
            return None
        # ASIN patterns in search result HTML
        asins = re.findall(r"/dp/([A-Z0-9]{10})", resp.text)
        if asins:
            return asins[0]
        # Fallback: data-asin attribute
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
        # Look for hiRes image URL in the page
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
# Step 3: Image generation (HuggingFace -> Pixabay fallback)
# ---------------------------------------------------------------------------
def generate_image_hf(prompt: str) -> Optional[bytes]:
    """Call HuggingFace FLUX.1-schnell router endpoint."""
    if not HUGGINGFACE_API_KEY:
        return None
    headers = {
        "Authorization": f"Bearer {HUGGINGFACE_API_KEY}",
        "Content-Type": "application/json",
    }
    payload = {
        "inputs": prompt,
        "parameters": {
            "width": 1080,
            "height": 1080,
            "num_inference_steps": 4,
            "guidance_scale": 3.5,
        },
    }
    try:
        resp = requests.post(HF_FLUX_URL, headers=headers, json=payload, timeout=120)
        if resp.status_code == 200 and resp.headers.get("content-type", "").startswith("image"):
            return resp.content
        # Some HF responses return JSON error even on 200
        if resp.status_code == 200:
            try:
                err = resp.json()
                if "error" in err:
                    return None
            except Exception:
                pass
        return None
    except Exception:
        return None


def search_pixabay_image(search_query: str) -> Optional[bytes]:
    """Search Pixabay with strict validation to avoid unrelated images."""
    if not PIXABAY_API_KEY:
        return None
    # Use a very specific query; if too generic, append "product"
    query = search_query.strip()
    if len(query.split()) < 2:
        query = f"{query} product"
    params = {
        "key": PIXABAY_API_KEY,
        "q": query,
        "image_type": "photo",
        "per_page": 5,
        "safesearch": "true",
        "orientation": "horizontal",
    }
    try:
        resp = requests.get(
            PIXABAY_URL, params=params, headers=BROWSER_HEADERS, timeout=20
        )
        if resp.status_code != 200:
            return None
        data = resp.json()
        hits = data.get("hits", [])
        if not hits:
            return None
        # Pick the first hit that has a reasonable size and is not obviously a car/charging station
        for hit in hits:
            tags = (hit.get("tags") or "").lower()
            # Reject obviously wrong categories for consumer electronics
            if any(bad in tags for bad in ["car", "vehicle", "auto", "electric vehicle", "charging station"]):
                continue
            img_url = hit.get("webformatURL") or hit.get("largeImageURL")
            if not img_url:
                continue
            img_resp = requests.get(img_url, headers=BROWSER_HEADERS, timeout=20)
            if img_resp.status_code == 200:
                return img_resp.content
        return None
    except Exception:
        return None


def build_hf_prompt(description: str, product_name: str) -> str:
    """Build an extremely precise prompt for FLUX."""
    desc = description.strip() if description.strip() else product_name
    return (
        f"Photorealistic product photography of {desc}. "
        f"The object is placed centrally on a dark matte gaming desk. "
        f"Background: blurred dark gaming setup with subtle RGB accent lighting. "
        f"Lighting: soft studio key light from top-left, gentle rim light. "
        f"Camera: 50mm lens, f/2.8, shallow depth of field, sharp focus on the product. "
        f"Style: clean commercial product shot, high detail, realistic materials, "
        f"no text overlays, no watermarks, no people, no hands. "
        f"The product must be the only main subject."
    )


# ---------------------------------------------------------------------------
# Step 4: Instagram upload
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

    # Clean URL-encoded session ID
    session_id = urllib.parse.unquote(INSTAGRAM_SESSION_ID.strip())

    cl = Client()
    try:
        cl.login_by_sessionid(session_id)
    except Exception as e:
        print(f"ERROR: Instagram login failed: {e}", file=sys.stderr)
        return False

    # Feed post
    try:
        cl.photo_upload(image_path, caption)
        print("Feed post uploaded.")
    except Exception as e:
        print(f"ERROR: Feed upload failed: {e}", file=sys.stderr)
        return False

    # Story with link sticker
    try:
        cl.photo_upload_to_story(
            image_path,
            links=[StoryLink(webUri=amazon_link)],
        )
        print("Story uploaded with link sticker.")
    except Exception as e:
        print(f"ERROR: Story upload failed: {e}", file=sys.stderr)
        # Feed already succeeded; don't fail entire run
        return True

    return True


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main() -> int:
    # Validate essential secrets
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
    features = product.get("key_features", [])
    print(f"Product: {product_name} | Query: {search_query}")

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
    hf_prompt = build_hf_prompt(description, product_name)
    image_bytes = generate_image_hf(hf_prompt)

    if image_bytes is None:
        print("HuggingFace failed; trying Pixabay fallback...")
        # Use a very specific English search term
        pixabay_query = f"{search_query} product"
        image_bytes = search_pixabay_image(pixabay_query)

    if image_bytes is None:
        print("ERROR: No suitable image could be generated or found. Aborting to avoid bad post.", file=sys.stderr)
        return 1

    # Save image as JPEG
    image_path = Path("ghost_publisher_post.jpg")
    try:
        img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
        # Ensure 1080x1080 square (crop center if needed)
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
