import os
import json
import random
import urllib.parse
import requests
from datetime import datetime
from PIL import Image
from google import genai
from instagrapi import Client
from instagrapi.types import StoryLink

class GhostPublisher:
    def __init__(self):
        self.niches = [
            "Smart Home Beleuchtung & Automation",
            "Coole Technik-Gadgets für den Schreibtisch",
            "Gaming-Zubehör & Setup-Upgrades für Gamer"
        ]
        self.current_niche = random.choice(self.niches)
        self.gemini_key = os.environ.get("GEMINI_API_KEY")
        self.session_id = os.environ.get("INSTAGRAM_SESSION_ID")
        self.amazon_id = os.environ.get("AMAZON_AFFILIATE_ID", "dein-tag-21")
        self.pixabay_key = os.environ.get("PIXABAY_API_KEY")

    def generate_post_data(self):
        client = genai.Client(api_key=self.gemini_key)
        prompt = (
            f"Du bist ein deutscher Instagram-Creator für Gamer & Tech. Thema: '{self.current_niche}'. "
            "Wähle ein konkretes Amazon-Gadget (z. B. RGB Lightbar, Stream Deck, mechanische Tastatur, Smart Plug, Nanoleaf). "
            "Antworte NUR als JSON ohne Markdown:\n"
            '{"produktname": "Name", "suchbegriff_amazon": "suchbegriff", '
            '"pixabay_suche": "2 simple english words like gaming setup or keyboard neon", '
            '"caption": "Packender Instagram-Post auf Deutsch mit Emojis & Frage an die Community, OHNE Hashtags/Links, max 320 Zeichen"}'
        )

        response = None
        for m in ["gemini-3.5-flash-lite", "gemini-3.6-flash", "gemini-4-hydrogen"]:
            try:
                response = client.models.generate_content(model=m, contents=prompt)
                if response and response.text:
                    break
            except Exception:
                pass

        raw = response.text.strip().replace("```json", "").replace("```", "").strip()
        data = json.loads(raw)
        q = urllib.parse.quote_plus(data['suchbegriff_amazon'])
        link = "https://" + "www." + "amazon.de" + "/s?k=" + q + "&tag=" + self.amazon_id.strip()
        caption = (
            f"{data['caption']}\n\n"
            f"🎮 Setup-Tipp: {data['produktname']}\n"
            f"📲 Direktlink zum Produkt findest du jetzt in der Story!\n\n"
            f"#Anzeige #GamingSetup #SmartHome #TechGadgets #DeskSetup #GamerLife"
        )
        return data, caption, link

    def get_pixabay_photo(self, search_term):
        if not self.pixabay_key:
            raise ValueError("PIXABAY_API_KEY fehlt in den GitHub Secrets!")
        path = "post_image.jpg"
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
            "Accept": "application/json"
        }

        def query_pixabay(term):
            q = urllib.parse.quote_plus(term)
            url = (
                "https://" + "pixabay.com" + "/api/?key=" + self.pixabay_key.strip()
                + "&q=" + q + "&image_type=photo&orientation=horizontal&min_width=1000&per_page=20"
            )
            r = requests.get(url, headers=headers, timeout=15)
            r.raise_for_status()
            return r.json().get("hits", [])

        hits = query_pixabay(search_term)
        if not hits:
            hits = query_pixabay("gaming computer neon")
        if not hits:
            hits = query_pixabay("computer keyboard")
        if not hits:
            raise RuntimeError("Keine Pixabay-Fotos gefunden.")

        photo_url = random.choice(hits)["largeImageURL"]
        img_resp = requests.get(photo_url, headers={"User-Agent": headers["User-Agent"]}, timeout=15)
        img_resp.raise_for_status()
        with open(path, "wb") as f:
            f.write(img_resp.content)

        img = Image.open(path).convert("RGB")
        w, h = img.size
        m = min(w, h)
        img = img.crop(((w - m) / 2, (h - m) / 2, (w + m) / 2, (h + m) / 2))
        img = img.resize((1080, 1080), Image.Resampling.LANCZOS)
        img.save(path, quality=95)
        print(f"Profi-Foto von Pixabay geladen ({search_term})!")
        return path

    def run(self):
        print(f"--- Ghost Publisher Start ({datetime.now().strftime('%H:%M:%S')}) ---")
        data, caption, link = self.generate_post_data()
        print(f"Produkt: {data['produktname']}")
        img_path = self.get_pixabay_photo(data.get('pixabay_suche', 'gaming setup'))

        clean_sess = urllib.parse.unquote(self.session_id.strip()).replace("sessionid=", "")
        cl = Client()
        cl.delay_range = [2, 5]
        cl.login_by_sessionid(clean_sess)
        media = cl.photo_upload(img_path, caption)
        print(f"Feed-Post online! ID: {media.pk}")
        try:
            cl.photo_upload_to_story(img_path, links=[StoryLink(webUri=link)])
            print("Story mit klickbarem Link online!")
        except Exception as e:
            print(f"Story Hinweis: {e}")

if __name__ == "__main__":
    GhostPublisher().run()
