# FloorPredict panel for the Equinox card

[Version française](README-fr.md)

The [Equinox](https://github.com/KipK/equinox) thermostat card can show a « Regulation » panel for
each thermostat. Equinox has no built-in panel for FloorPredict: this folder provides one, as a custom
dashboard that the card loads from your Home Assistant configuration. Thanks to
[KipK](https://github.com/KipK), author of Equinox, for making that possible.

Without it, the menu of a tile whose thermostat uses FloorPredict only offers « Boost » and « History ».

## What it shows

**[Understanding the panels](panel.md)**: a picture of each panel and the explanation of every field, in plain
words. In short:

**Standard view**, meant for the people living in the house:

1. **Now**: one sentence on what the heating is doing (heating and expected cut, last cycle, stopped
   while the room still rises, stopped with the expected relight, safety or degraded mode, off), the
   measured temperature, the setpoint, the power of the current cycle and the outdoor temperature.
2. **24 hours**: graph of the measured temperature, the setpoint and the power; number of heating
   pulses and heating time over the period.
3. **Health**: green or orange lights (model loaded and used, model in agreement with the
   measurements, forecasts checked, sensor heard recently) and the learning status.

**Debug view**, four more sections: adaptation (multipliers in service, decisions taken), model
states (estimated temperatures, last decision, predicted peak), forecasts and their errors, model and
actions (plugin version, effective parameters, the three FloorPredict services).

The panel is available in English and in French and follows the language of Home Assistant.

## Installation

The Equinox card must already be installed: FloorPredict does not install it. Follow the instructions of
the [Equinox repository](https://github.com/KipK/equinox). The panel was tested with Equinox 0.5.7.

1. Create a toggle helper: *Settings → Devices & services → Helpers → Create helper → Toggle*,
   named « FloorPredict debug », so that its entity is `input_boolean.floorpredict_debug`. It switches between
   the standard and the debug view.
2. Copy `floorpredict.custom.js` from this folder into your Home Assistant configuration under the name
   `www/equinox/dash/custom.js` (create the folders if needed).
3. In the YAML of each Equinox card whose thermostat uses FloorPredict, add the last line:

   ```yaml
   type: custom:equinox-card
   entity: climate.my_room
   name: My room
   additional_dashboards: custom
   ```

4. Reload the page with **Ctrl+F5**. Home Assistant serves files under `/local/` with a cache of
   31 days and Equinox keeps the first file it loaded for the life of the page: without a forced
   reload (or a private window) the previous file, or its absence, stays in use.

Do not add the option to a card whose thermostat uses another algorithm: the panel would show
nothing useful there. A room switched to FloorPredict later gets the panel only once the option is added
to its card.

## Switching between the standard and the debug view

Turn `input_boolean.floorpredict_debug` on or off, from the buttons at the bottom of the panel (Equinox
asks for a confirmation) or from any Home Assistant card. The open panel follows at its next
refresh. The toggle is shared by all the cards.

## At each new version of the plugin

After each update of FloorPredict, copy `floorpredict.custom.js` again (step 2) and force the reload of the
page (step 4). The « FloorPredict » line of « Now » shows the version really running, whatever the panel
file; the version the file was built for is in its first lines.

## Removing the panel

Remove `additional_dashboards: custom` from the cards; the « Regulation » entry disappears.

## Good to know

- The times shown are forecasts of the equivalent model at the last decision; they are refined at
  each cycle.
- « Off, the air is still rising » follows the predicted peak (at least 0.02 °C above the current
  temperature).
- The heating time over 24 hours is an equivalent duration at full power, computed from the power
  really applied. It is neither a relay-closed time nor a consumption.

## For developers

`floorpredict.custom.js` is generated: do not edit it by hand. `build_custom_js.py` holds the sections,
conditions and texts; `python docs/equinox/build_custom_js.py` regenerates the file and `--check`
tells whether it is up to date (it fails as soon as the version in `manifest.json` changes).
Tests: `tests/test_equinox_dashboard.py`.
