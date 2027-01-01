"""Language and number format of the texts: decimal comma and true minus sign; identifiers
unchanged."""
import re

from floorpredict.learning import Multipliers
from floorpredict.texts import mult, num, rel, set_language, tr


def test_num_and_mult():
    assert num(0.0858, 4) == "0,0858" and num(19.5) == "19,50"
    assert num(-0.0123, 3, sign=True) == "−0,012" and num(0.013, 3, sign=True) == "+0,013"

    assert rel(0.0858, 0.0869) == " (\u22121,3 %)" and rel(1.0, 0.0) == ""
    m = Multipliers(k_gain=0.9)
    assert mult(m) == "0,9000/1,0000/1,0000" and m.key() == "0.9000/1.0000/1.0000"


def test_owner_texts_have_no_decimal_point():
    """Every French text built with a number format in the learning code goes through texts.num."""
    import inspect

    import floorpredict.adaptive as adaptive
    import floorpredict.learning as learning
    import floorpredict.service as service

    for mod in (adaptive, learning, service):
        src = inspect.getsource(mod)
        for line in src.splitlines():
            if re.search(r'f"[^"]*[àéèêç°][^"]*\{[^}]*:[+]?\.[1-9]f\}', line):
                raise AssertionError(f"{mod.__name__}: {line.strip()}")


def test_language_follows_home_assistant():
    for language, expected in (("fr", "fr"), ("fr-CA", "fr"), ("en", "en"), ("de", "en"), (None, "en")):
        set_language(language)
        assert tr("fr", "en") == expected, language
    assert num(-0.5) == "−0.50" and rel(0.0858, 0.0869) == " (−1.3%)"
    assert mult(Multipliers(k_gain=0.9)) == "0.9000/1.0000/1.0000"


def test_every_text_has_both_languages():
    """No French text outside ``tr``, and the two texts of a call show the same values."""
    import ast
    import pathlib

    root = pathlib.Path(__file__).resolve().parents[1] / "custom_components" / "vtherm_floorpredict"
    french = re.compile("[àâéèêëîïôùûçÀÉÈÊ]|« ")
    calls = 0
    for path in [root / "handler.py", *sorted((root / "floorpredict").glob("*.py"))]:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        covered = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "tr":
                if any(isinstance(a, ast.Starred) for a in node.args):
                    continue
                fr, en = node.args
                calls += 1
                covered.update(id(n) for n in ast.walk(fr))
                shown = [sorted(ast.dump(v.value) for v in ast.walk(a) if isinstance(v, ast.FormattedValue)
                                and isinstance(v.value, (ast.Name, ast.Attribute))) for a in (fr, en)]
                assert shown[0] == shown[1], f"{path.name}:{node.lineno}"
                assert not any(french.search(n.value) for n in ast.walk(en)
                               if isinstance(n, ast.Constant) and isinstance(n.value, str)), f"{path.name}:{node.lineno}"
            elif isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) == "BACKUP_TEXT":
                covered.update(id(n) for n in ast.walk(node))        # pairs given to tr(*pair)
            elif isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and ast.get_docstring(node):
                covered.add(id(node.body[0].value))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in covered:
                assert not french.search(node.value), f"{path.name}:{node.lineno}: {node.value}"
    assert calls > 60


def test_a_candidate_waits_for_a_comparable_service_in_both_languages():
    """The verdict reads its own reason: it must not depend on the language."""
    from floorpredict.service import ServiceConfig, ServiceMonitor, ServiceWindow

    for language in ("fr", "en"):
        set_language(language)
        m = ServiceMonitor(ServiceConfig())
        ok = ServiceWindow(setpoint=19.5)
        for _ in range(60):
            ok.add(3600.0, 0.0)
        ok.episodes = 9
        m.reference = {"multipliers": {"k_gain": 1.0, "k_time": 1.0, "k_rest": 1.0}, "window": ok.to_dict()}
        m.current = ServiceWindow.from_dict({**ok.to_dict(), "setpoint": 21.0})
        assert m.candidate_verdict()[0] == "pending", language
        m.current = ServiceWindow.from_dict(ok.to_dict())
        assert m.candidate_verdict()[0] == "accept", language
