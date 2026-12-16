import os
import sys
import zipfile
import io
import requests
import openpyxl

REPO_ZIP_URLS = [
    "https://github.com/zacbov/Anecdotes/archive/refs/heads/main.zip",
    "https://github.com/zacbov/Anecdotes/archive/refs/heads/master.zip"
]
OUTPUT_DIR = os.path.join("sorties", "anecdotes-video-prompts")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")

def generate_video_prompt(text_content):
    """
    Génère un prompt vidéo décrivant l'action visuelle et les bruitages, sans musique ni voix/dialogues.
    """
    if not text_content or not str(text_content).strip():
        return ""
    
    if not GEMINI_API_KEY:
        return f"[PROMPT VIDEO EXEMPLE - Pas de clé API] Visuel: Action basée sur '{str(text_content)[:60]}...' | Bruitages: Sons d'ambiance naturelle."
    
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={GEMINI_API_KEY}"
    prompt_instructions = (
        "Tu es un expert en création de prompts vidéo pour IA (Sora, Runway Gen-3, Kling, Luma). "
        "À partir du texte d'anecdote de plante fourni, génère un prompt vidéo illustrant l'action.\n\n"
        "RÈGLES IMPÉRATIVES :\n"
        "1. PAS DE MUSIQUE.\n"
        "2. PAS DE DIALOGUES, NI VOIX OFF, NI PERSONNAGES QUI PARLENT.\n"
        "3. Décris UNIQUEMENT l'action visuelle (plans de caméra, mouvement, sujets, décor, éclairage) et les BRUITAGES (effets sonores de la scène).\n"
        "4. Structure la réponse au format : [Visuel] ... | [Bruitages] ...\n\n"
        f"Texte de la scène :\n{text_content}"
    )
    
    payload = {
        "contents": [{"parts": [{"text": prompt_instructions}]}]
    }
    
    try:
        res = requests.post(url, json=payload, timeout=30)
        res.raise_for_status()
        data = res.json()
        return data["candidates"][0]["content"]["parts"][0]["text"].strip()
    except Exception as e:
        print(f"Erreur lors de l'appel Gemini API: {e}")
        return f"[Visuel] Scène basée sur: {str(text_content)[:60]} | [Bruitages] Bruits d'ambiance."

def fetch_anecdotes_files():
    """
    Télécharge les fichiers Excel du dépôt zacbov/Anecdotes.
    """
    files_data = {}
    print("Téléchargement des anecdotes depuis GitHub...")
    
    zip_bytes = None
    for zip_url in REPO_ZIP_URLS:
        try:
            r = requests.get(zip_url, timeout=30)
            if r.status_code == 200:
                zip_bytes = r.content
                break
        except Exception as e:
            print(f"Tentative {zip_url} échouée : {e}")
            
    if not zip_bytes:
        print("Téléchargement direct via API GitHub...")
        api_url = "https://api.github.com/repos/zacbov/Anecdotes/contents"
        res = requests.get(api_url, timeout=30)
        if res.status_code == 200:
            for item in res.json():
                if item.get("name", "").endswith(".xlsx") or item.get("name", "").endswith(".xls"):
                    file_res = requests.get(item["download_url"], timeout=30)
                    if file_res.status_code == 200:
                        files_data[item["name"]] = file_res.content
        return files_data

    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as z:
        for filename in z.namelist():
            if (filename.endswith(".xlsx") or filename.endswith(".xls")) and not os.path.basename(filename).startswith("~$"):
                basename = os.path.basename(filename)
                if basename:
                    files_data[basename] = z.read(filename)
                    
    return files_data

def process_excel_file(filename, content):
    """
    Lit le fichier Excel, duplique les colonnes dans la feuille 'Prompts_Video' et ajoute les prompts générés.
    """
    print(f"Traitement de : {filename}")
    wb = openpyxl.load_workbook(io.BytesIO(content))
    
    if not wb.sheetnames:
        return None

    main_sheet = wb[wb.sheetnames[0]]
    
    if "Prompts_Video" in wb.sheetnames:
        del wb["Prompts_Video"]
        
    prompt_sheet = wb.create_sheet(title="Prompts_Video")
    
    rows = list(main_sheet.iter_rows(values_only=True))
    if not rows:
        print(f"Fichier vide : {filename}")
        return None

    header = list(rows[0])
    header.append("Prompt Vidéo (Visuel & Bruitages)")
    prompt_sheet.append(header)
    
    for row in rows[1:]:
        row_list = list(row)
        text_parts = [str(cell) for cell in row_list if cell is not None and str(cell).strip()]
        row_text = " - ".join(text_parts)
        
        if row_text.strip():
            print(f"  - Génération prompt pour : {row_text[:50]}...")
            video_prompt = generate_video_prompt(row_text)
        else:
            video_prompt = ""
            
        row_list.append(video_prompt)
        prompt_sheet.append(row_list)

    out_path = os.path.join(OUTPUT_DIR, filename)
    wb.save(out_path)
    print(f"Sauvegardé sous : {out_path}")
    return out_path

def main():
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    files = fetch_anecdotes_files()
    if not files:
        print("Aucun fichier Excel trouvé dans le dépôt zacbov/Anecdotes.")
        return

    processed_count = 0
    for filename, content in files.items():
        out_path = process_excel_file(filename, content)
        if out_path:
            processed_count += 1

    print(f"Opération terminée. {processed_count} fichier(s) enregistrés dans {OUTPUT_DIR}.")

if __name__ == "__main__":
    main()
