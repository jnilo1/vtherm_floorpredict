# FloorPredict for Versatile Thermostat

<img src="custom_components/vtherm_floorpredict/brand/icon.png" alt="FloorPredict icon" width="96">

🇫🇷 **Ce guide existe en français : [lire la version française](https://github.com/jnilo1/vtherm_floorpredict/blob/main/README-fr.md)**

> ⭐ **Is this project useful to you? Please consider
> [giving it a GitHub star](https://github.com/jnilo1/vtherm_floorpredict).** It
> helps others discover the project and motivates continued development.
>
> 💬 Questions and setup help: **[Discussions](https://github.com/jnilo1/vtherm_floorpredict/discussions)** ·
> Reproducible bug: **[open an Issue](https://github.com/jnilo1/vtherm_floorpredict/issues)**

FloorPredict is a regulation algorithm for **electric underfloor heating**, delivered as a plugin for
[Versatile Thermostat](https://github.com/jmcollin78/versatile_thermostat) (VTherm) in Home Assistant.

A heated slab keeps giving heat for hours after the relay opens. A thermostat that waits for the room
to reach the setpoint before cutting therefore overshoots. FloorPredict works the other way round: at each
cycle it predicts how far the room temperature would still rise if the heating stopped now, and it
stops as soon as that predicted peak reaches the setpoint.

## Where it stands

FloorPredict heats all nine rooms of its author's house every day, and it works very well there. The
regulator has been in service in that house since November 2026, at first in one room.

It took over from a conventional French **pilot wire** ("fil pilote") installation: a Delta Dore Starbox F02
energy manager, which gave the orders, and one Delta Dore Minor 12 wall thermostat per zone. Relays
driven by Home Assistant replaced the energy manager and now give the orders on the pilot wire. The wall
thermostats stayed in place and carry them out. If your installation is similar, mind two settings:

- leave each wall thermostat **in automatic mode**: switched off, it ignores the orders and the room is
  not heated;
- set its comfort setpoint **above** the one in Home Assistant (21 °C for 19.5 °C in that house),
  otherwise it cuts before FloorPredict does.

It is easy to try, and easy to undo:

- you start with **one room**; your other thermostats are not touched;
- going back takes **one setting**: put the field **Algorithm** back to `tpi`;
- if the model drifts away from the measurements for too long, FloorPredict switches by itself to a
  simple hysteresis until they agree again.

This is the first public version, and that house is so far the only one where it has been used:
electric cables in a concrete slab, on/off relays, 30-minute cycles. If yours is different, keep an
eye on the first room for a few days before moving the others, and tell us how it goes in the
[Discussions](https://github.com/jnilo1/vtherm_floorpredict/discussions).

## Before you start

- **Keep your floor limiter in service.** FloorPredict regulates the room temperature; it does not
  protect the floor. It never measures the slab temperature: it estimates it with a model. The floor
  temperature limit must be enforced by hardware that does not depend on Home Assistant (a floor
  thermostat or limiter fitted with the installation).
- **The goal is comfort:** holding the setpoint with less overshoot. FloorPredict makes no claim about
  energy consumption.
- **The model is an equivalent model, not a physical description of your house.** Its three nodes
  (slab, air, walls) are fitted to reproduce the room temperature; their values are not the real
  thermal properties of your building.

## Requirements

| Component | Minimum version |
|---|---|
| Home Assistant | 2026.11 |
| Versatile Thermostat | 10.6.6 |
| `vtherm_api` | 0.14.1 (installed automatically) |

FloorPredict drives a thermostat of type **`over_switch`**, that is, an on/off relay. The room needs a
temperature sensor and VTherm needs an outdoor temperature sensor. A room sensor that reports at
least every 30 minutes is recommended.

**Optional: the Equinox card.** FloorPredict works without it and does not install it. If you want the
readable « Regulation » panel described in [Diagnostics](#diagnostics), install the
[Equinox](https://github.com/KipK/equinox) card yourself, version 0.5.8 or later: the FloorPredict panel is
part of it.

## Installation

[![Open this repository in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=jnilo1&repository=vtherm_floorpredict&category=integration)

With [HACS](https://hacs.xyz) installed, this button opens the page of FloorPredict in your HACS: go
straight to step 3. Without the button:

1. In HACS, open the three-dot menu at the top right, then **Custom repositories**.
2. Paste `https://github.com/jnilo1/vtherm_floorpredict`, choose the type **Integration**, then click
   **Add**.
3. Search for **Versatile Thermostat FloorPredict** in HACS, open it and click **Download**.
4. Restart Home Assistant.
5. *Settings → Devices & services → Add integration → Versatile Thermostat FloorPredict*. This first
   entry, « FloorPredict defaults », holds the settings shared by all your FloorPredict thermostats.

*Without HACS*: copy `custom_components/vtherm_floorpredict` into the `custom_components` folder of your
Home Assistant configuration, then continue from step 4.

## Putting a room under FloorPredict

1. Make sure the heating power of the room is declared, either as the device power in the VTherm
   configuration of the thermostat or in the FloorPredict setting « Nominal heating power ». FloorPredict
   scales its model to that power; without it, it falls back to a plain hysteresis.
2. Open the VTherm configuration of the thermostat and, in the field **Algorithm**, choose
   `floorpredict` instead of `tpi`. Only that thermostat is reloaded.
3. Optional: to give a room its own settings, add the integration a second time
   (*Add integration → Versatile Thermostat FloorPredict*), select the thermostat and fill in the form.
   Without such an entry the room uses the defaults. This is also where you can give the floor area of
   the room, so that the model starts closer to your room.

A sensor named **FloorPredict Diagnostics** appears on the thermostat's device. Its state is
`predictive` in normal operation.

To leave FloorPredict, set the field **Algorithm** of the thermostat back to `tpi`.

## What to expect

- **Warm-up from cold.** FloorPredict heats without interruption while the predicted peak is below the
  setpoint, then stops before the room reaches the setpoint and lets the slab finish the rise.
- **Holding the setpoint.** The room is relit when its temperature falls 0.1 °C below the setpoint,
  unless the model still predicts a rise that will bring it back by itself. Pulses are separated by
  at least 60 minutes, except when the room is more than 0.5 °C below the setpoint.
- **Last cycle.** The last heating cycle before a cut can be a fraction of a cycle, so that the cut
  falls at the computed time and not at the next cycle boundary.
- **Safeguards.** Two rules bring a heating request back to zero:
  - on the **measured air**: when the room sensor reaches the setpoint + 0.3 °C. This is checked
    at each decision and, while heating, at the next call of the algorithm (every 120 seconds at
    most);
  - on the **estimated slab**: when the slab temperature computed by the model reaches 27 °C. This
    is checked at a decision only, normally once per cycle, and it is not a measurement.

  Both only open the relay: the air and the floor may go on warming with the heat already stored.
  They are software limits; they do not replace the hardware limiter.
- **First days.** The model starts from a common starting point and adapts to the room (see below).
  Until it has, the first peaks can end a few tenths of a degree above or below the setpoint.

## Settings

The same form is used for the defaults and for each per-thermostat entry. Only the floor area is asked
per thermostat alone.

| Setting | Default | Range | What it does |
|---|---|---|---|
| Nominal heating power | 0 W | 0 to 20 000 W | Power of the floor in this room. 0 = use the device power declared in VTherm. |
| Floor area of the room (per thermostat, optional) | empty | 0 to 500 m² | The whole room, including the parts without heating cable. Used to size the starting model. Empty = the model is sized on the power alone. Not used with your own model file. |
| 3R3C model file | empty | | Your own model for the room (see « Your own model »). Empty = built-in model. |
| Cut margin above setpoint | 0 °C | −0.5 to 0.5 °C | The heating stops when the predicted peak reaches setpoint + margin. Negative = stops earlier. |
| Relight below setpoint minus | 0.1 °C | 0 to 1 °C | The room is relit when its temperature falls this far below the setpoint. |
| Minimum delay between two pulses | 60 min | 0 to 240 min | Rest time of the relay between two heating pulses. |
| Hard cut above setpoint plus | 0.3 °C | 0.05 to 2 °C | When the measured room temperature reaches the setpoint plus this value, FloorPredict stops heating, whatever the model says. |
| Fractional last cycle | on | | Allows a shorter last cycle so that the cut falls at the computed time. |
| Silent room sensor: no backup heating in frost by mild weather | off | | See "If the room sensor stops reporting". |
| Silent room sensor: outdoor threshold | 5 °C | 0 to 15 °C | At or above it, the weather is called mild. Below it, a cold alert is sent if the sensor is silent. |
| Silent room sensor: time at or above the outdoor threshold | 24 h | 1 to 168 h | Unbroken mild weather required before the backup heating stops. |
| Silent room sensor: maximum age of the outdoor reading | 3 h | 0.5 to 12 h | Beyond it, the outdoor temperature is considered unknown. |
| Minimal activation / deactivation delay | 0 s | 0 to 3 600 s | Shortest on and off durations accepted by your relay. |

## How the model adapts

FloorPredict starts every room from the same built-in model, identified on a real room and
scaled to yours. If you gave the floor area, the area sets the size of the model and the declared
power sets how fast it heats: FloorPredict then knows from the first day whether your floor is strong or
weak for its size. Without the area, it scales the whole model to the power, as if every floor had the
same power per m² (about 70 W/m² of room).

Adding, changing or removing the area changes the starting model, so the adaptation of that room starts
again. The measurements already recorded are kept.

FloorPredict then corrects three multipliers, each kept between 0.5 and 2:

- the **gain** (how much the room warms for a given power),
- the **inertia** (how slowly the room reacts),
- the **restitution** (how fast the slab hands its heat to the room).

The rules are deliberately cautious:

- nothing is proposed before three complete heating-then-rest sequences have been observed, and
  the first day of measurements is left out when the model is judged;
- at most one change a day, one step of about 10 % at a time;
- a change is first applied provisionally and compared, on the following measurements, with the
  previous values. It is kept only if the forecasts really improve; otherwise FloorPredict returns to the
  previous values.

A room that is heated rarely therefore adapts slowly. The current multipliers and the history of
the decisions are published in the diagnostics sensor.

The model, the state estimation, the control law and the validation rules are described in detail,
with their numerical values, in [docs/algorithm.md](docs/algorithm.md) (anyone
interested is welcome to read it).

### Your own model

If you have identified a 3R3C model for a room, save it as a JSON file in
`<config>/vtherm_floorpredict/` and give its name in the setting « 3R3C model file » (left empty, FloorPredict
looks for a file named after the thermostat, in lower case). The file holds the seven parameters,
capacities in kJ/K and conductances in W/K:

```json
{"params": {"C_s": 1500.0, "C_a": 2937.2, "C_w": 81348.2,
            "G_sa": 104.59, "G_aw": 35.90, "G_ae": 0.50, "G_we": 146.37}}
```

The service `vtherm_floorpredict.reload_floorpredict_model` reads the file again without restarting Home
Assistant. Loading a new model restarts the adaptation from it.

## Diagnostics

The sensor **FloorPredict Diagnostics** of each thermostat has three possible states:

| State | Meaning |
|---|---|
| `predictive` | Normal operation: decisions are taken on the model. |
| `fallback` | The model disagreed with the measurements for too long: FloorPredict regulates by simple hysteresis until they agree again. |
| `no_model` | No power declared and no model file: simple hysteresis only. |

Its attributes hold the estimated temperatures, the predicted peak, the reason of the last
decision, the next expected event, the heating pulses of the last 24 hours and the state of the
adaptation. They are recorded by the recorder.

For a readable view of these values, the optional
[Equinox](https://github.com/KipK/equinox) card contains a FloorPredict panel from its version 0.5.8. It is
installed separately; the panel then shows by itself. See [docs/equinox](docs/equinox/README.md), and
[Understanding the panels](docs/equinox/panel.md) for a picture of each panel and the explanation of every
field.

### If the room sensor stops reporting

After 3 hours without any message from the room sensor (or the delay of VTherm's safety mode when
it is set), FloorPredict stops deciding on its model and applies the safety power configured in VTherm.
Normal operation resumes by itself at the first new measurement.

> **Backup heating when the room sensor is lost.** When FloorPredict no longer receives a usable indoor
> measurement, it applies the configured backup command. The percentage shown is the fraction of the
> cycle during which heating is requested. The temperature of the room and of the pipes may keep
> falling, even if the Frost preset is selected. If the building is exposed to frost, provide a
> suitable local protection and have the areas at risk checked when an alert comes.

FloorPredict never raises this power when it gets colder: no measurement would control it, and no
percentage suits every house.

**Option: no heating by mild weather.** Without the option, a room in frost protection whose sensor goes
silent is heated at the backup power even when it is mild outside. With the option, FloorPredict commands
0 % when three conditions hold together: VTherm's Frost preset is requested (a low setpoint set by hand
is not enough), every outdoor reading has been at or above the threshold for the configured time, and
the last one is recent enough. The backup power comes back as soon as one is missing: a reading below
the threshold, a silent outdoor sensor, a history too short after a restart, or another preset. The
option is off by default. An outdoor temperature that stays exactly the same for longer than the maximum
age counts as a missing reading.

**Alerts.** A Home Assistant notification, in French or in English depending on its language, gives the
last measurement and its age, the power commanded and the outdoor temperature. The event
`vtherm_floorpredict_event` is fired at the same time; its `message` field holds the same text, ready to
be sent to a phone by an automation.

| Event type | When |
|---|---|
| `degraded_start` | the sensor is considered silent (and again after a restart of Home Assistant) |
| `degraded_cold` | the outdoor temperature falls below the threshold during the outage, at once |
| `degraded_reminder` | every day while the outage lasts |
| `degraded_end` | the measurement is back |

The cold alert and the reminder are sent only while the thermostat is in heating mode. After a cold
alert, the next one waits until the outdoor temperature has risen 1 °C above the threshold.

While VTherm's own safety mode is active, FloorPredict takes no decision and lets VTherm impose its
power. Note that VTherm's safety mode also watches the outdoor sensor: an outdoor temperature that
does not change for longer than the safety delay triggers it.

### If the slab limit holds the heating back

FloorPredict stops heating when its model estimates the slab at 27 °C (see [What to expect](#what-to-expect)).
In very cold weather, or in a room that loses a lot of heat, this precaution can keep the room below the
setpoint. If you gave the floor area, this can happen more often with a floor that is powerful for its
size, because the model then estimates its slab warmer. FloorPredict tells you: over the last 48 hours, and with at least 24 hours observed, it
compares the setpoint with the measured temperature and counts the time spent under that limit. The 6
hours after a raise of the setpoint are left out. This alert never changes the heating.

A Home Assistant notification is sent once at the start (and again after a restart of Home
Assistant) and once when things are back to normal, with the
same event `vtherm_floorpredict_event`:

| Event type | When |
|---|---|
| `slab_limited_start` | the room stays on average 0.4 °C or more below the setpoint, and the slab limit was in force at least 10 % of the time |
| `slab_limited_end` | the average gap is back under 0.3 °C, or the limit in force less than 5 % of the time |

The slab temperature is calculated, not measured, so the alert does not mean that your floor is too
small. Check the declared power, the floor area and the model first. The figures are in the attributes
`slab_limited` and `slab_limit` of the diagnostics sensor.

## Services

All three target a thermostat that uses FloorPredict.

| Service | Effect |
|---|---|
| `vtherm_floorpredict.reset_floorpredict_state` | Forgets the estimated temperatures and the timing of the pulses. The model and the adaptation are kept. |
| `vtherm_floorpredict.reload_floorpredict_model` | Reads the model file again. |
| `vtherm_floorpredict.reset_floorpredict_learning` | Forgets the learned multipliers and returns to the starting model. |

## Known limits

- **Sun and other free gains are not modelled.** In a room with large sunny windows the temperature
  can rise above the setpoint with the heating off; FloorPredict can only stop heating.
- **One starting model.** It comes from one room of one house. On a very different construction
  (thin screed, wooden floor, very light or very heavy slab) the adaptation may take longer or reach
  its bounds. Giving the floor area helps with the size of the room and the strength of the floor, not
  with the type of construction or the insulation. It has been checked on simulated rooms, not yet in
  real ones.
- **Electric floors on an on/off relay only.** Hydronic floors, valves and climate entities are not
  supported.
- The times shown for the next cut or relight are forecasts of the model; they are refined at each
  cycle.

## Removing FloorPredict

Set the field **Algorithm** of each thermostat back to `tpi`, delete the FloorPredict entries in
*Devices & services*, then uninstall the integration and restart Home Assistant.

## FloorPredict and SmartPI

[SmartPI](https://github.com/KipK/vtherm_smartpi) is the reference regulation plugin for Versatile
Thermostat, and FloorPredict owes it a lot (see the acknowledgements below). The two plugins do not
compete: they answer different questions.

**SmartPI is a general-purpose regulator.** It learns a first-order model of the room (one heat
capacity, one loss rate, plus dead times), derives the gains of a PI controller and a feed-forward
from it, and outputs a heating percentage that it adjusts continuously. It needs no prior knowledge
of the room and it drives relays, valves and climate entities alike.

**FloorPredict does one thing only: electric cables in a slab.** In such a room the heat first goes into
the slab, and the slab then hands it to the air over several hours. Two things follow:

- the room keeps warming long after the relay has opened, so the right moment to stop is well
  before the setpoint is reached, and it depends on how much heat the slab already holds;
- the slab itself is never measured.

FloorPredict is built around that single difficulty:

| | SmartPI | FloorPredict |
|---|---|---|
| Scope | Any emitter: relay, valve, climate | Electric floor on an on/off relay |
| Model | First order (room) with dead times, learned from scratch | Slab, air and walls as three separate nodes, the slab being estimated |
| Starting point | None needed: learns the room | A built-in model scaled to the declared power (and to the floor area if you give it), then three bounded corrections |
| Decision | A heating percentage, adjusted continuously by a PI and a feed-forward | Heat fully, then stop when the predicted peak of the free rise reaches the setpoint |
| Relay | Modulated at each cycle | Long pulses separated by rests of an hour or more |

Each choice has its price. FloorPredict depends on a built-in starting model (see
[Known limits](#known-limits)), it knows nothing about valves or radiators, and it is younger and far
less widely used than SmartPI.

In short: for radiators, valves, or a floor that SmartPI already regulates to your satisfaction,
use SmartPI. FloorPredict is for electric floors whose slab is heavy enough that the room overshoots
for hours after the heating stops.

## Acknowledgements

FloorPredict would not exist without the work of two people:

- **Jean-Marc Collin** ([@jmcollin78](https://github.com/jmcollin78)), author of
  [Versatile Thermostat](https://github.com/jmcollin78/versatile_thermostat). FloorPredict is a plugin
  for it: the thermostat, its cycles, its safety mode and the plugin interface that lets another
  algorithm take the place of TPI are all his.
- **KipK** ([@KipK](https://github.com/KipK)), author of
  [SmartPI](https://github.com/KipK/vtherm_smartpi), the first regulation plugin for Versatile
  Thermostat, and of the [Equinox](https://github.com/KipK/equinox) card. The Home Assistant layer
  of FloorPredict started as a fork of the SmartPI one, and the FloorPredict panel is displayed by Equinox.

Thank you both.

## Contributing

Tests and repository layout are described in [CONTRIBUTING.md](CONTRIBUTING.md).

## License

FloorPredict is distributed under the [Apache License 2.0](LICENSE). Part of its Home Assistant layer
derives from SmartPI, also under the Apache License 2.0: see [NOTICE](NOTICE).
