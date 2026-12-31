# Générateur de Prompts Vidéo pour Anecdotes de Plantes

Ce projet récupère les fichiers Excel des anecdotes de plantes depuis le dépôt `zacbov/Anecdotes`, analyse chaque partie d'histoire, et ajoute une nouvelle feuille `Prompts_Video` contenant toutes les colonnes d'origine ainsi qu'une nouvelle colonne avec des prompts vidéo optimisés pour les générateurs d'images/vidéos (Runway, Sora, Kling, Luma).

## Spécifications des Prompts
- **Visuel** : Description de l'action, cadrage, sujet et lumière.
- **Bruitages** : Description des effets sonores et bruits d'ambiance.
- **Contraintes** : Sans musique, sans voix off et sans dialogue.

## Entrées
- Fichiers `.xlsx` téléchargés depuis `https://github.com/zacbov/Anecdotes`.

## Sorties
- Fichiers Excel enrichis enregistrés dans `sorties/anecdotes-video-prompts/`.
- Export CSV dans `sorties/anecdotes-video-prompts/csv/` : un fichier `prompts-<plante>.csv` par plante (colonnes `nom,prompt`, uniquement les prompts terminés, sans les lignes AUDIO/PAUSE). Format prévu pour l'import en lot dans un générateur vidéo comme Google Flow.
