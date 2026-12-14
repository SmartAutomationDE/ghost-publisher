import os
import io
import json
import random
from datetime import datetime
from PIL import Image, ImageDraw, ImageFont
from google import genai
from google.genai import types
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
        self.ig_user = os.environ.get("INSTAGRAM_USERNAME")
        self.ig_pass = os.environ.get("INSTAGRAM_PASSWORD")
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
            '"bild_prompt_englisch": "Photorealistic close-up product photo of [product] on a modern dark gaming desk with subtle RGB ambient lighting, 8k, studio lighting, no text", '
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

    def generate_ai_image(self, image_prompt, product_name):
        """Erstellt mit deinem Gemini/Imagen API-Key ein echtes KI-Produktbild"""
        image_path = "post_image.jpg"
        client = genai.Client(api_key=self.gemini_key)
        
        imagen_models = [
            "imagen-3.0-generate-002",
            "imagen-4.0-generate-001"
        ]
        
        for img_model in imagen_models:
            try:
                print(f"Generiere KI-Bild mit {img_model}...")
                result = client.models.generate_images(
                    model=img_model,
                    prompt=image_prompt,
                    config=types.GenerateImagesConfig(
                        number_of_images=1,
                        output_mime_type="image/jpeg",
                        aspect_ratio="1:1"
                    )
                )
                for generated_image in result.generated_images:
                    img = Image.open(io.BytesIO(generated_image.image.image_bytes))
                    img.save(image_path, quality=95)
                    print("KI-Bild erfolgreich generiert!")
                    return image_path
            except Exception as e:
                print(f"Bild-Modell {img_model} nicht verfügbar ({e})...")

        # Backup-Grafik, falls Imagen im kostenlosen Tarif gerade limitiert ist
        print("Erstelle Backup-Grafik mit Produktname...")
        img = Image.new('RGB', (1080, 1080), color=(15, 18, 28))
        draw = ImageDraw.Draw(img)
        draw.rectangle([(40, 40), (1040, 1040)], outline=(0, 220, 130), width=6)
        font_title = ImageFont.load_default(size=46)
        font_sub = ImageFont.load_default(size=30)
        draw.text((90, 420), "GAMING & TECH SETUP FIND", fill=(0, 220, 130), font=font_sub)
        draw.text((90, 490), product_name[:34], fill=(255, 255, 255), font=font_title)
        img.save(image_path, quality=95)
        return image_path

    def post_to_instagram(self, image_path, caption):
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
        if self.config.get("status") != "active":
            print("Bot steht in der config.json auf 'inactive'.")
            return

        print(f"--- Ghost Publisher Start ({datetime.now().strftime('%H:%M:%S')}) ---")
        print(f"Gewählte Nische: {self.current_niche}")
        
        data, caption = self.generate_post_data()
        print(f"Gewähltes Produkt: {data['produktname']}")
        
        image_path = self.generate_ai_image(data['bild_prompt_englisch'], data['produktname'])
        self.post_to_instagram(image_path, caption)

if __name__ == '__main__':
    bot = GhostPublisher()
    bot.run()
