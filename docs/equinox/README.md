# FloorPredict panel of the Equinox card

[Version française](README-fr.md)

From its version **0.5.8**, the [Equinox](https://github.com/KipK/equinox) thermostat card contains a
« Regulation » panel for FloorPredict. There is no file to copy and no option to set. Thanks to
[KipK](https://github.com/KipK), author of Equinox, who made it part of the card.

**[Understanding the panels](panel.md)**: a picture of each panel and the explanation of every field, in plain
words.

## Installation

1. Install the Equinox card, or update it, to version 0.5.8 or later. FloorPredict does not install it:
   follow the instructions of the [Equinox repository](https://github.com/KipK/equinox).
2. Add an Equinox card for your thermostat:

   ```yaml
   type: custom:equinox-card
   entity: climate.my_room
   name: My room
   ```

3. Open the menu of the card (the three dots) and choose **Regulation**.

FloorPredict 1.0.0 or later is required. The panel follows the language of Home Assistant, in English and in
French.

## If « Regulation » does not appear, or if the panel looks old

- Check that the thermostat uses the FloorPredict algorithm.
- Reload the page with **Ctrl+F5** after an update of Equinox: the browser keeps the former card in memory.
- Look for an `additional_dashboards` line in the card. With `disabled`, the panel is hidden. With `custom`,
  Equinox shows the file `www/equinox/dash/custom.js` of your configuration instead of the built-in panel.
  Remove the line in both cases.
- If you had copied `floorpredict.custom.js` by hand, remove this line from each card. You can then delete the
  file `custom.js` and the toggle `input_boolean.floorpredict_debug`, if nothing else uses them.

## What it shows

1. **Now**: what the heating is doing and what comes next.
2. **24 hours**: the temperature, the setpoint and the heating of the last day.
3. **Health**: lights for the model, the sensor and the learning.

Four more technical sections follow: **Learning**, **Model states**, **Forecasts**, **Model and actions**. You
can ignore them day to day.

## Good to know

- The times shown are forecasts of the equivalent model at the last decision; they are refined at
  each cycle.
- « Off, the air is still rising » follows the predicted peak (at least 0.02 °C above the current
  temperature).
- The heating time over 24 hours is an equivalent duration at full power, computed from the power
  really applied. It is neither a relay-closed time nor a consumption.

## For developers

`floorpredict.json` is the source of the panel built into Equinox
(`src/data/dashboards/regulation/floorpredict.json`). It is generated: do not edit it by hand.
`build_custom_js.py` holds the sections, conditions and texts; `python docs/equinox/build_custom_js.py`
regenerates the file, `--check` tells whether it is up to date and `--builtin FILE` writes it into a clone of
Equinox, to propose a change there. Tests: `tests/test_equinox_dashboard.py`.
