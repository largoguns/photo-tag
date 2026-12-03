r"""Convert DDColor tiny to the mixed-precision ONNX in models/ (optional `ddcolor` engine).

«DDColor: Towards Photo-Realistic Image Colorization via Dual Decoders» (Kang et al.,
ICCV 2023; piddnad/DDColor and the weights piddnad/ddcolor_paper_tiny, both Apache-2.0).
In float32 the model takes 220 MB and, with float16 weights, 111 MB: both above GitHub's
100 MB per file. So the largest tensors are stored as int8 per output channel and the
rest as float16, each with a DequantizeLinear or Cast back to float32 (the maths stays in
float32), within a budget of 95 MB. Run it once, in a throw-away container: torch and onnx
are not project dependencies.

    docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp -v "$PWD":/work -w /work \
      python:3.12-slim sh -c '
        python -m venv /tmp/v && . /tmp/v/bin/activate &&
        pip install -q torch torchvision --index-url https://download.pytorch.org/whl/cpu &&
        pip install -q onnx opencv-python-headless numpy scikit-image tqdm pyyaml scipy &&
        python scripts/agents/convert_ddcolor.py models/colorization_ddcolor_tiny.onnx'

The authors' code is downloaded at a fixed commit (it defines the network); it runs only
inside that container. The ONNX takes `input` = the lightness as a grey RGB image, 0–1,
1×3×512×512, and gives `output` = a and b, 1×2×512×512 (ddcolor/pipeline.py).
"""

import hashlib
import io
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

import numpy as np

COMMIT = "2adb63f2656ac41cbdf7b894cddd94121a3faf13"
SOURCE_URL = f"https://github.com/piddnad/DDColor/archive/{COMMIT}.tar.gz"
SOURCE_SHA256 = "b71fac033b8b4794f1945814a3fefbbb48bfa867218303919c8daf909e5936f2"
WEIGHTS_URL = "https://huggingface.co/piddnad/ddcolor_paper_tiny/resolve/main/pytorch_model.bin"
WEIGHTS_SHA256 = "8a1277bc90a1bfbb6d2d83933a9a6bc821931879ca93e26e4fcec12165d41fce"
INPUT = 512
BUDGET_MB = 95


def fetch(url, sha256):
    data = urllib.request.urlopen(url, timeout=600).read()  # noqa: S310 (fixed https URL)
    digest = hashlib.sha256(data).hexdigest()
    if digest != sha256:
        sys.exit(f"Unexpected download {url}: sha256 {digest}")
    return data


def build_model(workdir):
    import torch

    with tarfile.open(fileobj=io.BytesIO(fetch(SOURCE_URL, SOURCE_SHA256))) as archive:
        archive.extractall(workdir, filter="data")
    sys.path.insert(0, str(Path(workdir) / f"DDColor-{COMMIT}"))
    from ddcolor import DDColor, build_ddcolor_model

    weights = Path(workdir) / "ddcolor_paper_tiny.bin"
    weights.write_bytes(fetch(WEIGHTS_URL, WEIGHTS_SHA256))
    model = build_ddcolor_model(
        DDColor,
        model_path=str(weights),
        input_size=INPUT,
        model_size="tiny",
        device=torch.device("cpu"),
    )
    # The spectral norm of the last layer computes its weight at run time: bake it in.
    for module in model.modules():
        for hook in list(module._forward_pre_hooks.values()):
            if type(hook).__name__ == "SpectralNorm":
                torch.nn.utils.remove_spectral_norm(module)
    return model.eval()


def mixed_precision(model, budget_mb=BUDGET_MB):
    """int8 per output channel for the largest weights until the file fits, float16 for the
    rest; each followed by DequantizeLinear or Cast so every operation runs in float32."""
    import onnx
    from onnx import TensorProto, helper, numpy_helper

    graph = model.graph
    weights = [
        i for i in graph.initializer if i.data_type == TensorProto.FLOAT and len(i.dims) >= 2
    ]
    others = sum(len(i.raw_data) for i in graph.initializer if i not in weights)
    excess = sum(int(np.prod(i.dims)) * 2 for i in weights) + others - budget_mb * 1e6
    to_int8 = set()
    for initializer in sorted(weights, key=lambda i: -int(np.prod(i.dims))):
        if excess <= 0:
            break
        to_int8.add(initializer.name)
        excess -= int(np.prod(initializer.dims))  # one byte saved per value
    initializers, nodes = [], []
    for initializer in graph.initializer:
        if initializer not in weights:
            initializers.append(initializer)
            continue
        values = numpy_helper.to_array(initializer)
        name = initializer.name
        if name in to_int8:
            scale = np.abs(values).reshape(values.shape[0], -1).max(1) / 127
            scale[scale == 0] = 1
            shape = (-1,) + (1,) * (values.ndim - 1)
            quantized = np.round(values / scale.reshape(shape)).clip(-127, 127).astype(np.int8)
            q = numpy_helper.from_array(quantized, f"{name}_int8")
            s = numpy_helper.from_array(scale.astype(np.float32), f"{name}_scale")
            initializers += [q, s]
            nodes.append(helper.make_node("DequantizeLinear", [q.name, s.name], [name], axis=0))
        else:
            half = numpy_helper.from_array(values.astype(np.float16), f"{name}_fp16")
            initializers.append(half)
            nodes.append(helper.make_node("Cast", [half.name], [name], to=TensorProto.FLOAT))
    del graph.initializer[:]
    graph.initializer.extend(initializers)
    all_nodes = nodes + list(graph.node)
    del graph.node[:]
    graph.node.extend(all_nodes)
    produced = {node.output[0] for node in nodes}
    inputs = [i for i in graph.input if i.name not in produced]
    del graph.input[:]
    graph.input.extend(inputs)
    onnx.checker.check_model(model)
    print(f"int8 tensors: {len(to_int8)} of {len(weights)}")
    return model


def grey_inputs(count=3):
    """Lightness as grey RGB at 512×512, like ddcolor/pipeline.py, from smooth random scenes."""
    import cv2

    inputs = []
    for seed in range(count):
        rng = np.random.default_rng(seed)
        small = rng.random((12, 16, 3)).astype(np.float32)
        image = cv2.resize(small, (INPUT, INPUT), interpolation=cv2.INTER_CUBIC).clip(0, 1)
        lightness = cv2.cvtColor(image, cv2.COLOR_BGR2Lab)[:, :, :1]
        lab = np.concatenate([lightness, np.zeros_like(lightness), np.zeros_like(lightness)], -1)
        rgb = cv2.cvtColor(lab, cv2.COLOR_LAB2RGB)
        inputs.append(rgb.transpose(2, 0, 1)[None].astype(np.float32))
    return inputs


def main(out):
    import cv2
    import onnx
    import torch

    with tempfile.TemporaryDirectory() as workdir:
        model = build_model(workdir)
        inputs = grey_inputs()
        with torch.no_grad():
            references = [model(torch.from_numpy(x)).numpy() for x in inputs]
            fp32 = Path(workdir) / "fp32.onnx"
            torch.onnx.export(
                model,
                torch.from_numpy(inputs[0]),
                fp32,
                input_names=["input"],
                output_names=["output"],
                opset_version=17,
                dynamo=False,
            )
        onnx.save(mixed_precision(onnx.load(fp32)), out)
    digest = hashlib.sha256(Path(out).read_bytes()).hexdigest()
    print(f"wrote {out}: {Path(out).stat().st_size} bytes, sha256 {digest}")
    net = cv2.dnn.readNetFromONNX(str(out))
    worst = mean = 0.0
    for x, reference in zip(inputs, references, strict=True):
        net.setInput(x)
        difference = np.abs(net.forward() - reference)
        worst = max(worst, float(difference.max()))
        mean += float(difference.mean()) / len(inputs)
    print(f"OpenCV (mixed) vs PyTorch fp32: mean |ab| {mean:.3f}, max {worst:.2f}")
    if mean > 0.3 or worst > 2:
        sys.exit("The mixed-precision model drifts too much")


if __name__ == "__main__":
    main(Path(sys.argv[1] if len(sys.argv) > 1 else "models/colorization_ddcolor_tiny.onnx"))
