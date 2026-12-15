"""Planificateur autonome — exécute les tâches planifiées décrites dans projets/*/plan.json.

Le workflow .github/workflows/plan.yml (cron toutes les 30 min) appelle ce script.
Il ne modifie jamais les workflows : il ne lit que les plan.json des projets.
"""
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROJETS = os.path.join(ROOT, "projets")
SORTIES = os.path.join(ROOT, "sorties")
API_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


def log(msg):
    print(msg, flush=True)


def load_plan(slug):
    path = os.path.join(PROJETS, slug, "plan.json")
    try:
        with open(path, encoding="utf-8") as f:
            plan = json.load(f)
    except Exception as e:
        log(f"[{slug}] plan.json invalide ({e}) : ignoré.")
        return None
    if not isinstance(plan, dict) or not plan.get("enabled", False):
        return None
    try:
        plan["every_hours"] = max(float(plan.get("every_hours", 24)), 0.5)
    except (TypeError, ValueError):
        plan["every_hours"] = 24.0
    plan.setdefault("type", "prompt")
    return plan


def state_path(slug):
    return os.path.join(SORTIES, slug, ".plan-state.json")


def due(slug, plan):
    path = state_path(slug)
    if not os.path.exists(path):
        return True
    try:
        with open(path, encoding="utf-8") as f:
            last = datetime.fromisoformat(json.load(f)["last_run"])
    except Exception:
        return True
    elapsed = (datetime.now(timezone.utc) - last).total_seconds()
    return elapsed >= plan["every_hours"] * 3600 - 120


def mark_run(slug):
    os.makedirs(os.path.dirname(state_path(slug)), exist_ok=True)
    with open(state_path(slug), "w", encoding="utf-8") as f:
        json.dump({"last_run": datetime.now(timezone.utc).isoformat()}, f)


def call_gemini(model, prompt, api_key, timeout=480, max_output_tokens=65536):
    body = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.85, "maxOutputTokens": max_output_tokens},
    }
    req = urllib.request.Request(
        API_URL.format(model=model),
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8")), None
    except urllib.error.HTTPError as e:
        return None, {"status": e.code, "detail": e.read().decode("utf-8", "replace")[:300]}
    except Exception as e:
        return None, {"status": 0, "detail": str(e)[:300]}


def model_ok(model, keys):
    for key in keys:
        _, err = call_gemini(model, 'Réponds uniquement avec {"ok": true}.', key, timeout=60, max_output_tokens=16)
        if err is None:
            return True
    return False


def run_prompt_task(slug, plan, models, keys):
    prompt = str(plan.get("prompt", "")).strip()
    if not prompt:
        log(f"[{slug}] ERREUR : type 'prompt' sans champ prompt.")
        return False
    green = list(models)
    if plan.get("ping", True):
        green = []
        for model in models:
            ok = model_ok(model, keys)
            log(f"[{slug}] ping {model} : {'FEU VERT' if ok else 'feu rouge'}")
            if ok:
                green.append(model)
        if not green:
            log(f"[{slug}] Aucun modèle disponible : tâche reportée au prochain passage.")
            return False
    text, err = None, None
    max_attempts = 4
    for attempt in range(1, max_attempts + 1):
        model = green[(attempt - 1) % max(len(green), 1)]
        key = keys[(attempt - 1) % max(len(keys), 1)]
        log(f"[{slug}] génération via {model} (tentative {attempt}/{max_attempts})")
        payload, err = call_gemini(model, prompt, key)
        if err:
            log(f"[{slug}]  échec API ({err['status']}) : {err['detail']}")
            if err["status"] == 429:
                log(f"[{slug}]  {model} : quota épuisé, retiré de la rotation.")
                if model in green:
                    green.remove(model)
                if not green:
                    log(f"[{slug}] Tous les modèles ont épuisé leur quota : tâche reportée.")
                    return False
                continue
            if err["status"] in (500, 503, 0):
                time.sleep(min(10 * attempt, 40))
                continue
            return False
        try:
            text = payload["candidates"][0]["content"]["parts"][0]["text"]
        except (KeyError, IndexError, TypeError):
            text = None
            log(f"[{slug}]  réponse vide ou bloquée.")
            continue
        break
    if not text:
        return False
    out = os.path.join(SORTIES, slug, datetime.now(timezone.utc).strftime("%Y-%m-%d-%H%M") + ".md")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        f.write(text)
    log(f"[{slug}] écrit : {os.path.relpath(out, ROOT)}")
    return True


def run_project_task(slug, plan):
    run_py = os.path.join(PROJETS, slug, "run.py")
    if not os.path.exists(run_py):
        log(f"[{slug}] ERREUR : type 'project' mais projets/{slug}/run.py introuvable.")
        return False
    reqs = os.path.join(PROJETS, slug, "requirements.txt")
    if os.path.exists(reqs):
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-r", reqs], check=False)
    timeout = float(plan.get("timeout_seconds", 1800))
    log(f"[{slug}] exécution de run.py (timeout {int(timeout)}s)")
    try:
        result = subprocess.run([sys.executable, run_py], cwd=os.path.join(PROJETS, slug), timeout=timeout)
    except subprocess.TimeoutExpired:
        log(f"[{slug}] run.py a dépassé {int(timeout)}s : tâche reportée.")
        return False
    if result.returncode != 0:
        log(f"[{slug}] run.py a échoué (code {result.returncode}) : tâche reportée.")
        return False
    return True


def main():
    keys = [k.strip() for k in os.environ.get("GEMINI_API_KEY", "").split(",") if k.strip()]
    models = [m.strip() for m in os.environ.get("MODELS", "gemini-4-hydrogen,gemini-3.8-flash").split(",") if m.strip()]
    if not os.path.isdir(PROJETS):
        log("Aucun dossier projets/.")
        return
    plans = []
    for slug in sorted(os.listdir(PROJETS)):
        if not os.path.isdir(os.path.join(PROJETS, slug)):
            continue
        plan = load_plan(slug)
        if plan and due(slug, plan):
            plans.append((slug, plan))
    if not plans:
        log("Aucune tâche planifiée à exécuter.")
        return
    log(f"Tâches dues : {', '.join(slug for slug, _ in plans)}")
    ran = 0
    for slug, plan in plans:
        if plan["type"] == "project":
            ok = run_project_task(slug, plan)
        else:
            if not keys:
                log(f"[{slug}] ERREUR : GEMINI_API_KEY manquant, tâche reportée.")
                ok = False
            else:
                ok = run_prompt_task(slug, plan, models, keys)
        if ok:
            mark_run(slug)
            ran += 1
    log(f"Terminé : {ran}/{len(plans)} tâche(s) exécutée(s).")


if __name__ == "__main__":
    main()
