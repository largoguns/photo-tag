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
