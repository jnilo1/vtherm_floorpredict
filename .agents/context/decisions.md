# Decisions

Choices that are not obvious from the code, and the ideas already set aside. Come back to one only with new
evidence.

| Choice | Why |
|---|---|
| Electric floors on a relay only | The power of a hydronic floor depends on its flow and water temperature, which the model does not know. |
| One starting model, scaled by the declared power, and by the room area when it is given | A user cannot be asked for the thermal properties of a floor. The area is that of the room, not of the heating mat, and stays optional. |
| Three bounded multipliers, not the seven parameters of the model | The air temperature alone does not identify more. |
| One candidate at a time, compared with the set in service on the same readings | A change of weather would otherwise pass for a progress. |
| The cut on the estimated slab stays at 27 °C | It is a software limit on a computed state. When it keeps the room cold, the plugin says so instead of raising it. |
| A rise of the air is set aside only when the floor is off, with wide bounds (`floorpredict/external_heat.py`) | In a room that the starting model describes badly, a tighter rule takes the floor for a fire and removes the readings the learning needs. |
| A silent sensor gives a fixed power, 0 % unless configured | Without an indoor measurement nothing controls a power that rises with the cold. |
| The physical protection of the floor is a separate device | No software state can guarantee a surface temperature. |
| The Home Assistant layer derives from SmartPI | See `NOTICE`; the notices at the top of the files stay. |
| The takeover of a FloorPI state is kept | FloorPI is the former, unpublished name of the plugin. The code only reads its file. |

Set aside:

- **Fitting the whole model automatically after a few days.** No reliable gain in simulation.
- **Raising the backup power with the cold** while the sensor is silent.
- **Filling a gap in the readings by interpolation** before learning from it.
- **Telling the user that the floor is undersized** when the slab cut limits the heating: the estimated state
  may be the one that is wrong.
