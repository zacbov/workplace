"""Enrichit chaque ligne des storyboards EGO d'un prompt vidéo (visuel + bruitages).

Incrémental : la feuille Prompts_Video est créée puis reprise d'un run à l'autre ;
les lignes PAUSE (silences) sont ignorées et les lignes déjà pourvues ne sont
jamais refaites. En cas de quota épuisé, la progression est sauvegardée et le
prochain run reprend là où celui-ci s'est arrêté. Aucun texte de remplacement :
une ligne sans prompt reste simplement à faire.
"""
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


def column_index(header, keyword):
    for i, cell in enumerate(header):
        if cell and keyword in str(cell).strip().lower():
            return i
    return None


def row_scene(header, row, section_col, type_col, contenu_col):
    parts = []
    for col in (section_col, type_col, contenu_col):
        if col is not None and col < len(row) and row[col] is not None and str(row[col]).strip():
            parts.append(f"{header[col]} : {row[col]}")
    if parts:
        return "\n".join(parts)
    return " - ".join(str(c) for c in row if c is not None and str(c).strip())


def process_file(filename, content, client):
    out_path = os.path.join(OUTPUT_DIR, filename)
    source = openpyxl.load_workbook(io.BytesIO(content))
    main_sheet = source[source.sheetnames[0]]
    rows = list(main_sheet.iter_rows(values_only=True))
    if not rows:
        print(f"[{filename}] fichier source vide, ignoré.")
        return None

    header = list(rows[0])
    type_col = column_index(header, "type")
    contenu_col = column_index(header, "contenu")
    section_col = column_index(header, "section")

    if os.path.exists(out_path):
        wb = openpyxl.load_workbook(out_path)
        sheet = wb["Prompts_Video"]
        pending = sum(1 for r in sheet.iter_rows(min_row=2) if len(r) > len(header) and r[len(header)].value is None)
        print(f"[{filename}] reprise : {pending} ligne(s) restante(s).")
    else:
        wb = openpyxl.Workbook()
        sheet = wb.active
        sheet.title = "Prompts_Video"
        sheet.append(header + ["Prompt Vidéo (Visuel & Bruitages)"])
        for row in rows[1:]:
            sheet.append(list(row) + [None])

    done = 0
    try:
        for r_idx, row in enumerate(sheet.iter_rows(min_row=2), start=2):
            cells = list(row)
            if len(cells) <= len(header):
                continue
            prompt_cell = cells[len(header)]
            if prompt_cell.value is not None:
                continue
            source_row = rows[r_idx - 1]
            base_type = ""
            if type_col is not None and type_col < len(source_row):
                base_type = str(source_row[type_col] or "").split("(")[0].strip().upper()
            if base_type == "PAUSE":
                prompt_cell.value = "-"
                continue
            scene = row_scene(header, source_row, section_col, type_col, contenu_col)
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


def main():
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    client = GeminiClient()
    files = fetch_storyboards()
    if not files:
        print("Aucun storyboard trouvé dans zacbov/Anecdotes.")
        return
    processed = 0
    try:
        for filename, content in sorted(files.items()):
            if process_file(filename, content, client):
                processed += 1
    except QuotaEpuise:
        print("Toutes les paires modèle/clé ont épuisé leur quota du jour. Arrêt propre.")
    print(f"Terminé : {processed} fichier(s) traité(s) cette passe.")
    if not client.pairs:
        print("Prochaine disponibilité : rechargement des quotas vers 08h00 UTC (9h00, heure de Paris).")


if __name__ == "__main__":
    main()
