# FloorPredict : description de l'algorithme de régulation

[English version](algorithm.md)

Ce document décrit l’algorithme de la version 1.0.1 de FloorPredict
(`custom_components/vtherm_floorpredict/floorpredict/`). Toute personne intéressée est invitée à le lire. Le mode d’emploi
figure dans le [README](../README-fr.md).

> **Protection du sol.** Avant d’activer FloorPredict, vérifiez que l’installation dispose d’un
> dispositif matériel adapté qui peut interrompre la chauffe indépendamment de Home Assistant,
> de Versatile Thermostat et de FloorPredict. Maintenez ce dispositif en service. Le seuil logiciel
> de 27 °C porte sur un état calculé du modèle (§ 4.5). Il ne garantit pas la température du
> sol fini.

Le modèle est un **modèle thermique équivalent**, ajusté sur la température de la pièce. Ses
capacités, conductances et températures internes s’interprètent dans le cadre de ce modèle.

## 1. Principe

FloorPredict commande un plancher chauffant électrique rayonnant sur relais tout ou rien. Sur
l’installation d’essai, l’émetteur est un câble noyé dans une dalle en béton et le cycle
Versatile Thermostat dure 30 minutes. La sortie de FloorPredict est une fraction de marche demandée
pour ce cycle.

La loi de commande repose sur une **coupure prédictive**.

1. Un modèle à trois nœuds (dalle, air, parois) est recalé sur les nouveaux relevés de température
   d’air.
2. À chaque décision prédictive, le modèle calcule le maximum de température d’air prévu si la
   chauffe cessait à cet instant.
3. En chauffe, FloorPredict vise une coupure au moment où ce maximum prévu atteint la cible. À
   l’arrêt, le rallumage dépend de la température mesurée, de la remontée prévue et des délais du
   § 4.4.

Trois multiplicateurs bornés peuvent adapter la réponse du modèle à la pièce (§ 7).

## 2. Modèle équivalent 3R3C

### 2.1 Équations

Les états sont $T_s$ (nœud « dalle »), $T_a$ (nœud « air », recalé sur la sonde) et $T_w$
(nœud « parois »). Les entrées sont la fraction de puissance $u \in [0,1]$ et la température
extérieure $T_{ext}$.

```math
\begin{aligned}
C_s \,\dot T_s &= P\,u - G_{sa}\,(T_s - T_a) \\
C_a \,\dot T_a &= G_{sa}\,(T_s - T_a) - G_{aw}\,(T_a - T_w) - G_{ae}\,(T_a - T_{ext}) \\
C_w \,\dot T_w &= G_{aw}\,(T_a - T_w) - G_{we}\,(T_w - T_{ext})
\end{aligned}
```

Pour un temps exprimé en secondes, les équations s’emploient avec les capacités en J/K, les
conductances en W/K et la puissance en W. Le code multiplie par 1 000 les capacités stockées
en kJ/K. L’appellation « 3R3C » est conservée dans le plugin. Le réseau comporte trois
capacités et quatre branches conductrices, avec la branche directe $G_{ae}$.

```
   P·u
    │
  [ C_s ]──G_sa──[ C_a ]──G_aw──[ C_w ]──G_we── T_ext
   dalle           air  │        parois
                        └────────G_ae────────── T_ext
```

Le coefficient $G_{sa}$ représente le transfert du plancher vers la pièce. Le modèle
ne distingue pas les échanges radiatifs et convectifs. Il ne comporte ni pertes de
sous-face explicites, ni apports solaires ou internes, ni échanges explicites avec les
pièces voisines. Les pertes vers l’extérieur utilisent une seule température, sans termes
propres au vent ou au rayonnement vers le ciel. Les effets omis peuvent contribuer à
l’écart entre l’air calculé et la mesure. L’observateur corrige cet écart à chaque nouveau
relevé (§ 3), sans en identifier la cause.

### 2.2 Discrétisation

Le système linéaire $\dot x = A x + B w$, avec $x = (T_s, T_a, T_w)$ et $w = (u, T_{ext})$, est
discrétisé exactement pour des entrées constantes par morceaux, par l'exponentielle de la matrice
augmentée :

```math
\exp\!\left(\begin{bmatrix} A & B \\ 0 & 0 \end{bmatrix}\Delta t\right)
= \begin{bmatrix} A_d & B_d \\ 0 & I \end{bmatrix},
\qquad x_{k+1} = A_d\,x_k + B_d\,w_k
```

L’exponentielle est calculée numériquement en Python pur par série de Taylor, mise à
l’échelle et élévations au carré. Le pas est arrondi à la seconde en exploitation et à la
minute dans le rejeu de proposition (§ 7.2), avec un minimum d’une unité pour les pas
strictement positifs. Le calcul du pic utilise en plus une grille de cinq minutes.

### 2.3 Modèle de départ

L’a priori commun provient d’une pièce équipée de câbles dans une dalle béton. Le jeu
d’ajustement comprend 164 relevés d’air pris du 1er au 4 novembre 2026, sur environ 71 h,
pendant des montées, des coupures et des périodes de maintien. La puissance déclarée dans
le thermostat était de 890 W. L’ajustement retient une **référence de 820 W**, estimée à
partir d’une marche d’environ 820 VA relevée par la téléinformation du compteur général,
en assimilant puissance apparente et puissance active pour la charge résistive.

L’ajustement a été fait par moindres carrés sous bornes, en boucle ouverte, avec l’état
horodaté du relais et la température extérieure tenue entre relevés. Les deux températures
internes initiales sont aussi ajustées. Les résidus sur l’air sont calculés aux instants de
mesure ramenés au point le plus proche d’une grille de 60 s. La racine de l’erreur
quadratique moyenne sur ces données d’ajustement est de 0,043 °C.

| Paramètre | Valeur à 820 W |
|---|---:|
| $C_s$ | 1 500 kJ/K |
| $C_a$ | 2 937,2 kJ/K |
| $C_w$ | 81 348,2 kJ/K |
| $G_{sa}$ | 104,59 W/K |
| $G_{aw}$ | 35,90 W/K |
| $G_{ae}$ | 0,50 W/K |
| $G_{we}$ | 146,37 W/K |

| Grandeur dérivée du modèle | Valeur |
|---|---:|
| Constantes de temps modales | 2,5 h, 33 h et 164 h |
| Conductance statique équivalente $G_{eq} = G_{ae} + \dfrac{G_{aw}G_{we}}{G_{aw}+G_{we}}$ | 29,3 W/K |
| Écart air − extérieur en régime établi, à pleine puissance $P/G_{eq}$ | 28,0 K |
| Écart nœud dalle − air en régime établi, à pleine puissance $P/G_{sa}$ | 7,8 K |

- **Dalle.** Les relevés d’air ne déterminent pas $C_s$ de façon unique. À puissance fixée,
  les profils exploratoires entre 300 et 1 500 kJ/K donnent des ajustements de l’air
  quasi identiques, avec des trajectoires très différentes pour le nœud dalle. L’ajustement
  se dégrade pour des valeurs suffisamment élevées, sous les hypothèses et bornes de
  l’étude. La valeur de 1 500 kJ/K est la borne basse retenue par convention pour l’a priori.
- **Air.** $C_a$ représente une inertie effective vue par la sonde. À titre d’échelle, elle
  vaut environ 100 fois la capacité thermique de 25 m³ d’air (environ 30 kJ/K). Le mobilier
  et les surfaces intérieures peuvent contribuer à cette inertie apparente. L’ajustement
  n’en détermine pas les parts respectives.
- **Parois.** Le troisième nœud représente l’inertie lente. Dans ce jeu de paramètres, il
  porte la plus grande capacité du modèle et la branche qui le traverse représente environ
  98 % de la conductance statique vers l’extérieur. $G_{ae}$ atteint sa borne basse
  d’ajustement. Ces valeurs décrivent la répartition des flux dans le modèle. Aucun point
  de mesure n’est associé à la température de cet état.
- **Gain et modes.** Le gain statique et le mode intermédiaire sont plus stables que
  plusieurs paramètres individuels dans les variantes explorées. Leur précision reste
  conditionnelle à la puissance de référence, aux bornes et à la durée d’enregistrement.
  En particulier, les 71 h de relevés contraignent faiblement le mode de 164 h.

### 2.4 Mise à l'échelle par la puissance et la surface

**Avec la surface au sol de la pièce** (réglage facultatif $S$, toute la pièce, zones sans câble
comprises), les trois capacités et les quatre conductances de l’a priori intégré sont multipliées
par $S/11{,}85$, et la puissance du modèle est la puissance déclarée $P$. La pièce de référence
mesure 11,85 m² pour 820 W : avec ces deux valeurs, on retrouve exactement l’a priori. La puissance
par m² compte alors : à surface égale, un plancher deux fois plus puissant réchauffe deux fois plus
vite le nœud « dalle ». L’hypothèse est une similitude par surface au sol, à construction et isolation
comparables. Une surface qui donne moins de 30 ou plus de 200 W/m² est utilisée telle que déclarée,
avec un avertissement dans le journal de Home Assistant.

**Sans la surface**, une puissance déclarée $P>0$ multiplie les trois capacités, les
quatre conductances et la puissance du modèle par le même facteur $P/820$. Cette opération
correspond à une hypothèse de similitude par surface chauffée, à construction et densité
de puissance comparables. Un fichier de modèle propre à la pièce peut remplacer l’a priori.

Sans la surface, le facteur commun se simplifie dans les équations de température. À états initiaux,
température extérieure, commande normalisée et multiplicateurs identiques, la trajectoire
prédite est donc identique quelle que soit la puissance déclarée. Les températures et les
commandes observées dans les pièces réelles peuvent différer, et les grandeurs exprimées
en W, W/K, kJ/K ou kWh dépendent de l’échelle choisie.

### 2.5 Multiplicateurs

L’adaptation (§ 7) règle trois multiplicateurs, chacun borné entre 0,5 et 2.

| Multiplicateur | S’applique à | Effet dans le modèle |
|---|---|---|
| $k_{gain}$ | $P$ | Multiplie le gain statique air/commande et la composante de la réponse due à la chauffe. Les constantes de temps restent identiques. |
| $k_{time}$ | $C_s$, $C_a$, $C_w$ | Multiplie les trois constantes de temps par le même facteur. Le gain statique reste identique. |
| $k_{rest}$ | $G_{sa}$ | Modifie le couplage dalle → air, les modes de restitution et l’écart stationnaire dalle − air. Le gain statique air/commande reste identique. |

L’apprentissage laisse $G_{aw}$, $G_{ae}$ et $G_{we}$ aux valeurs du modèle de base pour
la pièce. À température extérieure constante, $k_{gain}$ ajuste le rapport entre puissance
et déperditions en régime établi. Un écart réel de déperditions peut aussi modifier la
dynamique et la réponse à la météo. Les multiplicateurs améliorent éventuellement la
prédiction dans les régimes observés. Ils ne permettent pas d’attribuer séparément les
écarts aux déperditions, à la puissance délivrée, aux apports ou aux échanges avec les
pièces voisines.

## 3. Estimation de l'état

### 3.1 Propagation

L’état est propagé avec une trace de la **fraction de chauffe reconstituée** à partir des
reçus horodatés du planificateur de Versatile Thermostat. Pour un reçu de fraction $u$,
le modèle prend le relais fermé pendant $u\,T_{cycle}$, puis ouvert jusqu’à la fin du cycle.
Les reçus attestent l’exécution côté planificateur. Le plugin dispose en plus d’un contrôle
de l’état du relais après une demande d’arrêt. Un écart détecté exclut la période concernée
des évaluations. La trace ne mesure pas la puissance électrique au plancher.

Les portions qui ne sont pas couvertes par les reçus sont signalées comme inconnues.
La propagation y utilise une valeur de substitution, par exemple la dernière fraction
commandée après un cycle sans nouveau reçu. Les fenêtres d’évaluation qui contiennent
un segment déclaré inconnu sont écartées. En propagation ordinaire, l’observateur ne
propage que les quatre dernières heures d’un intervalle plus long.

La valeur extérieure disponible à l’appel est tenue constante pendant la propagation.
En l’absence de valeur extérieure, le calcul utilise $T_{mes}-10$ K.

### 3.2 Correction

À chaque nouveau relevé de la sonde, daté de son propre horodatage, avec l'innovation
$e = T_{mes} - \hat T_a$ :

```math
\hat T_a \leftarrow T_{mes}, \qquad
\hat T_s \leftarrow \hat T_s + \lambda\,e, \qquad
\hat T_w \leftarrow \hat T_w + \lambda\,e, \qquad \lambda = 0{,}15
```

Le gain du nœud air vaut 1. Les deux autres états reçoivent la même correction de
température, dans le sens de l’innovation. Il s’agit d’un observateur à gain fixe. Le
gain de 0,15 ne dépend ni de l’intervalle entre les relevés ni d’un modèle de bruit.
Il n’a pas été établi comme un gain de Kalman ou comme un optimum. La qualité de
l’estimation dépend notamment du modèle, des perturbations et de la cadence des relevés.

Un relevé plus récent que le dernier relevé assimilé peut arriver après que l’état a été
propagé au-delà de son horodatage. L’observateur repart alors du dernier état corrigé,
assimile le relevé à sa date puis repropage l’état avec les entrées disponibles.
Les relevés de date identique ou antérieure à la dernière assimilation sont écartés.

### 3.3 Initialisation

Au premier relevé, ou après un état sauvegardé vieux de plus de 24 heures :

```math
\hat T_s = T_{mes} + 1{,}5\ \text{K}, \qquad \hat T_a = T_{mes}, \qquad \hat T_w = T_{mes} - 3\ \text{K}
```

Ces écarts sont des valeurs d’initialisation. Le mode rapide du modèle et les corrections
sur l’air modifient ensuite les estimations. La durée de convergence des états internes
n’est pas établie. En particulier, la constante lente de 164 h appartient au modèle en
boucle ouverte et ne donne pas un temps de convergence de l’observateur.

### 3.4 Bilan des corrections

Les corrections modifient l’énergie stockée calculée pour chaque nœud de
$C_s\lambda e$, $C_a e$ et $C_w\lambda e$. Leur cumul par nœud est publié en kWh dans les
diagnostics. Pour un jeu de paramètres fixe et sans réinitialisation, la somme des trois
équations donne le bilan du modèle
$E_{\mathrm{entrée}} + E_{\mathrm{corr}} = E_{\mathrm{pertes\,nettes}} + \Delta E_{\mathrm{stockée}}$.
$E_{\mathrm{entrée}}$ est l’intégrale de $P\,u$ et les pertes nettes proviennent des deux
branches vers $T_{ext}$. Un cumul positif indique que les corrections ajoutent de
l’énergie au modèle. Sa dérive peut signaler un biais de prévision, sans en déterminer la
cause. Ces énergies sont calculées dans le modèle équivalent. Elles ne constituent ni un
comptage électrique ni une estimation des économies.

## 4. Loi de commande

### 4.1 Instants de décision

FloorPredict prend normalement une décision par cycle. Il peut aussi décider au changement de
consigne, au retour d’un arrêt ou d’un délestage et aux échéances programmées d’une durée
minimale ou d’un dernier cycle fractionnaire. Un rappel périodique toutes les 120 s
complète les rappels de Versatile Thermostat. Les nouveaux relevés datés sont assimilés
même entre deux décisions. En cours de chauffe, le seuil d’air du § 4.5 peut déclencher
une décision dès le prochain appel.

### 4.2 Pic de montée libre

À partir de l’état estimé $\hat x$, le modèle est simulé à puissance nulle et température
extérieure constante. Le pic est le plus grand des 97 points évalués entre 0 et 8 h.

```math
T_{pic} = \max_{j=0,\ldots,96} \hat T_a(j \times 5\,\mathrm{min}\mid u=0)
```

L’instant initial est compris dans le maximum. Le résultat est le maximum sur la grille et
sur cet horizon.

### 4.3 En chauffe

La cible du pic est $T^* = T_{consigne} + m$, avec une marge $m$ nulle par défaut. En
chauffe à pleine puissance, la durée normale minimale de marche est d’un cycle. Une fois
ce délai écoulé :

1. Si le pic prévu après coupure immédiate atteint $T^*$, FloorPredict demande l’arrêt.
2. Sinon, avec le dernier cycle fractionnaire activé, FloorPredict simule un cycle complet de
   plus. Si son pic atteint $T^*$, une dichotomie en 12 itérations cherche la fraction $f$
   du cycle dont le pic prévu approche la cible par le bas. Le calcul simule d’abord
   la chauffe de durée $f\,T_{cycle}$, puis la montée libre sur le reste de l’horizon.
   Si la durée trouvée est inférieure à 60 s, FloorPredict demande l’arrêt.
3. Sinon, FloorPredict demande un cycle complet de plus.

Après la fraction programmée, le relais s’ouvre et FloorPredict clôt l’impulsion. Le seuil
de 60 s porte sur la durée calculée par FloorPredict. La fraction effectivement programmée
dépend aussi des contraintes du planificateur et du relais.

**Exemple calculé.** Avec l’a priori à 820 W, un cycle de 30 min, un extérieur à 8 °C
et des états initiaux $(\hat T_s,\hat T_a,\hat T_w)=(22{,}0;\ 19{,}1;\ 16{,}0)$ °C,
le pic prévu est de 19,365 °C si la chauffe cesse maintenant, et de 19,575 °C après
un cycle complet supplémentaire. Pour une cible de 19,50 °C, la dichotomie donne une
fraction de 0,648, soit environ 19 min 26 s de chauffe. Le pic calculé avec cette
fraction est de 19,50 °C, environ 3 h 19 après la décision. Les valeurs illustrent la
commande sur un état fictif.

### 4.4 À l'arrêt

Avec le seuil de rallumage $T_{consigne} - \delta$ ($\delta$ = 0,1 K par défaut) :

1. si $T_a$ est au-dessus du seuil : rien ;
2. si le modèle prévoit encore une montée qui ramènera l'air au-dessus du seuil
   ($T_{pic} \ge T_{consigne} - \delta$ et $T_{pic} - T_a \ge 0{,}02$ K) : **attente**. Rallumer
   maintenant ne ferait qu'ajouter au pic à venir. Cette attente est bornée à 3 heures, pour qu'un
   modèle trop optimiste ne laisse pas la pièce se refroidir ;
3. sinon, si le dernier arrêt date d'au moins 60 minutes : **rallumage** à pleine puissance ;
4. sinon, si $T_a \le T_{consigne} - 0{,}5$ K : rallumage sans attendre les 60 minutes ;
5. sinon : attente de la fin des 60 minutes.

La température comparée aux seuils est la mesure ; le pic vient de l'état estimé.

Un arrêt imposé de l'extérieur (thermostat arrêté, délestage) interrompt l'impulsion en cours. Si
l'interruption dure moins d'un cycle, à consigne et réglages inchangés et avec une mesure récente,
l'impulsion est reprise par la règle du § 4.3 au lieu de passer par la règle de rallumage. Cette reprise est distincte du
rallumage sur déficit profond décrit au point 4.

### 4.5 Garde-fous

Lorsque FloorPredict contrôle la chauffe, ces règles ramènent à zéro une demande positive.

| Garde-fou | Condition | Quand le seuil est examiné |
|---|---|---|
| Coupure dure sur l’air | $T_{mes} \ge T_{consigne} + 0{,}3$ K par défaut | À la décision et, en cours de chauffe, dès l’appel suivant si le seuil est atteint. |
| Coupure sur la dalle estimée | $\hat T_s \ge 27$ °C | À une décision, avec un modèle disponible. Ce seuil ne déclenche pas à lui seul un appel ou une décision en cours de cycle. |

Ces seuils commandent l’arrêt de la chauffe. L’air et le sol peuvent continuer à
se réchauffer sous l’effet de la chaleur accumulée. Lorsque la sécurité de Versatile
Thermostat impose sa propre commande, voir § 5.2.

Le seuil de 27 °C porte sur le nœud « dalle » du modèle équivalent (§ 2.3). L’écart
entre cet état et la température de surface réelle n’est ni caractérisé ni borné par
les données d’ajustement. FloorPredict ne vérifie pas la température maximale du sol fini.
Utilisez le dispositif matériel indépendant décrit en tête de ce document.

**Chauffe limitée par la dalle estimée.** Ce diagnostic ne change aucune commande. Il cumule, sur
une fenêtre glissante de 48 h par tranches d’une heure, le déficit
$\max(0,\ T_{consigne}-T_{mes})$, le temps pendant lequel la décision en vigueur est une coupure
dalle, et la chauffe que les règles des § 4.3 et § 4.4 demandaient avant cette coupure. Les arrêts, les
délestages, une sonde muette, la sécurité de Versatile Thermostat, les trous de plus de 15 min entre
deux appels et les 6 h qui suivent une hausse de consigne de plus de 0,1 K ne sont pas observés. Avec au
moins 24 h observées, la limitation commence quand le déficit moyen atteint 0,4 K et que la coupure
dalle couvre au moins 10 % du temps observé. Elle se termine quand le déficit moyen passe sous 0,3 K ou
cette part sous 5 %. Ces seuils ont été choisis sur des pièces simulées. Le diagnostic ne dit pas si le
plancher est sous-dimensionné ou si l’état estimé est faux.

**Référence pour la France.** L’article 35, 2°, de l’arrêté du 23 juin 1978 fixe, dans
son champ d’application, une exigence de conception et d’installation de 28 °C au
contact du sol fini, en tout point, dans les conditions de base. Les 27 °C du modèle
et les 28 °C au sol fini concernent deux grandeurs différentes.
[Arrêté du 23 juin 1978, titre III, Légifrance](https://www.legifrance.gouv.fr/codes/id/LEGIARTI000006828031/1978-07-21/).

## 5. Dégradations

### 5.1 Repli en hystérésis

Le modèle est déclaré divergent quand l'innovation dépasse 0,5 K en valeur absolue sur une suite
d'au moins deux relevés consécutifs couvrant au moins une heure (relevés espacés de 90 minutes au
plus). C'est une propriété des relevés : l'absence de mesure ne prouve rien.

La régulation passe alors en hystérésis sur la mesure, marche sous $T_{consigne} - 0{,}3$ K et
arrêt au-dessus de $T_{consigne} + 0{,}2$ K, et les états non mesurés sont réinitialisés (§ 3.3).
Le retour au mode prédictif exige la même preuve en sens inverse : innovation en valeur absolue
inférieure ou égale à 0,2 K, avec la même durée et les mêmes règles de continuité.

Sans puissance
positive déclarée et sans fichier fournissant un modèle valide, l’hystérésis est le seul
mode de régulation thermique disponible.

### 5.2 Sonde muette

Lorsque le dernier contact de la sonde de pièce dépasse le délai de sécurité configuré
dans Versatile Thermostat (3 h par défaut), FloorPredict suspend la régulation prédictive.
Il demande la fraction de secours configurée dans le thermostat (0 % à défaut) et exclut
la période des évaluations et de l’apprentissage. Le retour peut suivre un contact de
l’appareil sans nouvelle valeur de température, si cette information est configurée.
La reprise passe par la règle de rallumage. Seule une valeur de température fraîchement
datée constitue une nouvelle observation pour l’estimation.

La fraction de secours est fixe : elle n’augmente pas avec le froid. Une option, désactivée par
défaut, la ramène à 0 % si le préréglage hors-gel est demandé, si toutes les mesures extérieures
valides sont au moins égales au seuil depuis la durée réglée, sans écart entre deux mesures supérieur
à l’âge maximal, et si la dernière respecte cet âge. Un doute sur l’extérieur rend la fraction
configurée. Après un redémarrage, la valeur extérieure sauvegardée puis republiée à l’identique dans
les dix premières minutes n’est pas comptée comme une nouvelle mesure.

La sécurité de Versatile Thermostat peut aussi prendre la main, y compris selon la
surveillance extérieure de ce thermostat. Dans cet état, Versatile Thermostat impose
sa puissance et FloorPredict suspend ses décisions thermiques ordinaires.

## 6. Vérification des prévisions

Quand une décision prédictive met fin à une impulsion, elle fige un état estimé, une
température extérieure et les paramètres du modèle. La prévision suppose une puissance
nulle à compter de la décision. Un dernier cycle fractionnaire peut déjà avoir ouvert
le relais au moment où cette décision est prise. Les évaluations visent 1 h, 2 h et 4 h.

- Le premier relevé daté à ±15 min de l’échéance sert à l’évaluation si la fenêtre est
  admissible. La prévision est propagée à l’heure du relevé. Les mesures ne sont pas
  interpolées.
- La fenêtre doit être couverte par une trace connue et sans période exclue. La
  couverture admet une tolérance de 0,01 s aux raccords. Le budget de chauffe résiduelle
  est d’une seconde équivalente à pleine puissance sur toute la fenêtre, pour tenir
  compte du datage de l’ouverture du relais.
- Un rallumage ou une période d’inactivité annule les échéances encore en attente.
  Sans relevé dans la tolérance ou si la fenêtre est inadmissible, l’échéance est
  comptée comme non évaluable.

Par horizon, les diagnostics donnent les décomptes, le biais (mesure − prévision),
l’erreur absolue moyenne, le maximum absolu et la dernière erreur. Ces statistiques
décrivent les prévisions émises à la coupure. La comparaison qui intervient dans
l’apprentissage est celle du § 7.4.

## 7. Adaptation des multiplicateurs

### 7.1 Données

Un tampon glissant de 7 jours conserve les relevés horodatés, la température extérieure et les
segments de puissance appliquée, avec leurs portions inconnues et les périodes exclues (arrêt,
délestage, sonde muette, repli, montée que le plancher n’explique pas).

**Montée que le plancher n’explique pas.** Un feu, un poêle ou un fort soleil réchauffe l’air sans le
plancher. Une fois cette montée reconnue, sa période est écartée de l’apprentissage ; les statistiques de
prévision et le service observé s’interrompent jusqu’à sa fin. Ce qu’ils avaient déjà compté est gardé. Elle n’est jugée que plancher arrêté et puissance connue :

- dans les 8 h qui suivent une coupure, un relevé est anormal au-dessus de l’air à la coupure
  + 4 fois la montée prévue + 1 K. Le facteur 4 correspond à une puissance doublée et à des
  capacités divisées par deux, les bornes du § 2.5. La période commence alors à la coupure ;
- ensuite, un relevé est anormal s’il dépasse de plus de 0,5 K le plus bas relevé des 4 dernières
  heures, le plus long horizon de prévision. La période commence alors à ce relevé le plus bas.

Elle se termine quand l’air est revenu à 0,2 K du niveau attendu sans cette chaleur, à la reprise
de la chauffe, ou au plus tard après 24 h. Ces bornes sont larges, pour qu’une pièce très différente du modèle de départ serve encore
à l’apprentissage : une montée modérée ou lente, ou dans une pièce qui chauffe toutes les quelques heures, n’est
pas reconnue. Les décisions de chauffe, les protections, l’estimation de l’état et les alertes du § 7.4 ne
changent pas.

Deux motifs alimentent la qualification des séquences informatives.

- **Restitution.** Une impulsion d’au moins 30 min est suivie d’au moins 1 h d’arrêt.
  Dans les six premières heures qui suivent la coupure et avant la reprise de chauffe,
  il faut au moins trois relevés espacés de 45 min au plus, dont un relevé inférieur au
  maximum observé jusque-là. La séquence est acquise dès que ce préfixe satisfait les
  critères.
- **Remontée.** La chauffe dure au moins 2 h et comporte au moins huit relevés.

La qualification tient compte de la couverture de la trace de chauffe et des exclusions.

### 7.2 Critère

Pour chaque jeu de multiplicateurs, le tampon est rejoué en assimilant les observations
dans l’ordre chronologique. Les 24 premières heures servent à initialiser l’observateur
et sont écartées du score. Le premier relevé de chaque tranche de 30 min peut servir de
point de départ d’une prévision à 1 h, 2 h ou 4 h. Le relevé le plus proche de chaque
échéance est retenu s’il tombe à ±15 min et que sa fenêtre est admissible.

La prévision rejoue la trace de chauffe enregistrée sur cette fenêtre et tient la
température extérieure disponible au départ. Le score est la moyenne des erreurs
absolues moyennes par horizon, avec le même poids pour chaque horizon évaluable. Le
rejeu compare donc des modèles sous les commandes historiques. Il n’estime pas les
trajectoires qu’auraient causées leurs propres décisions de chauffe.

### 7.3 Proposition

Le module explore la grille logarithmique $1{,}1^n$ dans les bornes du § 2.5. Depuis un
point de cette grille, un pas vaut environ +10 % ou −9,09 %.

Au plus une proposition peut être retenue en 24 h. Elle intervient à l’arrêt, hors
repli, délestage et périodes inactives, avec une mesure récente, au moins trois
séquences informatives dans le tampon et un repère de service (§ 7.5). Le jeu en service
et ses voisins admissibles sont évalués, jusqu’à six voisins en ne modifiant qu’un
multiplicateur à la fois. Le meilleur voisin doit améliorer le score d’au moins
0,01 K et 10 %.

### 7.4 Validation

Le candidat commande le chauffage à titre provisoire. En parallèle, le jeu de référence
de la comparaison conserve son observateur et reçoit les mêmes relevés et la même trace
de chauffe. Lors de la première décision admissible de chaque tranche de 30 min, chaque
modèle fige une prévision à 1 h, 2 h et 4 h avec la même fraction de chauffe tenue
constante. Un changement de commande annule les échéances concernées.

Les erreurs sont appariées sur le même relevé à ±15 min. Les fenêtres doivent être sans
exclusion ni segment inconnu et la fraction moyenne reconstituée doit respecter le
scénario à ±5 points de puissance. La vérification de couverture admet jusqu’à 60 s sans
segment. Cette règle est propre à l’apprentissage.

| Issue | Condition |
|---|---|
| Rejet sur prévision | Dès qu’un horizon a assez de paires (6 à 1 h, 6 à 2 h, 3 à 4 h), un écart de MAE appariées supérieur à +0,02 K provoque le rejet. |
| Rejet sur fonctionnement | Service dégradé (§ 7.5), alerte grave ou passage en repli. |
| Validation | Au moins trois séquences informatives depuis l’activation, six paires à 1 h, six à 2 h, et trois à 4 h si cet horizon est évaluable. Avec moins de trois paires à 4 h, cet horizon ne peut être écarté qu’après six séquences. Il faut aussi un écart de MAE appariées à 2 h $\le -0{,}01$ K et un service comparable au repère. |
| Expiration | Lorsque le candidat est en attente depuis plus de sept jours, retour au jeu précédent faute de preuve. |

L’écart apparié est la MAE du candidat moins la MAE de la référence sur les mêmes paires.
Après un rejet pour dégradation, le même candidat face au même jeu de référence attend
2, puis 4, puis 8 nouvelles séquences (plafond de 8). Une expiration impose une attente
de deux séquences sans faire monter ce palier.

La coupure dure sur l’air constitue une alerte grave. En dehors des périodes exclues par
la logique d’alerte, un relevé supérieur à la consigne de plus de 0,5 K déclenche aussi
une alerte grave s’il y a une chauffe en cours ou une impulsion récente (dans les 6 h).
Un déficit de plus de 0,5 K constaté sur des relevés espacés de plus de 30 min déclenche
une alerte sous la même consigne, hors remise en température.

### 7.5 Garde de service

Le service est évalué sur les relevés admissibles, à consigne stable, avec le thermostat
en mode chauffage prédictif, hors délestage, périodes inactives, remise en température
ou descente après baisse de consigne. Les relevés d’entretien entre deux impulsions
peuvent donc être admissibles. Chaque relevé est pondéré par le temps écoulé depuis le
précédent, plafonné à 45 min.

- Part du temps observé à ±0,3 K de la consigne.
- Dépassement maximal observé, $\max(0,\ T_{mes}-T_{consigne})$.

Le repère initial peut être établi sur l’a priori, après 24 h admissibles et deux
séquences. À consigne comparable, le candidat est rejeté dès 12 h admissibles si la
part dans la bande baisse de plus de 5 points ou si le dépassement augmente de plus de
0,10 K par rapport au repère. L’acceptation exige au moins 24 h et deux séquences,
et le respect des deux tolérances. Un refus pour service dégradé bloque aussi le sens
du déplacement pendant quatre nouvelles séquences.

Une fois le jeu validé, le contrôle se poursuit sur une fenêtre glissante de 72 h, avec
au moins 24 h admissibles à la consigne en cours pour déclencher un retour au jeu du
repère. Le remplacement d’un repère exige au moins 48 h admissibles et des résultats
au moins égaux sur les deux indicateurs. Il est limité à une consolidation par jour.

### 7.6 Portée

- Un candidat est activé à l’arrêt. Un rejet peut rétablir le jeu précédent pendant
  une impulsion. Le changement de modèle conserve la chronologie de commande et sert
  aux décisions suivantes.
- L'adaptation règle trois degrés de liberté sur un modèle de structure fixe. Elle ne corrige pas une
  structure inadaptée : apports solaires importants, plancher de construction très différente,
  couplage fort avec une pièce voisine.
- Une pièce chauffée rarement fournit peu de séquences ; l'adaptation y est lente, et les règles
  ci-dessus peuvent ne jamais conclure.

## 8. Limites connues

- **Apports solaires et internes.** Ils peuvent produire une innovation de même signe
  sur plusieurs relevés. Une partie de cette innovation corrige les deux états internes,
  ce qui peut biaiser la prévision suivante et influer sur l’adaptation. Seules les plus
  fortes montées sont reconnues et écartées de l’apprentissage (§ 7.1).
- **Extérieur tenu sur l’horizon.** La prévision ne prend pas en compte une évolution
  de la météo. L’erreur correspondante dépend de l’ampleur et du moment de la variation,
  des états initiaux et des chemins de transfert du modèle.
- **Dalle estimée.** Une mesure de surface renseigne la température de surface au point
  instrumenté. L’interprétation du nœud « dalle » demanderait une relation validée
  entre ce point de mesure et l’état interne, ainsi que des essais conçus pour
  la vérifier (§ 2.3 et § 4.5).
- **Cadence et quantification de la sonde.** Une variation par paliers contribue à
  l’innovation. Le gain s’applique à chaque nouveau relevé. Le nombre de relevés sur
  une même durée change donc l’effet cumulé des corrections.
- **Transfert de l’a priori.** Le modèle commun vient d’une pièce d’une seule maison.
  Un autre plancher électrique, par exemple une chape mince ou un plancher sec, peut
  avoir une dynamique que la mise à l’échelle et les trois multiplicateurs bornés ne
  reproduisent pas. L’ajustement initial et les essais dans une seule maison ne
  démontrent pas ce transfert.
- **Domaine d’emploi.** FloorPredict vise le plancher électrique rayonnant sur relais
  tout ou rien. Les planchers hydrauliques ont une puissance qui dépend du débit et
  de la température de départ et sortent du domaine du plugin.

## 9. Tableau des valeurs

| Grandeur | Valeur | Réglable |
|---|---|---|
| Horizon de montée libre | 8 h | non |
| Pas de simulation | 5 min | non |
| Gain de l'observateur $\lambda$ | 0,15 | non |
| Marge de coupure $m$ | 0 K | oui |
| Seuil de rallumage $\delta$ | 0,1 K | oui |
| Délai minimal entre impulsions | 60 min | oui |
| Déficit levant ce délai | 0,5 K | non |
| Durée minimale de marche | un cycle | non |
| Attente de montée libre, au plus | 3 h | non |
| Montée minimale pour cette attente | 0,02 K | non |
| Dernier cycle fractionnaire | activé par défaut | oui |
| Durée minimale de la fraction calculée | 60 s | non |
| Coupure dure | consigne + 0,3 K | oui |
| Coupure dalle (estimée) | 27 °C | non |
| Limitation par la dalle : fenêtre, minimum observé | 48 h, 24 h | non |
| Limitation par la dalle : début | déficit moyen ≥ 0,4 K et coupure ≥ 10 % du temps | non |
| Limitation par la dalle : fin | déficit moyen < 0,3 K ou coupure < 5 % du temps | non |
| Limitation par la dalle : écarté après une hausse de consigne | 6 h | non |
| Puissance et surface de référence de l’a priori | 820 W, 11,85 m² | valeurs de la pièce : oui |
| Divergence : amplitude de l’innovation et durée | > 0,5 K, au moins 1 h | non |
| Reprise : amplitude de l’innovation et durée | ≤ 0,2 K, au moins 1 h | non |
| Hystérésis de repli | −0,3 K / +0,2 K | non |
| Sonde muette | délai de sécurité du thermostat, 3 h à défaut | par le thermostat |
| Sonde muette : coupure en hors-gel par temps doux | désactivée | oui |
| Sonde muette : seuil extérieur, durée, âge maximal | 5 °C, 24 h, 3 h | oui |
| État sauvegardé périmé | 24 h | non |
| Horizons de prévision | 1 h, 2 h, 4 h | non |
| Tolérance d'appariement à un relevé | 15 min | non |
| Bornes des multiplicateurs | 0,5 à 2 | non |
| Pas de la grille | ×1,1 | non |
| Tampon d'adaptation | 7 jours | non |
| Intervalle entre propositions | 24 h | non |
| Amélioration exigée pour proposer | 0,01 K et 10 % | non |
| Amélioration exigée pour valider | 0,01 K à 2 h | non |
| Dégradation tolérée à un horizon | 0,02 K | non |
| Expiration d'un candidat | 7 jours | non |
| Bande de service | ±0,3 K | non |
| Montée non expliquée par le plancher, dans les 8 h d'une coupure | 4 × montée prévue + 1 K | non |
| Montée non expliquée par le plancher, ensuite | 0,5 K au-dessus du plus bas relevé de 4 h | non |
| Fin de cette montée | 0,2 K, au plus tard 24 h | non |
