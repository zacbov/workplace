"""Vérification des faits : Gemini compare les scripts EGO aux notes de Claude.

Pour chaque plante notée dans donnees/notes-claude.json, le script extrait les
lignes du storyboard (storyboards/<slug>.xlsx du dépôt zacbov/Anecdotes), ajoute
le contenu des fichiers JSON déposés dans donnees-claude/ (archives Claude,
si présents), et demande à Gemini un rapport de vérification : verdict par
point (confirmé / infirmé / nuancé / à sourcer) + reformulation proposée.
Aucun texte n'est remplacé dans les scripts d'origine : le résultat est un
rapport Markdown dans sorties/verif-faits-anecdotes/<slug>.md.

Incrémental : les rapports déjà écrits ne sont jamais refaits. En cas de
QuotaEpuise, la progression est sauvegardée et le prochain run reprend.
"""
import io
import json
import os
import sys
import zipfile

import openpyxl
import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from scripts.gemini import GeminiClient, QuotaEpuise

BASE = os.path.dirname(os.path.abspath(__file__))
RACINE = os.path.dirname(os.path.dirname(BASE))
INBOX = os.path.join(RACINE, "inbox")
REPO_ZIP_URL = "https://github.com/zacbov/Anecdotes/archive/refs/heads/main.zip"
NOTES_PATH = os.path.join(BASE, "donnees", "notes-claude.json")
DONNEES_CLAUDE = os.path.join(BASE, "donnees-claude")
OUTPUT_DIR = os.path.join("sorties", "verif-faits-anecdotes")
SUIVI_PATH = os.path.join(OUTPUT_DIR, ".claude-suivi.json")

GRAVITE_LIBELLE = {
    "danger": "DANGER — ne pas publier en l'état",
    "corriger": "À corriger avant publication",
    "verifier": "À vérifier avant publication",
    "conforme": "Rien de bloquant relevé",
}

# Slugs des notes dont le nom de storyboard diffère (titres vérifiés dans Anecdotes).
ALIASES = {
    "carotte-sauvage": "carotte",
    "fausse-girolle": "fausse",
    "faux-mousseron": "mousseron",
    "genevrier-sabine": "genevrier",
    "laccaire-amethyste": "laccaire",
    "laitue-mer": "laitue",
    "lierre-terrestre": "lierre",
    "petite-centauree": "centauree",
}

PROMPT = """Tu es un vérificateur de faits pour des scripts vidéo grand public sur les plantes et champignons.
On te donne :
1. Le contenu d'un script de storyboard (lignes numérotées).
2. Des notes d'erreurs relevées par un premier relecteur, avec numéros de lignes quand ils existent.
{donnees_claude}{claude_json}
Ta tâche : pour CHAQUE point des notes, comparer avec le script réel et rendre un verdict, puis corriger.
Format de réponse OBLIGATOIRE (Markdown, en français) :

## Vérification — {plante}

**Gravité :** {gravite}

Pour chaque point :

### Point
- **Note :** <la note du relecteur>
- **Verdict :** confirmé | infirmé | nuancé | à sourcer
- **Analyse :** 2-4 phrases maximum, basées sur le script et tes connaissances.
- **Reformulation proposée :** <si le verdict est confirmé ou nuancé : le texte exact à substituer dans le script, prêt à copier-coller ; sinon : « aucune »>

Termine par :

## Priorité
<une phrase : quel(s) point(s) corriger en premier et pourquoi.>

Ne modifie rien d'autre dans le script. N'invente pas de sources : si tu ne sais pas, écris « à sourcer ».
"""


def fetch_repo_files():
    r = requests.get(REPO_ZIP_URL, timeout=120)
    r.raise_for_status()
    xlsx = {}
    jsons = {}
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        for name in z.namelist():
            base = os.path.basename(name)
            if not base:
                continue
            if base.endswith(".xlsx") and "/storyboards/" in name and not base.startswith("~$"):
                xlsx[os.path.splitext(base)[0]] = z.read(name)
            elif base.endswith(".json") and name.count("/") == 1:
                jsons[os.path.splitext(base)[0]] = z.read(name)
    return xlsx, jsons


def notes_disponibles(note):
    """Faux si la note n'est qu'un placeholder (notes originales non recollées)."""
    return not all(p.startswith("Notes Claude indisponibles") for p in note["points"])


def script_lines(content):
    """Extrait les lignes « N°. [Type] Contenu » d'un storyboard xlsx."""
    wb = openpyxl.load_workbook(io.BytesIO(content), read_only=True)
    if not wb.sheetnames:
        return ""
    rows = list(wb[wb.sheetnames[0]].iter_rows(values_only=True))
    header_idx = None
    for i, row in enumerate(rows):
        for cell in row:
            if cell is not None and str(cell).strip().lower() == "type":
                header_idx = i
                break
        if header_idx is not None:
            break
    if header_idx is None:
        return ""
    header = [c if c is not None else "" for c in rows[header_idx]]
    def col(keyword):
        for j, cell in enumerate(header):
            if cell and keyword in str(cell).strip().lower():
                return j
        return None
    type_col = col("type")
    contenu_col = col("contenu")
    numero_col = col("n°")
    if numero_col is None:
        numero_col = 0
    lignes = []
    for row in rows[header_idx + 1:]:
        numero = row[numero_col] if numero_col < len(row) else None
        if not isinstance(numero, int):
            continue
        base_type = ""
        if type_col is not None and type_col < len(row):
            base_type = str(row[type_col] or "").split("(")[0].strip()
        contenu = ""
        if contenu_col is not None and contenu_col < len(row):
            contenu = str(row[contenu_col] or "").replace("\n", " ").strip()
        if contenu:
            lignes.append(f"{numero}. [{base_type}] {contenu}")
    return "\n".join(lignes)


def fichiers_claude(slug):
    """Fichiers JSON de Claude correspondant à ce slug : donnees-claude/, racine du dépôt ou inbox/."""
    resultats = []
    for dossier in (DONNEES_CLAUDE, RACINE, INBOX):
        if not os.path.isdir(dossier):
            continue
        for name in sorted(os.listdir(dossier)):
            if name.endswith(".json") and slug in name:
                resultats.append(os.path.join(dossier, name))
    return resultats


def donnees_claude_blob(slug):
    """Contenu des JSON Claude correspondant à ce slug."""
    extraits = []
    for path in fichiers_claude(slug):
        try:
            with open(path, encoding="utf-8") as f:
                extraits.append(f"--- {os.path.basename(path)} ---\n" + f.read()[:12000])
        except Exception as e:
            print(f"[{slug}] fichier Claude illisible {path} : {e}", flush=True)
    return "\n".join(extraits)


def charger_suivi():
    """Slug -> liste des fichiers Claude utilisés pour le rapport déjà écrit."""
    try:
        with open(SUIVI_PATH, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def enregistrer_suivi(suivi):
    with open(SUIVI_PATH, "w", encoding="utf-8") as f:
        json.dump(suivi, f, ensure_ascii=False)


def rapport(slug, note, script, client, claude_json=None):
    points = "\n".join(f"{i}. {p}" for i, p in enumerate(note["points"], start=1))
    blob = donnees_claude_blob(slug)
    bloc = ""
    if blob:
        bloc = "\n3. Des extraits de la relecture complète de Claude (JSON), qui font foi :\n" + blob + "\n"
    json_claude = ""
    if claude_json:
        contenu = claude_json.decode("utf-8") if isinstance(claude_json, bytes) else claude_json
        json_claude = "\n4. Les prompts vidéo réécrits par Claude (JSON à la racine d'Anecdotes), qui font foi :\n" + contenu[:14000] + "\n"
    prompt = PROMPT.format(plante=note.get("plante", slug), gravite=note.get("gravite", "verifier"),
                           donnees_claude=bloc, claude_json=json_claude) + f"\n## Notes du relecteur (gravité : {note.get('gravite', 'verifier')})\n{points}\n\n## Script (lignes numérotées)\n{script}"
    print(f"[{slug}] appel Gemini ({len(prompt)} caractères).", flush=True)
    return client.call(prompt, temperature=0.3)


def main():
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    with open(NOTES_PATH, encoding="utf-8") as f:
        notes = json.load(f)
    xlsx, jsons = fetch_repo_files()
    print(f"{len(notes)} plante(s) notée(s), {len(xlsx)} storyboard(s), {len(jsons)} JSON Claude à la racine d'Anecdotes.", flush=True)
    client = GeminiClient()
    faits = 0
    sautees = 0
    sans_script = []
    sans_notes = []
    suivi = charger_suivi()
    try:
        for slug, note in sorted(notes.items()):
            slug_sortie = ALIASES.get(slug, slug)
            out_path = os.path.join(OUTPUT_DIR, f"{slug_sortie}.md")
            claude_json = jsons.get(slug)
            empreinte = [os.path.basename(p) for p in fichiers_claude(slug)]
            if claude_json:
                empreinte.append(f"anecdotes:{len(claude_json)}")
            if os.path.exists(out_path):
                if suivi.get(slug) == empreinte:
                    sautees += 1
                    continue
                print(f"[{slug}] nouveau contenu Claude : rapport refait.", flush=True)
            if not notes_disponibles(note):
                sans_notes.append(slug)
                continue
            content = xlsx.get(ALIASES.get(slug, slug))
            if not content:
                sans_script.append(slug)
                continue
            script = script_lines(content)
            if not script:
                sans_script.append(slug)
                continue
            texte = rapport(slug, note, script, client, claude_json)
            if not texte:
                print(f"[{slug}] réponse vide, reporté au prochain run.", flush=True)
                continue
            with open(out_path, "w", encoding="utf-8") as f:
                f.write(texte + "\n")
            suivi[slug] = empreinte
            enregistrer_suivi(suivi)
            faits += 1
            print(f"[{slug}] rapport écrit.", flush=True)
    except QuotaEpuise:
        enregistrer_suivi(suivi)
        print("Toutes les paires modèle/clé ont épuisé leur quota du jour. Arrêt propre.", flush=True)
    if sans_script:
        print(f"Plantes notées sans storyboard trouvé ({len(sans_script)}) : {', '.join(sans_script)}", flush=True)
    if sans_notes:
        print(f"Plantes en attente des notes originales de Claude ({len(sans_notes)}) : {', '.join(sans_notes)}", flush=True)
    print(f"Terminé : {faits} rapport(s) écrit(s), {sautees} déjà en place.", flush=True)
    if not client.pairs:
        print("Prochaine disponibilité : rechargement des quotas vers 08h00 UTC.", flush=True)


if __name__ == "__main__":
    main()
