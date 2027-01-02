"""Enrichit chaque ligne des storyboards EGO d'un prompt vidéo (visuel + bruitages).

Ne pioche que les anecdotes VÉRIFIÉES : une plante n'est traitée que si un
rapport de vérification des faits existe dans sorties/verif-faits-anecdotes/
(<plante>.md, produit par le projet verif-faits-anecdotes). Les autres
storyboards sont ignorés, même s'ils existent dans Anecdotes.

Le classeur d'origine est conservé intact : la feuille Prompts_Video est ajoutée
à côté (double sauvegarde). Incrémental : les lignes PAUSE (silences) et les
lignes d'annexe sont ignorées (marquées -), les lignes déjà pourvues ne sont
jamais refaites. En cas de quota épuisé, la progression est sauvegardée et le
prochain run reprend. Aucun texte de remplacement. À chaque run, les prompts
des plantes vérifiées sont aussi exportés en CSV (un fichier par plante dans
sorties/anecdotes-video-prompts/csv/) pour import dans un générateur vidéo
(ex. Google Flow).
"""
import csv
import io
import os
import sys
import zipfile

import openpyxl
import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from scripts.gemini import GeminiClient, QuotaEpuise

REPO_ZIP_URL = "https://github.com/zacbov/Anecdotes/archive/refs/heads/main.zip"
OUTPUT_DIR = os.path.join("sorties", "anecdotes-video-prompts")
VERIF_DIR = os.path.join("sorties", "verif-faits-anecdotes")


def verifiee(plante):
    """Vrai si un rapport de vérification des faits existe pour cette plante."""
    return os.path.exists(os.path.join(VERIF_DIR, f"{plante}.md"))

INSTRUCTIONS = (
    "Tu es un expert en création de prompts vidéo pour IA générative (Sora, Runway, Kling, Luma). "
    "À partir de la ligne de storyboard fournie, écris UN prompt vidéo en français.\n"
    "RÈGLES IMPÉRATIVES :\n"
    "1. AUCUNE musique.\n"
    "2. AUCUN dialogue, voix off ou personnage qui parle.\n"
    "3. Décris uniquement l'action visuelle (plans, caméra, sujets, décor, lumière) et les BRUITAGES.\n"
    "4. Format : [Visuel] ... | [Bruitages] ...\n"
    "5. Réponds uniquement avec le prompt, sans introduction."
)


def fetch_storyboards():
    r = requests.get(REPO_ZIP_URL, timeout=60)
    r.raise_for_status()
    files = {}
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        for name in z.namelist():
            base = os.path.basename(name)
            if base.endswith(".xlsx") and not base.startswith("~$"):
                files[base] = z.read(name)
    return files


def find_header(rows):
    for i, row in enumerate(rows):
        for cell in row:
            if cell is not None and str(cell).strip().lower() == "type":
                return i
    return None


def column_index(header, keyword):
    for i, cell in enumerate(header):
        if cell and keyword in str(cell).strip().lower():
            return i
    return None


def process_file(filename, content, client):
    out_path = os.path.join(OUTPUT_DIR, filename)
    if os.path.exists(out_path):
        wb = openpyxl.load_workbook(out_path)
        print(f"[{filename}] reprise depuis la sortie existante.")
    else:
        wb = openpyxl.load_workbook(io.BytesIO(content))
    if not wb.sheetnames:
        print(f"[{filename}] classeur vide, ignoré.")
        return None

    source = wb[wb.sheetnames[0]]
    rows = list(source.iter_rows(values_only=True))
    header_idx = find_header(rows)
    if header_idx is None:
        print(f"[{filename}] en-tête introuvable, ignoré.")
        return None
    header = [c if c is not None else "" for c in rows[header_idx]]
    type_col = column_index(header, "type")
    contenu_col = column_index(header, "contenu")
    section_col = column_index(header, "section")
    numero_col = column_index(header, "n°")
    if numero_col is None:
        numero_col = 0

    existing = list(wb["Prompts_Video"].iter_rows(values_only=True)) if "Prompts_Video" in wb.sheetnames else None
    if existing is not None and len(existing) == len(rows) - header_idx:
        sheet = wb["Prompts_Video"]
        print(f"[{filename}] reprise de la feuille existante.")
    else:
        if "Prompts_Video" in wb.sheetnames:
            del wb["Prompts_Video"]
        sheet = wb.create_sheet("Prompts_Video")
        sheet.append(list(rows[header_idx]) + ["Prompt Vidéo (Visuel & Bruitages)"])
        for row in rows[header_idx + 1:]:
            sheet.append([c if c is not None else "" for c in row] + [None])

    done = 0
    try:
        for r_idx, row in enumerate(sheet.iter_rows(min_row=2), start=2):
            cells = list(row)
            prompt_cell = cells[-1]
            source_row = rows[header_idx + r_idx - 1] if header_idx + r_idx - 1 < len(rows) else None
            numero = source_row[numero_col] if source_row and numero_col < len(source_row) else None
            base_type = ""
            if source_row and type_col is not None and type_col < len(source_row):
                base_type = str(source_row[type_col] or "").split("(")[0].strip().upper()
            if not isinstance(numero, int) or base_type in ("PAUSE", "AUDIO"):
                if prompt_cell.value != "-":
                    prompt_cell.value = "-"
                continue
            if prompt_cell.value is not None:
                continue
            parts = []
            for col in (section_col, type_col, contenu_col):
                if col is not None and col < len(source_row) and source_row[col] is not None and str(source_row[col]).strip():
                    parts.append(f"{header[col]} : {source_row[col]}")
            scene = "\n".join(parts)
            if not scene.strip():
                prompt_cell.value = "-"
                continue
            prompt_cell.value = client.call(f"{INSTRUCTIONS}\n\nLigne de storyboard :\n{scene}")
            done += 1
            if done % 5 == 0:
                wb.save(out_path)
                print(f"[{filename}] progression : {done} prompt(s) cette passe.")
    except QuotaEpuise:
        wb.save(out_path)
        print(f"[{filename}] quota épuisé : progression sauvegardée, reprise au prochain run.")
        raise
    wb.save(out_path)
    print(f"[{filename}] terminé : {done} prompt(s) générés cette passe.")
    return out_path


def exporter_csv():
    csv_dir = os.path.join(OUTPUT_DIR, "csv")
    os.makedirs(csv_dir, exist_ok=True)
    total = 0
    for filename in sorted(os.listdir(OUTPUT_DIR)):
        if not filename.endswith(".xlsx") or filename.startswith("~$"):
            continue
        wb = openpyxl.load_workbook(os.path.join(OUTPUT_DIR, filename))
        if "Prompts_Video" not in wb.sheetnames:
            continue
        rows = list(wb["Prompts_Video"].iter_rows(values_only=True))
        if not rows:
            continue
        header = [c if c is not None else "" for c in rows[0]]
        type_col = column_index(header, "type")
        numero_col = column_index(header, "n°")
        plante = os.path.splitext(filename)[0]
        if not verifiee(plante):
            continue
        lignes = []
        for idx, row in enumerate(rows[1:], start=1):
            prompt = row[-1]
            if prompt is None or str(prompt).strip() in ("", "-"):
                continue
            base_type = ""
            if type_col is not None and type_col < len(row):
                base_type = str(row[type_col] or "").split("(")[0].strip().upper()
            if base_type in ("AUDIO", "PAUSE"):
                continue
            numero = row[numero_col] if numero_col is not None and numero_col < len(row) else None
            nom = f"{plante}-{numero:04d}" if isinstance(numero, int) else f"{plante}-{idx:04d}"
            lignes.append((nom, str(prompt)))
        if not lignes:
            continue
        with open(os.path.join(csv_dir, f"prompts-{plante}.csv"), "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.writer(f)
            writer.writerow(["nom", "prompt"])
            writer.writerows(lignes)
        total += len(lignes)
        print(f"[{filename}] export CSV : {len(lignes)} prompt(s).")
    print(f"Export CSV terminé : {total} prompt(s) dans {csv_dir}.")


def main():
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    client = GeminiClient()
    files = fetch_storyboards()
    if not files:
        print("Aucun storyboard trouvé dans zacbov/Anecdotes.")
        return
    processed = 0
    ignorees = []
    try:
        for filename, content in sorted(files.items()):
            plante = os.path.splitext(filename)[0]
            if not verifiee(plante):
                ignorees.append(plante)
                continue
            if process_file(filename, content, client):
                processed += 1
    except QuotaEpuise:
        print("Toutes les paires modèle/clé ont épuisé leur quota du jour. Arrêt propre.")
    exporter_csv()
    print(f"Terminé : {processed} fichier(s) traité(s) cette passe.")
    if ignorees:
        print(f"{len(ignorees)} storyboard(s) ignoré(s) sans rapport de vérification (sorties/verif-faits-anecdotes/).")
    if not client.pairs:
        print("Prochaine disponibilité : rechargement des quotas vers 08h00 UTC (9h00, heure de Paris).")


if __name__ == "__main__":
    main()
