# Comprendre les panneaux FloorPredict

[English version](panel.md) · [Installer le panneau](README-fr.md)

Ce guide explique, champ par champ, ce que montrent les panneaux FloorPredict de la carte Equinox.
Aucune connaissance en chauffage n'est nécessaire.

**L'essentiel tient en une phrase : lisez la première ligne du panneau « Maintenant », et jetez un œil aux
voyants de « Santé » si quelque chose vous étonne.** Le reste est là pour les curieux.

Les images montrent un salon d'exemple, calculé par simulation. Vos chiffres seront différents, et c'est
normal.

## Trois idées pour tout comprendre

- **Un plancher chauffant a de l'élan.** La dalle stocke la chaleur et continue de chauffer la pièce
  longtemps après l'arrêt. FloorPredict coupe donc avant que la température demandée soit atteinte : la
  dalle finit le travail.
- **FloorPredict prévoit, puis vérifie.** Il calcule la suite avec un modèle simplifié de la pièce, et
  corrige ce calcul à chaque nouvelle mesure de la sonde. Les heures annoncées sont des estimations :
  elles bougent, c'est leur rôle.
- **Il chauffe par longues périodes.** Quelques chauffes de plusieurs heures par jour sont un
  fonctionnement normal. Un chauffage arrêté alors qu'il manque un ou deux dixièmes de degré l'est aussi.

## Ouvrir les panneaux

Dans le menu de la carte Equinox (les trois points), choisissez **Régulation**. Trois panneaux s'affichent :
[Maintenant](#maintenant), [24 heures](#24-heures) et [Santé](#santé).

Le bouton **Afficher le diagnostic**, en bas de « Santé », en ajoute quatre autres, plus techniques :
[Apprentissage](#apprentissage), [États du modèle](#états-du-modèle), [Prévisions](#prévisions) et
[Modèle et actions](#modèle-et-actions). Vous pouvez vous en passer entièrement.

**Les couleurs :** vert, tout va bien ; bleu, une information ; gris, rien de particulier ; orange, à
regarder ; rouge, il manque quelque chose. Deux tirets (`--`) veulent dire « pas de valeur pour
l'instant ».

---

## Maintenant

*Que fait le chauffage, et que va-t-il se passer ensuite ?*

![Panneau Maintenant pendant une chauffe](images/now-fr.png)

Sur cette image, le chauffage est en marche. Il fait 19,29 °C pour 19,5 °C demandés. FloorPredict
pense couper vers 12 h 33, et la pièce finira de monter toute seule.

### La phrase du haut

| Ce que vous lisez | Ce que cela veut dire |
|---|---|
| **Chauffe, coupure prévue** | Le chauffage est en marche et l'heure d'arrêt est déjà estimée. |
| **Chauffe** | Le chauffage est en marche. L'arrêt n'est pas prévu dans les 8 prochaines heures (la pièce part de loin, par exemple), ou n'est pas encore estimé. |
| **Dernier cycle de chauffe** | Le chauffage va s'arrêter dans les minutes qui viennent. |
| **Arrêté, l'air monte encore** | Le chauffage est coupé, mais la dalle rend sa chaleur : la température continue de monter. |
| **Arrêté, rallumage prévu** | La pièce est à température. L'heure du prochain allumage est estimée. |
| **Arrêté** | Rien à faire pour l'instant : pas de rallumage prévu dans les 12 prochaines heures, ou décision suivante en attente. |
| **Chauffage à l'arrêt** | Le thermostat n'est pas en mode chauffage. Remettez-le en marche si vous voulez chauffer. |
| **Délestage en cours** | Le gestionnaire de puissance de Versatile Thermostat a coupé le chauffage. Il reprendra seul. |
| **Régulation de secours** | FloorPredict n'utilise pas son modèle. Il chauffe comme un thermostat ordinaire : marche sous la consigne moins 0,3 °C, arrêt à la consigne plus 0,2 °C. Voir [Santé](#santé). |
| **Diagnostic FloorPredict indisponible** | Le panneau ne reçoit rien. Vérifiez que ce thermostat utilise bien FloorPredict. |

### Les messages qui peuvent s'ajouter

| Message | Ce que cela veut dire | À faire |
|---|---|---|
| **Rallumage différé** | Il fait un peu frais, mais la dalle a encore de quoi réchauffer la pièce. FloorPredict attend, 3 heures au plus. | Rien. |
| **Délai minimal entre deux chauffes** | Le chauffage vient de s'arrêter, il patiente avant de repartir (une heure par défaut). Si la pièce est nettement trop froide, il n'attend pas. | Rien. |
| **Coupure de sécurité : l'air dépasse la consigne** | La pièce a dépassé la température demandée de la marge prévue (0,3 °C par défaut), souvent à cause du soleil ou après une baisse de la consigne. | Rien, sauf si cela revient souvent. |
| **Coupure de sécurité : la dalle estimée atteint 27 °C** | Le modèle calcule une dalle chaude et arrête la chauffe. C'est une température calculée, pas mesurée : elle ne remplace pas la protection de votre plancher. | Rien si c'est passager. |
| **Consigne non atteinte : la dalle estimée limite la chauffe** | Depuis un jour ou plus, la pièce reste trop froide parce que cette limite de 27 °C arrête la chauffe. | Vérifiez la puissance et la surface déclarées dans les réglages. |

### Les champs

| Champ | Ce que cela veut dire |
|---|---|
| **FloorPredict** | La version de FloorPredict qui pilote réellement la pièce. |
| **Dernier relevé d'air** | L'heure de la dernière température utilisée par FloorPredict. |
| **Dernier message de la sonde** | L'heure à laquelle la sonde a donné signe de vie pour la dernière fois. Elle peut être plus récente que le dernier relevé, quand la température n'a pas changé. |
| **Dernière décision il y a** | Le temps écoulé depuis que FloorPredict a choisi de chauffer ou non. Il décide surtout à chaque début de cycle. |
| **Air mesuré** | La température de la pièce, donnée par la sonde. |
| **Consigne** | La température que vous demandez. |
| **Puissance (cycle en cours)** | La part du cycle pendant laquelle le plancher chauffe. 100 % : il chauffe tout le cycle. 40 % sur un cycle de 30 minutes : il chauffe 12 minutes puis s'arrête. 0 % : il est coupé. |
| **Extérieur** | La température dehors, donnée par la sonde extérieure réglée dans Versatile Thermostat. |
| **Prochain événement** | Ce qui est attendu ensuite : **Coupure** (le chauffage s'arrêtera), **Pic de l'air** (la pièce atteindra son maximum) ou **Rallumage** (le chauffage repartira). Si c'est encore loin : **Pas de coupure avant 8 h** ou **Pas de rallumage avant 12 h**. **Aucun** : rien n'est annoncé. |
| **Modèle** | **Utilisé** : tout est normal. **Secours (marche/arrêt)** : FloorPredict se comporte comme un thermostat ordinaire. **Absent** : aucune puissance n'est déclarée pour la pièce. **Inactif** : FloorPredict ne pilote pas ce thermostat en ce moment. |
| **Heure estimée** | L'heure prévue de cet événement. |
| **Dans** | Le temps qui reste avant cet événement. |
| **Air visé au pic** | Pendant une chauffe : la température la plus haute que la pièce doit atteindre après la coupure. C'est normalement votre consigne. |
| **Pic prévu** | Après la coupure : la température la plus haute que la pièce devrait atteindre. |
| **Seuil de rallumage** | À l'arrêt : la température sous laquelle le chauffage pourra repartir, 0,1 °C sous la consigne par défaut. |
| **Puis rallumage vers** | Après la coupure : l'heure estimée du prochain allumage, une fois le maximum passé. |

Les dernières lignes changent selon la situation. Voici le même panneau juste après une coupure :

![Panneau Maintenant après la coupure, l'air monte encore](images/now-rising-fr.png)

Le chauffage est arrêté (0 %), la pièce devrait monter jusqu'à 19,52 °C vers 7 h 10, et le chauffage
repartir vers 8 h 45.

---

## 24 heures

*Comment s'est passée la dernière journée ?*

![Panneau 24 heures](images/24-hours-fr.png)

**Air, consigne et puissance (24 h).** Le premier graphique compare la température de la pièce à celle que vous demandez, le second montre quand
le plancher a chauffé. Une douce vague autour de la consigne est le signe d'un bon fonctionnement.
Regardez l'échelle avant de vous inquiéter : sur l'image, toute la vague tient dans 0,3 °C.

| Champ | Ce que cela veut dire |
|---|---|
| **Air mesuré** (courbe) | La température de la pièce. |
| **Consigne** (courbe) | La température demandée. |
| **Puissance** (courbe) | 100 : le plancher chauffe tout le cycle. 0 : il est arrêté. Entre les deux : il ne chauffe qu'une partie du cycle. |
| **Chauffes** | Le nombre d'allumages sur la période. |
| **Temps de chauffe** | La durée totale de chauffe, ramenée à la pleine puissance : deux heures à 50 % comptent pour une heure. Ce n'est pas une consommation électrique. |
| **Part du temps** | Le même temps de chauffe, en pourcentage de la période. Plus il fait froid, plus il monte. S'il reste proche de 100 % et que la pièce est trop froide, le plancher chauffe déjà tout ce qu'il peut. |
| **Air minimum** | La température la plus basse de la période. |
| **Air maximum** | La température la plus haute de la période. |
| **Période couverte** | La durée réellement prise en compte. Elle est plus courte qu'un jour juste après l'installation. |

---

## Santé

*FloorPredict a-t-il tout ce qu'il lui faut ?*

![Panneau Santé](images/health-fr.png)

Si les voyants sont verts, tout va bien. Un voyant orange isolé n'est pas une panne : laissez passer une
heure ou deux avant de chercher.

| Voyant | Vert | Autre couleur : ce que cela veut dire, et quoi faire |
|---|---|---|
| **Modèle thermique** | **Chargé et utilisé** | **Écarté (secours)** : les prévisions se sont trop éloignées des mesures. La pièce reste chauffée, plus simplement, et le modèle revient seul quand l'accord est retrouvé. **Absent** : déclarez la puissance du plancher dans les réglages. **FloorPredict inactif** : il ne pilote pas ce thermostat. |
| **Modèle et mesure** | **Accord normal** : la dernière prévision était juste à 0,1 °C près. | **Écart inhabituel** : la pièce n'a pas réagi comme prévu. Le soleil, du monde, une fenêtre ouverte ou un appareil qui chauffe suffisent. À regarder seulement si cela dure. |
| **Apprentissage** | **Prévisions évaluées** : FloorPredict a pu comparer ses prévisions à la réalité. | **Aucune prévision évaluée** : normal pendant environ 1 h 30 après l'installation, une adaptation ou une réinitialisation. |
| **Valeur de température** | **Valeur récente** : une nouvelle température est arrivée il y a moins de 45 minutes. | **Pas de nouvelle valeur depuis 45 min** : souvent, la température n'a simplement pas changé. Regardez le voyant suivant. |
| **Communication de la sonde** | **Message récent** : la sonde a donné signe de vie il y a moins de 45 minutes. | **Pas de message depuis 45 min** : certaines sondes se taisent quand rien ne change. Si cela dure, vérifiez la pile et la portée radio. Après 3 heures de silence par défaut, FloorPredict passe à la puissance de secours. |
| **Datation de la valeur** | **Datée par la sonde** ou **Datée par VTherm** : on sait de quand date la température. | **Datée à la lecture** : l'heure est celle où FloorPredict a lu la valeur, cela fonctionne. **Date inconnue : valeur non utilisée** : FloorPredict attend une mesure dont il connaît l'heure. **Non déclarée** : pas d'information. |

Un voyant qui affiche **Inconnu** attend simplement sa première donnée.

### État de l'apprentissage

FloorPredict part de réglages communs à toutes les pièces, puis les ajuste à la vôtre, par petits pas et sur
plusieurs jours. Un ajustement est d'abord mis à l'essai, puis gardé seulement s'il fait mieux. **Il n'y a
rien à faire, et la pièce est chauffée normalement pendant ce temps**, quel que soit l'état affiché.

| État affiché | Ce que cela veut dire |
|---|---|
| **A priori commun** | FloorPredict utilise les réglages de départ. |
| **Apprentissage** | Il observe la pièce. |
| **Candidat en validation** | Un ajustement est à l'essai. |
| **Jeu appris validé** | Un ajustement a fait ses preuves, il est conservé. |
| **Retour au dernier jeu fiable** | L'essai n'a pas convaincu : FloorPredict a repris les réglages précédents. |
| **Données insuffisantes** | L'essai n'a pas pu être départagé à temps. Les réglages précédents sont repris, un autre essai viendra. |

| Champ | Ce que cela veut dire |
|---|---|
| **Raison** | L'explication détaillée de l'état de l'apprentissage, en termes techniques. Sur l'image : l'essai n'a pas encore fait mieux que les réglages précédents, et il sera abandonné s'il n'y parvient pas. |
| **Source du modèle** | L'origine des réglages utilisés. `prior:…` : réglages de départ. `learned:provisoire` : ajustement à l'essai. `learned:validé` : ajustement conservé. `learned:retour` : retour aux réglages précédents. `file:…` : fichier que vous avez fourni. |
| **Dernière adaptation** | La date du dernier ajustement mis à l'essai. `--` s'il n'y en a pas encore eu. |
| **Afficher le diagnostic** / **Masquer le diagnostic** | Ajoute ou retire les quatre panneaux techniques, sur toutes vos cartes à la fois. Le chauffage n'en est pas modifié. |

---

## Les panneaux techniques

Rien de ce qui suit n'est nécessaire au quotidien. Ces panneaux servent à comprendre un comportement
surprenant, ou à donner des détails quand vous demandez de l'aide.

## Apprentissage

*Comment FloorPredict s'est-il ajusté à ma pièce ?*

![Panneau Apprentissage](images/learning-fr.png)

**Multiplicateurs en service.** Ce sont trois réglages fins. 1,00 veut dire « comme au départ » ; ils
restent toujours entre 0,5 et 2.

| Champ | Ce que cela veut dire |
|---|---|
| **Gain effectif ×** | L'effet du chauffage sur la pièce. Sous 1, la pièce se réchauffe moins que prévu au départ ; au-dessus, davantage. L'isolation, les pièces voisines et la puissance réelle jouent ensemble : ce chiffre ne mesure aucune des trois séparément. |
| **Échelle de temps ×** | Le rythme de la pièce. Au-dessus de 1, elle se réchauffe et se refroidit plus lentement que prévu au départ. |
| **Restitution ×** | La facilité avec laquelle la dalle passe sa chaleur à l'air. Au-dessus de 1, elle la donne plus vite. |

**Repère de service (24 h et 2 épisodes requis).** Avant d'essayer un ajustement, FloorPredict note d'abord comment la pièce est tenue, pour
pouvoir comparer ensuite. Il lui faut 24 heures et 2 épisodes.

| Champ | Ce que cela veut dire |
|---|---|
| **Maintien observé** | Le nombre d'heures pendant lesquelles la tenue de la température a pu être observée, à consigne stable. |
| **Épisodes informatifs** | Le nombre de chauffes ou de refroidissements assez longs pour apprendre quelque chose. |
| **Séquences dans le tampon (7 j)** | Le nombre de ces épisodes gardés en mémoire sur les 7 derniers jours. Une pièce peu chauffée en a peu et apprend plus lentement. |

**Décisions de l'apprentissage.** Des refus et des retours sont normaux : ils montrent que FloorPredict ne
garde pas un réglage qui n'a pas fait ses preuves.

| Champ | Ce que cela veut dire |
|---|---|
| **Adaptations validées** | Le nombre d'ajustements conservés. |
| **Refus** | Le nombre d'ajustements abandonnés parce qu'ils faisaient moins bien. |
| **Retours** | Le nombre de fois où FloorPredict a repris les réglages précédents, refus compris. |
| **Réessais** | Le nombre d'ajustements essayés de nouveau après un premier échec. |

---

## États du modèle

*Que calcule FloorPredict en ce moment, et pourquoi a-t-il décidé cela ?*

![Panneau États du modèle](images/model-states-fr.png)

FloorPredict se représente la pièce en trois blocs : la dalle, l'air et les murs. Seul l'air est mesuré. Les
deux autres sont des **valeurs de calcul**, utiles pour prévoir, mais qu'aucun thermomètre ne retrouverait
exactement.

| Champ | Ce que cela veut dire |
|---|---|
| **Dalle estimée** | La température de dalle calculée. Ce n'est pas la température de surface de votre sol. |
| **Air estimé** | La température de l'air selon le modèle. Elle doit rester très proche de l'air mesuré. |
| **Murs estimés** | Un bloc qui représente tout ce qui est lent dans la pièce, entre l'intérieur et l'extérieur. Une valeur basse en hiver (8,89 °C sur l'image) est normale : ce n'est pas la température de vos murs. |
| **Air mesuré** | La température donnée par la sonde. |
| **Innovation (mesuré − prédit)** | La surprise à la dernière mesure. 0 : la prévision était exacte. Positive : il fait plus chaud que prévu. Négative : plus froid. |
| **Somme des innovations** | Le total de ces surprises depuis la dernière réinitialisation. Si elle grandit toujours dans le même sens, le modèle se trompe toujours du même côté. |
| **Dernière raison** | Le motif de la dernière décision, sous forme de mot-clé. Voir [la liste](#les-mots-clés-de-dernière-raison). |
| **Décisions** | Le nombre de décisions prises. |
| **Recalages** | Le nombre de fois où une mesure a servi à corriger le calcul. |
| **Pic prédit** | La température maximale que la pièce atteindrait si le chauffage était coupé maintenant. |
| **Pic visé** | La température maximale souhaitée, normalement la consigne. |
| **Prédit − visé** | L'écart entre les deux. Tant qu'il est négatif, il faut encore chauffer. Quand il arrive à 0, c'est le moment de couper. |
| **Pic dans** | Le temps entre la dernière décision et ce maximum. 0 s : la pièce ne monterait plus si l'on coupait tout de suite. |
| **Commande** | La puissance demandée par FloorPredict pour le cycle. |
| **Puissance moyenne (intervalle)** | La puissance réellement appliquée en moyenne entre les deux derniers calculs. |
| **Dernier allumage** | L'heure du dernier démarrage du chauffage. |
| **Dernière coupure** | L'heure du dernier arrêt. |
| **Attente de montée depuis** | Si FloorPredict retarde un rallumage parce que la dalle a encore de la chaleur à donner, l'heure où cette attente a commencé. Sinon `--`. |

**Air mesuré et nœuds estimés (12 h).** Un « nœud » est l'un des trois blocs. Les courbes **Air mesuré** et
**Air estimé** doivent presque se confondre. La courbe **Dalle estimée** monte pendant les chauffes et
redescend ensuite. **Consigne** et **Puissance** servent de repères.

**Innovation et murs estimés (12 h).** La courbe **Innovation** doit osciller autour de zéro. La courbe
**Murs estimés** bouge très lentement.

### Les mots-clés de Dernière raison

| Mot-clé | Ce que cela veut dire |
|---|---|
| `heating` | La chauffe continue. |
| `relight` | Le chauffage redémarre. |
| `cut_partial` | Dernier cycle : le chauffage s'arrêtera avant la fin. |
| `cut_peak` | Coupure normale : la dalle a assez de chaleur pour finir. |
| `idle` | À l'arrêt, la pièce est assez chaude. |
| `rising` | Rallumage retardé : la dalle va encore réchauffer la pièce. |
| `min_off_hold` | Attente du délai minimal entre deux chauffes. |
| `min_on_hold` | Une chauffe commencée va jusqu'au bout de son premier cycle. |
| `hard_cut` | Coupure de sécurité : il fait trop chaud dans la pièce. |
| `slab_cut` | Coupure de sécurité : la dalle calculée atteint 27 °C. |
| `off`, `shedding` | Chauffage arrêté par le thermostat, ou par le délestage. |
| `sensor_dead` | La sonde ne donne plus de nouvelles. |
| `no_model` | Aucune puissance n'est déclarée. |
| `fallback_…` | Régulation de secours, sans modèle. |

---

## Prévisions

*FloorPredict prévoit-il juste ?*

![Panneau Prévisions](images/forecasts-fr.png)

FloorPredict note ses prévisions, attend, puis compare avec la vraie température, 1, 2 et 4 heures plus
tard. Il y a une colonne par échéance. **Les lignes à regarder sont les erreurs moyennes : quelques
centièmes ou un dixième de degré sont de bons résultats.**

Le panneau a deux tableaux : **Apprentissage : prévisions figées toutes les 30 min**, qui sert à juger les
ajustements, et **Régulation : montée libre prévue à chaque coupure**, qui dit si la température a bien
continué de monter comme prévu après l'arrêt.

| Champ | Ce que cela veut dire |
|---|---|
| **Évaluées** à 1 h, 2 h, 4 h | Le nombre de prévisions comparées à la réalité. |
| **Non évaluables** à 1 h, 2 h, 4 h | Le nombre de prévisions impossibles à vérifier, faute de mesure au bon moment par exemple. |
| **Annulées** à 1 h, 2 h, 4 h | Le nombre de prévisions abandonnées parce que le chauffage a changé d'état entre-temps. C'est normal, et fréquent à 4 h. |
| **Biais** à 1 h, 2 h, 4 h | La tendance. Positif : il fait en général plus chaud que prévu. Négatif : plus froid. Proche de 0 : pas de tendance. |
| **Erreur moyenne** à 1 h, 2 h, 4 h | L'écart habituel, sans tenir compte du sens. Plus c'est petit, mieux c'est. |
| **Erreur max** à 1 h, 2 h, 4 h | Le plus gros écart rencontré. Un après-midi très ensoleillé peut suffire à le creuser. |

Une colonne « 4 h » à 0 ou à `--` n'est pas un défaut : le chauffage change souvent d'état en moins de
quatre heures.

---

## Modèle et actions

*Avec quels réglages FloorPredict calcule-t-il ? Et comment repartir de zéro ?*

![Panneau Modèle et actions](images/model-actions-fr.png)

Ces nombres décrivent un modèle simplifié qui se comporte comme votre pièce. Ils ne donnent ni
l'épaisseur de votre dalle, ni la qualité de votre isolation. Il n'y a rien à y régler.

| Champ | Ce que cela veut dire |
|---|---|
| **Version du plugin** | La version de FloorPredict. |
| **Puissance du modèle** | La puissance utilisée dans les calculs : celle de départ, corrigée par le gain effectif. Elle peut donc différer de la puissance déclarée, et ce n'est pas une mesure. |
| **Constante rapide** | Le rythme des réactions les plus rapides de la pièce, comme la dalle qui passe sa chaleur à l'air. |
| **Constante moyenne** | Le rythme intermédiaire. |
| **Constante lente** | Le rythme le plus lent, celui de l'ensemble du bâtiment sur plusieurs jours. |
| **Constantes** ci-dessus | Une durée en heures : plus elle est longue, plus la réaction est lente. |

**Paramètres effectifs (a priori × multiplicateurs, modèle équivalent).** Ce sont les réglages de départ,
corrigés par l'apprentissage.

| Champ | Ce que cela veut dire |
|---|---|
| **C dalle**, **C air**, **C murs** | La quantité de chaleur que chaque bloc peut stocker. Plus le nombre est grand, plus le bloc change lentement. « C air » compte aussi les meubles et tout ce qui suit la température de l'air. |
| **G dalle–air**, **G air–murs** | La facilité avec laquelle la chaleur passe d'un bloc à l'autre. |
| **G air–extérieur**, **G murs–extérieur** | La facilité avec laquelle elle s'échappe dehors, directement ou à travers les murs. |

### Les boutons

Chaque bouton demande une confirmation. En fonctionnement normal, vous n'en avez pas besoin.

| Bouton | Ce qu'il fait | Quand s'en servir |
|---|---|---|
| **Réinitialiser l'apprentissage** | Oublie les ajustements propres à votre pièce et repart des réglages de départ. Il faut ensuite plusieurs jours pour réapprendre. | Après un gros changement : travaux d'isolation, nouveau revêtement de sol, sonde déplacée. |
| **Recharger le modèle** | Relit le fichier de modèle de la pièce. | Seulement si vous avez écrit ou modifié ce fichier vous-même. |
| **Réinitialiser l'état** | Oublie les températures calculées, les heures de chauffe et les statistiques de prévision. | Après des mesures fausses, par exemple une sonde mal réglée puis corrigée. |
