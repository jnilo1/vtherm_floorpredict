# Panneau FloorPredict de la carte Equinox

[English version](README.md)

La carte thermostat [Equinox](https://github.com/KipK/equinox) contient, à partir de sa version **0.5.8**, un
panneau « Régulation » pour FloorPredict. Il n'y a pas de fichier à copier ni d'option à régler. Merci à
[KipK](https://github.com/KipK), auteur d'Equinox, qui l'a intégré à sa carte.

**[Comprendre les panneaux](panel-fr.md)** : une image de chaque panneau et l'explication de chaque champ, en
mots simples.

## Installation

1. Installez la carte Equinox, ou mettez-la à jour, en version 0.5.8 ou plus récente. FloorPredict ne
   l'installe pas : suivez les instructions du [dépôt Equinox](https://github.com/KipK/equinox).
2. Ajoutez une carte Equinox pour votre thermostat :

   ```yaml
   type: custom:equinox-card
   entity: climate.ma_piece
   name: Ma pièce
   ```

3. Ouvrez le menu de la carte (les trois points) et choisissez **Régulation**.

Il faut FloorPredict 1.0.0 ou plus récent. Le panneau suit la langue de Home Assistant, en français et en
anglais.

## Si « Régulation » n'apparaît pas, ou si le panneau semble ancien

- Vérifiez que le thermostat utilise bien l'algorithme FloorPredict.
- Rechargez la page par **Ctrl+F5** après une mise à jour d'Equinox : le navigateur garde l'ancienne carte en
  mémoire.
- Regardez si la carte contient la ligne `additional_dashboards`. Avec `disabled`, le panneau est masqué.
  Avec `custom`, Equinox affiche le fichier `www/equinox/dash/custom.js` de votre configuration à la place
  du panneau intégré. Retirez la ligne dans les deux cas.
- Si vous aviez copié `floorpredict.custom.js` à la main, retirez cette ligne de chaque carte. Vous pouvez
  ensuite supprimer le fichier `custom.js` et l'interrupteur `input_boolean.floorpredict_debug`, s'ils ne
  servent à rien d'autre.

## Ce qu'il montre

1. **Maintenant** : ce que fait le chauffage et ce qui va changer.
2. **24 heures** : la température, la consigne et la chauffe de la dernière journée.
3. **Santé** : des voyants pour le modèle, la sonde et l'apprentissage.

Quatre sections plus techniques suivent : **Apprentissage**, **États du modèle**, **Prévisions**, **Modèle et
actions**. Vous pouvez les ignorer au quotidien.

## Bon à savoir

- Les heures affichées sont des prévisions du modèle équivalent à la dernière décision ; elles se
  précisent à chaque cycle.
- « Arrêté, l'air monte encore » suit le pic prévu (au moins 0,02 °C au-dessus de la température
  actuelle).
- Le temps de chauffe sur 24 heures est une durée équivalente à pleine puissance, calculée sur la
  puissance réellement appliquée. Ce n'est ni un temps de relais fermé ni une consommation.

## Pour les développeurs

`floorpredict.json` est la source du panneau intégré à Equinox
(`src/data/dashboards/regulation/floorpredict.json`). Il est généré : ne l'éditez pas à la main.
`build_custom_js.py` porte les sections, les conditions et les textes ;
`python docs/equinox/build_custom_js.py` régénère le fichier, `--check` dit s'il est à jour et
`--builtin FICHIER` l'écrit dans un clone d'Equinox, pour y proposer une modification.
Tests : `tests/test_equinox_dashboard.py`.
