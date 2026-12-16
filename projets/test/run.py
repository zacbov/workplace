import os
import json
from datetime import datetime


def main():
    output_dir = os.path.join("sorties", "test")
    os.makedirs(output_dir, exist_ok=True)

    result_path = os.path.join(output_dir, "resultat.json")
    data = {
        "status": "ok",
        "message": "Le projet test a été exécuté avec succès.",
        "timestamp": datetime.now().isoformat()
    }

    with open(result_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)

    print(f"Exécution terminée. Fichier généré : {result_path}")


if __name__ == "__main__":
    main()
