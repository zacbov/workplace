"""Planificateur autonome — exécute les tâches planifiées décrites dans projets/*/plan.json.

Le workflow .github/workflows/plan.yml (cron toutes les 30 min) appelle ce script.
Il ne modifie jamais les workflows : il ne lit que les plan.json des projets.
"""
import json
import os
import subprocess
import sys
from datetime import datetime, timezone

try:
    from scripts.gemini import GeminiClient, QuotaEpuise
except ImportError:
    from gemini import GeminiClient, QuotaEpuise

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROJETS = os.path.join(ROOT, "projets")
SORTIES = os.path.join(ROOT, "sorties")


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


def run_prompt_task(slug, plan, client):
    prompt = str(plan.get("prompt", "")).strip()
    if not prompt:
        log(f"[{slug}] ERREUR : type 'prompt' sans champ prompt.")
        return False
    try:
        text = client.call(prompt)
    except QuotaEpuise:
        log(f"[{slug}] quotas du jour épuisés : tâche reportée au prochain passage.")
        return False
    if not text:
        log(f"[{slug}] réponse vide ou API indisponible : tâche reportée.")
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
    models = [m.strip() for m in os.environ.get("MODELS", "").split(",") if m.strip()]
    client = GeminiClient(models=models or None)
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
            ok = run_prompt_task(slug, plan, client)
        if ok:
            mark_run(slug)
            ran += 1
    log(f"Terminé : {ran}/{len(plans)} tâche(s) exécutée(s).")


if __name__ == "__main__":
    main()
