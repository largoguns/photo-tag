# Third-party models

## `face_landmarks.onnx`

- **What it does**: locates 478 points on a real face (MediaPipe Face Mesh V2) for the face morphing of memory videos (`videos/services/mesh.py`). It only finds points; nothing is generated.
- **Source**: Google MediaPipe Face Landmarker, converted to ONNX in [fernandotonon/QtMeshEditor-facemesh-onnx](https://huggingface.co/fernandotonon/QtMeshEditor-facemesh-onnx).
- **Licence**: Apache-2.0 (code and weights), as stated by that repository.
- **File**: sha256 `d16e5a55e6a480284d468ee32469692464049518c311662ab3956681de31e3e9`, 4 920 979 bytes.
- **Interface**: input `[1,256,256,3]` RGB in [0,1] (a face crop); outputs 478 × (x, y, z) in pixels of the crop, a face-presence logit and an auxiliary score. Loaded with OpenCV (`cv2.dnn`) like the other models; never downloaded at run time.

## `colorization_zhang2016.onnx`

- **What it does**: guesses the colours of a black-and-white or sepia photo from its lightness («Colorful Image Colorization», Zhang, Isola and Efros, ECCV 2016) for the colorized versions (`scanner/services/colorize.py`, docs/spec/colorize.md). It only adds the a and b channels; the photo keeps its own lightness and detail, and the original is never modified.
- **Source**: the authors' weights from [richzhang/colorization](https://github.com/richzhang/colorization), as published for their PyTorch port (`colorization_release_v2-9b330a0b.pth`, sha256 `9b330a0bae53f4ded77b1e23defbf78beaa09c10ebc4c4999e8e4f4a160b93f9`). Converted with `scripts/agents/convert_zhang2016.py` (torch 2.15, onnx 1.23), adding the paper's annealed-mean temperature (2.606) that their Caffe model applies. Weights stored as float16 with a cast to float32, so the maths stays in float32. The original Caffe model (129 MB) does not fit in GitHub and OpenCV 5 no longer reads Caffe.
- **Checked**: against the original Caffe model (`colorization_release_v2.caffemodel`, sha256 `f5af1e602646328c792e1094f9876fe9cd4c09ac46fa886e5708a1abc89137b1`, run with OpenCV 4.14), the output differs by less than 1 unit of a/b (range ±110) on any pixel.
- **Licence**: BSD-2-Clause, © 2016 Richard Zhang, Phillip Isola, Alexei A. Efros. All rights reserved. Redistributions in binary form must reproduce this copyright notice, the list of conditions of the licence and its disclaimer (see the repository's `LICENSE`): the software is provided «as is», without any warranty.
- **File**: sha256 `b110980a05550e76e3c0c48ab32341125e4ea8df967ac9ad3197c9dfd10e4013`, 64 522 009 bytes.
- **Interface**: input `l` `[1,1,224,224]` = lightness (0–100) minus 50; output `ab` `[1,2,56,56]`. Loaded with OpenCV (`cv2.dnn`) like the other models; never downloaded at run time.

## `colorization_ddcolor_tiny.onnx`

- **What it does**: optional colorization engine `ddcolor` (`scanner/services/colorize.py`, docs/spec/colorize.md): guesses more vivid colours than `zhang2016` from the lightness of a black-and-white or sepia photo («DDColor: Towards Photo-Realistic Image Colorization via Dual Decoders», Kang et al., ICCV 2023). Like the other engine it only adds the a and b channels; the photo keeps its own lightness and the original is never modified.
- **Source**: the network code of [piddnad/DDColor](https://github.com/piddnad/DDColor) at commit `2adb63f2656ac41cbdf7b894cddd94121a3faf13` (tarball sha256 `b71fac033b8b4794f1945814a3fefbbb48bfa867218303919c8daf909e5936f2`) and the weights [piddnad/ddcolor_paper_tiny](https://huggingface.co/piddnad/ddcolor_paper_tiny) (`pytorch_model.bin`, sha256 `8a1277bc90a1bfbb6d2d83933a9a6bc821931879ca93e26e4fcec12165d41fce`, 220 372 845 bytes). Converted with `scripts/agents/convert_ddcolor.py` (torch 2.15, onnx 1.23, OpenCV 5.1): spectral norm baked into the weights, ONNX opset 17 at 512×512, then **mixed precision** to fit GitHub's 100 MB per file: the 6 largest of 185 weight tensors as int8 per output channel (DequantizeLinear) and the rest as float16 (Cast); every operation still runs in float32.
- **Checked**: run by OpenCV against the original model in PyTorch float32, the a/b output differs by 0.11 on average and at most 1.1 (range ±110).
- **Licence**: Apache-2.0 (code and weights), as stated by both repositories. Modified: converted to ONNX with mixed-precision weights, as described above.
- **File**: sha256 `330599d956453c818e38a820035f826b8539fb6bc92f4a36f238117e6eaccb32`, 94 052 429 bytes.
- **Interface**: input `input` `[1,3,512,512]` = the lightness as a grey RGB image in 0–1 (Lab with a = b = 0, as `ddcolor/pipeline.py` does); output `output` `[1,2,512,512]` = a and b. Loaded with OpenCV (`cv2.dnn`), about 3 s per photo on a desktop CPU; never downloaded at run time.
