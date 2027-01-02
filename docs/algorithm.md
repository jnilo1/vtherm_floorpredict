# FloorPredict: description of the regulation algorithm

[Version française](algorithm-fr.md)

This document describes the algorithm of version 1.0.1 of FloorPredict
(`custom_components/vtherm_floorpredict/floorpredict/`). Anyone curious about how it works is welcome to read it. The user guide
is the [README](../README.md).

> **Floor protection.** Before enabling FloorPredict, check that the installation has a suitable
> hardware device able to interrupt the heating independently of Home Assistant, of Versatile
> Thermostat and of FloorPredict. Keep that device in service. The 27 °C software threshold bears on a
> computed state of the model (§ 4.5). It does not guarantee the temperature of the finished
> floor.

The model is an **equivalent thermal model**, fitted on the room temperature. Its capacities,
conductances and internal temperatures are to be interpreted within that model.

## 1. Principle

FloorPredict drives an electric radiant floor on an on/off relay. In the test installation the emitter
is a cable embedded in a concrete slab and the Versatile Thermostat cycle lasts 30 minutes. The
output of FloorPredict is an on-time fraction requested for that cycle.

The control law rests on a **predictive cut**.

1. A three-node model (slab, air, walls) is re-anchored on the new air temperature readings.
2. At each predictive decision, the model computes the maximum air temperature expected if the
   heating stopped at that instant.
3. While heating, FloorPredict aims at a cut when that expected maximum reaches the target. While idle,
   the relight depends on the measured temperature, on the expected rise and on the delays of
   § 4.4.

Three bounded multipliers can adapt the response of the model to the room (§ 7).

## 2. Equivalent 3R3C model

### 2.1 Equations

The states are $T_s$ (« slab » node), $T_a$ (« air » node, re-anchored on the sensor) and $T_w$
(« walls » node). The inputs are the power fraction $u \in [0,1]$ and the outdoor temperature
$T_{ext}$.

```math
\begin{aligned}
C_s \,\dot T_s &= P\,u - G_{sa}\,(T_s - T_a) \\
C_a \,\dot T_a &= G_{sa}\,(T_s - T_a) - G_{aw}\,(T_a - T_w) - G_{ae}\,(T_a - T_{ext}) \\
C_w \,\dot T_w &= G_{aw}\,(T_a - T_w) - G_{we}\,(T_w - T_{ext})
\end{aligned}
```

For a time expressed in seconds, the equations are used with the capacities in J/K, the
conductances in W/K and the power in W. The code multiplies by 1 000 the capacities stored in
kJ/K. The name « 3R3C » is kept in the plugin. The network has three capacities and four
conducting branches, with the direct branch $G_{ae}$.

```
   P·u
    │
  [ C_s ]──G_sa──[ C_a ]──G_aw──[ C_w ]──G_we── T_ext
   slab            air  │        walls
                        └────────G_ae────────── T_ext
```

The coefficient $G_{sa}$ represents the transfer from the floor to the room. The model does not
distinguish radiative from convective exchanges. It has no explicit losses from the underside, no
solar or internal gains, and no explicit exchanges with the neighbouring rooms. The losses to the
outside use a single temperature, without terms specific to the wind or to radiation to the sky.
The omitted effects may contribute to the gap between the computed air and the measurement. The
observer corrects that gap at each new reading (§ 3), without identifying its cause.

### 2.2 Discretisation

The linear system $\dot x = A x + B w$, with $x = (T_s, T_a, T_w)$ and $w = (u, T_{ext})$, is
discretised exactly for piecewise-constant inputs, through the exponential of the augmented matrix:

```math
\exp\!\left(\begin{bmatrix} A & B \\ 0 & 0 \end{bmatrix}\Delta t\right)
= \begin{bmatrix} A_d & B_d \\ 0 & I \end{bmatrix},
\qquad x_{k+1} = A_d\,x_k + B_d\,w_k
```

The exponential is computed numerically in pure Python by a Taylor series, with scaling and
squaring. The step is rounded to the second in operation and to the minute in the proposal replay
(§ 7.2), with a minimum of one unit for strictly positive steps. The peak computation also uses a
five-minute grid.

### 2.3 Starting model

The common prior comes from a room fitted with cables in a concrete slab. The fitting set holds
164 air readings taken from 1 to 4 November 2026, over about 71 h, during rises, cuts and holding
periods. The power declared in the thermostat was 890 W. The fit retains a **reference of 820 W**,
estimated from a step of about 820 VA read on the teleinformation output of the main meter,
apparent and active power being taken as equal for the resistive load.

The fit was made by bounded least squares, in open loop, with the timestamped state of the relay
and the outdoor temperature held between readings. The two initial internal temperatures are
fitted as well. The residuals on the air are computed at the measurement instants brought to the
nearest point of a 60 s grid. The root-mean-square error on these fitting data is 0.043 °C.

| Parameter | Value at 820 W |
|---|---:|
| $C_s$ | 1 500 kJ/K |
| $C_a$ | 2 937.2 kJ/K |
| $C_w$ | 81 348.2 kJ/K |
| $G_{sa}$ | 104.59 W/K |
| $G_{aw}$ | 35.90 W/K |
| $G_{ae}$ | 0.50 W/K |
| $G_{we}$ | 146.37 W/K |

| Quantity derived from the model | Value |
|---|---:|
| Modal time constants | 2.5 h, 33 h and 164 h |
| Equivalent static conductance $G_{eq} = G_{ae} + \dfrac{G_{aw}G_{we}}{G_{aw}+G_{we}}$ | 29.3 W/K |
| Air − outdoor difference in steady state, at full power $P/G_{eq}$ | 28.0 K |
| Slab node − air difference in steady state, at full power $P/G_{sa}$ | 7.8 K |

- **Slab.** The air readings do not determine $C_s$ uniquely. At fixed power, the exploratory
  profiles between 300 and 1 500 kJ/K give almost identical fits of the air, with very different
  trajectories for the slab node. The fit degrades for sufficiently high values, under the
  assumptions and bounds of the study. The value of 1 500 kJ/K is the lower bound retained by
  convention for the prior.
- **Air.** $C_a$ represents an effective inertia seen by the sensor. As a scale, it is about
  100 times the heat capacity of 25 m³ of air (about 30 kJ/K). The furniture and the inner surfaces
  may contribute to that apparent inertia. The fit does not determine their respective shares.
- **Walls.** The third node represents the slow inertia. In this parameter set it carries the
  largest capacity of the model, and the branch that goes through it represents about 98 % of the
  static conductance to the outside. $G_{ae}$ reaches its lower fitting bound. These values
  describe the distribution of the flows in the model. No measurement point is associated with the
  temperature of that state.
- **Gain and modes.** The static gain and the intermediate mode are more stable than several
  individual parameters across the variants explored. Their precision remains conditional on the
  reference power, on the bounds and on the length of the recording. In particular, the 71 h of
  readings constrain the 164 h mode weakly.

### 2.4 Scaling by the power and the floor area

**With the floor area of the room** (optional setting $S$, whole room including the parts without
cable), the three capacities and the four conductances of the built-in prior are multiplied by
$S/11.85$, and the power of the model is the declared power $P$. The reference room measures
11.85 m² for 820 W: with these two values the prior is found again exactly. The power per m² now
counts: at equal area, a floor twice as powerful heats the slab node twice as fast. The assumption is
a similarity per floor area, at comparable construction and insulation. An area that gives less than
30 or more than 200 W/m² is used as declared, with a warning in the Home Assistant log.

**Without the area**, a declared power $P>0$ multiplies the three capacities, the four
conductances and the power of the model by the same factor $P/820$. This operation corresponds to
an assumption of similarity per heated area, with comparable construction and power density. A
model file specific to the room can replace the prior.

Without the area, the common factor cancels out in the temperature equations. With identical initial states, outdoor
temperature, normalised command and multipliers, the predicted trajectory is therefore identical
whatever the declared power. The temperatures and the commands observed in real rooms may differ,
and the quantities expressed in W, W/K, kJ/K or kWh depend on the chosen scale.

### 2.5 Multipliers

The adaptation (§ 7) tunes three multipliers, each bounded between 0.5 and 2.

| Multiplier | Applies to | Effect in the model |
|---|---|---|
| $k_{gain}$ | $P$ | Multiplies the static air/command gain and the component of the response due to the heating. The time constants stay identical. |
| $k_{time}$ | $C_s$, $C_a$, $C_w$ | Multiplies the three time constants by the same factor. The static gain stays identical. |
| $k_{rest}$ | $G_{sa}$ | Changes the slab → air coupling, the restitution modes and the stationary slab − air difference. The static air/command gain stays identical. |

The learning leaves $G_{aw}$, $G_{ae}$ and $G_{we}$ at the values of the base model for the room.
At constant outdoor temperature, $k_{gain}$ adjusts the ratio between power and losses in steady
state. A real difference in losses may also change the dynamics and the response to the weather.
The multipliers possibly improve the prediction in the regimes observed. They do not allow the
gaps to be attributed separately to the losses, to the power delivered, to the gains or to the
exchanges with the neighbouring rooms.

## 3. State estimation

### 3.1 Propagation

The state is propagated with a trace of the **heating fraction rebuilt** from the timestamped
receipts of the Versatile Thermostat scheduler. For a receipt of fraction $u$, the model takes the
relay as closed for $u\,T_{cycle}$, then open until the end of the cycle. The receipts attest the
execution on the scheduler side. The plugin also has a check of the relay state after a stop
request. A detected mismatch excludes the period concerned from the evaluations. The trace does
not measure the electric power at the floor.

The portions not covered by receipts are flagged as unknown. The propagation uses a substitute
value there, for instance the last commanded fraction after a cycle without a new receipt. The
evaluation windows that contain a segment declared unknown are discarded. In ordinary propagation
the observer only propagates the last four hours of a longer interval.

The outdoor value available at the call is held constant during the propagation. Without an
outdoor value, the computation uses $T_{meas}-10$ K.

### 3.2 Correction

At each new reading of the sensor, dated by its own timestamp, with the innovation
$e = T_{meas} - \hat T_a$:

```math
\hat T_a \leftarrow T_{meas}, \qquad
\hat T_s \leftarrow \hat T_s + \lambda\,e, \qquad
\hat T_w \leftarrow \hat T_w + \lambda\,e, \qquad \lambda = 0.15
```

The gain of the air node is 1. The two other states receive the same temperature correction, in
the direction of the innovation. This is a fixed-gain observer. The gain of 0.15 depends neither
on the interval between readings nor on a noise model. It has not been established as a Kalman
gain or as an optimum. The quality of the estimation depends in particular on the model, on the
disturbances and on the rate of the readings.

A reading more recent than the last assimilated one may arrive after the state has been propagated
beyond its timestamp. The observer then starts again from the last corrected state, assimilates
the reading at its date and propagates the state again with the inputs available. Readings dated
at or before the last assimilation are discarded.

### 3.3 Initialisation

At the first reading, or after a saved state older than 24 hours:

```math
\hat T_s = T_{meas} + 1.5\ \text{K}, \qquad \hat T_a = T_{meas}, \qquad \hat T_w = T_{meas} - 3\ \text{K}
```

These offsets are initialisation values. The fast mode of the model and the corrections on the air
then change the estimates. The convergence time of the internal states is not established. In
particular, the slow constant of 164 h belongs to the open-loop model and does not give a
convergence time of the observer.

### 3.4 Balance of the corrections

The corrections change the stored energy computed for each node by $C_s\lambda e$, $C_a e$ and
$C_w\lambda e$. Their running total per node is published in kWh in the diagnostics. For a fixed
parameter set and without re-initialisation, the sum of the three equations gives the balance of
the model
$E_{\mathrm{input}} + E_{\mathrm{corr}} = E_{\mathrm{net\,losses}} + \Delta E_{\mathrm{stored}}$.
$E_{\mathrm{input}}$ is the integral of $P\,u$ and the net losses come from the two branches to
$T_{ext}$. A positive total indicates that the corrections add energy to the model. Its drift may
signal a forecast bias, without determining its cause. These energies are computed in the
equivalent model. They are neither an electricity metering nor an estimate of savings.

## 4. Control law

### 4.1 Decision instants

FloorPredict normally takes one decision per cycle. It may also decide at a change of setpoint, at the
return from a stop or from load shedding, and at the scheduled deadlines of a minimum duration or
of a fractional last cycle. A periodic call every 120 s complements the calls of Versatile
Thermostat. New dated readings are assimilated even between two decisions. While heating, the air
threshold of § 4.5 can trigger a decision at the next call.

### 4.2 Free-rise peak

From the estimated state $\hat x$, the model is simulated at zero power and constant outdoor
temperature. The peak is the largest of the 97 points evaluated between 0 and 8 h.

```math
T_{peak} = \max_{j=0,\ldots,96} \hat T_a(j \times 5\,\mathrm{min}\mid u=0)
```

The initial instant is part of the maximum. The result is the maximum on the grid and over that
horizon.

### 4.3 While heating

The target of the peak is $T^* = T_{set} + m$, with a margin $m$ of zero by default. While heating
at full power, the normal minimum on time is one cycle. Once that delay has elapsed:

1. If the peak expected after an immediate cut reaches $T^*$, FloorPredict requests the stop.
2. Otherwise, with the fractional last cycle enabled, FloorPredict simulates one more full cycle. If
   its peak reaches $T^*$, a bisection in 12 iterations looks for the fraction $f$ of the cycle
   whose expected peak approaches the target from below. The computation first simulates the
   heating of duration $f\,T_{cycle}$, then the free rise over the rest of the horizon. If the
   duration found is shorter than 60 s, FloorPredict requests the stop.
3. Otherwise, FloorPredict requests one more full cycle.

After the scheduled fraction the relay opens and FloorPredict closes the pulse. The 60 s threshold
bears on the duration computed by FloorPredict. The fraction actually scheduled also depends on the
constraints of the scheduler and of the relay.

**Computed example.** With the prior at 820 W, a 30 min cycle, 8 °C outdoors and initial states
$(\hat T_s,\hat T_a,\hat T_w)=(22.0;\ 19.1;\ 16.0)$ °C, the expected peak is 19.365 °C if the
heating stops now, and 19.575 °C after one more full cycle. For a target of 19.50 °C, the
bisection gives a fraction of 0.648, that is about 19 min 26 s of heating. The peak computed with
that fraction is 19.50 °C, about 3 h 19 after the decision. The values illustrate the command on
a fictitious state.

### 4.4 While idle

With the relight threshold $T_{set} - \delta$ ($\delta$ = 0.1 K by default):

1. if $T_a$ is above the threshold: nothing;
2. if the model still predicts a rise that will bring the air back above the threshold
   ($T_{peak} \ge T_{set} - \delta$ and $T_{peak} - T_a \ge 0.02$ K): **wait**. Relighting now
   would only add to the coming peak. This wait is bounded to 3 hours, so that a too optimistic
   model does not let the room cool down;
3. otherwise, if the last stop is at least 60 minutes old: **relight** at full power;
4. otherwise, if $T_a \le T_{set} - 0.5$ K: relight without waiting for the 60 minutes;
5. otherwise: wait for the end of the 60 minutes.

The temperature compared with the thresholds is the measurement; the peak comes from the estimated
state.

A stop imposed from outside (thermostat off, load shedding) interrupts the pulse in progress. If
the interruption lasts less than one cycle, with the setpoint and the settings unchanged and a
recent measurement, the pulse is resumed through the rule of § 4.3 instead of the relight rule.
This resume is distinct from the relight on deep deficit described in point 4.

### 4.5 Safeguards

When FloorPredict controls the heating, these rules bring a positive request back to zero.

| Safeguard | Condition | When the threshold is examined |
|---|---|---|
| Hard cut on the air | $T_{meas} \ge T_{set} + 0.3$ K by default | At the decision and, while heating, at the next call if the threshold is reached. |
| Cut on the estimated slab | $\hat T_s \ge 27$ °C | At a decision, with a model available. This threshold does not by itself trigger a call or a decision during a cycle. |

These thresholds command the stop of the heating. The air and the floor may go on warming under
the effect of the accumulated heat. When the safety of Versatile Thermostat imposes its own
command, see § 5.2.

The 27 °C threshold bears on the « slab » node of the equivalent model (§ 2.3). The gap between
that state and the real surface temperature is neither characterised nor bounded by the fitting
data. FloorPredict does not check the maximum temperature of the finished floor. Use the independent
hardware device described at the top of this document.

**Heating limited by the estimated slab.** This diagnostic changes no command. It sums, over a
sliding window of 48 h in hourly slots, the deficit $\max(0,\ T_{set}-T_{meas})$, the time during which
the decision in force is a slab cut, and the heating that the rules of § 4.3 and § 4.4 asked for before
that cut. Off periods, load shedding, a silent sensor, the safety of Versatile Thermostat, gaps of more
than 15 min between two calls and the 6 h after a raise of the setpoint by more than 0.1 K are not
observed. With at least 24 h observed, the limitation begins when the mean deficit reaches 0.4 K and the
slab cut covers at least 10 % of the observed time. It ends when the mean deficit falls below 0.3 K or
that share below 5 %. These thresholds were chosen on simulated rooms. The diagnostic does not tell
whether the floor is undersized or the estimated state is wrong.

**Reference for France.** Article 35, 2°, of the order (arrêté) of 23 June 1978 sets, within its
scope, a design and installation requirement of 28 °C in contact with the finished floor, at any
point, under the base conditions. The 27 °C of the model and the 28 °C at the finished floor
concern two different quantities.
[Arrêté du 23 juin 1978, titre III, Légifrance](https://www.legifrance.gouv.fr/codes/id/LEGIARTI000006828031/1978-07-21/).

## 5. Degraded operation

### 5.1 Fallback to hysteresis

The model is declared divergent when the innovation exceeds 0.5 K in absolute value over a run of
at least two consecutive readings spanning at least one hour (readings no more than 90 minutes
apart). It is a property of the readings: the absence of a measurement proves nothing.

The regulation then switches to a hysteresis on the measurement, on below $T_{set} - 0.3$ K and off
above $T_{set} + 0.2$ K, and the unmeasured states are re-initialised (§ 3.3). Returning to the
predictive mode requires the same proof the other way round: innovation in absolute value at or
below 0.2 K, with the same duration and the same continuity rules.

Without a positive declared power and without a file providing a valid model, the hysteresis is
the only thermal regulation mode available.

### 5.2 Silent sensor

When the last contact of the room sensor exceeds the safety delay configured in Versatile
Thermostat (3 h by default), FloorPredict suspends the predictive regulation. It requests the safety
fraction configured in the thermostat (0 % by default) and excludes the period from the
evaluations and from the learning. The return may follow a contact of the device without a new
temperature value, if that information is configured. The resumption goes through the relight
rule. Only a freshly dated temperature value is a new observation for the estimation.

The safety fraction is fixed: it does not rise with the cold. An option, off by default, brings it to
0 % if the frost preset is requested, if every valid outdoor reading has been at or above the threshold
for the configured time, with no interval between two readings longer than the maximum age, and if the
last one is within that age. Any doubt about the outdoor temperature gives the configured fraction
back. After a restart, the saved outdoor value published again unchanged within the first ten minutes
is not counted as a new reading.

The safety of Versatile Thermostat may also take over, including according to that thermostat's
monitoring of the outdoor sensor. In that state Versatile Thermostat imposes its power and FloorPredict
suspends its ordinary thermal decisions.

## 6. Verification of the forecasts

When a predictive decision ends a pulse, it freezes an estimated state, an outdoor temperature and
the parameters of the model. The forecast assumes zero power from the decision on. A fractional
last cycle may already have opened the relay when that decision is taken. The evaluations aim at
1 h, 2 h and 4 h.

- The first dated reading within ±15 min of the due time is used for the evaluation if the window
  is admissible. The forecast is propagated to the time of the reading. Measurements are not
  interpolated.
- The window must be covered by a known trace and free of excluded periods. The coverage allows a
  tolerance of 0.01 s at the joints. The budget of residual heating is one second equivalent at
  full power over the whole window, to account for the dating of the relay opening.
- A relight or an inactive period cancels the due times still pending. Without a reading within
  the tolerance, or if the window is not admissible, the due time is counted as not evaluable.

Per horizon, the diagnostics give the counts, the bias (measurement − forecast), the mean absolute
error, the absolute maximum and the last error. These statistics describe the forecasts issued at
the cut. The comparison that enters the learning is that of § 7.4.

## 7. Adaptation of the multipliers

### 7.1 Data

A rolling buffer of 7 days keeps the timestamped readings, the outdoor temperature and the segments
of applied power, with their unknown portions and the excluded periods (stop, load shedding, silent
sensor, fallback, rise that the floor does not explain).

**Rise that the floor does not explain.** A fire, a stove or strong sun warms the air without the floor.
Once such a rise is recognised, its period is left out of the learning, and the forecast statistics
and the observed service stop until its end. What they had counted before is kept. It is judged only while the floor is off and its power is known:

- in the 8 h after a cut, a reading is abnormal above the air at the cut + 4 times the forecast
  rise + 1 K. The factor 4 corresponds to a power doubled and capacities halved, the bounds of § 2.5.
  The period then starts at the cut;
- later, a reading is abnormal when it exceeds by more than 0.5 K the lowest one of the last 4 h,
  the longest forecast horizon. The period then starts at that lowest reading.

It ends when the air is back within 0.2 K of the level expected without that heat, when the heating
resumes, or after 24 h at the latest. These bounds are wide, so that a room very different from the starting model still teaches
something: a moderate or slow rise, or one in a room that heats every few hours, is not recognised.
The heating decisions, the safeguards, the state estimation and the alerts of § 7.4 do not change.

Two patterns feed the qualification of the informative sequences.

- **Restitution.** A pulse of at least 30 min is followed by at least 1 h of stop. Within the first
  six hours after the cut and before heating resumes, at least three readings no more than 45 min
  apart are needed, one of them below the maximum observed until then. The sequence is acquired as
  soon as this prefix meets the criteria.
- **Warm-up.** The heating lasts at least 2 h and includes at least eight readings.

The qualification takes into account the coverage of the heating trace and the exclusions.

### 7.2 Criterion

For each set of multipliers, the buffer is replayed by assimilating the observations in
chronological order. The first 24 hours serve to initialise the observer and are left out of the
score. The first reading of each 30 min slot may serve as the starting point of a forecast at 1 h,
2 h or 4 h. The reading nearest to each due time is kept if it falls within ±15 min and its window
is admissible.

The forecast replays the heating trace recorded over that window and holds the outdoor temperature
available at the start. The score is the mean of the mean absolute errors per horizon, with the
same weight for each evaluable horizon. The replay therefore compares models under the historical
commands. It does not estimate the trajectories their own heating decisions would have caused.

### 7.3 Proposal

The module explores the logarithmic grid $1.1^n$ within the bounds of § 2.5. From a point of that
grid, one step is about +10 % or −9.09 %.

At most one proposal may be retained per 24 h. It takes place while idle, outside the fallback,
load shedding and inactive periods, with a recent measurement, at least three informative
sequences in the buffer and a service reference (§ 7.5). The set in service and its admissible
neighbours are evaluated, up to six neighbours by changing one multiplier at a time. The best
neighbour must improve the score by at least 0.01 K and 10 %.

### 7.4 Validation

The candidate commands the heating provisionally. In parallel, the reference set of the comparison
keeps its observer and receives the same readings and the same heating trace. At the first
admissible decision of each 30 min slot, each model freezes a forecast at 1 h, 2 h and 4 h with the
same heating fraction held constant. A change of command cancels the due times concerned.

The errors are paired on the same reading within ±15 min. The windows must be free of exclusions
and of unknown segments, and the mean rebuilt fraction must match the scenario within ±5 power
points. The coverage check allows up to 60 s without a segment. This rule is specific to the
learning.

| Outcome | Condition |
|---|---|
| Rejection on forecast | As soon as a horizon has enough pairs (6 at 1 h, 6 at 2 h, 3 at 4 h), a difference of paired MAE above +0.02 K causes the rejection. |
| Rejection on operation | Degraded service (§ 7.5), grave alert or switch to the fallback. |
| Validation | At least three informative sequences since the activation, six pairs at 1 h, six at 2 h, and three at 4 h if that horizon is evaluable. With fewer than three pairs at 4 h, that horizon can only be set aside after six sequences. A difference of paired MAE at 2 h $\le -0.01$ K and a service comparable to the reference are also required. |
| Expiry | When the candidate has been pending for more than seven days, return to the previous set for lack of proof. |

The paired difference is the MAE of the candidate minus the MAE of the reference over the same
pairs. After a rejection for degradation, the same candidate against the same reference set waits
for 2, then 4, then 8 new sequences (cap of 8). An expiry imposes a wait of two sequences without
raising that level.

The hard cut on the air is a grave alert. Outside the periods excluded by the alert logic, a
reading above the setpoint by more than 0.5 K also triggers a grave alert if a heating is in
progress or a pulse is recent (within 6 h). A deficit of more than 0.5 K observed on readings more
than 30 min apart triggers an alert under the same setpoint, outside a warm-up.

### 7.5 Service guard

The service is evaluated on the admissible readings, at a stable setpoint, with the thermostat in
predictive heating mode, outside load shedding, inactive periods, a warm-up or a descent after a
lowered setpoint. The holding readings between two pulses may therefore be admissible. Each
reading is weighted by the time elapsed since the previous one, capped at 45 min.

- Share of the observed time within ±0.3 K of the setpoint.
- Maximum overshoot observed, $\max(0,\ T_{meas}-T_{set})$.

The initial reference may be established on the prior, after 24 admissible hours and two
sequences. At a comparable setpoint, the candidate is rejected from 12 admissible hours if the
share within the band drops by more than 5 points or if the overshoot rises by more than 0.10 K
relative to the reference. Acceptance requires at least 24 h and two sequences, and compliance
with both tolerances. A refusal for degraded service also blocks the direction of the move for
four new sequences.

Once the set is validated, the check goes on over a rolling window of 72 h, with at least 24
admissible hours at the current setpoint to trigger a return to the set of the reference.
Replacing a reference requires at least 48 admissible hours and results at least equal on both
indicators. It is limited to one consolidation per day.

### 7.6 Scope

- A candidate is activated while idle. A rejection may restore the previous set during a pulse.
  The change of model keeps the command chronology and serves the following decisions.
- The adaptation tunes three degrees of freedom on a model of fixed structure. It does not correct
  an unsuitable structure: large solar gains, a floor of very different construction, a strong
  coupling with a neighbouring room.
- A room heated rarely provides few sequences; the adaptation is slow there, and the rules above
  may never conclude.

## 8. Known limits

- **Solar and internal gains.** They may produce an innovation of the same sign over several
  readings. Part of that innovation corrects the two internal states, which may bias the next
  forecast and influence the adaptation. Only the largest rises are recognised and left out of the
  learning (§ 7.1).
- **Outdoor temperature held over the horizon.** The forecast does not take a change in the weather
  into account. The corresponding error depends on the size and the timing of the variation, on
  the initial states and on the transfer paths of the model.
- **Estimated slab.** A surface measurement informs on the surface temperature at the instrumented
  point. Interpreting the « slab » node would require a validated relation between that
  measurement point and the internal state, and tests designed to check it (§ 2.3 and § 4.5).
- **Rate and quantisation of the sensor.** A variation in steps contributes to the innovation. The
  gain applies to each new reading. The number of readings over a given duration therefore changes
  the cumulative effect of the corrections.
- **Transfer of the prior.** The common model comes from one room of a single house. Another
  electric floor, for instance a thin screed or a dry floor, may have dynamics that the scaling
  and the three bounded multipliers do not reproduce. The initial fit and the tests in a single
  house do not demonstrate that transfer.
- **Field of use.** FloorPredict targets the electric radiant floor on an on/off relay. Hydronic floors
  have a power that depends on the flow and on the supply temperature and are outside the scope of
  the plugin.

## 9. Table of values

| Quantity | Value | Adjustable |
|---|---|---|
| Free-rise horizon | 8 h | no |
| Simulation step | 5 min | no |
| Observer gain $\lambda$ | 0.15 | no |
| Cut margin $m$ | 0 K | yes |
| Relight threshold $\delta$ | 0.1 K | yes |
| Minimum delay between pulses | 60 min | yes |
| Deficit waiving that delay | 0.5 K | no |
| Minimum on time | one cycle | no |
| Free-rise wait, at most | 3 h | no |
| Minimum rise for that wait | 0.02 K | no |
| Fractional last cycle | enabled by default | yes |
| Minimum duration of the computed fraction | 60 s | no |
| Hard cut | setpoint + 0.3 K | yes |
| Slab cut (estimated) | 27 °C | no |
| Limited by the slab: window, minimum observed | 48 h, 24 h | no |
| Limited by the slab: start | mean deficit ≥ 0.4 K and cut ≥ 10 % of the time | no |
| Limited by the slab: end | mean deficit < 0.3 K or cut < 5 % of the time | no |
| Limited by the slab: left out after a setpoint raise | 6 h | no |
| Reference power and floor area of the prior | 820 W, 11.85 m² | room values: yes |
| Divergence: size of the innovation and duration | > 0.5 K, at least 1 h | no |
| Recovery: size of the innovation and duration | ≤ 0.2 K, at least 1 h | no |
| Fallback hysteresis | −0.3 K / +0.2 K | no |
| Silent sensor | safety delay of the thermostat, 3 h by default | through the thermostat |
| Silent sensor: cut in frost by mild weather | off | yes |
| Silent sensor: outdoor threshold, time, maximum age | 5 °C, 24 h, 3 h | yes |
| Stale saved state | 24 h | no |
| Forecast horizons | 1 h, 2 h, 4 h | no |
| Tolerance when matching a reading | 15 min | no |
| Bounds of the multipliers | 0.5 to 2 | no |
| Grid step | ×1.1 | no |
| Adaptation buffer | 7 days | no |
| Interval between proposals | 24 h | no |
| Improvement required to propose | 0.01 K and 10 % | no |
| Improvement required to validate | 0.01 K at 2 h | no |
| Degradation tolerated at a horizon | 0.02 K | no |
| Expiry of a candidate | 7 days | no |
| Service band | ±0.3 K | no |
| Rise not explained by the floor, within 8 h of a cut | 4 × forecast rise + 1 K | no |
| Rise not explained by the floor, later | 0.5 K above the lowest reading of 4 h | no |
| End of that rise | 0.2 K, 24 h at the latest | no |
