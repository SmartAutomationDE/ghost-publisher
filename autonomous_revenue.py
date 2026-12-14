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
            "(z. B. Govee RGB Lightbar, Keychron mechanische Tastatur, Elgato Stream Deck, Philips Hue Play, Nanoleaf Shapes, Headset-Ständer RGB). "
            "Antworte AUSSCHLIESSLICH im folgenden JSON-Format ohne Markdown-Codeblöcke:\n"
            '{"produktname": "Name des Produkts", '
            '"suchbegriff_amazon": "kurzer suchbegriff", '
            '"bild_suche": "produktname desk setup aesthetic", '
            '"ki_bild_prompt": "Ultra realistic professional product photography of [exact product in english] placed on a sleek dark modern gaming desk, ambient RGB neon backlight, cinematic moody lighting, 85mm lens, sharp focus, 8k, no text, no watermark", '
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
        
        query_encoded = urllib.parse.quote_plus(data['suchbegriff_amazon'])
        amazon_link = "".join([
            "https://", "www.", "amazon.de",
            "/s?k=",
            query_encoded,
            "&tag=",
            self.amazon_id.strip()
        ])
        
        full_caption = (
            f"{data['caption']}\n\n"
            f"🎮 Setup-Tipp: {data['produktname']}\n"
            f"📲 Direktlink zum Produkt findest du jetzt in der Story!\n\n"
            f"#Anzeige #GamingSetup #SmartHome #TechGadgets #DeskSetup #GamerLife"
        )
        return data, full_caption, amazon_link

    def prepare_square_image(self, image_path):
        """Schneidet das Bild sauber auf 1080x1080 für Instagram zu"""
        img = Image.open(image_path).convert("RGB")
        width, height = img.size
        if width < 500 or height < 500:
            raise ValueError("Bildauflösung zu gering")

        min_dim = min(width, height)
        left = (width - min_dim) / 2
        top = (height - min_dim) / 2
        img = img.crop((left, top, left + min_dim, top + min_dim))
        img = img.resize((1080, 1080), Image.Resampling.LANCZOS)
        img.save(image_path, quality=95)
        return image_path

    def get_high_quality_image(self, search_term, ai_prompt):
        """1. Echtes Produkt-/Setup-Foto via DuckDuckGo | 2. Fallback: Echter KI-Bildgenerator (Imagen/Gemini) | Keine Müll-Grafiken!"""
        image_path = "post_image.jpg"
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
        }

        # STUFE 1: Echtes Foto zum Produkt suchen
        try:
            print(f"Stufe 1: Suche echtes Setup-Foto für '{search_term}'...")
            with DDGS() as ddgs:
                results = list(ddgs.images(
                    keywords=search_term,
                    region="de-de",
                    safesearch="moderate",
                    size="Large",
                    max_results=15
                ))

            random.shuffle(results)
            for item in results:
                img_url = item.get("image")
                if not img_url or any(bad in img_url.lower() for bad in ["logo", "icon", "banner", "svg"]):
                    continue
                try:
                    req = urllib.request.Request(img_url, headers=headers)
                    with urllib.request.urlopen(req, timeout=12) as resp, open(image_path, "wb") as f:
                        f.write(resp.read())

                    self.prepare_square_image(image_path)
                    print(f"ERFOLG (Stufe 1): Echtes Produktfoto geladen! ({img_url})")
                    return image_path
                except Exception:
                    continue
        except Exception as e:
            print(f"Stufe 1 Hinweis: {e}")

        # STUFE 2: KI-Bildgenerator mit Fotorealismus-Prompt (falls kein echtes Foto gefunden wurde)
        print("Stufe 2: Starte KI-Bildgenerator mit Setup-Prompt...")
        client = genai.Client(api_key=self.gemini_key)
        
        # Versuch A: Gemini Native Image Generation
        for img_model in ["gemini-2.5-flash-image", "gemini-3.5-flash-image"]:
            try:
                response = client.models.generate_content(
                    model=img_model,
                    contents=ai_prompt,
                    config=types.GenerateContentConfig(response_modalities=["IMAGE"])
                )
                for part in response.candidates[0].content.parts:
                    if part.inline_data is not None:
                        with open(image_path, "wb") as f:
                            f.write(part.inline_data.data)
                        self.prepare_square_image(image_path)
                        print(f"ERFOLG (Stufe 2): Hochauflösendes KI-Produktfoto mit {img_model} erstellt!")
                        return image_path
            except Exception as e:
                print(f"Bild-Modell {img_model} übersprungen ({e})...")

        # Versuch B: Imagen Modell
        for imagen_model in ["imagen-3.0-generate-002", "imagen-4.0-generate-001"]:
            try:
                result = client.models.generate_images(
                    model=imagen_model,
                    prompt=ai_prompt,
                    config=types.GenerateImagesConfig(
                        number_of_images=1,
                        output_mime_type="image/jpeg",
                        aspect_ratio="1:1"
                    )
                )
                for generated_image in result.generated_images:
                    with open(image_path, "wb") as f:
                        f.write(generated_image.image.image_bytes)
                    self.prepare_square_image(image_path)
                    print(f"ERFOLG (Stufe 2): KI-Produktfoto mit {imagen_model} erstellt!")
                    return image_path
            except Exception as e:
                print(f"Imagen-Modell {imagen_model} übersprungen ({e})...")

        # STUFE 3: Kein Müll-Bild posten! Lieber sauber abbrechen.
        raise RuntimeError("ABBRUCH: Weder echtes Foto noch KI-Bild verfügbar – kein Müll-Bild gepostet!")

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
