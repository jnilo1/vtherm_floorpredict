# Contributing

## Layout

- `custom_components/vtherm_floorpredict/floorpredict/`: the core, free of Home Assistant and of numpy.
  `model.py` (parameters, exact discretisation), `observer.py`, `controller.py` (decision rules,
  safeguards), `learning.py` and `adaptive.py` (multipliers and their validation), `algo.py` (what
  Versatile Thermostat sees as `prop_algorithm`), `power_trace.py` (power really applied).
- `custom_components/vtherm_floorpredict/*.py`: the Home Assistant glue. `handler.py` is the only code
  that touches the Versatile Thermostat runtime.
- `tests/`: unit tests; `tests/fakes/runtime.py` fakes the thermostat and its scheduler,
  `tests/stubs/` holds a stub `versatile_thermostat`.
- `tests_vtherm/`: contract tests against the real, published Versatile Thermostat.
- `docs/algorithm.md` (French: `docs/algorithm-fr.md`): the regulation algorithm in detail. Keep it in
  step with the code: it quotes the numerical values of `controller.py`, `observer.py`, `learning.py`
  and `service.py`.
- `docs/equinox/`: the panel for the Equinox card and its generator.
- `scripts/`: download of the tested versions and run of the full suites.
- `AGENTS.md`, `CLAUDE.md`, `.agents/`, `.claude/`: instructions for AI coding agents, optional for everyone
  else.

## Tests

The core tests need Python 3.12 or later and pytest only:

```bash
python -m pytest
```

The Home Assistant tests (`tests/test_ha_*.py`) are skipped when Home Assistant is not installed.
The full suites run on the minimum supported pair (Home Assistant 2026.11.1, Versatile Thermostat
10.6.6, `vtherm_api` 0.14.1):

```bash
sh scripts/fetch_test_deps.sh    # copies of VTherm 10.6.6 and vtherm_api 0.14.1 into .vendor/
sh scripts/run_suites.sh         # environment described at the top of the script
```

The same suites run on GitHub for each pull request (`.github/workflows/`).

## Rules

- The model is an equivalent model: do not present its parameters as physical properties.
- No claim about energy consumption, in the code, the texts or the documentation.
- The saved state of a thermostat must survive an update: a change of format comes with its
  migration and a test.
- The texts shown to the user exist in French and in English, and so do the README and the documents
  in `docs/`: change both together. In the core, write them with `tr(fr, en)` (`texts.py`).
- The Home Assistant layer derives from SmartPI: keep the notices at the top of its files and `NOTICE`.
- The Equinox panel is written by `docs/equinox/build_custom_js.py`. After a change, run it, then propose
  the new `floorpredict.json` to Equinox: the users get it with an Equinox release.
