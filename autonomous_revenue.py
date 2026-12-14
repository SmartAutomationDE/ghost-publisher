import os
import json
import random
import time
from datetime import datetime

# Konfiguration aus config.json laden
def load_config():
    try:
        with open('config.json', 'r', encoding='utf-8') as f:
            return json.load(f)
    except FileNotFoundError:
        # Falls keine config.json existiert, trotzdem starten, wenn Secrets da sind
        return {"status": "active", "model": "gemini-pro"}

class GhostPublisher:
    def __init__(self):
        self.config = load_config()
        self.niche = self.config.get("niche", "KI-Tools & Produktivität")
        
        # Zugangsdaten & Amazon Partner-ID direkt aus den GitHub Secrets laden
        self.amazon_id = os.environ.get("AMAZON_AFFILIATE_ID", "dein-tag-21")
        self.gemini_key = os.environ.get("GEMINI_API_KEY")
        self.ig_user = os.environ.get("INSTAGRAM_USERNAME")
        self.ig_pass = os.environ.get("INSTAGRAM_PASSWORD")

        # Amazon-Such- oder Produktlinks automatisch mit deiner Partner-ID bauen
        self.affiliate_links = self.config.get("affiliate_links", [
            f"https://amazon.de{self.amazon_id}",
            f"https://amazon.de{self.amazon_id}"
        ])

    def generate_content(self):
        """Generiert Post-Texte inklusive Amazon-Affiliate-Link und Pflichtkennzeichnung"""
        hooks = [
            "Das verändert deinen Alltag komplett: ",
            "Warum du das bisher falsch gemacht hast: ",
            "Der beste Produktivitäts-Hack für 2026: "
        ]
        bodies = [
            "Dieses Setup spart mir jede Woche mehrere Stunden Arbeit.",
            "Wer smart arbeitet, nutzt genau solche Tools im Alltag.",
            "Mein absoluter Geheimtipp für mehr Fokus am Schreibtisch."
        ]
        
        hook = random.choice(hooks)
        body = random.choice(bodies)
        link = random.choice(self.affiliate_links)
        
        # Rechtssichere Kennzeichnung für das Amazon Partnerprogramm
        content = (
            f"{hook}\n\n"
            f"{body}\n\n"
            f"👉 Direkt auf Amazon ansehen: {link}\n\n"
            f"ℹ️ Anzeige | Als Amazon-Partner verdiene ich an qualifizierten Verkäufen.\n"
            f"#Werbung #AmazonFinds #Produktivität #Tech"
        )
        return content

    def post_to_platform(self, content):
        """Postet den Inhalt (aktuell als Konsolen-Log / API-Vorbereitung)"""
        print(f"[POSTING] {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
        print(f"Account: {self.ig_user if self.ig_user else 'Nicht hinterlegt (Secret fehlt)'}")
        print(f"Amazon Partner-ID aktiv: {self.amazon_id}")
        print(f"--- BEITRAG ---\n{content}\n---------------")
        print("Status: Erfolgreich verarbeitet.\n")

    def run(self):
        if self.config.get("status") == "inactive":
            print("Bot steht in der config.json auf 'inactive'.")
            return

        print(f"--- Ghost Publisher gestartet | Nische: {self.niche} ---")
        
        # Prüfen, ob die wichtigsten Secrets angekommen sind
        if not self.amazon_id or self.amazon_id == "dein-tag-21":
            print("WARNUNG: AMAZON_AFFILIATE_ID wurde nicht in den Secrets gefunden!")

        # Erstellt 2 Beiträge pro Durchlauf
        for i in range(1, 3):
            print(f"Erstelle Beitrag {i} von 2...")
            content = self.generate_content()
            self.post_to_platform(content)
            time.sleep(1)

if __name__ == '__main__':
    bot = GhostPublisher()
    bot.run()
