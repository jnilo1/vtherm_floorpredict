"""3R3C thermal model: slab (T_s), room air (T_a, measured), walls/mass (T_w).

  C_s dT_s/dt = P*u - G_sa (T_s - T_a)
  C_a dT_a/dt = G_sa (T_s - T_a) - G_aw (T_a - T_w) - G_ae (T_a - T_ext)
  C_w dT_w/dt = G_aw (T_a - T_w) - G_we (T_w - T_ext)

State x = (T_s, T_a, T_w); inputs w = (u, T_ext), u in [0, 1].
Capacities in kJ/K, conductances in W/K, power in W.

Pure Python (no numpy): Home Assistant does not ship numpy/scipy, and the
matrices are 3x3, so a hand-rolled matrix exponential is enough. The exact
discretisation x[k+1] = Ad x[k] + Bd w[k] (w held over the step) is obtained
from the exponential of the augmented matrix [[A, B], [0, 0]] * dt.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import math

PARAM_NAMES = ("C_s", "C_a", "C_w", "G_sa", "G_aw", "G_ae", "G_we")
IDX_SLAB, IDX_AIR, IDX_WALL = 0, 1, 2
N_STATES = 3

# Historical prior shape: 3R3C fit of a 1055 W room, RMSE 0.043 degC.
# Kept for the benches and archives only: the product prior is the one below.
LEGACY_PRIOR_POWER_W = 1055.0
LEGACY_PRIOR_PARAMS = {
    "C_s": 3364.68,
    "C_a": 1366.95,
    "C_w": 58420.86,
    "G_sa": 112.38,
    "G_aw": 22.96,
    "G_ae": 9.56,
    "G_we": 150.0,
}

# Product prior for electric radiant floors: 3R3C fit of one test room (890 W
# declared, 820 W measured by the whole-house meter) on the raw timestamped readings of
# 1-4 Nov 2026 (RMSE 0.043 degC), variant "P fixed at 820 W, C_s >= 1500 kJ/K as a
# plausibility convention". Scaled by the declared power of the room it is used in.
# Equivalent model, not physics.
PRIOR_POWER_W = 820.0
# floor area of that room, zones without cable included (about 8.3 m2 of it carry the heating mat)
PRIOR_AREA_M2 = 11.85
PRIOR_PARAMS = {
    "C_s": 1500.0,
    "C_a": 2937.2,
    "C_w": 81348.2,
    "G_sa": 104.59,
    "G_aw": 35.90,
    "G_ae": 0.50,
    "G_we": 146.37,
}
PRIOR_VERSION = "floor-2026-11-04-v3"
PRIOR_PROVENANCE = "Test room, 1-4 November 2026, fit on raw readings, P = 820 W (main meter), C_s >= 1500 kJ/K (convention)"


# Version of the meaning of the learned multipliers (k_gain on the power, k_time on the
# capacities, k_rest on G_sa); part of the base identity.
MULTIPLIER_CONVENTION = 1

Matrix = list[list[float]]


def _number(name: str, value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number, got {value!r}")
    return float(value)


@dataclass(frozen=True)
class FloorModelParams:
    """Physical parameters of one room plus the nominal heating power."""

    C_s: float
    C_a: float
    C_w: float
    G_sa: float
    G_aw: float
    G_ae: float
    G_we: float
    power_w: float

    def __post_init__(self) -> None:
        for name in PARAM_NAMES + ("power_w",):
            value = getattr(self, name)
            if not (isinstance(value, (int, float)) and math.isfinite(value) and value > 0):
                raise ValueError(f"{name} must be a positive finite number, got {value!r}")

    @classmethod
    def default_for_power(cls, power_w: float, area_m2: float | None = None) -> "FloorModelParams":
        """The product prior (``PRIOR_VERSION``) for a room of this declared power.

        With the floor area of the room (``area_m2``, the whole room, zones without cable
        included), capacities and conductances scale with the area and the power is the declared
        one: the heating rate follows the power per m2. Same slab and same losses per m2 as the
        reference room assumed.

        Without it, everything scales with the declared power, as before 0.5.3: the common factor
        cancels out of the temperature equations, so the declared power alone changes nothing in
        the predicted temperatures.

        Assumes the same construction and the same W/m2 density: capacities and
        conductances scale with the heated surface, i.e. with the power. A wrong
        declared power therefore does not give a simple proportional temperature error;
        the learned gain multiplier absorbs it.
        """
        k = area_m2 / PRIOR_AREA_M2 if area_m2 else power_w / PRIOR_POWER_W
        return cls(**{n: v * k for n, v in PRIOR_PARAMS.items()}, power_w=power_w)

    @classmethod
    def legacy_for_power(cls, power_w: float) -> "FloorModelParams":
        """The historical prior scaled; benches and archives only."""
        k = power_w / LEGACY_PRIOR_POWER_W
        return cls(**{n: v * k for n, v in LEGACY_PRIOR_PARAMS.items()}, power_w=power_w)

    @classmethod
    def from_dict(cls, data: dict, power_w: float | None = None) -> "FloorModelParams":
        """Build from a fit JSON (``{"params": {...}, ...}`` or a flat dict).

        Any other shape raises ``ValueError``: a root or ``params`` that is not an
        object, a missing parameter, or a value that is not a number."""
        if not isinstance(data, dict):
            raise ValueError(f"model JSON must be an object, got {type(data).__name__}")
        src = data.get("params", data)
        if not isinstance(src, dict):
            raise ValueError(f"model params must be an object, got {type(src).__name__}")
        values = {}
        for name in PARAM_NAMES:
            if name not in src:
                raise ValueError(f"parameter {name} missing")
            values[name] = _number(name, src[name])
        power = power_w if power_w is not None else src.get("power_w", data.get("power_w"))
        if power is None:
            raise ValueError("power_w missing")
        return cls(**values, power_w=_number("power_w", power))

    def to_dict(self) -> dict:
        return asdict(self)

    def base_id(self) -> str:
        """Identity of this model used as a learning base: the learned multipliers
        are relative to it. Seven parameters and the power, rounded to 6 decimals, plus the
        multiplier convention version; SHA-256, 16 hexadecimal characters."""
        canon = {"convention": MULTIPLIER_CONVENTION, **{n: round(float(getattr(self, n)), 6) for n in PARAM_NAMES + ("power_w",)}}
        return hashlib.sha256(json.dumps(canon, sort_keys=True).encode()).hexdigest()[:16]

    def matrices(self) -> tuple[Matrix, Matrix]:
        cs, ca, cw = self.C_s * 1e3, self.C_a * 1e3, self.C_w * 1e3
        a = [
            [-self.G_sa / cs, self.G_sa / cs, 0.0],
            [self.G_sa / ca, -(self.G_sa + self.G_aw + self.G_ae) / ca, self.G_aw / ca],
            [0.0, self.G_aw / cw, -(self.G_aw + self.G_we) / cw],
        ]
        b = [
            [self.power_w / cs, 0.0],
            [0.0, self.G_ae / ca],
            [0.0, self.G_we / cw],
        ]
        return a, b

    def steady_state(self, u: float, t_ext: float) -> list[float]:
        """Equilibrium state for constant inputs (solves A x = -B w)."""
        a, b = self.matrices()
        rhs = [-(b[i][0] * u + b[i][1] * t_ext) for i in range(N_STATES)]
        return _solve3(a, rhs)


# --- small dense linear algebra -------------------------------------------


def _zeros(n: int, m: int) -> Matrix:
    return [[0.0] * m for _ in range(n)]


def _identity(n: int) -> Matrix:
    out = _zeros(n, n)
    for i in range(n):
        out[i][i] = 1.0
    return out


def _matmul(x: Matrix, y: Matrix) -> Matrix:
    n, k, m = len(x), len(y), len(y[0])
    out = _zeros(n, m)
    for i in range(n):
        xi = x[i]
        oi = out[i]
        for j in range(m):
            s = 0.0
            for p in range(k):
                s += xi[p] * y[p][j]
            oi[j] = s
    return out


def _add(x: Matrix, y: Matrix) -> Matrix:
    return [[xa + ya for xa, ya in zip(rx, ry)] for rx, ry in zip(x, y)]


def _scale(x: Matrix, s: float) -> Matrix:
    return [[v * s for v in row] for row in x]


def _norm1(x: Matrix) -> float:
    return max(sum(abs(row[j]) for row in x) for j in range(len(x[0])))


def mat_vec(a: Matrix, v: list[float]) -> list[float]:
    return [sum(aij * vj for aij, vj in zip(row, v)) for row in a]


def expm(m: Matrix) -> Matrix:
    """Matrix exponential by scaling and squaring with a Taylor series.

    Accurate to ~1e-13 relative for the well-conditioned small matrices used
    here (checked against scipy.linalg.expm in tests/bench).
    """
    n = len(m)
    norm = _norm1(m)
    squarings = 0
    if norm > 0.5:
        squarings = int(math.ceil(math.log2(norm / 0.5)))
    scaled = _scale(m, 1.0 / (2**squarings))
    result = _identity(n)
    term = _identity(n)
    for k in range(1, 25):
        term = _scale(_matmul(term, scaled), 1.0 / k)
        result = _add(result, term)
        if _norm1(term) < 1e-17:
            break
    for _ in range(squarings):
        result = _matmul(result, result)
    return result


def _solve3(a: Matrix, rhs: list[float]) -> list[float]:
    """Gaussian elimination with partial pivoting for a 3x3 system."""
    n = len(a)
    aug = [list(a[i]) + [rhs[i]] for i in range(n)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(aug[r][col]))
        if abs(aug[pivot][col]) < 1e-300:
            raise ValueError("singular matrix")
        aug[col], aug[pivot] = aug[pivot], aug[col]
        for r in range(n):
            if r != col:
                f = aug[r][col] / aug[col][col]
                if f:
                    aug[r] = [x - f * y for x, y in zip(aug[r], aug[col])]
    return [aug[i][n] / aug[i][i] for i in range(n)]


# --- discretisation --------------------------------------------------------


def discretize(params: FloorModelParams, dt_s: float) -> tuple[Matrix, Matrix]:
    """Exact zero-order-hold discretisation: returns (Ad 3x3, Bd 3x2)."""
    if dt_s <= 0:
        raise ValueError("dt_s must be positive")
    a, b = params.matrices()
    n, m = N_STATES, 2
    aug = _zeros(n + m, n + m)
    for i in range(n):
        for j in range(n):
            aug[i][j] = a[i][j] * dt_s
        for j in range(m):
            aug[i][n + j] = b[i][j] * dt_s
    e = expm(aug)
    ad = [row[:n] for row in e[:n]]
    bd = [row[n:] for row in e[:n]]
    return ad, bd


class DiscreteModel:
    """Discretised model with a cache keyed by the (rounded) step length."""

    def __init__(self, params: FloorModelParams, dt_round_s: float = 1.0) -> None:
        self.params = params
        self._dt_round = dt_round_s
        self._cache: dict[float, tuple[Matrix, Matrix]] = {}

    def step_matrices(self, dt_s: float) -> tuple[Matrix, Matrix]:
        key = max(self._dt_round, round(dt_s / self._dt_round) * self._dt_round)
        mats = self._cache.get(key)
        if mats is None:
            if len(self._cache) > 64:
                self._cache.clear()
            mats = discretize(self.params, key)
            self._cache[key] = mats
        return mats

    def step(self, x: list[float], u: float, t_ext: float, dt_s: float) -> list[float]:
        ad, bd = self.step_matrices(dt_s)
        return [
            ad[i][0] * x[0] + ad[i][1] * x[1] + ad[i][2] * x[2] + bd[i][0] * u + bd[i][1] * t_ext
            for i in range(N_STATES)
        ]

    def free_rise_peak(
        self, x: list[float], t_ext: float, horizon_s: float, step_s: float = 300.0
    ) -> tuple[float, float]:
        """Max air temperature reached with the heater off over the horizon.

        Returns (peak_air, seconds_to_peak). T_ext is held constant.
        """
        peak = x[IDX_AIR]
        t_peak = 0.0
        z = list(x)
        t = 0.0
        ad, bd = self.step_matrices(step_s)
        while t < horizon_s:
            z = [
                ad[i][0] * z[0] + ad[i][1] * z[1] + ad[i][2] * z[2] + bd[i][1] * t_ext
                for i in range(N_STATES)
            ]
            t += step_s
            if z[IDX_AIR] > peak:
                peak, t_peak = z[IDX_AIR], t
        return peak, t_peak

    def peak_after_pulse(
        self, x: list[float], t_ext: float, u: float, pulse_s: float, horizon_s: float,
        step_s: float = 300.0,
    ) -> tuple[float, float]:
        """Air peak if the heater runs at ``u`` for ``pulse_s`` then stays off."""
        if pulse_s <= 0 or u <= 0:
            return self.free_rise_peak(x, t_ext, horizon_s, step_s)
        z = self.step(x, u, t_ext, pulse_s)
        peak, t_peak = self.free_rise_peak(z, t_ext, max(0.0, horizon_s - pulse_s), step_s)
        t_peak += pulse_s
        if x[IDX_AIR] > peak:  # the air may dip first: "now" is a candidate too
            peak, t_peak = x[IDX_AIR], 0.0
        return peak, t_peak

    def time_constants_h(self) -> list[float]:
        """Time constants (hours) from the eigenvalues of A (3x3, real spectrum)."""
        a, _ = self.params.matrices()
        return sorted(-1.0 / ev / 3600.0 for ev in _eigvals3_sym_like(a))


def _eigvals3_sym_like(a: Matrix) -> list[float]:
    """Real eigenvalues of the 3x3 A matrix.

    A is similar to a symmetric matrix (RC network), so its eigenvalues are real
    and negative; we find them as roots of the characteristic polynomial.
    """
    # characteristic polynomial  l^3 + c2 l^2 + c1 l + c0 = 0
    tr = a[0][0] + a[1][1] + a[2][2]
    m2 = (
        a[0][0] * a[1][1] - a[0][1] * a[1][0]
        + a[0][0] * a[2][2] - a[0][2] * a[2][0]
        + a[1][1] * a[2][2] - a[1][2] * a[2][1]
    )
    det = (
        a[0][0] * (a[1][1] * a[2][2] - a[1][2] * a[2][1])
        - a[0][1] * (a[1][0] * a[2][2] - a[1][2] * a[2][0])
        + a[0][2] * (a[1][0] * a[2][1] - a[1][1] * a[2][0])
    )
    c2, c1, c0 = -tr, m2, -det
    # trigonometric solution for three real roots
    p = c1 - c2 * c2 / 3.0
    q = 2.0 * c2**3 / 27.0 - c2 * c1 / 3.0 + c0
    r = math.sqrt(max(-p / 3.0, 0.0))
    if r == 0.0:
        return [-c2 / 3.0] * 3
    arg = max(-1.0, min(1.0, -q / (2.0 * r**3)))
    phi = math.acos(arg)
    return [2.0 * r * math.cos((phi + 2.0 * math.pi * k) / 3.0) - c2 / 3.0 for k in range(3)]
