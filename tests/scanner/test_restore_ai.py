"""Restoring with AI (docs/spec/restore-ai.md): the image maths of every step, with stand-ins
for the models (identity or a fixed value); the real ONNX only in the slow tests, skipped
when the model is not in the folder of models."""

import cv2
import numpy as np
import pytest

from scanner.services import restore, restore_ai
from tests.scanner.test_restore import specks, textured

Box = restore.Box


def identity_upscale(tile):
    return cv2.resize(tile, None, fx=2, fy=2, interpolation=cv2.INTER_NEAREST)


def constant_inpaint(value):
    def inpaint(crop, mask):
        return np.full_like(crop, value)

    return inpaint


# --- 1. Damage ------------------------------------------------------------------------------


def test_only_the_masked_pixels_change():
    image = textured()
    mask = np.zeros(image.shape[:2], np.uint8)
    cv2.line(mask, (100, 100), (300, 180), 255, 3)

    result, info = restore_ai.fill_damage(image, mask, constant_inpaint(0))

    near = cv2.dilate(mask, np.ones((2 * restore_ai.FEATHER + 3,) * 2, np.uint8)) > 0
    assert (result[~near] == image[~near]).all()
    assert (result[mask > 0] < 30).all()  # filled with what the model gave
    assert info["mask_percent"] > 0 and "skipped" not in info


def test_too_much_damage_is_left_alone_with_a_warning():
    image = textured()
    mask = np.zeros(image.shape[:2], np.uint8)
    mask[: image.shape[0] // 2 + 10] = 255  # over 25 %

    result, info = restore_ai.fill_damage(image, mask, constant_inpaint(0))

    assert (result == image).all() and info["skipped"] == "too_much_damage"


def test_inside_a_face_scratches_stay_in_the_mask_and_round_specks_go():
    mask = np.zeros((600, 800), np.uint8)
    face = Box(200, 150, 200, 240)
    cv2.circle(mask, (260, 230), 5, 255, -1)  # an eye, a mole
    cv2.line(mask, (220, 300), (380, 320), 255, 3)  # a scratch across the face
    cv2.circle(mask, (600, 400), 5, 255, -1)  # a speck outside faces

    kept = restore_ai._only_scratches_in_faces(mask.copy(), [face])

    assert kept[230, 260] == 0
    assert kept[310, 300] == 255
    assert kept[400, 600] == 255


def test_the_damage_mask_finds_the_specks():
    dirty, points = specks(textured(), count=30)

    mask = restore_ai.damage_mask(dirty)

    assert sum(mask[y, x] > 0 for x, y in points) >= 25


# --- 3. Detail ------------------------------------------------------------------------------


def test_tiles_with_an_identity_model_give_the_same_image_without_seams():
    image = textured((700, 1100))

    big = restore_ai.tiled(image, identity_upscale, tile=256, overlap=32)

    assert big.shape[:2] == (1400, 2200)
    assert (big[::2, ::2] == image).all()


def test_the_detail_keeps_the_size_and_mixes_by_strength():
    image = textured()

    def white(tile):
        return np.full((tile.shape[0] * 2, tile.shape[1] * 2, 3), 255, np.uint8)

    low = restore_ai.enhance_detail(image, white, "low")
    high = restore_ai.enhance_detail(image, white, "high")

    assert low.shape == image.shape and high.shape == image.shape
    expected = (image * 0.6 + 255 * 0.4).round()
    assert np.abs(low.astype(float) - expected).max() <= 1
    assert (high == 255).all()


def test_monochrome_detail_changes_only_the_lightness():
    sepia = textured()
    sepia[..., 0] = (sepia[..., 1] * 0.7).astype(np.uint8)  # a warm tone

    def brighter(tile):
        return cv2.resize(np.clip(tile.astype(int) + 40, 0, 255).astype(np.uint8), None, fx=2, fy=2)

    result = restore_ai.enhance_detail(sepia, brighter, "high", monochrome=True)

    before, after = cv2.cvtColor(sepia, cv2.COLOR_BGR2LAB), cv2.cvtColor(result, cv2.COLOR_BGR2LAB)
    assert after[..., 0].mean() > before[..., 0].mean() + 20
    assert np.abs(after[..., 1:].astype(int) - before[..., 1:].astype(int)).mean() < 3


# --- 4. Faces -------------------------------------------------------------------------------


def face_points(box):
    """The FFHQ points placed on a box (what YuNet would give for it)."""
    return restore_ai.FFHQ_TEMPLATE * (box.w / 512) + (box.x, box.y)


def by_box(image, face):
    return face_points(face)


def test_aligning_and_pasting_back_with_an_identity_model_keeps_the_face():
    image = textured()
    face = Box(250, 150, 220, 220)

    crop, matrix = restore_ai.align(image, face_points(face))
    result = restore_ai.paste_face(image, crop, matrix)

    assert crop.shape == (512, 512, 3)
    inner = (slice(200, 320), slice(300, 420))
    assert np.abs(result[inner].astype(int) - image[inner].astype(int)).mean() < 4


def test_faces_below_the_minimum_are_left_and_at_most_the_maximum_are_rebuilt(settings):
    settings.RESTORE_AI_FACE_MIN_PX = 24
    settings.RESTORE_AI_FACE_MAX = 2
    image = textured()
    faces = [Box(50, 50, 100, 100), Box(300, 50, 120, 120), Box(500, 300, 90, 90)]
    faces.append(Box(700, 500, 20, 20))  # too small
    seen = []

    def enhance(crop, fidelity):
        seen.append(fidelity)
        return crop

    _result, done = restore_ai.restore_faces(image, faces, enhance, by_box, fidelity=0.9)

    assert done == 2 and seen == [0.9, 0.9]


def test_a_face_not_found_again_is_left_as_it_is():
    image = textured()

    result, done = restore_ai.restore_faces(
        image, [Box(100, 100, 100, 100)], lambda c, f: c * 0, lambda i, f: None
    )

    assert done == 0 and (result == image).all()


# --- The whole restore ----------------------------------------------------------------------


def stand_ins(face_value=None):
    def enhance(crop, fidelity):
        return crop if face_value is None else np.full_like(crop, face_value)

    return {
        "damage": constant_inpaint(128),
        "detail": identity_upscale,
        "faces": enhance,
        "landmarks": by_box,
    }


def test_every_step_runs_and_says_what_it_did():
    dirty, _points = specks(textured(), count=40)
    faces = [Box(300, 200, 150, 150)]

    result, info = restore_ai.restore_ai(dirty, {}, faces, True, runners=stand_ins())

    assert result.shape == dirty.shape
    assert info["steps"] == ["damage", "color", "contrast", "detail", "faces"]
    assert info["faces_restored"] == 1 and info["face_engine"] == "codeformer"
    assert info["mask_percent"] > 0 and info["options"]["fidelity"] == 0.7


def test_steps_can_be_turned_off():
    image = textured()
    options = {"damage": False, "detail": "no", "faces": False, "color": False}

    _result, info = restore_ai.restore_ai(image, options, [], True, runners=stand_ins())

    assert info["steps"] == ["contrast"]


def test_steps_not_offered_are_off_and_options_are_validated():
    options = restore_ai.options_from(
        {"detail": "huge", "fidelity": "7", "faces": True}, offered=("damage",)
    )

    assert options["detail"] == "no" and options["faces"] is False
    assert options["fidelity"] == 1.0 and options["damage"] is True


def test_the_check_stops_between_steps():
    class Stop(Exception):
        pass

    def check():
        raise Stop

    with pytest.raises(Stop):
        restore_ai.restore_ai(textured(), {}, [], True, runners=stand_ins(), check=check)


def test_the_preview_is_around_the_largest_face():
    image = textured((1200, 1600))
    faces = [Box(100, 100, 50, 50), Box(1000, 600, 200, 200)]

    x0, y0, x1, y1 = restore_ai.preview_area(image, faces)

    assert (x1 - x0, y1 - y0) == (512, 512)
    assert x0 <= 1000 and x1 >= 1200 and y0 <= 600 and y1 >= 800


# --- Models ----------------------------------------------------------------------------------


def test_a_step_without_its_model_is_not_available(settings, tmp_path):
    settings.REMOTE_MODELS_DIR = tmp_path
    assert not restore_ai.LAMA.available()
    (tmp_path / restore_ai.LAMA.file).write_bytes(b"x")
    assert restore_ai.LAMA.available() or not restore_ai._has_onnxruntime()


def test_the_face_engine_is_configurable(settings):
    settings.RESTORE_AI_FACE_ENGINE = "gfpgan"
    assert restore_ai.model_for("faces") is restore_ai.GFPGAN
    settings.RESTORE_AI_FACE_ENGINE = "codeformer"
    assert restore_ai.model_for("faces") is restore_ai.CODEFORMER


def real(model):
    if not model.available():
        pytest.skip(f"{model.file} is not in the folder of models")
    return model


@pytest.mark.slow
def test_lama_fills_a_scratch():
    with restore_ai.loaded(real(restore_ai.LAMA)) as runner:
        crop = textured((512, 512))
        mask = np.zeros((512, 512), np.uint8)
        cv2.line(mask, (100, 100), (400, 300), 255, 5)
        out = restore_ai.lama_inpaint(runner)(crop, mask)
    assert out.shape == crop.shape and out.dtype == np.uint8


@pytest.mark.slow
def test_esrgan_doubles_a_tile():
    with restore_ai.loaded(real(restore_ai.ESRGAN)) as runner:
        out = restore_ai.esrgan_upscale(runner)(textured((200, 240))[:64, :96])
    assert out.shape == (128, 192, 3)


@pytest.mark.slow
@pytest.mark.parametrize("engine", ["codeformer", "gfpgan"])
def test_the_face_models_give_a_face_back(engine):
    model = real(restore_ai.FACE_ENGINES[engine])
    with restore_ai.loaded(model) as runner:
        out = restore_ai.face_enhancer(runner, engine)(textured((512, 512)), 0.7)
    assert out.shape == (512, 512, 3) and out.dtype == np.uint8 and out.std() > 1
