# Pitfalls

Paths are relative to `custom_components/vtherm_floorpredict/` unless they start with another folder of
the repository.

## Link with Versatile Thermostat

- **Two call paths.** VTherm calls the algorithm directly, at its start, at a temperature change and at a
  state update, possibly before `handler.py::control_heating`. What an observation needs (its date, the
  safety state) is read by the algorithm in both paths; do not set it in the handler alone.
- **Contact is not measurement.** The last contact of the sensor and the date of its value are two dates.
  A contact without a new value may end the silence, it is never a new observation for the model.
- **A command is not a relay.** A cycle restart can overlap a 0 % command and leave the relay closed for a
  cycle although the receipt says 0 %. `handler.py::_relay_guard_check` follows the relay after each stop.
  An "off" state older than the last closing command proves nothing.
- **Applied power comes from the receipts** of the scheduler (`floorpredict/power_trace.py`), not from
  the requested fraction. Two receipts are separated by a few milliseconds: see `RECEIPT_BRIDGE_S`.
- **A new decision restarts the cycle.** Calling for a decision more often changes the heating itself.
- **VTherm internals change.** Every access beyond the public interface is listed in `vtherm_access.py`,
  degrades without raising, and is checked by `tests_vtherm/test_vtherm_access.py`.
- **Removing a thermostat does not call the plugin**: `orphans.py` cleans up. A reload, an unavailable
  entity or a renamed one is not a removal.

## Regulation

- The air goes on rising after a cut, for hours on a thick slab. Judge a cut by the peak that follows, not by
  the temperature at the cut.
- The estimated slab depends on the model and on past corrections. The air alone does not identify it: two
  models that follow the air equally well can disagree widely on the slab.
- A heater too weak, an open window or a wrong sensor offset all look like a room that does not follow the
  model. Do not correct them with a parameter.
- No measurement is not a good measurement: the divergence and the return from it both need dated readings.

## Learning

- A period with unknown power, a silent sensor, load shedding, an interrupted cycle or a rise that the floor
  does not explain is excluded, never filled in.
- A better forecast does not prove a better service: a candidate must pass both (`floorpredict/service.py`).
- Learning is slow by design, and may never conclude in a room that is rarely heated. This is not a fault
  to fix by lowering the proof.
- Multipliers live on a logarithmic grid, so that a step can be undone exactly. A saved value off the grid is
  kept as it is.

## Tests

- An event listener in a Home Assistant test must be a `@callback`: a plain function runs in threads and
  records the events in any order.
- The core tests run with the journal in French (`tests/conftest.py`); Home Assistant tests follow the
  language of the test instance, English by default.
- Two Home Assistant test runs at the same time in one environment share their configuration folder and
  delete each other's files.
- `tests/stubs/` is not VTherm. What depends on its real behaviour belongs in `tests_vtherm/`.

## Reading a report

Ask for the version, the cycle length, the declared power, the kind of floor and the history of the
diagnostic sensor over the episode, and remind the user to remove names and addresses. Then check, in this order:

1. Does the relay really close and open when it is asked to, and does the heater draw power?
2. Is the temperature reading right and recent? Look for an offset and for gaps.
3. Is the declared power close to the real one? It scales the whole starting model.
4. What does the journal say about the last decision, the mode (predictive, hysteresis, degraded) and the
   learning?
5. Only then, question the model.
