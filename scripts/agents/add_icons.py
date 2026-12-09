r"""Add Material Symbols to the icon sprite static/img/icons.svg (used by {% icon %}).

The sprite holds the Rounded, weight 400 icons of @material-symbols/svg-400@0.49.0. Get
the package once and pass its folder and the names to add:

    mkdir -p /tmp/ms
    curl -sL https://registry.npmjs.org/@material-symbols/svg-400/-/svg-400-0.49.0.tgz \
        | tar xz -C /tmp/ms
    python scripts/agents/add_icons.py /tmp/ms/package inbox fact_check

Existing icons are left as they are; the sprite stays in alphabetical order.
"""

import re
import sys
from pathlib import Path

SPRITE = Path(__file__).resolve().parents[2] / "static" / "img" / "icons.svg"
SYMBOL = re.compile(r'<symbol id="i-([a-z0-9_-]+)".*?</symbol>', re.S)


def symbol(package, name):
    svg = (Path(package) / "rounded" / f"{name}.svg").read_text()
    view_box = re.search(r'viewBox="([^"]+)"', svg).group(1)
    paths = "".join(re.findall(r"<path [^>]*/>", svg))
    return f'<symbol id="i-{name}" viewBox="{view_box}">{paths}</symbol>'


def main(package, names):
    text = SPRITE.read_text()
    start = text.index("<symbol")
    end = text.rindex("</symbol>") + len("</symbol>")
    symbols = {m.group(1): m.group(0) for m in SYMBOL.finditer(text[start:end])}
    added = [name for name in names if name not in symbols]
    for name in added:
        symbols[name] = symbol(package, name)
    body = "\n".join(symbols[name] for name in sorted(symbols))
    SPRITE.write_text(text[:start] + body + text[end:])
    print(f"added: {', '.join(added) or 'nothing'}")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2:])
