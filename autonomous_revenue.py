import os
import io
import json
import random
import urllib.parse
import urllib.request
from datetime import datetime
from PIL import Image
from duckduckgo_search import DDGS
from google import genai
from google.genai import types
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

    def generate_post_data(self):
        client = genai.Client(api_key=self.gemini_key)
        prompt = (
            f"Du bist ein deutscher Instagram-Creator für Gamer & Tech. Thema: '{self.current_niche}'. "
            "Wähle ein konkretes Amazon-Gadget (z. B. RGB Lightbar, Stream Deck, mechanische Tastatur, Smart Plug, Nanoleaf). "
            "Antworte NUR als JSON ohne Markdown:\n"
            '{"produktname": "Name", "suchbegriff_amazon": "suchbegriff", '
            '"bild_suche": "produktname gaming setup", '
            '"ki_bild_prompt": "Ultra realistic product photo of [product in english] on a dark modern gaming desk, RGB neon lighting, 8k, no text", '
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

    def make_square(self, path):
        img = Image.open(path).convert("RGB")
        w, h = img.size
        if w < 500 or h < 500:
            raise ValueError("Zu klein")
        m = min(w, h)
        img = img.crop(((w - m) / 2, (h - m) / 2, (w + m) / 2, (h + m) / 2))
        img = img.resize((1080, 1080), Image.Resampling.LANCZOS)
        img.save(path, quality=95)
        return path

    def get_image(self, search_term, ai_prompt):
        path = "post_image.jpg"
        headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/126.0.0.0"}

        try:
            print(f"Stufe 1: Suche Foto für '{search_term}'...")
            with DDGS() as ddgs:
                res = list(ddgs.images(keywords=search_term, region="de-de", size="Large", max_results=12))
            random.shuffle(res)
            for item in res:
                u = item.get("image", "")
                if not u or any(b in u.lower() for b in ["logo", "icon", "banner", "svg"]):
                    continue
                try:
                    req = urllib.request.Request(u, headers=headers)
                    with urllib.request.urlopen(req, timeout=12) as r, open(path, "wb") as f:
                        f.write(r.read())
                    print("Stufe 1 Erfolg: Echtes Produktfoto geladen!")
                    return self.make_square(path)
                except Exception:
                    continue
        except Exception as e:
            print(f"Stufe 1 Hinweis: {e}")

        print("Stufe 2: Erstelle KI-Setup-Foto...")
        client = genai.Client(api_key=self.gemini_key)
        for im in ["gemini-2.5-flash-image", "gemini-3.5-flash-image"]:
            try:
                r = client.models.generate_content(
                    model=im,
                    contents=ai_prompt,
                    config=types.GenerateContentConfig(response_modalities=["IMAGE"])
                )
                for p in r.candidates[0].content.parts:
                    if p.inline_data:
                        with open(path, "wb") as f:
                            f.write(p.inline_data.data)
                        print(f"Stufe 2 Erfolg: KI-Bild erstellt ({im})!")
                        return self.make_square(path)
            except Exception as e:
                print(f"Modell {im}: {e}")

        raise RuntimeError("Kein hochwertiges Bild verfügbar – Abbruch (kein Müll-Bild gepostet).")

    def run(self):
        print(f"--- Ghost Publisher Start ({datetime.now().strftime('%H:%M:%S')}) ---")
        data, caption, link = self.generate_post_data()
        print(f"Produkt: {data['produktname']}")
        img_path = self.get_image(data['bild_suche'], data['ki_bild_prompt'])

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
