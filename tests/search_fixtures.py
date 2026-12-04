import ast
from pathlib import Path

FIXTURES = Path(__file__).with_name("fixtures") / "search"


def documentation_language():
    conf = Path(__file__).resolve().parents[1] / "source" / "conf.py"
    # Read the branch's Sphinx setting without importing its build extensions.
    for statement in ast.parse(conf.read_text(encoding="utf-8-sig")).body:
        if isinstance(statement, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "language"
            for target in statement.targets
        ):
            language = ast.literal_eval(statement.value)
            if isinstance(language, str) and language:
                return language
            break
    raise ValueError(f"{conf} must define language as a nonempty string")


LANGUAGE = documentation_language()
