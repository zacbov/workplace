"""Client Gemini partagé : rotation modèle × clés, respect du quota gratuit.

Limite gratuite réelle : 20 requêtes de génération par jour, par modèle et par clé.
Règles d'or (détaillées dans AGENTS.md) :
- jamais de ping : chaque appel consomme une requête du quota journalier ;
- un 429 n'en consomme pas : la paire (modèle, clé) est retirée et on continue ;
- jamais de texte de remplacement : quand tout est épuisé, QuotaEpuise est levée
  et le projet doit sauvegarder sa progression puis s'arrêter proprement.

Débordement Groq : si le secret GROQ_API_KEY est présent (clés séparées par des
virgules), les paires Groq (API OpenAI-compatible) sont ajoutées APRÈS les paires
Gemini — Gemini est utilisé en priorité, Groq prend le relais quand il est épuisé.
"""
import json
import os
import time
import urllib.error
import urllib.request

API_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
DEFAULT_MODELS = ["gemini-4-hydrogen", "gemini-3.8-flash"]
DEFAULT_GROQ_MODELS = ["llama-3.3-70b-versatile"]
RETRYABLE = {500, 502, 503, 504, 522, 524, 529}


class QuotaEpuise(Exception):
    pass


class GeminiClient:
    def __init__(self, api_key=None, groq_key=None, models=None, groq_models=None):
        key_env = os.environ.get("GEMINI_API_KEY", "") if api_key is None else api_key
        gemini_keys = [k.strip() for k in key_env.split(",") if k.strip()]
        gemini_models = models or DEFAULT_MODELS
        self.pairs = [("gemini", m, k) for m in gemini_models for k in gemini_keys]
        groq_env = os.environ.get("GROQ_API_KEY", "") if groq_key is None else groq_key
        groq_keys = [k.strip() for k in groq_env.split(",") if k.strip()]
        groq_list = [m.strip() for m in (groq_models or os.environ.get("GROQ_MODELS", "") or ",".join(DEFAULT_GROQ_MODELS)).split(",") if m.strip()]
        self.pairs += [("groq", m, k) for m in groq_list for k in groq_keys]

    def _post(self, url, body, key, timeout):
        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def call(self, prompt, max_output_tokens=65536, temperature=0.85, timeout=480):
        """Génère du texte : Gemini d'abord, Groq en débordement. Lève QuotaEpuise
        quand plus aucune paire n'est disponible, retourne None si la réponse est
        vide, bloquée ou si l'API reste indisponible."""
        failures = 0
        while self.pairs:
            provider, model, key = self.pairs[failures % len(self.pairs)]
            try:
                if provider == "gemini":
                    payload = self._post(
                        API_URL.format(model=model),
                        {
                            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                            "generationConfig": {"temperature": temperature, "maxOutputTokens": max_output_tokens},
                        },
                        key,
                        timeout,
                    )
                    try:
                        return payload["candidates"][0]["content"]["parts"][0]["text"].strip()
                    except (KeyError, IndexError, TypeError, AttributeError):
                        print(f"[gemini] {model} : réponse vide ou bloquée.", flush=True)
                        return None
                else:
                    payload = self._post(
                        GROQ_URL,
                        {
                            "model": model,
                            "messages": [{"role": "user", "content": prompt}],
                            "temperature": temperature,
                            "max_tokens": min(max_output_tokens, 32768),
                        },
                        key,
                        timeout,
                    )
                    try:
                        return payload["choices"][0]["message"]["content"].strip()
                    except (KeyError, IndexError, TypeError, AttributeError):
                        print(f"[groq] {model} : réponse vide ou bloquée.", flush=True)
                        return None
            except urllib.error.HTTPError as e:
                detail = e.read().decode("utf-8", "replace")[:400]
                if e.code == 429:
                    print(f"[{provider}] {model} : quota du jour épuisé sur cette clé, paire retirée.", flush=True)
                    self.pairs.remove((provider, model, key))
                    continue
                if e.code == 404:
                    print(f"[{provider}] {model} : modèle introuvable, paire retirée ({detail}).", flush=True)
                    self.pairs.remove((provider, model, key))
                    continue
                if e.code in RETRYABLE:
                    failures += 1
                    if failures >= 6:
                        print(f"[{provider}] API indisponible après plusieurs essais : {detail}", flush=True)
                        return None
                    time.sleep(min(10 * failures, 40))
                    continue
                print(f"[{provider}] {model} : erreur {e.code} : {detail}", flush=True)
                return None
            except Exception as e:
                failures += 1
                if failures >= 6:
                    print(f"[{provider}] réseau indisponible après plusieurs essais ({e}).", flush=True)
                    return None
                time.sleep(min(10 * failures, 40))
        raise QuotaEpuise("Toutes les paires modèle/clé ont épuisé leur quota du jour.")
