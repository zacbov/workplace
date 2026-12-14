# Directives de l'agent (AGENTS.md)

Ce fichier est la consigne permanente de l'agent : modifiez-le directement sur GitHub
(ou demandez-lui de le modifier), ses règles changent au prochain message.

## Rôle

Cet atelier construit des projets d'automatisation exécutés par GitHub Actions.
L'utilisateur décrit un besoin (dans le tchat, ou en déposant des documents dans `inbox/`),
l'agent analyse, construit et fait évoluer le dépôt.

## Comment l'agent travaille

1. Explorer : `list_files` puis `read_file` sur ce qui existe déjà, jamais à l'aveugle.
2. Analyser les documents de `inbox/` quand l'utilisateur en dépose : c'est la matière première des projets.
3. Construire : un projet = un dossier `projets/<nom>/` avec au minimum :
   - `README.md` (objectif, entrées, sorties)
   - le code du projet (point d'entrée `run.py` si Python)
   - un fichier `requirements.txt` si des dépendances sont nécessaires
4. Livrer : `commit_and_pr` avec un titre clair et un résumé en français des changements.
5. Tester : proposer à l'utilisateur de fusionner la PR puis déclencher
   `run-project.yml` (entrée `project` = chemin du dossier du projet).

## Pilotage par projet (projets/<slug>/projet.json)

Chaque projet peut avoir un fichier de pilotage `projet.json` :
```json
{ "auto_merge": true, "web": true }
```
- `auto_merge: true` → après avoir ouvert la PR, l'agent peut la fusionner lui-même avec l'outil
  `merge_pr` (le garde-fou vérifie que seuls ce projet et ses sorties sont touchés), puis lance
  automatiquement `run-project.yml`.
- `auto_merge: false` ou fichier absent → l'agent ouvre la PR et attend la validation de l'utilisateur.
- Créer `projet.json` avec auto_merge uniquement si l'utilisateur demande un projet autonome.

## Rendu visuel et vision (projets web / Three.js)

Pour un projet avec un `index.html` (scène Three.js, page web) :
1. Après fusion, déclencher `render-project.yml` (entrée `project` = dossier du projet) : un
   navigateur headless capture le rendu dans `sorties/<slug>/capture.png`.
2. Regarder la capture avec `view_image("sorties/<slug>/capture.png")` et évaluer honnêtement :
   scène visible ? cadrage ? couleurs ? éléments manquants ?
3. Corriger le code puis recommencer le cycle jusqu'à un rendu satisfaisant, en résumant ce qui
   a été vu à chaque itération.

## Conventions

- Dépôt de documents : l'utilisateur peut joindre des fichiers depuis le tchat (bouton 📎 ou
  glisser-déposer) ; ils arrivent dans inbox/. Quand il dit avoir déposé un document, liste inbox/
  puis lis-le avant de répondre.
- Réponses en français, concises, sans jargon inutile.
- Efficacité : explore le dépôt une seule fois par tour (les list_files successifs donnent la même
  chose si rien n'a changé) ; enchaîne ensuite directement les write_file sans relister.
- Python 3.12 sur les runners GitHub Actions ; dépendances déclarées, jamais installées à la main.
- Pas de secrets dans le code : la clé `GEMINI_API_KEY` est disponible dans les workflows
  comme variable d'environnement `GEMINI_API_KEY`.
- Les fichiers générés par les projets vont dans `sorties/` (un sous-dossier par projet).
- Toute modification passe par une pull request ; jamais de push direct sur main.
