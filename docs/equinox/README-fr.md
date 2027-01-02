# Panneau FloorPredict pour la carte Equinox

[English version](README.md)

La carte thermostat [Equinox](https://github.com/KipK/equinox) peut afficher un panneau
« Régulation » pour chaque thermostat. Equinox n'a pas de panneau intégré pour FloorPredict : ce dossier
en fournit un, sous la forme d'un tableau personnalisé que la carte charge depuis votre
configuration Home Assistant. Merci à [KipK](https://github.com/KipK), auteur d'Equinox, qui rend
cela possible.

Sans lui, le menu d'une tuile dont le thermostat utilise FloorPredict ne propose que « Boost » et
« Historique ».

## Ce qu'il montre

**[Comprendre les panneaux](panel-fr.md)** : une image de chaque panneau et l'explication de chaque champ, en
mots simples. En bref :

**Vue standard**, pour les occupants de la maison :

1. **Maintenant** : une phrase sur ce que fait le chauffage (chauffe et coupure prévue, dernier
   cycle, arrêt pendant que la pièce monte encore, arrêt et rallumage prévu, mode sécurité ou
   dégradé, arrêt), la température mesurée, la consigne, la puissance du cycle en cours et la
   température extérieure.
2. **24 heures** : graphe de la température mesurée, de la consigne et de la puissance ; nombre
   d'impulsions de chauffe et temps de chauffe sur la période.
3. **Santé** : des voyants verts ou orange (modèle chargé et utilisé, accord du modèle avec les
   mesures, prévisions vérifiées, sonde entendue récemment) et l'état de l'apprentissage.

**Vue debug**, quatre sections de plus : adaptation (multiplicateurs en service, décisions prises),
états du modèle (températures estimées, dernière décision, pic prévu), prévisions et leurs erreurs,
modèle et actions (version du plugin, paramètres effectifs, les trois services FloorPredict).

Le panneau existe en français et en anglais et suit la langue de Home Assistant.

## Installation

La carte Equinox doit déjà être installée : FloorPredict ne l'installe pas. Suivez les instructions du
[dépôt Equinox](https://github.com/KipK/equinox). Le panneau a été essayé avec Equinox 0.5.7.

1. Créez un interrupteur : *Paramètres → Appareils et services → Entrées → Créer une entrée →
   Interrupteur*, nommé « FloorPredict debug », pour que son entité soit `input_boolean.floorpredict_debug`.
   Il fait passer de la vue standard à la vue debug.
2. Copiez `floorpredict.custom.js` de ce dossier dans votre configuration Home Assistant sous le nom
   `www/equinox/dash/custom.js` (créez les dossiers s'ils manquent).
3. Dans le YAML de chaque carte Equinox dont le thermostat utilise FloorPredict, ajoutez la dernière
   ligne :

   ```yaml
   type: custom:equinox-card
   entity: climate.ma_piece
   name: Ma pièce
   additional_dashboards: custom
   ```

4. Rechargez la page par **Ctrl+F5**. Home Assistant sert les fichiers de `/local/` avec un cache
   de 31 jours et Equinox garde le premier fichier chargé pendant toute la vie de la page : sans
   rechargement forcé (ou fenêtre privée), l'ancien fichier, ou son absence, reste en usage.

N'ajoutez pas l'option sur une carte dont le thermostat utilise un autre algorithme : le panneau n'y
afficherait rien d'utile. Une pièce passée sous FloorPredict plus tard n'a le panneau qu'une fois
l'option ajoutée à sa carte.

## Passer de la vue standard à la vue debug

Activez ou désactivez `input_boolean.floorpredict_debug`, par les boutons en bas du panneau (Equinox
demande une confirmation) ou depuis n'importe quelle carte Home Assistant. Le panneau ouvert suit à
son prochain rafraîchissement. L'interrupteur est commun à toutes les cartes.

## À chaque nouvelle version du plugin

Après chaque mise à jour de FloorPredict, recopiez `floorpredict.custom.js` (étape 2) et forcez le
rechargement de la page (étape 4). La ligne « FloorPredict » de « Maintenant » donne la version qui tourne
réellement, quel que soit le fichier du panneau ; la version pour laquelle il a été généré est écrite dans
ses premières lignes.

## Retirer le panneau

Retirez `additional_dashboards: custom` des cartes ; l'entrée « Régulation » disparaît.

## Bon à savoir

- Les heures affichées sont des prévisions du modèle équivalent à la dernière décision ; elles se
  précisent à chaque cycle.
- « Arrêté, l'air monte encore » suit le pic prévu (au moins 0,02 °C au-dessus de la température
  actuelle).
- Le temps de chauffe sur 24 heures est une durée équivalente à pleine puissance, calculée sur la
  puissance réellement appliquée. Ce n'est ni un temps de relais fermé ni une consommation.

## Pour les développeurs

`floorpredict.custom.js` est généré : ne l'éditez pas à la main. `build_custom_js.py` porte les sections,
les conditions et les textes ; `python docs/equinox/build_custom_js.py` régénère le fichier et
`--check` dit s'il est à jour (il échoue dès que la version de `manifest.json` change).
Tests : `tests/test_equinox_dashboard.py`.
