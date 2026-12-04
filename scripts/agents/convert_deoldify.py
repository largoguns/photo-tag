r"""Convert DeOldify «stable» to the mixed-precision ONNX of the `deoldify` engine.

DeOldify (Jason Antic, jantic/DeOldify, MIT): a U-Net on a ResNet-101 with self-attention,
trained for old photos and portraits (docs/spec/colorize-engines.md, «Fotos antiguas»). The
network is the authors' own code at a fixed commit, on fastai 1.0.60 and torch 1.11 as its
README asks, with the «stable» generator weights (ColorizeStable_gen.pth, 874 MB). The
spectral norm is baked into the weights and the model is exported to ONNX, then stored as
int8 per output channel (the largest tensors) and float16, with float32 maths (about
230 MB): too big for the repository, so it goes to the models Release (models/remote.json,
scripts/agents/publish_models.md). Run it once, in a throw-away container: none of this is
a project dependency.

    docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp -v "$PWD":/work -w /work \
      python:3.8-slim sh -c '
        python -m venv /tmp/v && . /tmp/v/bin/activate &&
        pip install -q torch==1.11.0+cpu torchvision==0.12.0+cpu \
          --extra-index-url https://download.pytorch.org/whl/cpu &&
        pip install -q --no-deps fastai==1.0.60 &&
        pip install -q "numpy<1.24" fastprogress==0.2.6 pandas matplotlib scipy \
          beautifulsoup4 packaging pyyaml requests numexpr bottleneck nvidia-ml-py3 \
          "Pillow<10" onnx==1.16.2 &&
        python scripts/agents/convert_deoldify.py models/colorization_deoldify.onnx'

The ONNX takes `input` = the photo as a grey RGB image in 0–1 (1×3×H×W, H and W multiples
of 16; DeOldify's render factor × 16, 560 by default) and gives `output` = the colorized
RGB image in 0–1 (the ImageNet normalization and its undoing happen inside, as in the
authors' ColorizerFilter). Only its a and b are used: the photo keeps its own lightness.
It also writes `<output>.check.npz` (inputs and PyTorch outputs) to check the result with
the project's OpenCV (`python scripts/agents/convert_deoldify.py --check <onnx>`).
"""

import hashlib
import io
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))

COMMIT = "5f86c28923799036ad4b1bf7af8c629ac65efd75"
SOURCE_URL = f"https://github.com/jantic/DeOldify/archive/{COMMIT}.tar.gz"
SOURCE_SHA256 = "dac46ec57416529cdc61e24e7185c5e08901e8682f7dbd6456931a5f533981c2"
WEIGHTS_URL = "https://www.dropbox.com/s/axsd2g85uyixaho/ColorizeStable_gen.pth?dl=1"
WEIGHTS_SHA256 = None  # printed on the first run and recorded in models/NOTICE.md
BUDGET_MB = 240
SIZE = 560  # render factor 35
MEAN = np.float32([0.485, 0.456, 0.406])  # imagenet_stats
STD = np.float32([0.229, 0.224, 0.225])


def sha256_of(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while chunk := handle.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def build(workdir):
    import torch

    data = urllib.request.urlopen(SOURCE_URL, timeout=600).read()  # noqa: S310
    if hashlib.sha256(data).hexdigest() != SOURCE_SHA256:
        sys.exit("Unexpected source tarball")
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        archive.extractall(workdir)
    sys.path.insert(0, str(Path(workdir) / f"DeOldify-{COMMIT}"))
    from deoldify.unet import DynamicUnetWide
    from fastai.layers import NormType
    from fastai.vision import models
    from fastai.vision.learner import create_body

    weights = Path(workdir) / "ColorizeStable_gen.pth"
    urllib.request.urlretrieve(WEIGHTS_URL, weights)  # noqa: S310 (fixed https URL)
    digest = sha256_of(weights)
    print(f"weights sha256 {digest}, {weights.stat().st_size} bytes")
    if WEIGHTS_SHA256 and digest != WEIGHTS_SHA256:
        sys.exit("Unexpected weights")
    # As deoldify.generators.gen_inference_wide, without a Learner (no data needed).
    body = create_body(models.resnet101, pretrained=False)
    net = DynamicUnetWide(
        body,
        n_classes=3,
        blur=True,
        blur_final=True,
        self_attention=True,
        y_range=(-3.0, 3.0),
        norm_type=NormType.Spectral,
        last_cross=True,
        bottle=False,
        nf_factor=2,
    )
    state = torch.load(weights, map_location="cpu")
    net.load_state_dict(state["model"] if "model" in state else state)
    net.eval()
    for module in net.modules():  # bake the spectral norm into the weights
        for hook in list(module._forward_pre_hooks.values()):
            if type(hook).__name__ == "SpectralNorm":
                torch.nn.utils.remove_spectral_norm(module)
    return net


def make_export(net):
    import torch
    from torch import nn

    class Export(nn.Module):
        def __init__(self, net):
            super().__init__()
            self.net = net
            self.register_buffer("mean", torch.from_numpy(MEAN).view(1, 3, 1, 1))
            self.register_buffer("std", torch.from_numpy(STD).view(1, 3, 1, 1))

        def forward(self, rgb):
            out = self.net((rgb - self.mean) / self.std)
            return out * self.std + self.mean

    return Export(net).eval()


def samples(count=2, size=SIZE):
    rng = np.random.default_rng(0)
    result = []
    for _ in range(count):
        small = rng.random((10, 10)).astype(np.float32)
        grey = np.kron(small, np.ones((size // 10 + 1, size // 10 + 1), np.float32))[:size, :size]
        result.append(np.repeat(grey[None, None], 3, axis=1))
    return result


def main(out):
    import onnx
    import torch
    from convert_ddcolor import mixed_precision

    with tempfile.TemporaryDirectory() as workdir:
        model = make_export(build(workdir))
        inputs = samples()
        with torch.no_grad():
            references = [model(torch.from_numpy(x)).numpy() for x in inputs]
            fp32 = Path(workdir) / "fp32.onnx"
            torch.onnx.export(
                model,
                torch.from_numpy(inputs[0]),
                fp32,
                input_names=["input"],
                output_names=["output"],
                opset_version=13,
                do_constant_folding=True,
            )
        onnx.save(mixed_precision(onnx.load(fp32), BUDGET_MB), out)
    np.savez_compressed(
        f"{out}.check.npz", inputs=np.stack(inputs), references=np.stack(references)
    )
    print(f"wrote {out}: {Path(out).stat().st_size} bytes, sha256 {sha256_of(out)}")


def check(out):
    """With the project's OpenCV: the ONNX against the PyTorch outputs saved by main()."""
    import cv2

    saved = np.load(f"{out}.check.npz")
    net = cv2.dnn.readNetFromONNX(str(out))
    worst = mean = 0.0
    for x, reference in zip(saved["inputs"], saved["references"], strict=True):
        net.setInput(x)
        difference = np.abs(net.forward() - reference) * 255
        worst = max(worst, float(difference.max()))
        mean += float(difference.mean()) / len(saved["inputs"])
    print(f"OpenCV (mixed) vs PyTorch fp32, RGB 0–255: mean {mean:.2f}, max {worst:.1f}")
    if mean > 2 or worst > 25:
        sys.exit("The mixed-precision model drifts too much")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--check"]:
        check(Path(sys.argv[2]))
    else:
        main(Path(sys.argv[1] if len(sys.argv) > 1 else "models/colorization_deoldify.onnx"))
