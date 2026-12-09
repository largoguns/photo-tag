"""Which checks a change needs (AGENTS.md, «Tests»), from the files it touches.

    python scripts/agents/test_plan.py            # changes not yet committed
    python scripts/agents/test_plan.py main       # changes since a branch or commit
    python scripts/agents/test_plan.py --run      # and run the pytest commands

Levels:
- smoke + unit: `pytest` (the heavy tests are left out). Always.
- feature: the test files of the code touched (they name its module), run by name, heavy
  ones included.
- image / video / migration: only when their area changes.
- visual review: when templates, CSS, JS or translations change, at 390 and 1440 px.
"""

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# Paths (regular expressions on the repository path) that wake up each heavy level.
IMAGE = [
    r"^scanner/services/",
    r"^scanner/management/",
    r"^catalog/services/(then_now|colorize_\w+|restore_ai_\w+|external_versions|thumbnails"
    r"|image_cache|variant_storage)\.py$",
    r"^models/",
    r"^tests/scanner/(mobile_synthetic|synthetic)\w*\.py$",
    r"^tests/conftest\.py$",
]
VIDEO = [r"^videos/services/", r"^videos/management/"]
MIGRATION = [r"/migrations/\d{4}_\w+\.py$"]
EVERYTHING = [r"^Dockerfile$", r"^pyproject\.toml$", r"^phototag/settings\w*\.py$"]
FEATURE_MAX_FILES = 12
UI = [r"^templates/", r"^static/", r"^locale/", r"views\.py$"]


def changed(base):
    if base:
        names = git("diff", "--name-only", f"{base}...HEAD") + git("diff", "--name-only")
    else:
        names = git("diff", "--name-only", "HEAD")
    names += git("ls-files", "--others", "--exclude-standard")
    return sorted({name for name in names if name})


def git(*args):
    result = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True)
    return result.stdout.splitlines()


def matches(paths, patterns):
    return [path for path in paths if any(re.search(pattern, path) for pattern in patterns)]


def feature_tests(paths):
    """Test files touched, and those that import a touched module."""
    tests = {path for path in paths if re.match(r"^tests/.*test_\w+\.py$", path)}
    modules = [
        Path(path).with_suffix("").as_posix().replace("/", ".")
        for path in paths
        if path.endswith(".py")
        and not path.startswith(("tests/", "scripts/"))
        and "/migrations/" not in path
    ]
    if modules:
        patterns = []
        for module in modules:
            package, _, name = module.rpartition(".")
            patterns.append(rf"^\s*(import|from) {re.escape(module)}\b")
            if package:
                patterns.append(
                    rf"^\s*from {re.escape(package)} import [^\n]*\b{re.escape(name)}\b"
                )
        found = re.compile("|".join(patterns), re.M)
        for test in (ROOT / "tests").rglob("test_*.py"):
            if found.search(test.read_text()):
                tests.add(test.relative_to(ROOT).as_posix())
    return sorted(test for test in tests if (ROOT / test).exists())


def plan(paths):
    commands = [("smoke + unit", ["pytest"])]
    tests = feature_tests(paths)
    # Many files means a shared module (models, settings): plain `pytest` already runs them.
    if tests and len(tests) <= FEATURE_MAX_FILES:
        commands.append(("feature", ["pytest", *tests]))
    everything = matches(paths, EVERYTHING)
    for label, patterns in (("image", IMAGE), ("video", VIDEO), ("migration", MIGRATION)):
        if everything or matches(paths, patterns):
            commands.append((label, ["pytest", "-m", label]))
    return commands


def main(argv):
    run = "--run" in argv
    args = [arg for arg in argv if arg != "--run"]
    paths = changed(args[0] if args else None)
    if not paths:
        print("No changes.")
        return 0
    print(f"{len(paths)} changed files.\n")
    commands = plan(paths)
    for label, command in commands:
        print(f"# {label}\n{' '.join(command)}\n")
    if matches(paths, UI):
        print(
            "# visual review (only the screens touched)\n"
            "UI_WIDTHS=390,1440 UI_VARIANTS=light-es UI_PAGES=/admin/,... "
            "node scripts/agents/ui_check.mjs http://127.0.0.1:8765 /tmp/ui-shots\n"
        )
    if not run:
        return 0
    status = 0
    for label, command in commands:
        print(f"\n=== {label}: {' '.join(command)}", flush=True)
        status |= subprocess.run([sys.executable, "-m", *command], cwd=ROOT).returncode
    return status


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
