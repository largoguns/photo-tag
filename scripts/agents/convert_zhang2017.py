r"""Convert the zhang2017 colorization model («Guiado») to the half-precision ONNX in models/.

«Real-Time User-Guided Image Colorization with Learned Deep Priors» (Zhang, Zhu, Isola,
Geng, Lin, Yu and Efros, SIGGRAPH 2017; richzhang/colorization, BSD-2-Clause). Like
zhang2016, the network is the authors' own code (downloaded at a fixed commit) with their
PyTorch weights, exported to ONNX with float16 weights and float32 maths (about 70 MB).
Run it once, in a throw-away container: torch and onnx are not project dependencies.

    docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp -v "$PWD":/work -w /work \
      python:3.12-slim sh -c '
        python -m venv /tmp/v && . /tmp/v/bin/activate &&
        pip install -q torch --index-url https://download.pytorch.org/whl/cpu &&
        pip install -q onnx opencv-python-headless numpy scikit-image &&
        python scripts/agents/convert_zhang2017.py models/colorization_zhang2017.onnx'

The ONNX takes `l` = lightness 0–100 (1×1×256×256), `ab` = the a and b of the colour hints
(1×2×256×256, 0 where there is none) and `mask` = 1 where there is a hint, else 0
(1×1×256×256); it gives `out` = a and b (1×2×256×256). The normalization of the authors'
BaseColor (L − 50) / 100 and ab / 110 happens inside. It prints the sha256 of the result
(recorded in models/NOTICE.md) and checks OpenCV against PyTorch in float32.
"""

import hashlib
import io
import sys
import tarfile
import tempfile
import types
import urllib.request
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from convert_zhang2016 import half_weights, sha256_of  # noqa: E402

COMMIT = "4f6009ed1495b1300231ebeb41cc4015557ddef7"
SOURCE_URL = f"https://github.com/richzhang/colorization/archive/{COMMIT}.tar.gz"
SOURCE_SHA256 = "6dc4f56417c90b8c9480ec0e7c49ccc1f8d00647c3d5d09612407fb36d8f99b5"
WEIGHTS_URL = "https://colorizers.s3.us-east-2.amazonaws.com/siggraph17-df00044c.pth"
WEIGHTS_SHA256_PREFIX = "df00044c"  # torch hub convention: the start of the file's sha256
INPUT = 256


def fetch(url):
    return urllib.request.urlopen(url, timeout=600).read()  # noqa: S310 (fixed https URL)


def build(workdir):
    import torch

    data = fetch(SOURCE_URL)
    if hashlib.sha256(data).hexdigest() != SOURCE_SHA256:
        sys.exit("Unexpected source tarball")
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        archive.extractall(workdir, filter="data")
    # Only the network: the package's __init__ also imports the demos (and IPython).
    package = types.ModuleType("colorizers")
    package.__path__ = [str(Path(workdir) / f"colorization-{COMMIT}" / "colorizers")]
    sys.modules["colorizers"] = package
    from colorizers.siggraph17 import SIGGRAPHGenerator

    weights = Path(workdir) / Path(WEIGHTS_URL).name
    weights.write_bytes(fetch(WEIGHTS_URL))
    digest = sha256_of(weights)
    if not digest.startswith(WEIGHTS_SHA256_PREFIX):
        sys.exit(f"Unexpected weights: sha256 {digest}")
    print(f"weights sha256 {digest}")
    net = SIGGRAPHGenerator()
    net.load_state_dict(torch.load(weights, map_location="cpu", weights_only=True))
    return net.eval()


def make_export(net):
    from torch import nn

    class Export(nn.Module):
        """(l, ab, mask) → ab: the authors' forward with three explicit inputs."""

        def __init__(self, net):
            super().__init__()
            self.net = net

        def forward(self, lightness, ab, mask):
            return self.net(lightness, ab, mask)

    return Export(net).eval()


def samples(count=3):
    import cv2

    rng = np.random.default_rng(0)
    result = []
    for index in range(count):
        small = rng.uniform(0, 100, (9, 9)).astype(np.float32)
        lightness = cv2.resize(small, (INPUT, INPUT), interpolation=cv2.INTER_CUBIC).clip(0, 100)
        ab = np.zeros((2, INPUT, INPUT), np.float32)
        mask = np.zeros((1, INPUT, INPUT), np.float32)
        if index:  # a few hints
            for _ in range(5 * index):
                y, x = rng.integers(10, INPUT - 10, 2)
                ab[:, y - 2 : y + 3, x - 2 : x + 3] = rng.uniform(-60, 60, (2, 1, 1))
                mask[:, y - 2 : y + 3, x - 2 : x + 3] = 1
        result.append((lightness[None, None], ab[None], mask[None]))
    return result


def main(out):
    import cv2
    import onnx
    import torch

    with tempfile.TemporaryDirectory() as workdir:
        model = make_export(build(workdir))
        inputs = samples()
        with torch.no_grad():
            references = [
                model(*(torch.from_numpy(x) for x in sample)).numpy() for sample in inputs
            ]
            fp32 = Path(workdir) / "fp32.onnx"
            torch.onnx.export(
                model,
                tuple(torch.from_numpy(x) for x in inputs[0]),
                fp32,
                input_names=["l", "ab", "mask"],
                output_names=["out"],
                opset_version=17,
                dynamo=False,
                do_constant_folding=True,
            )
        onnx.save(half_weights(onnx.load(fp32)), out)
    print(f"wrote {out}: {Path(out).stat().st_size} bytes, sha256 {sha256_of(out)}")
    net = cv2.dnn.readNetFromONNX(str(out))
    worst = 0.0
    for (lightness, ab, mask), reference in zip(inputs, references, strict=True):
        net.setInput(lightness, "l")
        net.setInput(ab, "ab")
        net.setInput(mask, "mask")
        worst = max(worst, float(np.abs(net.forward() - reference).max()))
    print(f"max |ab| difference, OpenCV (fp16 weights) vs PyTorch fp32: {worst:.3f}")
    if worst > 2:
        sys.exit("The half-precision model drifts too much")


if __name__ == "__main__":
    main(Path(sys.argv[1] if len(sys.argv) > 1 else "models/colorization_zhang2017.onnx"))
