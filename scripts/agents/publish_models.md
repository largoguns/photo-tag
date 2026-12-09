# Publishing the models of the Release

No model is committed: every ONNX file is attached to a GitHub Release of this repository
(or fetched from its origin at a fixed revision) and listed in `models/remote.json`; the
one-off `models` service downloads them into the NAS folder of models on each deployment
(`scripts/fetch_models.py`, docs/spec/restore-ai.md), and locally
`python scripts/fetch_models.py models/remote.json models` fills the git-ignored `models/`.
Origin, licences and checks of each one: `models/NOTICE.md`.

- `models-v1`: `colorization_deoldify.onnx` and `colorization_ddcolor_large.onnx`.
- `models-v2`: the ones committed until 2026-12-09, unchanged: YuNet, SFace, MobileNetV2,
  Face Mesh and the colorize models `zhang2016`, `zhang2017` and `ddcolor` (tiny). Created
  from a checkout that has them in `models/`:

  ```bash
  gh release create models-v2 --title "Models v2" \
    --notes "The models that were in the repository. Origin, licences and checks: models/NOTICE.md." \
    models/face_detection_yunet_2023mar.onnx models/face_recognition_sface_2021dec.onnx \
    models/mobilenetv2-7.onnx models/face_landmarks.onnx models/colorization_zhang2016.onnx \
    models/colorization_zhang2017.onnx models/colorization_ddcolor_tiny.onnx
  ```

- `models-v3`: the dictation model of the anecdotes (Parakeet TDT 0.6B v3 INT8 for
  sherpa-onnx, docs/spec/anecdote-voice-and-question.md), not converted: downloaded from its
  origin at a fixed revision, renamed with the `stt_parakeet_tdt_0.6b_v3_` prefix and
  attached as is:

  ```bash
  mkdir -p /tmp/parakeet && cd /tmp/parakeet
  B=https://huggingface.co/csukuangfj/sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8/resolve/ed5d745623472f97cfc2e6c2916ee248798fc5a8
  for f in encoder.int8.onnx decoder.int8.onnx joiner.int8.onnx tokens.txt; do
    curl -fL -C - -o "stt_parakeet_tdt_0.6b_v3_$f" "$B/$f"
  done
  sha256sum stt_parakeet_tdt_0.6b_v3_*   # must match models/remote.json
  gh release create models-v3 --repo largoguns/photo-tag --title "Models v3" \
    --notes "Dictation model (Parakeet TDT 0.6B v3, CC-BY-4.0). Origin, licence and checks: models/NOTICE.md." \
    stt_parakeet_tdt_0.6b_v3_*
  ```

## 1. Convert

In throw-away containers (torch, fastai and onnx are not project dependencies):

- DeOldify: the command in the docstring of `scripts/agents/convert_deoldify.py`, then check
  it with the project's OpenCV: `python scripts/agents/convert_deoldify.py --check <onnx>`.
- DDColor large: the command in the docstring of `scripts/agents/convert_ddcolor.py` with
  `large` as second argument. Its 912 MB of weights are better downloaded first with a
  resumable `curl -C -` into a folder mounted as `$MODEL_CACHE` (file named `<sha256>.bin`).

Each script prints the sha256 and the size of the result.

## 2. Publish

With the GitHub CLI, from the repository (whoever owns it):

```bash
gh release create models-v1 --title "Colorize models v1" \
  --notes "Models too big for the repository. Origin, licences and checks: models/NOTICE.md." \
  models/colorization_deoldify.onnx models/colorization_ddcolor_large.onnx
```

A new version of a model goes to a new Release (`models-v2`…): a published file never changes.

## 3. Record

Put the URL (`https://github.com/<owner>/<repo>/releases/download/models-v1/<file>`), the
size, the sha256, the licence and the source revision of each file in `models/remote.json`,
and the sha256 in
`models/NOTICE.md`. The next deployment downloads them; the worker measures them at night
(`colorize_benchmark`) and they are offered once they are within the limits.
