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
        self.niches = [
            "Smart Home Beleuchtung, Sensoren & Automation",
            "Coole Technik-Gadgets für den Schreibtisch & Alltag",
            "Gaming-Zubehör, Streaming-Gear & Setup-Upgrades"
        ]
        self.gemini_key = os.environ.get("GEMINI_API_KEY")
        self.session_id = os.environ.get("INSTAGRAM_SESSION_ID")
        self.amazon_id = os.environ.get("AMAZON_AFFILIATE_ID", "dein-tag-21").strip()
        self.hf_key = os.environ.get("HUGGINGFACE_API_KEY")
        self.pixabay_key = os.environ.get("PIXABAY_API_KEY")

    def invent_product_and_search(self):
        """1. Gemini wählt jedes Mal ein neues Produkt aus deinen Nischen"""
        client = genai.Client(api_key=self.gemini_key)
        niche = random.choice(self.niches)
        idea_prompt = (
            f"Wähle EIN konkretes, echtes Elektronik- oder Gaming-Produkt aus der Nische '{niche}', "
            "das es auf Amazon zu kaufen gibt (immer abwechslungsreich, nicht immer dasselbe). "
            "Antworte NUR als JSON ohne Markdown:\n"
            '{"suchbegriff_de": "Amazon Suchbegriff auf Deutsch (z.B. Vertikale Gaming Maus)", '
            '"produkt_en": "Exact English product name for photo search (z.B. vertical gaming mouse)"}'
        )
        res = client.models.generate_content(model="gemini-3.5-flash-lite", contents=idea_prompt)
        idea = json.loads(res.text.strip().replace("```json", "").replace("```", "").strip())

        keyword = idea["suchbegriff_de"]
        en_term = idea["produkt_en"]
        q = urllib.parse.quote_plus(keyword)
        search_url = "https://" + "www." + "amazon.de" + "/s?k=" + q
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/126.0.0.0 Safari/537.36",
            "Accept-Language": "de-DE,de;q=0.9"
        }
        try:
            r = requests.get(search_url, headers=headers, timeout=15)
            asins = re.findall(r'data-asin="(B0[A-Z0-9]{8})"', r.text)
            imgs = re.findall(r'src="(https://m\.media-amazon\.com/images/I/[^"]+\.jpg)"', r.text)
            if asins and imgs:
                link = "https://" + "www." + "amazon.de" + "/dp/" + asins[0] + "?tag=" + self.amazon_id
                img_bytes = requests.get(imgs[0], headers=headers, timeout=15).content
                return keyword, en_term, link, img_bytes
        except Exception as e:
            print(f"Amazon Hinweis: {e}")

        return keyword, en_term, "https://" + "www." + "amazon.de" + "/s?k=" + q + "&tag=" + self.amazon_id, None

    def analyze_and_write(self, keyword, en_term, amazon_img_bytes):
        """2. Gemini schaut sich das Amazon-Bild an & schreibt Prompt + Instagram-Post"""
        client = genai.Client(api_key=self.gemini_key)
        prompt = (
            f"Du bist ein deutscher Instagram-Creator für Gamer & Tech. Produkt: '{keyword}' ({en_term}). "
            "Beschreibe exakt dieses Produkt als alleiniges Hauptmotiv auf einem dunklen modernen Schreibtisch/Setup. "
            "Antworte NUR als JSON ohne Markdown:\n"
            '{"produktname": "Passender deutscher Produktname", '
            f'"flux_prompt": "Close-up studio product photography of ONLY a {en_term}, single hero product centered on a sleek dark matte desk, subtle RGB rim lighting, 85mm lens, sharp focus, 8k, no text, no watermark", '
            '"caption": "Packender Instagram-Post auf Deutsch mit Emojis & Frage an die Community, OHNE Hashtags/Links, max 320 Zeichen"}'
        )

        contents = [prompt]
        if amazon_img_bytes:
            contents.append(types.Part.from_bytes(data=amazon_img_bytes, mime_type="image/jpeg"))

        response = client.models.generate_content(model="gemini-3.5-flash-lite", contents=contents)
        data = json.loads(response.text.strip().replace("```json", "").replace("```", "").strip())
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

    def generate_image(self, flux_prompt, en_term):
        if self.hf_key:
            headers = {"Authorization": f"Bearer {self.hf_key.strip()}", "Content-Type": "application/json"}
            for model in ["black-forest-labs/FLUX.1-schnell", "stabilityai/stable-diffusion-xl-base-1.0"]:
                try:
                    print(f"Generiere 1:1 Produktfoto mit {model}...")
                    url = "https://" + "router.huggingface.co" + "/hf-inference/models/" + model
                    r = requests.post(url, headers=headers, json={"inputs": flux_prompt}, timeout=45)
                    if r.status_code == 200 and r.headers.get("content-type", "").startswith("image/"):
                        print(f"ERFOLG: Exaktes KI-Bild mit {model} erstellt!")
                        return self.save_square(r.content)
                except Exception as e:
                    print(f"HF Hinweis: {e}")

        if self.pixabay_key:
            print(f"Suche Produktfoto auf Pixabay für: '{en_term}'...")
            q = urllib.parse.quote_plus(en_term)
            url = "https://" + "pixabay.com" + "/api/?key=" + self.pixabay_key.strip() + "&q=" + q + "&image_type=photo&per_page=15"
            hits = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=15).json().get("hits", [])
            if hits:
                img_r = requests.get(random.choice(hits)["largeImageURL"], headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
                return self.save_square(img_r.content)

        raise RuntimeError("Kein passendes Bild gefunden – Abbruch.")

    def run(self):
        print(f"--- Ghost Publisher Start ({datetime.now().strftime('%H:%M:%S')}) ---")
        keyword, en_term, amazon_link, amazon_img = self.invent_product_and_search()
        data, caption = self.analyze_and_write(keyword, en_term, amazon_img)
        print(f"Produkt: {data['produktname']} | Link: {amazon_link}")

        img_path = self.generate_image(data['flux_prompt'], en_term)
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
