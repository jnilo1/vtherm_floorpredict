"""Notifications shown by Home Assistant, in the language of Home Assistant: French, English for
every other language. Both tables hold the same keys and the same placeholders (checked by a test)."""
from __future__ import annotations

from typing import Any

from homeassistant.util import dt as dt_util

TEXTS: dict[str, dict[str, str]] = {
    "fr": {
        "date": "%d/%m/%Y à %H:%M",
        "unknown_date": "date inconnue",
        "degraded_title": "Absence de mesure de température récente — chauffage en mode dégradé",
        "degraded_end_title": "Mesure de température revenue — fin du mode dégradé",
        "degraded_cold_title": "Froid dehors et sonde muette — vérifier la pièce",
        "degraded_start": "**{name}** : aucune mesure de température exploitable depuis le {last}{age}{value}.",
        "degraded_cold": "**{name}** : il fait {outdoor} °C dehors et la pièce n'a plus de mesure de température depuis "
                         "le {last}{age}{value}. **Faire vérifier la température sur place.**",
        "degraded_reminder": "**{name}** : toujours aucune mesure de température depuis le {last}{age}{value}.",
        "degraded_age": " ({duration} sans nouvelle mesure)",
        "degraded_value": ", dernière valeur {value} °C",
        "degraded_power": "FloorPredict commande la puissance de secours : {power} % du cycle, sans décision sur son "
                          "modèle. Le confort n'est plus garanti.",
        "degraded_power_mild": "FloorPredict ne chauffe pas : hors-gel demandé et temps doux dehors. La chauffe de "
                               "secours ({backup} % du cycle) reprend s'il fait plus froid ou si la mesure extérieure manque.",
        "degraded_outdoor": "Température extérieure : {outdoor} °C.",
        "degraded_outdoor_unknown": "Température extérieure récente : inconnue.",
        "degraded_warning": "La température de la pièce et celle des canalisations peuvent continuer à baisser, même en hors-gel.",
        "degraded_advice": "Cela ne signifie pas forcément une panne de la sonde : vérifier sa communication et sa pile. "
                           "Le mode dégradé s'arrête de lui-même à la prochaine mesure reçue.",
        "degraded_end": "**{name}** : {back}. Mode dégradé du {start} au {end}{duration}. Les décisions normales de "
                        "FloorPredict ont repris.",
        "back_measurement": "mesure de température reçue le {at}",
        "back_contact": "contact de l'appareil rétabli le {at}, sans nouvelle température",
        "slab_limited_start_title": "Chauffage limité par la température estimée de la dalle",
        "slab_limited_start": "**{name}** : la consigne n'a pas pu être maintenue ({deficit} °C de moins en moyenne sur "
                              "{observed} h observées). Pendant {cut} h, FloorPredict a retenu la chauffe parce que son modèle "
                              "estimait la dalle à {limit} °C ou plus. Cette température est calculée, pas mesurée : le "
                              "plancher n'est pas forcément trop petit. Vérifier la puissance, la surface de la pièce et le "
                              "modèle déclarés, puis les caractéristiques du plancher.",
        "slab_limited_end_title": "Chauffage de nouveau normal — fin de la limitation par la dalle",
        "slab_limited_end": "**{name}** : la dalle estimée n'empêche plus de tenir la consigne ({deficit} °C de moins en "
                            "moyenne sur {observed} h observées).",
        "relay_unconfirmed_title": "Arrêt du chauffage non confirmé — vérifier le relais",
        "relay_confirmed_title": "Arrêt du chauffage confirmé",
        "relay_confirmed": "**{name}** : le relais est de nouveau constaté ouvert ({at}).",
        "relay_unconfirmed": "**{name}** : après une demande d'arrêt du chauffage le {at}, l'ouverture du relais "
                             "({relays}) n'a pas pu être confirmée après {elapsed} de suivi (dernier état constaté : "
                             "{state}). Le relais peut être resté fermé : vérifier son état et sa communication.",
        "relay_state_on": "fermé",
        "relay_state_unconfirmed": "ouvert depuis avant la dernière fermeture commandée, ou inconnu",
    },
    "en": {
        "date": "%d %b %Y at %H:%M",
        "unknown_date": "an unknown date",
        "degraded_title": "No recent temperature reading — heating in degraded mode",
        "degraded_end_title": "Temperature reading back — end of the degraded mode",
        "degraded_cold_title": "Cold outside and silent sensor — check the room",
        "degraded_start": "**{name}**: no usable temperature reading since {last}{age}{value}.",
        "degraded_cold": "**{name}**: it is {outdoor} °C outside and the room has had no temperature reading since "
                         "{last}{age}{value}. **Have the temperature checked on site.**",
        "degraded_reminder": "**{name}**: still no temperature reading since {last}{age}{value}.",
        "degraded_age": " ({duration} without a new reading)",
        "degraded_value": ", last value {value} °C",
        "degraded_power": "FloorPredict commands the backup power: {power} % of the cycle, without any decision from its "
                          "model. Comfort is no longer guaranteed.",
        "degraded_power_mild": "FloorPredict is not heating: frost protection requested and mild weather outside. The "
                               "backup heating ({backup} % of the cycle) resumes if it gets colder or if the outdoor "
                               "reading is lost.",
        "degraded_outdoor": "Outdoor temperature: {outdoor} °C.",
        "degraded_outdoor_unknown": "Recent outdoor temperature: unknown.",
        "degraded_warning": "The temperature of the room and of the pipes may keep falling, even with the frost preset.",
        "degraded_advice": "The sensor has not necessarily failed: check its communication and its battery. The degraded "
                           "mode ends by itself at the next reading received.",
        "degraded_end": "**{name}**: {back}. Degraded mode from {start} to {end}{duration}. FloorPredict is back to its "
                        "normal decisions.",
        "back_measurement": "temperature reading received on {at}",
        "back_contact": "contact with the device restored on {at}, without a new temperature",
        "slab_limited_start_title": "Heating limited by the estimated slab temperature",
        "slab_limited_start": "**{name}**: the setpoint could not be held ({deficit} °C below it on average over {observed} h "
                              "observed). For {cut} h, FloorPredict held the heating back because its model estimated the "
                              "slab at {limit} °C or more. That temperature is calculated, not measured: the floor is not "
                              "necessarily too small. Check the declared power, floor area and model, then the "
                              "characteristics of the floor.",
        "slab_limited_end_title": "Heating back to normal — no longer limited by the slab",
        "slab_limited_end": "**{name}**: the estimated slab no longer prevents the setpoint from being held ({deficit} °C "
                            "below it on average over {observed} h observed).",
        "relay_unconfirmed_title": "Heating stop not confirmed — check the relay",
        "relay_confirmed_title": "Heating stop confirmed",
        "relay_confirmed": "**{name}**: the relay is seen open again ({at}).",
        "relay_unconfirmed": "**{name}**: after a request to stop heating on {at}, the opening of the relay ({relays}) "
                             "could not be confirmed after {elapsed} of checks (last state seen: {state}). The relay may "
                             "have stayed closed: check its state and its communication.",
        "relay_state_on": "closed",
        "relay_state_unconfirmed": "open since before the last commanded closing, or unknown",
    },
}


class Messages:
    """The table of one language, and the formats that go with it."""

    def __init__(self, language: str | None) -> None:
        self.language = "fr" if str(language or "").lower().split("-")[0] == "fr" else "en"
        self._texts = TEXTS[self.language]

    def __call__(self, key: str, **values: Any) -> str:
        return self._texts[key].format(**values)

    def date(self, ts: float | None) -> str:
        if ts is None:
            return self._texts["unknown_date"]
        return dt_util.as_local(dt_util.utc_from_timestamp(ts)).strftime(self._texts["date"])

    def temperature(self, value: float) -> str:
        text = f"{value:.1f}".replace("-", "−")
        return text.replace(".", ",") if self.language == "fr" else text
