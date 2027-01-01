"""Maximum error of the forecasts over the same period as the other statistics.

In ``learning.forecasts_frozen`` the maximum
absolute error, new in 0.4.6, was tracked only since the update while the count, the bias
and the mean error run from the activation; a horizon without evaluation since the update
showed ``abs_max_c`` = 0.0 next to a mean error of 0.129 / 0.228 degC. Correction chosen
among two possible ones: same collection period
when it is known, otherwise the value is absent (None), never 0.0.
"""
import pytest

from floorpredict.controller import CutForecasts
from floorpredict.forecasts import ForecastBook
from floorpredict.model import IDX_AIR, DiscreteModel, FloorModelParams

from tests.test_model_base import T0, learned_state, make

PARAMS = FloorModelParams.default_for_power(890)
MODEL = DiscreteModel(PARAMS)
X0 = [21.0, 19.0, 12.0]


def evaluate(book: ForecastBook, ts: float, offsets: dict) -> None:
    """Emit at ``ts`` (power 0, 5 degC outside) and evaluate each horizon on a reading
    ``offsets[h]`` above its forecast, exactly at the due time."""
    book.emit(ts, X0, 0.0, 5.0)
    for h in sorted(book.horizons):
        predicted = MODEL.step(list(X0), 0.0, 5.0, h)[IDX_AIR]
        book.on_observation(ts + h, predicted + offsets.get(h, 0.0), MODEL)


def saved_by_046(n: float, sum_abs: float, abs_max: float | None) -> dict:
    """A statistic as 0.4.6 saved it: no ``abs_max_n``; ``abs_max`` only when an
    evaluation happened since the update."""
    st = {"n": n, "sum_abs": sum_abs, "sum_err": sum_abs, "cancelled": 2.0, "unevaluable": 1.0}
    if abs_max is not None:
        st["abs_max"] = abs_max
    return st


def test_new_book_reports_the_maximum_over_all_its_evaluations():
    book = ForecastBook()
    evaluate(book, T0, {3600.0: 0.05, 7200.0: -0.20, 14400.0: 0.10})
    evaluate(book, T0 + 1800.0, {3600.0: -0.08, 7200.0: 0.03, 14400.0: 0.30})
    s = book.summary()
    assert s["1h"]["abs_max_c"] == pytest.approx(0.08) and s["1h"]["abs_max_evaluated"] == 2
    assert s["2h"]["abs_max_c"] == pytest.approx(0.20)
    assert s["4h"]["abs_max_c"] == pytest.approx(0.30) and s["4h"]["evaluated"] == 2


def test_no_evaluation_reports_no_maximum():
    s = ForecastBook().summary()
    assert s["2h"]["evaluated"] == 0 and s["2h"]["abs_max_c"] is None
    assert s["2h"]["abs_max_evaluated"] == 0


def test_14_nov_statistic_without_maximum_is_absent_not_zero():
    """The case of section 6.9: counts and mean error from the activation, no evaluation
    since the update (no ``abs_max``): 0.4.6 showed 0.0."""
    book = ForecastBook()
    book.load({"stats": {"2h": saved_by_046(40.0, 40 * 0.129, None), "4h": saved_by_046(30.0, 30 * 0.228, None)}})
    s = book.summary()
    for key, mae in (("2h", 0.129), ("4h", 0.228)):
        assert s[key]["mae_c"] == pytest.approx(mae)
        assert s[key]["abs_max_c"] is None and s[key]["abs_max_evaluated"] is None


def test_partial_maximum_saved_by_046_stays_absent_after_new_evaluations():
    """A maximum collected since the update covers fewer evaluations than the count; new
    evaluations do not make it comparable: absent until the book is replaced."""
    book = ForecastBook()
    book.load({"stats": {"1h": saved_by_046(50.0, 50 * 0.05, 0.04)}})
    evaluate(book, T0, {3600.0: 0.5})
    s = book.summary()["1h"]
    assert s["evaluated"] == 51 and s["last_c"] == pytest.approx(0.5)
    assert s["abs_max_c"] is None and s["abs_max_evaluated"] is None
    # the maximum itself is still collected (kept in the saved state)
    assert book.stats["1h"]["abs_max"] == pytest.approx(0.5)


def test_saved_statistic_without_evaluation_starts_complete():
    """Only cancelled or not evaluable due times so far: nothing escaped the maximum."""
    book = ForecastBook()
    book.load({"stats": {"1h": saved_by_046(0.0, 0.0, None)}})
    evaluate(book, T0, {3600.0: -0.07})
    s = book.summary()["1h"]
    assert s["evaluated"] == 1 and s["abs_max_evaluated"] == 1
    assert s["abs_max_c"] == pytest.approx(0.07) and s["cancelled"] == 2


def test_coverage_survives_save_and_load():
    book = ForecastBook()
    evaluate(book, T0, {3600.0: 0.12, 7200.0: 0.0, 14400.0: 0.0})
    again = ForecastBook()
    again.load(book.to_dict())
    evaluate(again, T0 + 1800.0, {3600.0: 0.02})
    s = again.summary()["1h"]
    assert s["evaluated"] == 2 and s["abs_max_evaluated"] == 2 and s["abs_max_c"] == pytest.approx(0.12)


def test_cut_forecasts_saved_by_046_keep_their_maximum():
    """The cut forecasts (method 2) were created by 0.4.6 with their maximum: complete."""
    cf = CutForecasts((3600.0, 7200.0))
    cf.load({"method": 2, "params": PARAMS.to_dict(), "pending": [], "stats": {"1h": saved_by_046(4.0, 0.4, 0.17)}})
    s = cf.book.summary()["1h"]
    assert s["abs_max_c"] == pytest.approx(0.17) and s["abs_max_evaluated"] == 4


def test_learning_book_saved_by_046_shows_no_zero_maximum():
    """End to end on the learning's frozen forecasts (``forecasts_frozen``)."""
    clock = [T0]
    _old, saved = learned_state(clock)
    book = saved["learning"]["book"]
    book["stats"] = {"2h": saved_by_046(40.0, 40 * 0.129, None), "4h": saved_by_046(30.0, 30 * 0.228, None)}
    new = make(clock)
    assert new.load_state(saved)
    frozen = new.manager.diagnostics()["forecasts_frozen"]
    assert frozen["2h"]["mae_c"] == pytest.approx(0.129) and frozen["2h"]["abs_max_c"] is None
    assert frozen["4h"]["mae_c"] == pytest.approx(0.228) and frozen["4h"]["abs_max_c"] is None
    # a book created by this version is complete
    fresh = make([T0]).manager.diagnostics()["forecasts_frozen"]
    assert all(v["abs_max_evaluated"] == v["evaluated"] for v in fresh.values())
