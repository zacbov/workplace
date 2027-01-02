# verif-faits-anecdotes

Vérification des faits des scripts EGO par Gemini, à partir des notes de relecture de Claude.

## Objectif

Claude a relu une grande partie des scripts de plantes/champignons (lots 1 à 60)
et livré des notes d'erreurs. Ce projet fait relire à Gemini, plante par plante,
le script réel (storyboard xlsx du dépôt zacbov/Anecdotes) au regard de ces notes,
et produit un **rapport d'écarts** : verdict par point (confirmé / infirmé /
nuancé / à sourcer) et reformulation proposée, prête à copier-coller.

**Aucun texte n'est remplacé dans les scripts d'origine** : la sortie est un
rapport, la correction reste manuelle.

## Entrées

- `donnees/notes-claude.json` : notes de Claude, fusionnées (294 entrées).
  Clé = slug du storyboard Anecdotes (`absinthe`, `amanite2`, `camomille2`, …),
  valeur = `{plante, gravite, points[]}`. Gravités : `danger` (ne pas publier),
  `corriger`, `verifier`, `conforme`.
- **Fichiers JSON de Claude à la racine d'Anecdotes** (source principale) : les
  prompts réécrits par Claude, nommés par plante (`absinthe.json`, …). Tout JSON
  racine dont le nom correspond à un slug noté est ajouté au prompt et fait foi
  devant les notes résumées. Quand un JSON apparaît ou change, le rapport de la
  plante est **refait automatiquement** au run suivant.
- `donnees-claude/` (optionnel) : fichiers JSON de Claude déposés dans workplace.
  Ils peuvent aussi être à **la racine du dépôt workplace** ou dans `inbox/`, peu
  importe : tout JSON dont le nom contient le slug (`girolle.json`,
  `claude-girolle.json`, …) est ramassé.
- Dépôt zacbov/Anecdotes (téléchargé à chaque run) : storyboards xlsx dans
  `storyboards/`.

## Sorties

- `sorties/verif-faits-anecdotes/<slug>.md` : un rapport par plante, nommé
  d'après le **slug du storyboard** (ex. le rapport de la petite centaurée est
  `centauree.md`) — c'est ce nom que le projet `anecdotes-video-prompts`
  vérifie pour décider de traiter une plante.

## Fonctionnement

- Lancé par le planificateur (`plan.json`, toutes les heures) ou manuellement via
  `run-project.yml` (entrée `project` = `projets/verif-faits-anecdotes`).
- Appels Gemini via le client partagé `scripts/gemini.py` (rotation modèle × clé,
  20 req/jour/paire).
- Incrémental : les rapports existants ne sont jamais refaits ; en cas de
  QuotaEpuise, la progression est sauvegardée et le prochain run reprend.

## Limites connues

- Un seul slug noté n'a pas (encore) de storyboard : `herbe-chantres` — il sera
  traité dès que son script sera généré dans Anecdotes. Les autres écarts de nom
  sont gérés par la table `ALIASES` de `run.py` (ex. `laccaire-amethyste` →
  `laccaire`, `petite-centauree` → `centauree`), vérifiés sur les titres réels.
- Les plantes du lot ~39 dont les notes originales ont été tronquées portent une
  entrée « à reprendre depuis le message original de Claude » : recoller ces
  notes pour enrichir leur rapport.
