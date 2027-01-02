# AGENTS.md: FloorPredict

Instructions for any AI coding agent (Claude Code, Codex, others) working in this repository. A
human contributor only needs [CONTRIBUTING.md](CONTRIBUTING.md). Answer in the language of the
user; code, comments and commit messages are in English.

## What this is

FloorPredict is a Home Assistant custom integration (`custom_components/vtherm_floorpredict`) that
plugs into Versatile Thermostat (VTherm) through `vtherm_api`, under the algorithm name
`floorpredict`. It drives an electric underfloor heating on an on/off relay. A three-node model
(slab, air, walls) is re-anchored on each temperature reading; the heating is cut when the air peak
expected after the cut reaches the setpoint. VTherm owns the entity, the cycle, the sensors and its
own safety; FloorPredict requests an on-time fraction between 0 and 1.

## What to read

| Task | Read first |
|---|---|
| Any change | `CONTRIBUTING.md` (layout, tests, rules), `.agents/context/pitfalls.md` |
| Regulation or learning | `docs/algorithm.md`, `.agents/context/decisions.md` |
| Link with VTherm, relays, dates of readings | module docstrings of `custom_components/vtherm_floorpredict/vtherm_access.py` and `custom_components/vtherm_floorpredict/handler.py` |
| Saved state | docstring of `custom_components/vtherm_floorpredict/state_store.py` |
| A user's report | `.agents/context/pitfalls.md`, "Reading a report" |
| Equinox panel | `docs/equinox/README.md` |

Load only what the task needs: `handler.py`, `algo.py` and `adaptive.py` are about 1000 lines each,
search them before reading them whole.

## Rules

1. **No invention.** A statement rests on the code, a test, a measurement or a source. Say
   "not verified" otherwise.
2. **Any house, any climate.** No default, threshold or text tuned for one installation. A new
   constant says where its value comes from.
3. **Equivalent model.** Its parameters and its slab temperature are not physical measurements. The
   27 °C cut bears on a computed state and does not protect the floor: never suggest it does.
4. **No claim about energy consumption**, in the code, the texts or the documents.
5. **Simulation is not proof.** A change of the regulation or of the learning comes with a test, and
   its description says what was simulated and what was measured in a real room.
6. **The saved state survives an update.** A change of format comes with its migration and a test.
7. **French and English together**: README, `docs/`, translations, notifications, journal.
8. **Keep the core free of Home Assistant and of numpy** (`floorpredict/` package), and every access
   to VTherm internals in `vtherm_access.py`.
9. **Tests.** Run the affected files while working, the full suites once at the end. Never skip or
   weaken a test to make it pass.
10. **Publishing is the maintainer's decision.** No tag, no release, no push to `main` without an
    explicit request.
11. **Privacy.** No name of a person or a room, address, e-mail, token, real entity id or raw history
    of a house in this repository. Describe field data by its scale. Do not send a user's data to an
    outside service.
12. **Stay in scope.** Change what the task needs; report the rest.

## Commands

```bash
python -m pytest -q                         # core; Home Assistant tests are skipped without it
python -m pytest -q tests/test_controller.py
sh scripts/fetch_test_deps.sh               # test copies of VTherm and vtherm_api, once
sh scripts/run_suites.sh                    # Home Assistant suite, then contract with the real VTherm
python docs/equinox/build_custom_js.py      # after a change of the panel
```

## Keeping these files useful

`AGENTS.md` and `.agents/context/` describe the current state, without dates nor history. Update them
in the same change as the code they describe, do not repeat what `docs/` already says, and remove
what is no longer true. `tests/test_agent_files.py` checks that the files and symbols they name exist
and that no personal data slipped in. Notes of a task in progress go to `.agents/local/`, which git
ignores.
