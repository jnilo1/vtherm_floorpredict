# Understanding the FloorPredict panels

[Version française](panel-fr.md) · [Install the panel](README.md)

This guide explains, field by field, what the FloorPredict panels of the Equinox card show. No knowledge
of heating is needed.

**The essential fits in one sentence: read the first line of the "Now" panel, and glance at the lights in
"Health" if something surprises you.** The rest is there for the curious.

The pictures show an example living room, computed by simulation. Your figures will be different, and that
is normal.

## Three ideas that explain everything

- **A heated floor has momentum.** The slab stores heat and keeps warming the room long after the heating
  stops. FloorPredict therefore cuts before the requested temperature is reached: the slab finishes the
  job.
- **FloorPredict forecasts, then checks.** It works out what comes next with a simplified model of the
  room, and corrects this calculation at every new sensor reading. The times shown are estimates: they
  move, and that is their purpose.
- **It heats in long periods.** A few heating periods of several hours per day are normal. So is a
  heating that is off while one or two tenths of a degree are missing.

## Opening the panels

In the menu of the Equinox card (the three dots), choose **Regulation**. Three panels appear:
[Now](#now), [24 hours](#24-hours) and [Health](#health).

The **Show diagnostics** button, at the bottom of "Health", adds four more technical ones:
[Learning](#learning), [Model states](#model-states), [Forecasts](#forecasts) and
[Model and actions](#model-and-actions). You can do without them entirely.

**The colours:** green, all is well; blue, some information; grey, nothing special; orange, worth a look;
red, something is missing. Two dashes (`--`) mean "no value for now".

---

## Now

*What is the heating doing, and what happens next?*

![Now panel while heating](images/now-en.png)

In this picture, the heating is on. The room is at 19.29 °C for 19.5 °C requested. FloorPredict expects to
cut around 12:33 PM, and the room will finish warming up on its own.

### The sentence at the top

| What you read | What it means |
|---|---|
| **Heating, cut planned** | The heating is on and its stop time is already estimated. |
| **Heating** | The heating is on. No stop is expected within the next 8 hours (the room has a long way to go, for example), or it is not estimated yet. |
| **Last heating cycle** | The heating will stop within minutes. |
| **Off, the air is still rising** | The heating is off, but the slab gives back its heat: the temperature keeps rising. |
| **Off, relight expected** | The room is at temperature. The time of the next start is estimated. |
| **Off** | Nothing to do for now: no start expected within the next 12 hours, or the next decision is pending. |
| **Heating off** | The thermostat is not in heat mode. Turn it back on if you want heating. |
| **Load shedding** | The power manager of Versatile Thermostat has switched the heating off. It resumes by itself. |
| **Fallback regulation** | FloorPredict is not using its model. It heats like an ordinary thermostat: on below the setpoint minus 0.3 °C, off at the setpoint plus 0.2 °C. See [Health](#health). |
| **FloorPredict diagnostics unavailable** | The panel receives nothing. Check that this thermostat uses FloorPredict. |

### Messages that may be added

| Message | What it means | What to do |
|---|---|---|
| **Relight deferred** | It is a little cool, but the slab still has enough heat to warm the room. FloorPredict waits, for 3 hours at most. | Nothing. |
| **Minimum time between two heating pulses** | The heating has just stopped and waits before starting again (one hour by default). If the room is clearly too cold, it does not wait. | Nothing. |
| **Safety cut: the air is above the setpoint** | The room went past the requested temperature by the planned margin (0.3 °C by default), often because of the sun or after the setpoint was lowered. | Nothing, unless it keeps coming back. |
| **Safety cut: the estimated slab reaches 27 °C** | The model computes a warm slab and stops the heating. This temperature is calculated, not measured: it does not replace the protection of your floor. | Nothing if it is temporary. |
| **Setpoint not reached: the estimated slab limits the heating** | For a day or more, the room has stayed too cold because this 27 °C limit stops the heating. | Check the power and the floor area declared in the settings. |

### The fields

| Field | What it means |
|---|---|
| **FloorPredict** | The version of FloorPredict that really drives the room. |
| **Latest air reading** | The time of the latest temperature used by FloorPredict. |
| **Latest sensor message** | The last time the sensor gave a sign of life. It can be more recent than the latest reading, when the temperature has not changed. |
| **Last decision ago** | The time since FloorPredict chose to heat or not. It mostly decides at the start of each cycle. |
| **Measured air** | The room temperature, given by the sensor. |
| **Setpoint** | The temperature you ask for. |
| **Power (current cycle)** | The part of the cycle during which the floor heats. 100%: it heats for the whole cycle. 40% of a 30-minute cycle: it heats for 12 minutes, then stops. 0%: it is off. |
| **Outdoor** | The temperature outside, given by the outdoor sensor set in Versatile Thermostat. |
| **Next event** | What is expected next: **Cut** (the heating will stop), **Air peak** (the room will reach its highest point) or **Relight** (the heating will start again). If it is still far away: **No cut within 8 h** or **No relight within 12 h**. **None**: nothing is announced. |
| **Model** | **In use**: all is normal. **Fallback (on/off)**: FloorPredict behaves like an ordinary thermostat. **Missing**: no power is declared for the room. **Inactive**: FloorPredict is not driving this thermostat at the moment. |
| **Estimated time** | The expected time of this event. |
| **In** | The time left before this event. |
| **Targeted air peak** | While heating: the highest temperature the room should reach after the cut. This is normally your setpoint. |
| **Predicted peak** | After the cut: the highest temperature the room is expected to reach. |
| **Relight threshold** | While off: the temperature below which the heating may start again, 0.1 °C below the setpoint by default. |
| **Then relight around** | After the cut: the estimated time of the next start, once the highest point has passed. |

The last lines change with the situation. Here is the same panel just after a cut:

![Now panel after the cut, the air is still rising](images/now-rising-en.png)

The heating is off (0%), the room should rise to 19.52 °C around 7:10 AM, and the heating should start again
around 8:45 AM.

---

## 24 hours

*How did the last day go?*

![24 hours panel](images/24-hours-en.png)

**Air, setpoint and power (24 h).** The first graph compares the room temperature with the one you ask for, the second shows when the floor was
heating. A gentle wave around the setpoint is the sign of good operation. Look at the scale before
worrying: in the picture, the whole wave fits within 0.3 °C.

| Field | What it means |
|---|---|
| **Measured air** (curve) | The room temperature. |
| **Setpoint** (curve) | The requested temperature. |
| **Power** (curve) | 100: the floor heats for the whole cycle. 0: it is off. In between: it heats for only part of the cycle. |
| **Heating pulses** | The number of times the heating started over the period. |
| **Heating time** | The total heating duration, converted to full power: two hours at 50% count as one hour. It is not an electricity consumption. |
| **Share of time** | The same heating time, as a percentage of the period. The colder it is, the higher it gets. If it stays close to 100% and the room is too cold, the floor is already heating as much as it can. |
| **Lowest air** | The lowest temperature of the period. |
| **Highest air** | The highest temperature of the period. |
| **Period covered** | The duration really taken into account. It is shorter than a day just after the installation. |

---

## Health

*Does FloorPredict have everything it needs?*

![Health panel](images/health-en.png)

If the lights are green, all is well. A single orange light is not a failure: give it an hour or two before
investigating.

| Light | Green | Another colour: what it means, and what to do |
|---|---|---|
| **Thermal model** | **Loaded and in use** | **Set aside (fallback)**: the forecasts drifted too far from the readings. The room is still heated, in a simpler way, and the model comes back by itself once they agree again. **Missing**: declare the power of the floor in the settings. **FloorPredict inactive**: it is not driving this thermostat. |
| **Model and reading** | **Normal agreement**: the latest forecast was right within 0.1 °C. | **Unusual gap**: the room did not react as expected. The sun, people, an open window or an appliance that gives off heat are enough. Worth a look only if it lasts. |
| **Learning** | **Forecasts evaluated**: FloorPredict was able to compare its forecasts with reality. | **No forecast evaluated**: normal for about 1 h 30 after the installation, an adaptation or a reset. |
| **Temperature value** | **Recent value**: a new temperature arrived less than 45 minutes ago. | **No new value for 45 min**: often, the temperature simply has not changed. Look at the next light. |
| **Sensor communication** | **Recent message**: the sensor gave a sign of life less than 45 minutes ago. | **No message for 45 min**: some sensors stay silent when nothing changes. If it lasts, check the battery and the radio range. After 3 hours of silence by default, FloorPredict switches to the backup power. |
| **Value dating** | **Dated by the sensor** or **Dated by VTherm**: the age of the temperature is known. | **Dated when read**: the time is the one at which FloorPredict read the value, and this works. **Unknown date: value not used**: FloorPredict waits for a reading whose time it knows. **Not declared**: no information. |

A light that shows **Unknown** is simply waiting for its first data.

### Learning status

FloorPredict starts from settings common to all rooms, then adjusts them to yours, in small steps and over
several days. An adjustment is first put on trial, then kept only if it does better. **There is nothing to
do, and the room is heated normally in the meantime**, whatever the status shown.

| Status shown | What it means |
|---|---|
| **Common prior** | FloorPredict uses the starting settings. |
| **Learning** | It is observing the room. |
| **Candidate under validation** | An adjustment is on trial. |
| **Learned set validated** | An adjustment has proved itself and is kept. |
| **Back to the last reliable set** | The trial was not convincing: FloorPredict went back to the previous settings. |
| **Insufficient data** | The trial could not be decided in time. The previous settings are back, and another trial will come. |

| Field | What it means |
|---|---|
| **Reason** | The detailed explanation of the learning status, in technical terms. In the picture: the trial has not done better than the previous settings so far, and it will be dropped if it does not. |
| **Model source** | Where the settings in use come from. `prior:…`: starting settings. `learned:provisional`: adjustment on trial. `learned:validated`: adjustment kept. `learned:rolled back`: back to the previous settings. `file:…`: a file you provided. |
| **Last adaptation** | The date of the last adjustment put on trial. `--` if there has been none yet. |
| **Show diagnostics** / **Hide diagnostics** | Adds or removes the four technical panels, on all your cards at once. The heating does not change. |

---

## The technical panels

Nothing below is needed day to day. These panels help to understand a surprising behaviour, or to give
details when you ask for help.

## Learning

*How has FloorPredict adjusted to my room?*

![Learning panel](images/learning-en.png)

**Multipliers in use.** These are three fine settings. 1.00 means "as at the start"; they always stay
between 0.5 and 2.

| Field | What it means |
|---|---|
| **Effective gain ×** | The effect of the heating on the room. Below 1, the room warms up less than first expected; above, more. Insulation, neighbouring rooms and the real power all play together: this figure measures none of the three on its own. |
| **Time scale ×** | The pace of the room. Above 1, it warms up and cools down more slowly than first expected. |
| **Restitution ×** | How easily the slab passes its heat to the air. Above 1, it gives it back faster. |

**Service reference (24 h and 2 episodes required).** Before trying an adjustment, FloorPredict first notes how well the room is held, to be
able to compare later. It needs 24 hours and 2 episodes.

| Field | What it means |
|---|---|
| **Holding observed** | The number of hours during which the temperature holding could be observed, at a stable setpoint. |
| **Informative episodes** | The number of heating or cooling periods long enough to learn something from. |
| **Sequences in the buffer (7 d)** | The number of these episodes kept in memory over the last 7 days. A room that is rarely heated has few and learns more slowly. |

**Learning decisions.** Refusals and rollbacks are normal: they show that FloorPredict does not keep a
setting that has not proved itself.

| Field | What it means |
|---|---|
| **Validated adaptations** | The number of adjustments kept. |
| **Refusals** | The number of adjustments dropped because they did worse. |
| **Rollbacks** | The number of times FloorPredict went back to the previous settings, refusals included. |
| **Retries** | The number of adjustments tried again after a first failure. |

---

## Model states

*What is FloorPredict computing right now, and why did it decide that?*

![Model states panel](images/model-states-en.png)

FloorPredict pictures the room as three blocks: the slab, the air and the walls. Only the air is measured.
The other two are **computed values**, useful for forecasting, but no thermometer would find exactly the
same figures.

| Field | What it means |
|---|---|
| **Estimated slab** | The computed slab temperature. It is not the surface temperature of your floor. |
| **Estimated air** | The air temperature according to the model. It should stay very close to the measured air. |
| **Estimated walls** | One block that stands for everything slow in the room, between inside and outside. A low value in winter (8.89 °C in the picture) is normal: it is not the temperature of your walls. |
| **Measured air** | The temperature given by the sensor. |
| **Innovation (measured − predicted)** | The surprise at the latest reading. 0: the forecast was exact. Positive: warmer than expected. Negative: colder. |
| **Sum of innovations** | The total of these surprises since the last reset. If it keeps growing in the same direction, the model is always wrong on the same side. |
| **Last reason** | The reason of the last decision, as a keyword. See [the list](#the-keywords-of-last-reason). |
| **Decisions** | The number of decisions taken. |
| **Corrections** | The number of times a reading was used to correct the calculation. |
| **Predicted peak** | The highest temperature the room would reach if the heating were cut now. |
| **Targeted peak** | The highest temperature wanted, normally the setpoint. |
| **Predicted − target** | The gap between the two. As long as it is negative, more heating is needed. When it gets to 0, it is time to cut. |
| **Peak in** | The time between the last decision and this highest point. 0 s: the room would not rise any further if the heating were cut right away. |
| **Command** | The power requested by FloorPredict for the cycle. |
| **Mean power (interval)** | The power really applied, on average, between the last two calculations. |
| **Last on** | The time the heating last started. |
| **Last off** | The time the heating last stopped. |
| **Rising wait since** | If FloorPredict delays a start because the slab still has heat to give, the time when this wait began. Otherwise `--`. |

**Measured air and estimated nodes (12 h).** A "node" is one of the three blocks. The **Measured air** and
**Estimated air** curves should almost overlap. The **Estimated slab** curve rises while heating and falls
afterwards. **Setpoint** and **Power** are there as landmarks.

**Innovation and estimated walls (12 h).** The **Innovation** curve should swing around zero. The
**Estimated walls** curve moves very slowly.

### The keywords of Last reason

| Keyword | What it means |
|---|---|
| `heating` | The heating goes on. |
| `relight` | The heating starts again. |
| `cut_partial` | Last cycle: the heating will stop before its end. |
| `cut_peak` | Normal cut: the slab holds enough heat to finish. |
| `idle` | Off, the room is warm enough. |
| `rising` | Start delayed: the slab is still going to warm the room. |
| `min_off_hold` | Waiting for the minimum time between two heating periods. |
| `min_on_hold` | A heating period that has started runs to the end of its first cycle. |
| `hard_cut` | Safety cut: the room is too warm. |
| `slab_cut` | Safety cut: the computed slab reaches 27 °C. |
| `off`, `shedding` | Heating stopped by the thermostat, or by load shedding. |
| `sensor_dead` | The sensor no longer reports. |
| `no_model` | No power is declared. |
| `fallback_…` | Fallback regulation, without the model. |

---

## Forecasts

*Does FloorPredict forecast correctly?*

![Forecasts panel](images/forecasts-en.png)

FloorPredict notes its forecasts, waits, then compares them with the real temperature 1, 2 and 4 hours later.
There is one column per delay. **The lines to look at are the mean errors: a few hundredths or a tenth of a
degree are good results.**

The panel has two tables: **Learning: forecasts frozen every 30 min**, used to judge the adjustments, and
**Control: free rise forecast at each cut**, which tells whether the temperature kept rising as expected
after the heating stopped.

| Field | What it means |
|---|---|
| **Evaluated** at 1 h, 2 h, 4 h | The number of forecasts compared with reality. |
| **Not evaluable** at 1 h, 2 h, 4 h | The number of forecasts that could not be checked, for lack of a reading at the right time for example. |
| **Cancelled** at 1 h, 2 h, 4 h | The number of forecasts dropped because the heating changed state in the meantime. This is normal, and frequent at 4 h. |
| **Bias** at 1 h, 2 h, 4 h | The tendency. Positive: generally warmer than expected. Negative: colder. Close to 0: no tendency. |
| **Mean abs. error** at 1 h, 2 h, 4 h | The usual gap, whatever its direction. The smaller, the better. |
| **Max abs. error** at 1 h, 2 h, 4 h | The largest gap met. One very sunny afternoon can be enough to widen it. |

A "4 h" column at 0 or `--` is not a fault: the heating often changes state within four hours.

---

## Model and actions

*Which settings does FloorPredict compute with? And how do I start afresh?*

![Model and actions panel](images/model-actions-en.png)

These numbers describe a simplified model that behaves like your room. They give neither the thickness of
your slab nor the quality of your insulation. There is nothing to set here.

| Field | What it means |
|---|---|
| **Plugin version** | The version of FloorPredict. |
| **Model power** | The power used in the calculations: the starting one, corrected by the effective gain. It can therefore differ from the declared power, and it is not a measurement. |
| **Fast time constant** | The pace of the quickest reactions of the room, such as the slab passing its heat to the air. |
| **Middle time constant** | The pace in between. |
| **Slow time constant** | The slowest pace, that of the whole building over several days. |
| The **time constants** above | A duration in hours: the longer it is, the slower the reaction. |

**Effective parameters (prior × multipliers, equivalent model).** These are the starting settings, corrected
by the learning.

| Field | What it means |
|---|---|
| **C slab**, **C air**, **C walls** | The amount of heat each block can store. The larger the number, the more slowly the block changes. "C air" also counts the furniture and everything that follows the air temperature. |
| **G slab–air**, **G air–walls** | How easily heat passes from one block to another. |
| **G air–outdoor**, **G walls–outdoor** | How easily it escapes outside, directly or through the walls. |

### The buttons

Each button asks for a confirmation. In normal operation, you do not need them.

| Button | What it does | When to use it |
|---|---|---|
| **Reset the learning** | Forgets the adjustments made for your room and goes back to the starting settings. Learning again then takes several days. | After a big change: insulation work, new floor covering, sensor moved. |
| **Reload the model** | Reads the model file of the room again. | Only if you wrote or changed this file yourself. |
| **Reset the state** | Forgets the computed temperatures, the heating times and the forecast statistics. | After wrong readings, for example from a sensor that was badly set and then corrected. |
