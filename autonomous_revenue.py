import os
import io
import re
import json
import random
import urllib.parse
import requests
from datetime import datetime
from PIL import Image
from google import genai
from google.genai import types
from instagrapi import Client
from instagrapi.types import StoryLink

class GhostPublisher:
    def __init__(self):
        self.search_queries = [
            "Govee RGBIC Lightbar Gaming",
            "Elgato Stream Deck",
            "Mechanische Gaming Tastatur RGB",
            "Nanoleaf LED Wandpaneele",
            "Gaming Headset Staender RGB",
            "Smart Home LED Streifen WLAN",
            "Monitor Lightbar Schreibtischlampe"
        ]
        self.gemini_key = os.environ.get("GEMINI_API_KEY")
        self.session_id = os.environ.get("INSTAGRAM_SESSION_ID")
        self.amazon_id = os.environ.get("AMAZON_AFFILIATE_ID", "dein-tag-21").strip()
        self.hf_key = os.environ.get("HUGGINGFACE_API_KEY")
        self.pixabay_key = os.environ.get("PIXABAY_API_KEY")

    def fetch_amazon_product(self):
        """Sucht ein echtes Amazon-Produkt inkl. ASIN und Vorschaubild"""
        keyword = random.choice(self.search_queries)
        q = urllib.parse.quote_plus(keyword)
        search_url = "https://" + "www." + "amazon.de" + "/s?k=" + q
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
            "Accept-Language": "de-DE,de;q=0.9"
        }
        try:
            print(f"Suche echtes Produkt auf Amazon für: '{keyword}'...")
            r = requests.get(search_url, headers=headers, timeout=15)
            html = r.text
            # Extrahiert ASIN und Produktbild-URL aus den Suchergebnissen
            asins = re.findall(r'data-asin="(B0[A-Z0-9]{8})"', html)
            imgs = re.findall(r'src="(https://m\.media-amazon\.com/images/I/[^"]+\.jpg)"', html)
            if asins and imgs:
                asin = asins[0]
                img_url = imgs[0]
                product_link = "https://" + "www." + "amazon.de" + "/dp/" + asin + "?tag=" + self.amazon_id
                img_bytes = requests.get(img_url, headers=headers, timeout=15).content
                print(f"Amazon-Produkt gefunden (ASIN: {asin}) + Vorlagenbild geladen!")
                return keyword, product_link, img_bytes
        except Exception as e:
            print(f"Amazon-Abruf Hinweis ({e}), nutze Such-Fallback...")

        fallback_link = "https://" + "www." + "amazon.de" + "/s?k=" + q + "&tag=" + self.amazon_id
        return keyword, fallback_link, None

    def analyze_and_write(self, keyword, amazon_img_bytes):
        """Gemini schaut sich das Amazon-Bild an, baut den FLUX-Prompt und schreibt den Post"""
        client = genai.Client(api_key=self.gemini_key)
        prompt = (
            f"Du bist ein deutscher Instagram-Creator für Gamer & Tech. Das Produkt-Thema ist: '{keyword}'. "
            "Falls ein Produktbild angehängt ist, beschreibe exakt das Aussehen, die Form, Farbe und Beleuchtung dieses Produkts "
            "für einen fotorealistischen Bildgenerator (FLUX.1) in einer modernen dunklen Gaming-/Smart-Home-Schreibtisch-Umgebung. "
            "Antworte NUR als JSON ohne Markdown:\n"
            '{"produktname": "Kurzer passender Produktname auf Deutsch", '
            '"flux_prompt": "Ultra realistic commercial product photography of [exact visual description of the product in english] placed on a sleek dark gaming desk, subtle RGB ambient glow, 85mm lens, sharp focus, 8k, no text, no watermark", '
            '"caption": "Packender Instagram-Post auf Deutsch mit Emojis & Frage an die Community, OHNE Hashtags/Links, max 320 Zeichen"}'
        )

        contents = [prompt]
        if amazon_img_bytes:
            contents.append(types.Part.from_bytes(data=amazon_img_bytes, mime_type="image/jpeg"))

        response = None
        for m in ["gemini-3.5-flash-lite", "gemini-3.6-flash", "gemini-4-hydrogen"]:
            try:
                response = client.models.generate_content(model=m, contents=contents)
                if response and response.text:
                    print(f"Gemini Vision Analyse & Text erfolgreich ({m})!")
                    break
            except Exception:
                pass

        raw = response.text.strip().replace("```json", "").replace("```", "").strip()
        data = json.loads(raw)
        caption = (
            f"{data['caption']}\n\n"
            f"🎮 Setup-Tipp: {data['produktname']}\n"
            f"📲 Direktlink zum Produkt findest du jetzt in der Story!\n\n"
            f"#Anzeige #GamingSetup #SmartHome #TechGadgets #DeskSetup #GamerLife"
        )
        return data, caption

    def save_square(self, img_bytes, path="post_image.jpg"):
        img = Image.open(io.BytesIO(img_bytes)).convert("RGB")
        w, h = img.size
        m = min(w, h)
        img = img.crop(((w - m) / 2, (h - m) / 2, (w + m) / 2, (h + m) / 2))
        img = img.resize((1080, 1080), Image.Resampling.LANCZOS)
        img.save(path, quality=95)
        return path

    def generate_image(self, flux_prompt):
        if self.hf_key:
            headers = {
                "Authorization": f"Bearer {self.hf_key.strip()}",
                "Content-Type": "application/json"
            }
            for model in ["black-forest-labs/FLUX.1-schnell", "black-forest-labs/FLUX.1-dev"]:
                try:
                    print(f"Generiere neues Setup-Bild nach Amazon-Vorlage ({model})...")
                    url = "https://" + "router.huggingface.co" + "/hf-inference/models/" + model
                    r = requests.post(url, headers=headers, json={"inputs": flux_prompt}, timeout=45)
                    if r.status_code == 200 and r.headers.get("content-type", "").startswith("image/"):
                        print("ERFOLG: Eigenes KI-Produktbild erstellt!")
                        return self.save_square(r.content)
                except Exception as e:
                    print(f"HuggingFace Hinweis: {e}")

        if self.pixabay_key:
            print("Nutze Pixabay-Backup...")
            url = "https://" + "pixabay.com" + "/api/?key=" + self.pixabay_key.strip() + "&q=gaming+setup+rgb&image_type=photo&per_page=20"
            hits = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=15).json().get("hits", [])
            if hits:
                img_r = requests.get(random.choice(hits)["largeImageURL"], headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
                return self.save_square(img_r.content)

        raise RuntimeError("Kein Bild generiert.")

    def run(self):
        print(f"--- Ghost Publisher Start ({datetime.now().strftime('%H:%M:%S')}) ---")
        keyword, amazon_link, amazon_img = self.fetch_amazon_product()
        data, caption = self.analyze_and_write(keyword, amazon_img)
        print(f"Produkt: {data['produktname']} | Link: {amazon_link}")

        img_path = self.generate_image(data['flux_prompt'])
        clean_sess = urllib.parse.unquote(self.session_id.strip()).replace("sessionid=", "")
        cl = Client()
        cl.delay_range = [2, 5]
        cl.login_by_sessionid(clean_sess)
        media = cl.photo_upload(img_path, caption)
        print(f"Feed-Post online! ID: {media.pk}")
        try:
            cl.photo_upload_to_story(img_path, links=[StoryLink(webUri=amazon_link)])
            print("Story mit direktem Amazon-Produktlink online!")
        except Exception as e:
            print(f"Story Hinweis: {e}")

if __name__ == "__main__":
    GhostPublisher().run()
