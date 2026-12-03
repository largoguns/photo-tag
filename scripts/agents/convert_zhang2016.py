r"""Convert the zhang2016 colorization model to the half-precision ONNX in models/.

OpenCV 5 no longer reads Caffe models, and the original Caffe file (129 MB) does not fit in
GitHub. This rebuilds the network of «Colorful Image Colorization» (Zhang, Isola and Efros,
ECCV 2016; richzhang/colorization, BSD-2-Clause) with the authors' own PyTorch weights and
exports it to ONNX with float16 weights (about 65 MB; the maths stays in float32). Run it
once, in a throw-away container: torch and onnx are not project dependencies.

    docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp -v "$PWD":/work -w /work \
      python:3.12-slim sh -c '
        python -m venv /tmp/v && . /tmp/v/bin/activate &&
        pip install -q torch --index-url https://download.pytorch.org/whl/cpu &&
        pip install -q onnx opencv-python-headless numpy &&
        python scripts/agents/convert_zhang2016.py models/colorization_zhang2016.onnx'

It prints the sha256 of the result (recorded in models/NOTICE.md) and checks that OpenCV
runs it within a fraction of an a/b unit of PyTorch in float32.

The ONNX has the interface of the Caffe original: input `l` = lightness (0–100) minus 50,
1×1×224×224; output `ab` = the a and b channels, 1×2×56×56. Before the softmax, the class
scores are multiplied by 2.606, the «annealed mean» of the paper (the Caffe model's
`conv8_313_rh`), which the PyTorch port leaves out.
"""

import hashlib
import sys
import tempfile
import urllib.request
from pathlib import Path

import numpy as np
import torch
from torch import nn

WEIGHTS_URL = "https://colorizers.s3.us-east-2.amazonaws.com/colorization_release_v2-9b330a0b.pth"
WEIGHTS_SHA256_PREFIX = "9b330a0b"  # torch hub convention: the start of the file's sha256
TEMPERATURE = 2.606
INPUT = 224


def _block(channels, convs, stride_last=2, dilation=1, norm=True):
    """Convolutions + ReLU (+ BatchNorm), indexed like the authors' nn.Sequential."""
    layers = []
    for index, (cin, cout) in enumerate(convs):
        last = index == len(convs) - 1
        stride = stride_last if last else 1
        padding = dilation
        layers += [nn.Conv2d(cin, cout, 3, stride=stride, padding=padding, dilation=dilation)]
        layers += [nn.ReLU(True)]
    if norm:
        layers += [nn.BatchNorm2d(channels)]
    return nn.Sequential(*layers)


class ECCVGenerator(nn.Module):
    """Same modules and names as colorizers/eccv16.py, so the state dict loads as is."""

    def __init__(self):
        super().__init__()
        self.model1 = _block(64, [(1, 64), (64, 64)])
        self.model2 = _block(128, [(64, 128), (128, 128)])
        self.model3 = _block(256, [(128, 256), (256, 256), (256, 256)])
        self.model4 = _block(512, [(256, 512), (512, 512), (512, 512)], stride_last=1)
        self.model5 = _block(512, [(512, 512)] * 3, stride_last=1, dilation=2)
        self.model6 = _block(512, [(512, 512)] * 3, stride_last=1, dilation=2)
        self.model7 = _block(512, [(512, 512)] * 3, stride_last=1)
        self.model8 = nn.Sequential(
            nn.ConvTranspose2d(512, 256, kernel_size=4, stride=2, padding=1),
            nn.ReLU(True),
            nn.Conv2d(256, 256, 3, padding=1),
            nn.ReLU(True),
            nn.Conv2d(256, 256, 3, padding=1),
            nn.ReLU(True),
            nn.Conv2d(256, 313, 1),
        )
        self.softmax = nn.Softmax(dim=1)
        self.model_out = nn.Conv2d(313, 2, 1, bias=False)


class Export(nn.Module):
    """L - 50 (224×224) → ab (56×56): the Caffe model's interface."""

    def __init__(self, net, temperature):
        super().__init__()
        self.net, self.temperature = net, temperature

    def forward(self, centered_l):
        x = centered_l / 100  # the PyTorch port's normalize_l: (L - 50) / 100
        for block in (self.net.model1, self.net.model2, self.net.model3, self.net.model4):
            x = block(x)
        for block in (self.net.model5, self.net.model6, self.net.model7, self.net.model8):
            x = block(x)
        probabilities = self.net.softmax(x * self.temperature)
        return self.net.model_out(probabilities) * 110  # unnormalize_ab


def sha256_of(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while chunk := handle.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def load_weights(directory):
    path = Path(directory) / Path(WEIGHTS_URL).name
    if not path.exists():
        urllib.request.urlretrieve(WEIGHTS_URL, path)  # noqa: S310 (fixed https URL)
    digest = sha256_of(path)
    if not digest.startswith(WEIGHTS_SHA256_PREFIX):
        sys.exit(f"Unexpected weights: sha256 {digest}")
    print(f"weights sha256 {digest}")
    return torch.load(path, map_location="cpu", weights_only=True)


def half_weights(model):
    """Store the float32 weights as float16, each followed by a Cast back to float32.

    The file halves while every operation still runs in float32: a model converted to
    float16 as a whole drifts badly in OpenCV (softmax and accumulations in half precision).
    """
    import onnx
    from onnx import TensorProto, helper, numpy_helper

    graph = model.graph
    initializers, casts = [], []
    for initializer in graph.initializer:
        if initializer.data_type != TensorProto.FLOAT or len(initializer.dims) < 2:
            initializers.append(initializer)  # biases and scalars stay as they are (tiny)
            continue
        weights = numpy_helper.to_array(initializer)
        half = numpy_helper.from_array(weights.astype(np.float16), f"{initializer.name}_fp16")
        initializers.append(half)
        casts.append(
            helper.make_node(
                "Cast",
                [half.name],
                [initializer.name],
                to=TensorProto.FLOAT,
                name=f"{initializer.name}_to_fp32",
            )
        )
    del graph.initializer[:]
    graph.initializer.extend(initializers)
    nodes = casts + list(graph.node)
    del graph.node[:]
    graph.node.extend(nodes)
    # Older exporters also list the weights as graph inputs: keep only real inputs.
    real_inputs = [i for i in graph.input if i.name not in {c.output[0] for c in casts}]
    del graph.input[:]
    graph.input.extend(real_inputs)
    onnx.checker.check_model(model)
    return model


def export(out, temperature=TEMPERATURE):
    import onnx

    net = ECCVGenerator()
    with tempfile.TemporaryDirectory() as tmp:
        net.load_state_dict(load_weights(tmp))
    model = Export(net, temperature).eval()
    sample = torch.rand(1, 1, INPUT, INPUT) * 100 - 50
    with torch.no_grad(), tempfile.TemporaryDirectory() as tmp:
        fp32 = Path(tmp) / "fp32.onnx"
        torch.onnx.export(
            model,
            sample,
            fp32,
            input_names=["l"],
            output_names=["ab"],
            opset_version=17,
            dynamo=False,
            do_constant_folding=True,
        )
        onnx.save(half_weights(onnx.load(fp32)), out)
    print(f"wrote {out}: {Path(out).stat().st_size} bytes, sha256 {sha256_of(out)}")
    return model


def check(model, out):
    """The ONNX run by OpenCV matches PyTorch in float32 (to a fraction of an ab unit)."""
    import cv2

    net = cv2.dnn.readNetFromONNX(str(out))
    rng = np.random.default_rng(0)
    small = rng.uniform(0, 100, (7, 7)).astype(np.float32)
    lightness = cv2.resize(small, (INPUT, INPUT), interpolation=cv2.INTER_CUBIC)
    blob = (lightness - 50).reshape(1, 1, INPUT, INPUT)
    net.setInput(blob)
    onnx_ab = net.forward()
    with torch.no_grad():
        torch_ab = model(torch.from_numpy(blob)).numpy()
    error = float(np.abs(onnx_ab - torch_ab).max())
    print(f"max |ab| difference, OpenCV (fp16 weights) vs PyTorch fp32: {error:.3f}")
    if error > 2:
        sys.exit("The half-precision model drifts too much")


if __name__ == "__main__":
    target = Path(sys.argv[1] if len(sys.argv) > 1 else "models/colorization_zhang2016.onnx")
    check(export(target), target)
