# FloorPredict pour Versatile Thermostat

<img src="custom_components/vtherm_floorpredict/brand/icon.png" alt="Icône de FloorPredict" width="96">

[English version](README.md)

> ⭐ **Ce projet vous est utile ? Pensez à
> [lui donner une étoile sur GitHub](https://github.com/jnilo1/vtherm_floorpredict).** Cela
> aide d'autres personnes à le découvrir et encourage la poursuite du développement.
>
> 💬 Questions et aide à l'installation : **[Discussions](https://github.com/jnilo1/vtherm_floorpredict/discussions)** ·
> Bug reproductible : **[ouvrir une Issue](https://github.com/jnilo1/vtherm_floorpredict/issues)**

FloorPredict est un algorithme de régulation pour **plancher chauffant électrique**, livré sous forme de
plugin pour [Versatile Thermostat](https://github.com/jmcollin78/versatile_thermostat) (VTherm) dans
Home Assistant.

Une dalle chauffée continue à rendre sa chaleur pendant des heures après l'ouverture du relais. Un
thermostat qui attend que la pièce atteigne la consigne pour couper la dépasse donc. FloorPredict fait
l'inverse : à chaque cycle, il prévoit jusqu'où la température de la pièce monterait encore si le
chauffage s'arrêtait maintenant, et il coupe dès que ce pic prévu atteint la consigne.

## Où en est le projet

FloorPredict chauffe tous les jours les neuf pièces de la maison de son auteur, et il y fonctionne très
bien. Le régulateur y est en service depuis novembre 2026, d'abord dans une seule pièce.

Il y a pris la suite d'une installation classique à **fil pilote** : un gestionnaire d'énergie Delta Dore
Starbox F02, qui donnait les ordres, et un thermostat mural Delta Dore Minor 12 par zone. Des relais
commandés par Home Assistant ont remplacé le gestionnaire et donnent maintenant les ordres sur le fil
pilote. Les thermostats muraux sont restés en place et les exécutent. Si votre installation ressemble à
celle-ci, pensez à deux réglages :

- laissez chaque thermostat mural **en mode automatique** : à l'arrêt, il ignore les ordres et la pièce
  ne chauffe pas ;
- réglez sa consigne de confort **au-dessus** de celle de Home Assistant (21 °C pour 19,5 °C dans cette
  maison), sinon il coupe avant FloorPredict.

L'essayer est simple, revenir en arrière aussi :

- vous commencez par **une seule pièce** ; vos autres thermostats ne sont pas touchés ;
- le retour tient en **un réglage** : remettez le champ **Algorithme** sur `tpi` ;
- si le modèle s'écarte trop longtemps des mesures, FloorPredict passe de lui-même à une simple
  hystérésis, jusqu'à ce qu'ils s'accordent de nouveau.

C'est la première version publique, et cette maison est pour l'instant la seule où il a servi :
câbles électriques dans une dalle béton, relais tout ou rien, cycles de 30 minutes. Si la vôtre est
différente, gardez un œil sur la première pièce pendant quelques jours avant de passer les autres, et
racontez-nous le résultat dans les
[Discussions](https://github.com/jnilo1/vtherm_floorpredict/discussions).

## Avant de commencer

- **Gardez votre limiteur de sol en service.** FloorPredict régule la température de la pièce ; il ne
  protège pas le plancher. Il ne mesure jamais la température de la dalle : il l'estime avec un
  modèle. La limite de température du sol doit être assurée par un matériel qui ne dépend pas de Home
  Assistant (thermostat ou limiteur de sol posé avec l'installation).
- **Le but est le confort :** tenir la consigne avec moins de dépassement. FloorPredict n'annonce rien
  sur la consommation.
- **Le modèle est un modèle équivalent, pas une description physique de votre maison.** Ses trois
  nœuds (dalle, air, parois) sont ajustés pour reproduire la température de la pièce ; leurs valeurs
  ne sont pas les propriétés thermiques réelles du bâtiment.

## Prérequis

| Composant | Version minimale |
|---|---|
| Home Assistant | 2026.11 |
| Versatile Thermostat | 10.6.6 |
| `vtherm_api` | 0.14.1 (installé automatiquement) |

FloorPredict pilote un thermostat de type **`over_switch`**, c'est-à-dire un relais tout ou rien. La
pièce doit avoir une sonde de température et VTherm une sonde de température extérieure. Une sonde
de pièce qui émet au moins toutes les 30 minutes est recommandée.

**Facultatif : la carte Equinox.** FloorPredict fonctionne sans elle et ne l'installe pas. Si vous voulez
le panneau « Régulation » décrit dans [Diagnostic](#diagnostic), installez vous-même la carte
[Equinox](https://github.com/KipK/equinox), version 0.5.8 ou plus récente : le panneau FloorPredict en fait
partie.

## Installation

[![Ouvrir ce dépôt dans HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=jnilo1&repository=vtherm_floorpredict&category=integration)

Si [HACS](https://hacs.xyz) est installé, ce bouton ouvre la page de FloorPredict dans votre HACS : passez
directement à l'étape 3. Sans le bouton :

1. Dans HACS, ouvrez le menu aux trois points, en haut à droite, puis **Dépôts personnalisés**.
2. Collez `https://github.com/jnilo1/vtherm_floorpredict`, choisissez le type **Intégration**, puis
   cliquez sur **Ajouter**.
3. Cherchez **Versatile Thermostat FloorPredict** dans HACS, ouvrez-le et cliquez sur **Télécharger**.
4. Redémarrez Home Assistant.
5. *Paramètres → Appareils et services → Ajouter une intégration → Versatile Thermostat FloorPredict*.
   Cette première entrée, « FloorPredict defaults », porte les réglages communs à tous vos thermostats
   FloorPredict.

*Sans HACS* : copiez `custom_components/vtherm_floorpredict` dans le dossier `custom_components` de votre
configuration Home Assistant, puis reprenez à l'étape 4.

## Passer une pièce sous FloorPredict

1. Vérifiez que la puissance de chauffe de la pièce est déclarée, soit comme puissance de l'appareil
   dans la configuration VTherm du thermostat, soit dans le réglage FloorPredict « Puissance nominale de
   chauffe ». FloorPredict met son modèle à l'échelle de cette puissance ; sans elle, il se replie sur
   une simple hystérésis.
2. Ouvrez la configuration VTherm du thermostat et, dans le champ **Algorithme**, choisissez
   `floorpredict` à la place de `tpi`. Seul ce thermostat est rechargé.
3. Facultatif : pour donner à une pièce ses propres réglages, ajoutez l'intégration une seconde fois
   (*Ajouter une intégration → Versatile Thermostat FloorPredict*), choisissez le thermostat et
   remplissez le formulaire. Sans cette entrée, la pièce utilise les réglages communs. C'est aussi là
   que vous pouvez indiquer la surface au sol de la pièce, pour que le modèle parte plus près de la
   vôtre.

Un capteur nommé **FloorPredict Diagnostics** apparaît sur l'appareil du thermostat. Son état est
`predictive` en fonctionnement normal.

Pour quitter FloorPredict, remettez le champ **Algorithme** du thermostat sur `tpi`.

## À quoi s'attendre

- **Remontée à froid.** FloorPredict chauffe sans interruption tant que le pic prévu est sous la
  consigne, puis coupe avant que la pièce n'atteigne la consigne et laisse la dalle finir la montée.
- **Maintien de la consigne.** La pièce est rallumée quand sa température descend de 0,1 °C sous la
  consigne, sauf si le modèle prévoit encore une montée qui l'y ramènera d'elle-même. Deux
  impulsions sont séparées d'au moins 60 minutes, sauf si la pièce est à plus de 0,5 °C sous la
  consigne.
- **Dernier cycle.** Le dernier cycle de chauffe avant une coupure peut être une fraction de cycle,
  pour que la coupure tombe à l'heure calculée et non à la limite de cycle suivante.
- **Garde-fous.** Deux règles ramènent à zéro une demande de chauffe :
  - sur l'**air mesuré** : quand la sonde de la pièce atteint la consigne + 0,3 °C. C'est vérifié
    à chaque décision et, en cours de chauffe, à l'appel suivant de l'algorithme (toutes les
    120 secondes au plus) ;
  - sur la **dalle estimée** : quand la température de dalle calculée par le modèle atteint 27 °C.
    C'est vérifié lors d'une décision seulement, normalement une fois par cycle, et ce n'est pas
    une mesure.

  Toutes deux ne font qu'ouvrir le relais : l'air et le sol peuvent continuer à se réchauffer avec
  la chaleur déjà stockée. Ce sont des limites logicielles ; elles ne remplacent pas le limiteur
  matériel.
- **Premiers jours.** Le modèle part d'un point de départ commun et s'adapte à la pièce (voir plus
  bas). Tant que ce n'est pas fait, les premiers pics peuvent finir quelques dixièmes de degré
  au-dessus ou au-dessous de la consigne.

## Réglages

Le même formulaire sert aux réglages communs et à chaque entrée par thermostat. Seule la surface au sol
n'est demandée que par thermostat.

| Réglage | Défaut | Plage | Effet |
|---|---|---|---|
| Puissance nominale de chauffe | 0 W | 0 à 20 000 W | Puissance du plancher de la pièce. 0 = puissance de l'appareil déclarée dans VTherm. |
| Surface au sol de la pièce (par thermostat, facultatif) | vide | 0 à 500 m² | Toute la pièce, zones sans câble chauffant comprises. Sert à dimensionner le modèle de départ. Vide = modèle dimensionné sur la puissance seule. Sans effet avec votre propre fichier de modèle. |
| Fichier du modèle 3R3C | vide | | Votre propre modèle pour la pièce (voir « Votre propre modèle »). Vide = modèle intégré. |
| Marge de coupure au-dessus de la consigne | 0 °C | −0,5 à 0,5 °C | Le chauffage s'arrête quand le pic prévu atteint consigne + marge. Négative = arrêt plus tôt. |
| Rallumage sous consigne moins | 0,1 °C | 0 à 1 °C | La pièce est rallumée quand sa température descend de cet écart sous la consigne. |
| Délai minimal entre deux impulsions | 60 min | 0 à 240 min | Repos du relais entre deux impulsions de chauffe. |
| Coupure dure au-dessus de consigne plus | 0,3 °C | 0,05 à 2 °C | Quand la température mesurée de la pièce atteint la consigne plus cette valeur, FloorPredict arrête la chauffe, quoi que dise le modèle. |
| Dernier cycle fractionnaire | activé | | Autorise un dernier cycle plus court pour que la coupure tombe à l'heure calculée. |
| Sonde muette : pas de chauffe de secours en hors-gel par temps doux | désactivé | | Voir « Si la sonde de la pièce n'émet plus ». |
| Sonde muette : seuil extérieur | 5 °C | 0 à 15 °C | À partir de ce seuil, le temps est dit doux. En dessous, une alerte de froid est envoyée si la sonde est muette. |
| Sonde muette : durée au-dessus du seuil extérieur | 24 h | 1 à 168 h | Temps doux exigé, sans interruption, avant d'arrêter la chauffe de secours. |
| Sonde muette : âge maximal de la mesure extérieure | 3 h | 0,5 à 12 h | Au-delà, la température extérieure est considérée comme inconnue. |
| Délai minimal d'activation / de désactivation | 0 s | 0 à 3 600 s | Plus courtes durées de marche et d'arrêt acceptées par votre relais. |

## Comment le modèle s'adapte

FloorPredict fait partir chaque pièce du même modèle intégré, identifié sur une pièce
réelle et mis à l'échelle de la vôtre. Si vous avez indiqué la surface au sol, elle fixe la taille du
modèle et la puissance déclarée fixe sa vitesse de chauffe : FloorPredict sait alors dès le premier jour
si votre plancher est puissant ou faible pour sa taille. Sans la surface, il met tout le modèle à
l'échelle de la puissance, comme si tous les planchers avaient la même puissance par m² (environ
70 W/m² de pièce).

Ajouter, modifier ou retirer la surface change le modèle de départ : l'adaptation de cette pièce
recommence. Les mesures déjà enregistrées sont conservées.

FloorPredict corrige ensuite trois multiplicateurs, tenus chacun entre 0,5 et 2 :

- le **gain** (de combien la pièce se réchauffe pour une puissance donnée),
- l'**inertie** (la lenteur de réaction de la pièce),
- la **restitution** (la vitesse à laquelle la dalle rend sa chaleur à la pièce).

Les règles sont volontairement prudentes :

- rien n'est proposé avant trois séquences complètes de chauffe puis de repos, et la première
  journée de mesures est écartée quand le modèle est jugé ;
- un changement par jour au plus, d'un pas d'environ 10 % ;
- un changement est d'abord appliqué à titre provisoire et comparé, sur les mesures suivantes, aux
  valeurs précédentes. Il n'est gardé que si les prévisions s'améliorent vraiment ; sinon FloorPredict
  revient aux valeurs précédentes.

Une pièce rarement chauffée s'adapte donc lentement. Les multiplicateurs en service et l'historique
des décisions sont publiés dans le capteur de diagnostic.

Le modèle, l'estimation de l'état, la loi de commande et les règles de validation sont décrits en
détail, avec leurs valeurs numériques, dans [docs/algorithm-fr.md](docs/algorithm-fr.md) (toute
personne intéressée est invitée à le lire).

### Votre propre modèle

Si vous avez identifié un modèle 3R3C pour une pièce, enregistrez-le en JSON dans
`<config>/vtherm_floorpredict/` et indiquez son nom dans le réglage « Fichier du modèle 3R3C » (laissé
vide, FloorPredict cherche un fichier au nom du thermostat, en minuscules). Le fichier porte les sept
paramètres, capacités en kJ/K et conductances en W/K :

```json
{"params": {"C_s": 1500.0, "C_a": 2937.2, "C_w": 81348.2,
            "G_sa": 104.59, "G_aw": 35.90, "G_ae": 0.50, "G_we": 146.37}}
```

Le service `vtherm_floorpredict.reload_floorpredict_model` relit le fichier sans redémarrer Home Assistant.
Charger un nouveau modèle fait repartir l'adaptation de celui-ci.

## Diagnostic

Le capteur **FloorPredict Diagnostics** de chaque thermostat a trois états possibles :

| État | Signification |
|---|---|
| `predictive` | Fonctionnement normal : les décisions sont prises sur le modèle. |
| `fallback` | Le modèle s'est écarté trop longtemps des mesures : FloorPredict régule par simple hystérésis jusqu'à ce qu'ils s'accordent de nouveau. |
| `no_model` | Ni puissance déclarée ni fichier de modèle : simple hystérésis. |

Ses attributs portent les températures estimées, le pic prévu, la raison de la dernière décision, le
prochain événement attendu, les impulsions de chauffe des dernières 24 heures et l'état de
l'adaptation. Ils sont enregistrés par le recorder.

Pour lire ces valeurs confortablement, la carte facultative
[Equinox](https://github.com/KipK/equinox) contient un panneau FloorPredict à partir de sa version 0.5.8.
Elle s'installe à part ; le panneau s'affiche ensuite tout seul. Voir
[docs/equinox](docs/equinox/README-fr.md), et [Comprendre les panneaux](docs/equinox/panel-fr.md) pour une image de chaque panneau et
l'explication de chaque champ.

### Si la sonde de la pièce n'émet plus

Après 3 heures sans aucun message de la sonde de la pièce (ou le délai du mode sécurité de VTherm
quand il est réglé), FloorPredict cesse de décider sur son modèle et applique la puissance de sécurité
configurée dans VTherm. Le fonctionnement normal reprend de lui-même à la première nouvelle mesure.

> **Chauffe de secours sur perte de la sonde d'ambiance.** Lorsque FloorPredict ne reçoit plus de
> mesure intérieure exploitable, il applique la commande de secours configurée. Le pourcentage affiché
> indique la fraction du cycle pendant laquelle la chauffe est demandée. La température de la pièce et
> celle des canalisations peuvent continuer à baisser, même si le préréglage Hors-gel est sélectionné.
> Si le bâtiment est exposé au gel, prévoyez une protection locale adaptée et faites vérifier les
> zones à risque en cas d'alerte.

FloorPredict n'augmente jamais cette puissance quand il fait plus froid : aucune mesure ne la
contrôlerait, et aucun pourcentage ne convient à toutes les maisons.

**Option : ne pas chauffer par temps doux.** Sans l'option, une pièce en hors-gel dont la sonde se tait
est chauffée à la puissance de secours même s'il fait bon dehors. Avec l'option, FloorPredict commande
0 % quand trois conditions sont réunies : le préréglage Hors-gel de VTherm est demandé (une consigne
basse réglée à la main ne suffit pas), toutes les mesures extérieures sont au-dessus du seuil depuis la
durée réglée, et la dernière est assez récente. La puissance de secours revient dès qu'une condition
manque : mesure sous le seuil, sonde extérieure muette, historique trop court après un redémarrage, ou
autre préréglage. L'option est désactivée par défaut. Une température extérieure qui reste exactement la
même plus longtemps que l'âge maximal compte comme une mesure manquante.

**Alertes.** Une notification de Home Assistant, en français ou en anglais selon sa langue, donne la
dernière mesure et son âge, la puissance commandée et la température extérieure. L'événement
`vtherm_floorpredict_event` est émis en même temps ; son champ `message` contient le même texte, prêt à
être envoyé sur un téléphone par une automatisation.

| Type de l'événement | Quand |
|---|---|
| `degraded_start` | la sonde est jugée muette (et de nouveau après un redémarrage de Home Assistant) |
| `degraded_cold` | la température extérieure passe sous le seuil pendant la panne, tout de suite |
| `degraded_reminder` | chaque jour, tant que la panne dure |
| `degraded_end` | la mesure est revenue |

L'alerte de froid et le rappel ne sont envoyés que si le thermostat est en chauffage. Après une alerte
de froid, la suivante attend que l'extérieur soit remonté de 1 °C au-dessus du seuil.

Tant que le mode sécurité de VTherm est actif, FloorPredict ne prend aucune décision et laisse VTherm
imposer sa puissance. À noter : le mode sécurité de VTherm surveille aussi la sonde extérieure ; une
température extérieure qui ne change pas pendant plus longtemps que le délai de sécurité le
déclenche.

### Si la limite de dalle retient la chauffe

FloorPredict arrête de chauffer quand son modèle estime la dalle à 27 °C (voir
[À quoi s'attendre](#à-quoi-sattendre)). Par grand froid, ou dans une pièce qui perd beaucoup de
chaleur, cette précaution peut laisser la pièce sous la consigne. Si vous avez indiqué la surface, cela
peut arriver plus souvent avec un plancher puissant pour sa taille, car le modèle estime alors sa dalle
plus chaude. FloorPredict vous le dit : sur
les 48 dernières heures, et avec au moins 24 heures observées, il compare la consigne à la température
mesurée et compte le temps passé sous cette limite. Les 6 heures qui suivent une hausse de la consigne
sont écartées. Cette alerte ne change jamais la chauffe.

Une notification de Home Assistant est envoyée une fois au début (et de nouveau après un
redémarrage de Home Assistant) et une fois au retour à la normale, avec
le même événement `vtherm_floorpredict_event` :

| Type de l'événement | Quand |
|---|---|
| `slab_limited_start` | la pièce reste en moyenne à 0,4 °C ou plus sous la consigne, et la limite de dalle a joué au moins 10 % du temps |
| `slab_limited_end` | l'écart moyen est revenu sous 0,3 °C, ou la limite joue moins de 5 % du temps |

La température de la dalle est calculée, pas mesurée : l'alerte ne veut pas dire que votre plancher est
trop petit. Vérifiez d'abord la puissance, la surface et le modèle déclarés. Les chiffres sont dans les
attributs `slab_limited` et `slab_limit` du capteur de diagnostic.

## Services

Tous trois visent un thermostat qui utilise FloorPredict.

| Service | Effet |
|---|---|
| `vtherm_floorpredict.reset_floorpredict_state` | Oublie les températures estimées et la chronologie des impulsions. Le modèle et l'adaptation sont conservés. |
| `vtherm_floorpredict.reload_floorpredict_model` | Relit le fichier de modèle. |
| `vtherm_floorpredict.reset_floorpredict_learning` | Oublie les multiplicateurs appris et revient au modèle de départ. |

## Limites connues

- **Le soleil et les autres apports gratuits ne sont pas modélisés.** Dans une pièce à grandes baies
  ensoleillées, la température peut dépasser la consigne chauffage arrêté ; FloorPredict ne peut que
  cesser de chauffer.
- **Un seul modèle de départ.** Il vient d'une pièce d'une maison. Sur une construction très
  différente (chape mince, plancher bois, dalle très légère ou très lourde), l'adaptation peut être
  plus longue ou atteindre ses bornes. Indiquer la surface aide pour la taille de la pièce et la
  puissance du plancher, pas pour le type de construction ni l'isolation. Cela a été vérifié sur des
  pièces simulées, pas encore dans de vraies pièces.
- **Planchers électriques sur relais tout ou rien seulement.** Les planchers à eau, les vannes et
  les entités climate ne sont pas pris en charge.
- Les heures affichées pour la prochaine coupure ou le prochain rallumage sont des prévisions du
  modèle ; elles se précisent à chaque cycle.

## Retirer FloorPredict

Remettez le champ **Algorithme** de chaque thermostat sur `tpi`, supprimez les entrées FloorPredict dans
*Appareils et services*, puis désinstallez l'intégration et redémarrez Home Assistant.

## FloorPredict et SmartPI

[SmartPI](https://github.com/KipK/vtherm_smartpi) est le plugin de régulation de référence pour
Versatile Thermostat, et FloorPredict lui doit beaucoup (voir les remerciements plus bas). Les deux
plugins ne sont pas concurrents : ils répondent à des questions différentes.

**SmartPI est un régulateur généraliste.** Il apprend un modèle du premier ordre de la pièce (une
capacité thermique, un taux de déperdition, plus des temps morts), en déduit les gains d'un
régulateur PI et une anticipation, et produit un pourcentage de chauffe qu'il ajuste en continu. Il
n'a besoin d'aucune connaissance préalable de la pièce et pilote aussi bien des relais que des
vannes ou des entités climate.

**FloorPredict ne fait qu'une chose : les câbles électriques dans une dalle.** Dans une telle pièce, la
chaleur va d'abord dans la dalle, qui la rend ensuite à l'air pendant plusieurs heures. Deux
conséquences :

- la pièce continue à se réchauffer longtemps après l'ouverture du relais ; le bon moment pour
  arrêter se situe donc bien avant que la consigne soit atteinte, et il dépend de la chaleur déjà
  stockée dans la dalle ;
- la dalle elle-même n'est jamais mesurée.

FloorPredict est construit autour de cette seule difficulté :

| | SmartPI | FloorPredict |
|---|---|---|
| Domaine | Tout émetteur : relais, vanne, climate | Plancher électrique sur relais tout ou rien |
| Modèle | Premier ordre (pièce) avec temps morts, appris à partir de rien | Dalle, air et parois en trois nœuds séparés, la dalle étant estimée |
| Point de départ | Aucun : il apprend la pièce | Un modèle intégré mis à l'échelle de la puissance déclarée (et de la surface si vous la donnez), puis trois corrections bornées |
| Décision | Un pourcentage de chauffe, ajusté en continu par un PI et une anticipation | Chauffer à plein, puis arrêter quand le pic prévu de la montée libre atteint la consigne |
| Relais | Modulé à chaque cycle | Longues impulsions séparées par des repos d'une heure ou plus |

Chaque choix a son prix. FloorPredict dépend d'un modèle de départ intégré (voir
[Limites connues](#limites-connues)), il ne sait rien des vannes ni des radiateurs, et il est plus
jeune et bien moins répandu que SmartPI.

En résumé : pour des radiateurs, des vannes, ou un plancher que SmartPI régule déjà à votre
satisfaction, utilisez SmartPI. FloorPredict s'adresse aux planchers électriques dont la dalle est assez
lourde pour que la pièce dépasse la consigne pendant des heures après l'arrêt du chauffage.

## Remerciements

FloorPredict n'existerait pas sans le travail de deux personnes :

- **Jean-Marc Collin** ([@jmcollin78](https://github.com/jmcollin78)), auteur de
  [Versatile Thermostat](https://github.com/jmcollin78/versatile_thermostat). FloorPredict en est un
  plugin : le thermostat, ses cycles, son mode sécurité et l'interface de plugin qui permet à un
  autre algorithme de prendre la place de TPI sont les siens.
- **KipK** ([@KipK](https://github.com/KipK)), auteur de
  [SmartPI](https://github.com/KipK/vtherm_smartpi), le premier plugin de régulation pour Versatile
  Thermostat, et de la carte [Equinox](https://github.com/KipK/equinox). La couche Home Assistant
  de FloorPredict est née d'un fork de celle de SmartPI, et le panneau FloorPredict est affiché par Equinox.

Merci à tous les deux.

## Contribuer

Les tests et l'organisation du dépôt sont décrits dans [CONTRIBUTING.md](CONTRIBUTING.md).

## Licence

FloorPredict est distribué sous [licence Apache 2.0](LICENSE). Une partie de sa couche Home Assistant
dérive de SmartPI, lui aussi sous licence Apache 2.0 : voir [NOTICE](NOTICE).
