# Publishing the models of the Release

Some colorize models do not fit in the repository (more than 100 MB per file even
quantized): `colorization_deoldify.onnx` and `colorization_ddcolor_large.onnx`
(docs/spec/colorize-engines.md, «Modelos grandes»; origin and checks in `models/NOTICE.md`).
They are attached to the GitHub Release `models-v1` of this repository and listed in
`models/remote.json`; the one-off `models` service downloads them into the NAS folder of
models on each deployment (`scripts/fetch_models.py`, docs/spec/restore-ai.md).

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
