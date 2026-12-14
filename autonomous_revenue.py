import os
import json
import random
import urllib.parse
import urllib.request
from datetime import datetime
from PIL import Image, ImageDraw, ImageFont
from google import genai
from instagrapi import Client
from instagrapi.types import StoryLink

def load_config():
    try:
        with open('config.json', 'r', encoding='utf-8') as f:
            return json.load(f)
    except FileNotFoundError:
        return {
            "status": "active",
            "niches": [
                "Smart Home Beleuchtung & Automation",
                "Coole Technik-Gadgets für den Schreibtisch",
                "Gaming-Zubehör & Setup-Upgrades für Gamer"
            ]
        }

class GhostPublisher:
    def __init__(self):
        self.config = load_config()
        self.niches = self.config.get("niches", [
            "Smart Home Beleuchtung & Automation",
            "Coole Technik-Gadgets für den Schreibtisch",
            "Gaming-Zubehör & Setup-Upgrades für Gamer"
        ])
        self.current_niche = random.choice(self.niches)
        
        self.gemini_key = os.environ.get("GEMINI_API_KEY")
        self.session_id = os.environ.get("INSTAGRAM_SESSION_ID")
        self.amazon_id = os.environ.get("AMAZON_AFFILIATE_ID", "dein-tag-21")

    def generate_post_data(self):
        if not self.gemini_key:
            raise ValueError("GEMINI_API_KEY fehlt in den GitHub Secrets!")

        client = genai.Client(api_key=self.gemini_key)
        prompt = (
            f"Du bist ein erfolgreicher deutscher Instagram-Creator für Gamer und Technik-Fans. "
            f"Dein aktuelles Thema für diesen Post ist: '{self.current_niche}'. "
            "Wähle ein konkretes, gefragtes Produkt oder Gadget aus diesem Bereich, das auf Amazon beliebt ist "
            "(z. B. RGB-Lightbars, mechanische Tastaturen, Stream-Decks, Smart-Plugs, Headset-Ständer, Kabelmanagement, Mini-LED-Panels). "
            "Antworte AUSSCHLIESSLICH im folgenden JSON-Format ohne Markdown-Codeblöcke:\n"
            '{"produktname": "Name des Produkts", '
            '"suchbegriff_amazon": "kurzer suchbegriff", '
            '"subreddit": "battlestations oder MechanicalKeyboards oder smarthome oder DeskSetup", '
            '"caption": "Packender Instagram-Post auf Deutsch im lockeren Gamer/Tech-Stil mit passenden Emojis und Frage an die Community, OHNE Hashtags und OHNE Links im Text, max. 320 Zeichen"}'
        )

        models_to_try = [
            "gemini-3.5-flash-lite",
            "gemini-3.6-flash",
            "gemini-4-hydrogen"
        ]
        
        response = None
        last_error = None
        for model_name in models_to_try:
            try:
                response = client.models.generate_content(
                    model=model_name,
                    contents=prompt
                )
                if response and response.text:
                    break
            except Exception as e:
                last_error = e

        if not response or not response.text:
            raise RuntimeError(f"Gemini Fehler: {last_error}")
        
        raw_text = response.text.strip().replace("```json", "").replace("```", "").strip()
        data = json.loads(raw_text)
        
        # Sauberer Amazon-Link für den Story-Sticker
        query_encoded = urllib.parse.quote_plus(data['suchbegriff_amazon'])
        amazon_link = "".join([
            "https://", "www.", "amazon.de",
            "/s?k=",
            query_encoded,
            "&tag=",
            self.amazon_id.strip()
        ])
        
        # Cleanes Feed-Posting mit Hinweis auf die Story
        full_caption = (
            f"{data['caption']}\n\n"
            f"🎮 Setup-Tipp: {data['produktname']}\n"
            f"📲 Direktlink zum Produkt findest du jetzt in der Story!\n\n"
            f"#Anzeige #GamingSetup #SmartHome #TechGadgets #DeskSetup #GamerLife"
        )
        return data, full_caption, amazon_link

    def get_real_photo(self, subreddit_choice, product_name):
        """Lädt echte hochauflösende Setup-Fotos aus Tech/Gaming-Communities (ohne API-Key)"""
        image_path = "post_image.jpg"
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
        }
        
        # Sauberen Subreddit-Namen wählen
        allowed_subs = ["battlestations", "DeskSetup", "MechanicalKeyboards", "smarthome", "setups"]
        sub = subreddit_choice.strip().replace("r/", "").split()[0]
        if sub not in allowed_subs:
            sub = random.choice(allowed_subs)

        try:
            api_url = "".join([
                "https://", "www.", "reddit.com",
                "/r/", sub, "/hot.json?limit=35"
            ])
            print(f"Suche echtes Setup-Foto in r/{sub}...")
            req = urllib.request.Request(api_url, headers=headers)
            with urllib.request.urlopen(req, timeout=15) as resp:
                res = json.loads(resp.read().decode("utf-8"))

            posts = res.get("data", {}).get("children", [])
            valid_urls = []
            for post in posts:
                p_data = post.get("data", {})
                url = p_data.get("url", "")
                if not p_data.get("over_18") and url.lower().endswith((".jpg", ".jpeg", ".png")):
                    valid_urls.append(url)

            if valid_urls:
                photo_url = random.choice(valid_urls)
                print(f"Lade Foto herunter: {photo_url}")
                img_req = urllib.request.Request(photo_url, headers=headers)
                with urllib.request.urlopen(img_req, timeout=20) as img_resp, open(image_path, "wb") as f:
                    f.write(img_resp.read())

                img = Image.open(image_path).convert("RGB")
                width, height = img.size
                min_dim = min(width, height)
                left = (width - min_dim) / 2
                top = (height - min_dim) / 2
                img = img.crop((left, top, left + min_dim, top + min_dim))
                img = img.resize((1080, 1080), Image.Resampling.LANCZOS)
                img.save(image_path, quality=95)
                print("Echtes High-End Setup-Foto erfolgreich vorbereitet!")
                return image_path
        except Exception as e:
            print(f"Community-Foto Hinweis ({e}), nutze Backup-Grafik...")

        # Notfall-Backup
        img = Image.new('RGB', (1080, 1080), color=(15, 18, 28))
        draw = ImageDraw.Draw(img)
        draw.rectangle([(40, 40), (1040, 1040)], outline=(0, 220, 130), width=6)
        font_title = ImageFont.load_default(size=48)
        draw.text((80, 500), product_name[:32], fill=(255, 255, 255), font=font_title)
        img.save(image_path, quality=95)
        return image_path

    def post_to_instagram(self, image_path, caption, amazon_link):
        if not self.session_id:
            raise ValueError("INSTAGRAM_SESSION_ID fehlt in den GitHub Secrets!")

        clean_session = urllib.parse.unquote(self.session_id.strip())
        if clean_session.startswith("sessionid="):
            clean_session = clean_session.replace("sessionid=", "", 1)

        cl = Client()
        cl.delay_range = [2, 5]
        
        print("Logge bei Instagram ein...")
        cl.login_by_sessionid(clean_session)
        
        print("Veröffentliche Beitrag im Feed...")
        media = cl.photo_upload(image_path, caption)
        print(f"Feed-Post online! ID: {media.pk}")

        # Story mit echtem, anklickbarem Amazon-Link-Sticker posten
        try:
            print("Veröffentliche Story mit anklickbarem Amazon-Link...")
            cl.photo_upload_to_story(
                image_path,
                links=[StoryLink(webUri=amazon_link)]
            )
            print("Story mit anklickbarem Link ist online!")
        except Exception as e:
            print(f"Story-Upload Hinweis: {e}")

    def run(self):
        if self.config.get("status") != "active":
            print("Bot steht auf inactive.")
            return

        print(f"--- Ghost Publisher Start ({datetime.now().strftime('%H:%M:%S')}) ---")
        data, caption, amazon_link = self.generate_post_data()
        print(f"Produkt: {data['produktname']} | Link: {amazon_link}")
        
        image_path = self.get_real_photo(data.get('subreddit', 'battlestations'), data['produktname'])
        self.post_to_instagram(image_path, caption, amazon_link)

if __name__ == '__main__':
    bot = GhostPublisher()
    bot.run()
