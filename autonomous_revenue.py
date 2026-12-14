import os
import json
import random
import urllib.parse
from datetime import datetime
from PIL import Image, ImageDraw, ImageFont
from google import genai
from instagrapi import Client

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
            '"suchbegriff_amazon": "suchbegriff+mit+plus", '
            '"caption": "Packender Instagram-Post auf Deutsch im lockeren Gamer/Tech-Stil mit passenden Emojis und Call-to-Action, max. 400 Zeichen"}'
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
                print(f"Frage Text-Modell {model_name} an...")
                response = client.models.generate_content(
                    model=model_name,
                    contents=prompt
                )
                if response and response.text:
                    print(f"Erfolg mit Text-Modell: {model_name}")
                    break
            except Exception as e:
                print(f"Modell {model_name} nicht verfügbar ({e})...")
                last_error = e

        if not response or not response.text:
            raise RuntimeError(f"Keines der Gemini-Modelle konnte antworten: {last_error}")
        
        raw_text = response.text.strip().replace("```json", "").replace("```", "").strip()
        data = json.loads(raw_text)
        
        amazon_link = "".join([
            "https://amazon.de",
            "/s?k=",
            data['suchbegriff_amazon'],
            "&tag=",
            self.amazon_id
        ])
        
        full_caption = (
            f"{data['caption']}\n\n"
            f"🎮 Setup-Upgrade: {data['produktname']}\n"
            f"👉 Direkt auf Amazon checken: {amazon_link}\n\n"
            f"ℹ️ Anzeige | Als Amazon-Partner verdiene ich an qualifizierten Verkäufen.\n"
            f"#Werbung #GamingSetup #SmartHome #TechGadgets #GamerLife #AmazonFinds"
        )
        return data, full_caption

    def create_post_image(self, product_name):
        """Erstellt eine saubere 1080x1080 Gaming/Tech-Produkt-Grafik"""
        image_path = "post_image.jpg"
        img = Image.new('RGB', (1080, 1080), color=(15, 18, 28))
        draw = ImageDraw.Draw(img)
        
        # Moderner Neon-Rahmen & Akzente
        draw.rectangle([(40, 40), (1040, 1040)], outline=(0, 220, 130), width=6)
        draw.rectangle([(40, 40), (1040, 140)], fill=(25, 30, 45))
        
        font_header = ImageFont.load_default(size=28)
        font_title = ImageFont.load_default(size=48)
        font_sub = ImageFont.load_default(size=32)
        
        draw.text((80, 75), "GAMING & TECH SETUP FIND", fill=(0, 220, 130), font=font_header)
        draw.text((80, 430), "SETUP-UPGRADE DES TAGES:", fill=(160, 175, 200), font=font_sub)
        draw.text((80, 500), product_name[:32], fill=(255, 255, 255), font=font_title)
        draw.text((80, 920), "Link zum Produkt in der Beschreibung", fill=(0, 220, 130), font=font_sub)
        
        img.save(image_path, quality=95)
        return image_path

    def post_to_instagram(self, image_path, caption):
        if not self.session_id:
            raise ValueError("INSTAGRAM_SESSION_ID fehlt in den GitHub Secrets!")

        # Entfernt Leerzeichen und wandelt %3A sauber in Doppelpunkte um
        clean_session = urllib.parse.unquote(self.session_id.strip())
        if clean_session.startswith("sessionid="):
            clean_session = clean_session.replace("sessionid=", "", 1)

        cl = Client()
        cl.delay_range = [2, 5]
        
        print("Logge über bereinigte Instagram Session-ID ein...")
        cl.login_by_sessionid(clean_session)
        
        print("Lade Beitrag auf Instagram hoch...")
        media = cl.photo_upload(image_path, caption)
        print(f"ERFOLG! Beitrag ist online. Media-ID: {media.pk}")

    def run(self):
        if self.config.get("status") != "active":
            print("Bot steht in der config.json auf 'inactive'.")
            return

        print(f"--- Ghost Publisher Start ({datetime.now().strftime('%H:%M:%S')}) ---")
        print(f"Gewählte Nische: {self.current_niche}")
        
        data, caption = self.generate_post_data()
        print(f"Gewähltes Produkt: {data['produktname']}")
        
        image_path = self.create_post_image(data['produktname'])
        self.post_to_instagram(image_path, caption)

if __name__ == '__main__':
    bot = GhostPublisher()
    bot.run()
