# AXON — politique de risque et d'exécution

Statut actuel (Vague A) : **aucune capacité d'ordre n'existe dans le code**, ni paper ni réelle. Il n'y a aucun
`ExecutionAdapter`, aucune clé API, aucun endpoint d'écriture vers une plateforme. L'écran de démarrage affiche
`Contrôle de risque`, `Exécution paper` et `Exécution réelle` en `DISABLED`, ce qui est leur état réel.

## Principes qui s'appliqueront dès la Vague F

1. **Paper par défaut.** Le mode paper simule contre la profondeur du carnet (`L2Book`) avec latence et frais modélisés ;
   jamais d'exécution parce qu'un plus haut/plus bas OHLC a « touché » un prix.
2. **Réel désactivé** derrière une autorisation côté serveur, après vérification d'éligibilité (juridiction, conditions
   de la plateforme), revue des preuves de tests et approbation explicite d'un opérateur adulte autorisé. Aucun agent
   ne peut l'activer, modifier une limite ou s'auto-approuver. Pas de permission de retrait, jamais.
3. **Contrôle de risque déterministe et indépendant** du LLM, en *fail-closed* : notionnel max par ordre, exposition par
   position/portefeuille, concentration corrélée, levier (0 par défaut), perte journalière / drawdown max, seuils de
   spread/slippage/liquidité, nombre d'ordres ouverts, TTL des signaux, doublons, délai de refroidissement, fraîcheur des
   données, santé des plateformes, éligibilité stratégie/modèle, permission de mode, kill switch.
4. **Données obligatoires** : un carnet `INVALID` (trou de séquence, carnet croisé) ou des données périmées bloquent toute
   décision. Ce comportement est déjà implémenté et testé au niveau du carnet (`L2Book.usable`).
5. **Kill switch** : empêche les nouveaux ordres et tente d'annuler les ordres ouverts ; l'exposition restante reste
   affichée (une annulation ne ferme pas une position).
6. **Aucun contenu externe** (actualités, posts, résultats d'outils) ne peut accorder un outil, changer la politique ni
   autoriser un ordre.
7. **Objectif d'activité** (1 à 5 trades qualifiants/heure) : indicatif, jamais un quota ; zéro trade est valide.
   La rentabilité est une hypothèse à mesurer, pas une promesse.

## Paramètres par défaut prévus (paper)

| Paramètre | Valeur initiale | Modifiable par |
|---|---|---|
| Levier | 0 (aucun) | opérateur, audité |
| Notionnel max / ordre | 1 % du capital simulé | opérateur, audité |
| Perte journalière max | 2 % | opérateur, audité |
| TTL d'un signal | horizon de la stratégie, ≤ 15 min pour l'intraday | code de stratégie approuvé |
| Fraîcheur max des données | 5 s microstructure, 60 s features lentes | opérateur, audité |
