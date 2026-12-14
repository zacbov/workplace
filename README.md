# Workplace — atelier IA piloté par tchat

Un tchat où vous décrivez ce qu'il faut faire ; l'agent IA analyse le dépôt,
construit ou modifie les projets d'automatisation, et livre son travail en pull request.
Les projets tournent ensuite sur GitHub Actions, gratuitement.

```
Vous ←→ Tchat (Worker Cloudflare) ←→ Agent (API Gemini, palier gratuit)
                                        ↓ décide et prépare
                              Pull request sur ce dépôt ← vous approuvez
                                        ↓ après fusion
                              GitHub Actions exécute les projets
```

## Mise en place (une fois, ~10 minutes)

### 1. Secret GitHub

Créez un *personal access token* fine-grained : [github.com/settings/personal-access-tokens/new](https://github.com/settings/personal-access-tokens/new)
- *Repository access* : uniquement `zacbov/workplace`
- *Permissions* : **Contents** (read & write), **Pull requests** (read & write), **Actions** (read & write)

### 2. Déployer le Worker Cloudflare

Option sans installation : [dash.cloudflare.com](https://dash.cloudflare.com) → **Workers & Pages → Create → Worker → Deploy** (nom : `workplace`) → **Edit code** → collez tout le contenu de `worker/worker.js` → **Deploy**.

En ligne de commande, si vous préférez :

```bash
cd worker
npx wrangler deploy
```

### 3. Configurer le Worker

Dans le Worker → **Settings → Variables and Secrets** :

| Type | Nom | Valeur |
| --- | --- | --- |
| Secret | `GEMINI_API_KEY` | votre clé gratuite [Google AI Studio](https://aistudio.google.com/) |
| Secret | `GITHUB_TOKEN` | le token créé à l'étape 1 |
| Variable | `GITHUB_OWNER` | `zacbov` |
| Variable | `GITHUB_REPO` | `workplace` |
| Variable | `MODEL` | `gemini-4-hydrogen` |
| Variable | `MODEL_FALLBACK` | `gemini-3.8-flash` |
| Variable | `ACCESS_CODE` | une phrase secrète de votre choix (protège le tchat) |

Puis **Secrets → GEMINI_API_KEY** du dépôt GitHub (`Settings → Secrets and variables → Actions`)
si vos projets doivent appeler Gemini pendant leurs runs.

## Utilisation

1. Ouvrez l'URL du Worker : c'est le tchat.
2. Tapez votre code d'accès une fois (il reste dans le navigateur).
3. Décrivez le travail : « analyse inbox/rapport.csv et construis un projet qui… ».
4. **Déposez vos documents directement dans le tchat** : bouton 📎 ou glisser-déposer
   (max 15 Mo par fichier) — ils arrivent dans `inbox/` du dépôt.
5. L'agent lit le dépôt, prépare les fichiers et ouvre une **pull request** — vous l'approuvez d'un clic.
   Chaque fichier créé est cliquable dans le tchat : *👁 voir sur GitHub* et *⬇ télécharger*.
6. Après fusion : Actions → **« Exécuter un projet »** → Run workflow → chemin du projet
   (ou demandez-le dans le tchat, l'agent sait le déclencher).

> Les liens *⬇ télécharger* pointent vers `raw.githubusercontent.com` : ils fonctionnent
> tant que le dépôt reste public.

## Fichiers

| Chemin | Rôle |
| --- | --- |
| `AGENTS.md` | les directives permanentes de l'agent — modifiable à tout moment |
| `worker/worker.js` | le tchat + le cerveau agent (Cloudflare Worker, zéro dépendance) |
| `inbox/` | vos documents sources |
| `projets/` | les projets construits par l'agent |
| `sorties/` | les fichiers produits par les projets |
| `.github/workflows/run-project.yml` | l'exécuteur générique de projets |
| `.github/workflows/render-project.yml` | capture d'écran headless (Three.js, pages web) |
| `scripts/render.js` | le moteur de capture (Playwright) |
| `projets/<slug>/projet.json` | pilotage par projet : `auto_merge`, etc. |

## Limites connues

- L'agent ne peut pas exécuter de code : il écrit, vous validez, Actions exécute.
- Chaque conversation consomme votre quota Gemini gratuit (rotation Hydrogen → Flash intégrée).
- Les Workers gratuits limitent à ~50 appels réseau par conversation : les très gros chantiers se font en plusieurs messages.
- L'interface n'est pas diffusée : si vous mettez le Worker sur une URL publique, gardez un `ACCESS_CODE` solide.
