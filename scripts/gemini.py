"""Client Gemini partagé : rotation modèle × clés, respect du quota gratuit.

Limite gratuite réelle : 20 requêtes de génération par jour, par modèle et par clé.
Règles d'or (détaillées dans AGENTS.md) :
- jamais de ping : chaque appel consomme une requête du quota journalier ;
- un 429 n'en consomme pas : la paire (modèle, clé) est retirée et on continue ;
- jamais de texte de remplacement : quand tout est épuisé, QuotaEpuise est levée
  et le projet doit sauvegarder sa progression puis s'arrêter proprement.
"""
import json
import os
import time
import urllib.error
import urllib.request

API_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
DEFAULT_MODELS = ["gemini-4-hydrogen", "gemini-3.8-flash", "gemini-4-helium"]
RETRYABLE = {500, 502, 503, 504, 522, 524, 529}


class QuotaEpuise(Exception):
    pass


class GeminiClient:
    def __init__(self, api_key=None, models=None):
        key_env = os.environ.get("GEMINI_API_KEY", "") if api_key is None else api_key
        keys = [k.strip() for k in key_env.split(",") if k.strip()]
        self.models = models or DEFAULT_MODELS
        self.pairs = [(model, key) for model in self.models for key in keys]

    def call(self, prompt, max_output_tokens=65536, temperature=0.85, timeout=480):
        """Génère du texte. Lève QuotaEpuise quand plus aucune paire n'est disponible,
        retourne None si la réponse est vide, bloquée ou si l'API reste indisponible."""
        failures = 0
        while self.pairs:
            model, key = self.pairs[failures % len(self.pairs)]
            body = {
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": {"temperature": temperature, "maxOutputTokens": max_output_tokens},
            }
            req = urllib.request.Request(
                API_URL.format(model=model),
                data=json.dumps(body).encode("utf-8"),
                headers={"Content-Type": "application/json", "x-goog-api-key": key},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                try:
                    return payload["candidates"][0]["content"]["parts"][0]["text"].strip()
                except (KeyError, IndexError, TypeError, AttributeError):
                    print(f"[gemini] {model} : réponse vide ou bloquée.", flush=True)
                    return None
            except urllib.error.HTTPError as e:
                detail = e.read().decode("utf-8", "replace")[:400]
                if e.code == 429:
                    print(f"[gemini] {model} : quota du jour épuisé sur cette clé, paire retirée.", flush=True)
                    self.pairs.remove((model, key))
                    continue
                if e.code == 404:
                    print(f"[gemini] {model} : modèle introuvable, paire retirée ({detail}).", flush=True)
                    self.pairs.remove((model, key))
                    continue
                if e.code in RETRYABLE:
                    failures += 1
                    if failures >= 6:
                        print(f"[gemini] API indisponible après plusieurs essais : {detail}", flush=True)
                        return None
                    time.sleep(min(10 * failures, 40))
                    continue
                print(f"[gemini] {model} : erreur {e.code} : {detail}", flush=True)
                return None
            except Exception as e:
                failures += 1
                if failures >= 6:
                    print(f"[gemini] réseau indisponible après plusieurs essais ({e}).", flush=True)
                    return None
                time.sleep(min(10 * failures, 40))
        raise QuotaEpuise("Toutes les paires modèle/clé ont épuisé leur quota du jour.")
