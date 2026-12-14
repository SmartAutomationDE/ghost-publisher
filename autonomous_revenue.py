import os
import json
import random
import urllib.request
from datetime import datetime
from google import genai
from instagrapi import Client

# Konfiguration laden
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
        # Wählt bei jedem Durchlauf zufällig einen Schwerpunkt aus deinen 3 Nischen
        self.niches = self.config.get("niches", [
            "Smart Home Beleuchtung & Automation",
            "Coole Technik-Gadgets für den Schreibtisch",
            "Gaming-Zubehör & Setup-Upgrades für Gamer"
        ])
        self.current_niche = random.choice(self.niches)
        
        # Secrets aus GitHub laden
        self.gemini_key = os.environ.get("GEMINI_API_KEY")
        self.ig_user = os.environ.get("INSTAGRAM_USERNAME")
        self.ig_pass = os.environ.get("INSTAGRAM_PASSWORD")
        self.amazon_id = os.environ.get("AMAZON_AFFILIATE_ID", "dein-tag-21")

    def generate_post_data(self):
        """Fragt Gemini nach einem neuen Gaming/Tech/Smart-Home-Produkt und schreibt den Post"""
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
            '"suchbegriff_bild_englisch": "gaming setup neon desk", '
            '"caption": "Packender Instagram-Post auf Deutsch im lockeren Gamer/Tech-Stil mit passenden Emojis und Call-to-Action, max. 400 Zeichen"}'
        )

        response = client.models.generate_content(
            model='gemini-2.5-flash',
            contents=prompt
        )
        
        raw_text = response.text.strip().replace("```json", "").replace("```", "").strip()
        data = json.loads(raw_text)
        
        # Funktionierender Amazon-Suchlink mit deiner Partner-ID
        amazon_link = f"https://amazon.de{data['suchbegriff_amazon']}&tag={self.amazon_id}"
        
        full_caption = (
            f"{data['caption']}\n\n"
            f"🎮 Setup-Upgrade: {data['produktname']}\n"
            f"👉 Direkt auf Amazon checken: {amazon_link}\n\n"
            f"ℹ️ Anzeige | Als Amazon-Partner verdiene ich an qualifizierten Verkäufen.\n"
            f"#Werbung #GamingSetup #SmartHome #TechGadgets #GamerLife #AmazonFinds"
        )
        return data, full_caption

    def download_image(self, english_keyword):
        """Lädt automatisch ein passendes quadratisches 1080x1080 Bild für Instagram herunter"""
        image_path = "post_image.jpg"
        clean_kw = english_keyword.replace(" ", ",")
        url = f"https://loremflickr.com{clean_kw}"
        
        req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
        with urllib.request.urlopen(req) as response, open(image_path, 'wb') as out_file:
            out_file.write(response.read())
            
        return image_path

    def post_to_instagram(self, image_path, caption):
        """Loggt sich bei Instagram ein und lädt das Bild + Caption hoch"""
        if not self.ig_user or not self.ig_pass:
            raise ValueError("INSTAGRAM_USERNAME oder INSTAGRAM_PASSWORD fehlen in den Secrets!")

        cl = Client()
        cl.delay_range = [2, 5]
        
        print(f"Logge ein als {self.ig_user}...")
        cl.login(self.ig_user, self.ig_pass)
        
        print("Lade Beitrag auf Instagram hoch...")
        media = cl.photo_upload(image_path, caption)
        print(f"ERFOLG! Beitrag ist online. Media-ID: {media.pk}")

    def run(self):
        if self.config.get("status") == "inactive":
            print("Bot steht in der config.json auf 'inactive'.")
            return

        print(f"--- Ghost Publisher Start ({datetime.now().strftime('%H:%M:%S')}) ---")
        print(f"Gewählte Nische: {self.current_niche}")
        
        data, caption = self.generate_post_data()
        print(f"Gewähltes Produkt: {data['produktname']}")
        
        image_path = self.download_image(data['suchbegriff_bild_englisch'])
        print("Bild erfolgreich heruntergeladen.")
        
        self.post_to_instagram(image_path, caption)

if __name__ == '__main__':
    bot = GhostPublisher()
    bot.run()
