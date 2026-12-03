"""Colorize an image file with a colorization engine, to try it on real photos.

    python scripts/agents/colorize_file.py photo.jpg photo-color.jpg [--saturation 1.2]

Uses the same service as the worker (scanner/services/colorize.py); nothing is stored.
"""

import argparse
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "phototag.settings_test")

import cv2  # noqa: E402
import django  # noqa: E402

django.setup()

from scanner.services import color, colorize  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("source")
    parser.add_argument("target")
    parser.add_argument("--saturation", type=float, default=1.0)
    parser.add_argument("--engine", default=None, help=f"one of {sorted(colorize.ENGINES)}")
    args = parser.parse_args()

    image = cv2.imread(args.source, cv2.IMREAD_COLOR)
    if image is None:
        sys.exit(f"Cannot read {args.source}")
    engine = colorize.get_engine(args.engine)
    started = time.monotonic()
    result = colorize.colorize(image, engine, args.saturation)
    Path(args.target).write_bytes(colorize.encode_jpeg(result))
    print(
        f"{engine.name}: {image.shape[1]}x{image.shape[0]} in {time.monotonic() - started:.1f} s;"
        f" source {color.classify(image).mode}, result {color.classify(result).mode}"
    )


if __name__ == "__main__":
    main()
