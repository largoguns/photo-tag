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
