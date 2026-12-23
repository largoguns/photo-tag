# Third-party models

No model is in the repository or in the Docker image. Every one is listed in
`models/remote.json` (URL at a fixed revision, size, sha256, licence) and downloaded by
`scripts/fetch_models.py`: by the one-off `models` service into the NAS folder of models
on each deployment, and by hand into the git-ignored `models/` for local work. The ones
below up to «Models of the Release `models-v1`» (YuNet, SFace, MobileNetV2, Face Mesh and
the colorize models `zhang2016`, `zhang2017` and `ddcolor`) were committed until
2026-12-09 and are now attached, unchanged (same sha256), to the Release `models-v2`.
YuNet (`face_detection_yunet_2023mar.onnx`, MIT) and SFace
(`face_recognition_sface_2021dec.onnx`, Apache-2.0) come from OpenCV Zoo
(opencv/opencv_zoo); MobileNetV2 (`mobilenetv2-7.onnx`, Apache-2.0) from the ONNX Model
Zoo (onnx/models).

## `es_core_news_md` (Python package, in the Docker image)

- **What it does**: finds the names of people in what is told in a visit, so that none of them leaves the NAS (`catalog/services/name_mask.py`, docs/spec/visits.md). It is the exception to the rule above: a Python package installed when the image is built (`Dockerfile`), not a file of `models/remote.json`. Never downloaded at run time.
- **Source**: spaCy's Spanish pipeline by Explosion, version 3.8.0, from [explosion/spacy-models](https://github.com/explosion/spacy-models/releases/tag/es_core_news_md-3.8.0). Only its named entity recogniser is loaded.
- **Licence**: GNU GPL 3.0, as stated by the package. It is used as is, inside this private application, and is not redistributed in the repository.
- **File**: `es_core_news_md-3.8.0-py3-none-any.whl`, sha256 `478b8bb3f3e8eb149192f7d80e7cd64f990b7e9bccbc5329df41a57e86326be2`, 42 284 033 bytes.

## `scene_dinov2_small.onnx`

- **What it does**: describes what a photo shows (the room, the furniture, the trees, the clothes) as 384 numbers, to tell photos of the same event apart from the rest (`scanner/services/scene_v2.py`, docs/spec/event-matching.md). It only describes; nothing is generated.
- **Source**: DINOv2 ViT-S/14 by Meta AI ([facebook/dinov2-small](https://huggingface.co/facebook/dinov2-small)), as exported to ONNX by [onnx-community/dinov2-small](https://huggingface.co/onnx-community/dinov2-small) at revision `8b1f705a3a7f6f062f6bdd21986c1583d3ef105d` (`onnx/model.onnx`, float32), downloaded from there.
- **Licence**: Apache-2.0 (code and weights), as stated by both repositories.
- **File**: sha256 `f22797eabf810a75e41de68d378541ebea372122b25c4ce3ef25ff618250c20a`, 88 532 934 bytes.
- **Interface**: input `pixel_values` `[n,3,224,224]` RGB scaled to [0,1] and normalised with the ImageNet mean and deviation; output `last_hidden_state` `[n,257,384]`: the CLS token and the 16 × 16 patch tokens. Run with `onnxruntime` on the CPU; never downloaded at run time.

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

## `colorization_zhang2017.onnx`

- **What it does**: colorization engine `zhang2017`, shown as the style «Guiado» (`scanner/services/colorize.py`, docs/spec/colorize-engines.md): colours a black-and-white or sepia photo from its lightness and follows **colour hints**, points of the photo with the colour they must have («Real-Time User-Guided Image Colorization with Learned Deep Priors», Zhang, Zhu, Isola, Geng, Lin, Yu and Efros, SIGGRAPH 2017). Without hints it colours on its own. It only adds the a and b channels; the original is never modified.
- **Source**: the network code of [richzhang/colorization](https://github.com/richzhang/colorization) at commit `4f6009ed1495b1300231ebeb41cc4015557ddef7` (`colorizers/siggraph17.py`; tarball sha256 `6dc4f56417c90b8c9480ec0e7c49ccc1f8d00647c3d5d09612407fb36d8f99b5`) and the authors' PyTorch weights `siggraph17-df00044c.pth` (sha256 `df00044c0a4d7c3edcecf6f75437ce346a66e7a42612d9b968e1a7e17dbc6f66`). Converted with `scripts/agents/convert_zhang2017.py` (torch 2.15, onnx 1.23): ONNX opset 17 with three inputs, weights stored as float16 with a cast to float32, so the maths stays in float32.
- **Checked**: run by OpenCV 5.1 against PyTorch in float32, with and without hints, the a/b output differs by at most 0.26 (range ±110). Hints: `mask` = 1 where there is one and 0 elsewhere (a blue hint on a dress paints the dress and leaves the rest neutral; the ±0.5 convention of the training code does not).
- **Licence**: BSD-2-Clause, © 2016 Richard Zhang, Phillip Isola, Alexei A. Efros. All rights reserved. Redistributions in binary form must reproduce this copyright notice, the list of conditions of the licence and its disclaimer (see the repository's `LICENSE`): the software is provided «as is», without any warranty.
- **File**: sha256 `24afff78c606dccb46779249468e821d498b1897ebf300141dd031ddfe04beab`, 68 164 090 bytes.
- **Interface**: inputs `l` `[1,1,256,256]` = lightness 0–100, `ab` `[1,2,256,256]` = a and b of the hints (0 elsewhere), `mask` `[1,1,256,256]` = 1 where there is a hint; output `out` `[1,2,256,256]` = a and b. Each hint is a disc of radius 2 at 256×256, as in the paper. Loaded with OpenCV (`cv2.dnn`); never downloaded at run time.

## Models of the Release `models-v1`

Too big for GitHub even quantized (more than 100 MB per file), so they were the first ones attached to the repository's Release `models-v1` and listed in `models/remote.json` (name, URL, size, sha256, licence, source revision). They live in the NAS folder of models (`HOST_MODELS_DIR`, `/data/models`) and the one-off `models` service downloads them **on each deployment** (`scripts/fetch_models.py`), only when missing or with another sha256; a failed or wrong download leaves that engine unavailable without failing the deployment (docs/spec/restore-ai.md). They are never downloaded at run time, and never committed (`.gitignore`). How to publish them: `scripts/agents/publish_models.md`.

### `colorization_deoldify.onnx`

- **What it does**: colorization engine `deoldify`, the style «Fotos antiguas» (docs/spec/colorize-engines.md): DeOldify «stable», made for old photos and portraits, with good skin tones. It gives a colorized RGB image; only its a and b channels are used, with the photo's own lightness.
- **Source**: the network code of [jantic/DeOldify](https://github.com/jantic/DeOldify) at commit `5f86c28923799036ad4b1bf7af8c629ac65efd75` (tarball sha256 `dac46ec57416529cdc61e24e7185c5e08901e8682f7dbd6456931a5f533981c2`) on fastai 1.0.60 and torch 1.11, as its README asks, and the generator weights `ColorizeStable_gen.pth` linked from that README (sha256 `ca9cd7f43fb8b222c9a70f7b292e305a000694b0ff9d2ae4a6747b1a2e1ee5af`, 874 066 230 bytes). Converted with `scripts/agents/convert_deoldify.py`: the U-Net on ResNet-101 built as `deoldify.generators.gen_inference_wide` does (nf_factor 2, self-attention, blur, spectral norm), the spectral norm baked into the weights, the ImageNet normalization and its undoing inside the graph, ONNX opset 13 at 560×560 (render factor 35), then mixed precision within 240 MB: 33 of 123 weight tensors as int8 per output channel and the rest as float16; every operation runs in float32.
- **Checked**: run by OpenCV 5.1 against PyTorch in float32, the RGB output differs by 0.02 on average and at most 0.2 (on 0–255). On a desktop CPU: about 18 s and 2.5 GB at its peak for a 2000 × 1500 photo (`colorize_benchmark`).
- **Licence**: MIT, © 2018 Jason Antic (code and weights, as stated by the repository). Modified: converted to ONNX with mixed-precision weights, as described above.  The licence asks for its notice with every copy of the software:

  > MIT License
  >
  > Copyright (c) 2018 Jason Antic
  >
  > Permission is hereby granted, free of charge, to any person obtaining a copy
  > of this software and associated documentation files (the "Software"), to deal
  > in the Software without restriction, including without limitation the rights
  > to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
  > copies of the Software, and to permit persons to whom the Software is
  > furnished to do so, subject to the following conditions:
  >
  > The above copyright notice and this permission notice shall be included in all
  > copies or substantial portions of the Software.
  >
  > THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
  > IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
  > FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
  > AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
  > LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
  > OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
  > SOFTWARE.
- **File**: sha256 `95155cc06733b58e9d0813de8460481ca9f463890a005236ef5edc3022c69ef3`, 240 114 485 bytes.
- **Interface**: input `input` `[1,3,560,560]` = the photo as a grey RGB image in 0–1; output `output` `[1,3,560,560]` = the colorized RGB image in 0–1. Loaded with OpenCV (`cv2.dnn`) for each job and released after it.

### `colorization_ddcolor_large.onnx`

- **What it does**: colorization engine `ddcolor_large`, the style «Más vivo · alta calidad» (docs/spec/colorize-engines.md): the same DDColor as `ddcolor` with the paper's large model (ConvNeXt-L), richer colours and better separation of objects, much slower. Off unless listed in `COLORIZE_ENGINES`.
- **Source**: the network code of [piddnad/DDColor](https://github.com/piddnad/DDColor) at commit `2adb63f2656ac41cbdf7b894cddd94121a3faf13` (as `ddcolor`) and the weights [piddnad/ddcolor_paper](https://huggingface.co/piddnad/ddcolor_paper) (`pytorch_model.bin`, sha256 `5c77db8292398a2ec1397003f0a90266c28e97b013515d5e9a32e73a4c54a67d`, 911 914 869 bytes). Converted with `scripts/agents/convert_ddcolor.py … large`: spectral norm baked in, ONNX opset 17 at 512×512, mixed precision within 240 MB (87 of 239 weight tensors as int8 per output channel, the rest as float16); every operation runs in float32.
- **Checked**: run by OpenCV 5.1 against PyTorch in float32, the a/b output differs by 0.16 on average and at most 0.73 (range ±110). On a desktop CPU: about 11 s and 3.3 GB at its peak for a 2000 × 1500 photo, over the default memory limit (3000 MB).
- **Licence**: Apache-2.0 (code and weights), as stated by both repositories. Modified: converted to ONNX with mixed-precision weights.
- **File**: sha256 `b623679a78966285a58da6f0a085da4f1dbc0d8c3c280676e31e3884baa5bc17`, 241 070 416 bytes.
- **Interface**: as `colorization_ddcolor_tiny.onnx`. Loaded for each job and released after it.

## Models of restoring with AI (third-party ONNX)

Used by «Restaurar con IA» (`scanner/services/restore_ai.py`, docs/spec/restore-ai.md). They are **published in ONNX by third parties and not converted here**: each one is fetched as is from its source, at a fixed revision and checked by its sha256 (`models/remote.json`), by the one-off `models` service into the NAS folder of models (`HOST_MODELS_DIR`). Only `.onnx` files are fetched: never PyTorch pickles. This repository does not redistribute them. They run only in the `worker`, each one loaded for its step and released after it, with `COLORIZE_THREADS` threads.

Some do not run well in OpenCV, so they run with `onnxruntime` (CPU), the only extra dependency, used only for them: Real-ESRGAN does not load in `cv2.dnn` (its `Resize` layer fails) and LaMa takes about 7 times longer in `cv2.dnn` than in `onnxruntime`. CodeFormer and GFPGAN run in `cv2.dnn` (OpenCV 5 engine); on a desktop CPU their output differs from `onnxruntime` by about 1e-4.

### `restore_lama.onnx`

- **What it does**: step «Reparar arañazos y roturas»: fills the specks, scratches and tears the classic detection marks from what surrounds them (LaMa, «Resolution-robust Large Mask Inpainting with Fourier Convolutions», Suvorov et al., WACV 2022). Only the masked pixels of the photo change.
- **Source**: `lama_fp32.onnx` of [Carve/LaMa-ONNX](https://huggingface.co/Carve/LaMa-ONNX) at revision `c3c0c9e468934d62e79c329e35d82dd09ff8c444` (the big-lama model exported to ONNX; the one OpenCV's Model Zoo `inpainting_lama` uses).
- **Licence**: Apache-2.0, as stated by that repository and by the authors' [advimman/lama](https://github.com/advimman/lama).
- **File**: sha256 `1faef5301d78db7dda502fe59966957ec4b79dd64e16f03ed96913c7a4eb68d6`, 208 044 816 bytes.
- **Interface**: inputs `image` `[1,3,512,512]` RGB in 0–1 and `mask` `[1,1,512,512]` (1 = to fill); output `[1,3,512,512]` RGB in 0–255. Run with `onnxruntime`: about 8.5 s per damaged area on a desktop CPU.

### `restore_real_esrgan_x2.onnx`

- **What it does**: step «Detalle y grano»: takes grain and scanning noise away and gives sharpness back (Real-ESRGAN x2plus, «Real-ESRGAN: Training Real-World Blind Super-Resolution with Pure Synthetic Data», Wang et al., ICCVW 2021). The result is reduced back to the size of the photo and mixed with it (40, 70 or 100 %).
- **Source**: `real_esrgan_x2.onnx` of FaceFusion's model repository [facefusion/models-3.0.0](https://huggingface.co/facefusion/models-3.0.0) at revision `728b9659bd9691bf32cbf7f61af478d94b7ba81e` (the x2plus weights of [xinntao/Real-ESRGAN](https://github.com/xinntao/Real-ESRGAN) exported to ONNX by FaceFusion).
- **Licence**: BSD-3-Clause, © 2021 Xintao Wang, as stated by the Real-ESRGAN repository.
- **File**: sha256 `5be2d62ab3b0357986efb20a19638334c0e7a2a055ccbc52c77063da0482b3bb`, 69 552 244 bytes.
- **Interface**: input `input` `[1,3,H,W]` RGB in 0–1 (any size); output `[1,3,2H,2W]` RGB in 0–1. Run with `onnxruntime` by tiles of 512 px with 32 px of overlap: about 29 s per tile on a desktop CPU.

### `restore_codeformer.onnx`

- **What it does**: step «Mejorar caras» (default): rebuilds small or blurred faces aligned to 512 × 512 (CodeFormer, «Towards Robust Blind Face Restoration with Codebook Lookup Transformer», Zhou et al., NeurIPS 2022), with a fidelity weight `w` (the «Fidelidad» slider: higher, closer to the original). It invents plausible detail: the interface always says so.
- **Source**: `codeformer.onnx` of [facefusion/models-3.0.0](https://huggingface.co/facefusion/models-3.0.0) at revision `728b9659bd9691bf32cbf7f61af478d94b7ba81e` (the weights of [sczhou/CodeFormer](https://github.com/sczhou/CodeFormer) exported to ONNX by FaceFusion).
- **Licence**: **S-Lab License 1.0**, © S-Lab, Nanyang Technological University: use and redistribution are allowed for **non-commercial purposes only**; commercial use needs the authors' permission (full text: `LICENSE` of [sczhou/CodeFormer](https://github.com/sczhou/CodeFormer)). PhotoTag's use (a family archive) is non-commercial. If that ever changes, set `RESTORE_AI_FACE_ENGINE=gfpgan`.
- **File**: sha256 `21710e7ab61c82683576c428e9c1b6fe1ed419586b7b39e394c3449c294b550f`, 376 951 650 bytes.
- **Interface**: inputs `input` `[1,3,512,512]` RGB in −1…1 and `weight` (double, the fidelity 0–1); outputs `output` `[1,3,512,512]` RGB in −1…1 (plus `logits` and `features`, not used). Run with `cv2.dnn`: about 12 s per face on a desktop CPU.

### `restore_gfpgan_1.4.onnx`

- **What it does**: the alternative of «Mejorar caras» (`RESTORE_AI_FACE_ENGINE=gfpgan`): GFPGAN v1.4 («Towards Real-World Blind Face Restoration with Generative Facial Prior», Wang et al., CVPR 2021). No fidelity weight.
- **Source**: `gfpgan_1.4.onnx` of [facefusion/models-3.0.0](https://huggingface.co/facefusion/models-3.0.0) at revision `728b9659bd9691bf32cbf7f61af478d94b7ba81e` (the v1.4 weights of [TencentARC/GFPGAN](https://github.com/TencentARC/GFPGAN) exported to ONNX by FaceFusion).
- **Licence**: Apache-2.0, as stated by the GFPGAN repository.
- **File**: sha256 `accc4757b26bdb89b32b4d3500d4f79c9dff97c1dd7c7104bf9dcb95e3311385`, 340 299 087 bytes.
- **Interface**: input `input` `[1,3,512,512]` RGB in −1…1; output `[1,3,512,512]` RGB in −1…1. Run with `cv2.dnn`: about 7 s per face on a desktop CPU.

## Model of dictating anecdotes (third-party ONNX)

Used by the `stt` service (`scripts/stt_server.py`, docs/spec/anecdote-voice-and-question.md) to turn what is dictated into text, on the NAS. Published in ONNX by a third party and **not converted here**; attached as is to the `models-v3` Release and fetched by the `models` service into `HOST_MODELS_DIR`, checked by its sha256 (`models/remote.json`). Run with **sherpa-onnx** (CPU), loaded once when the service starts, with `STT_THREADS` threads.

### `stt_parakeet_tdt_0.6b_v3_*` (encoder, decoder, joiner and tokens)

- **What it does**: speech recognition of 16 kHz mono audio in 25 European languages, Spanish included, with punctuation and capitals (NVIDIA Parakeet TDT 0.6B v3, a FastConformer encoder with a Token-and-Duration Transducer decoder).
- **Source**: `encoder.int8.onnx`, `decoder.int8.onnx`, `joiner.int8.onnx` and `tokens.txt` of [csukuangfj/sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8](https://huggingface.co/csukuangfj/sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8) at revision `ed5d745623472f97cfc2e6c2916ee248798fc5a8` (the weights of [nvidia/parakeet-tdt-0.6b-v3](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3) exported from the `.nemo` checkpoint and quantised to INT8 by the sherpa-onnx project). Renamed with the `stt_parakeet_tdt_0.6b_v3_` prefix.
- **Licence**: CC-BY-4.0 (attribution: NVIDIA, «parakeet-tdt-0.6b-v3»; ONNX export by the k2-fsa/sherpa-onnx project).
- **Files**:
  - `stt_parakeet_tdt_0.6b_v3_encoder.int8.onnx`: sha256 `1afbe69c1ffdabee94755f42e4daf1d93549131a3da11356bda84fcef0f2c479`, 652 282 294 bytes.
  - `stt_parakeet_tdt_0.6b_v3_decoder.int8.onnx`: sha256 `0222a86147299d4dee90edf95b6d13827edb42ad8b7c9cf0b2582f030937c0b5`, 11 845 274 bytes.
  - `stt_parakeet_tdt_0.6b_v3_joiner.int8.onnx`: sha256 `cbd02f3696e9944970111fb439d9c3fd365a80374565f13f2b9c7007d253fc98`, 6 355 277 bytes.
  - `stt_parakeet_tdt_0.6b_v3_tokens.txt` (the vocabulary, plain text): sha256 `d58544679ea4bc6ac563d1f545eb7d474bd6cfa467f0a6e2c1dc1c7d37e3c35d`, 93 939 bytes.
- **Interface**: sherpa-onnx `OfflineRecognizer.from_transducer(..., model_type="nemo_transducer")`; float samples of 16 kHz mono in, text out. On a desktop CPU with 2 threads: 64 s of audio in about 11 s.
