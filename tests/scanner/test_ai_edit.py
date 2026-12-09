"""Google's AI as an image-editing provider (docs/spec/ai-editing-gemini.md): framing and
alignment, «solo color», the fixed instructions, and how Gemini's answers and errors are
read. No real call, except one optional test with GEMINI_API_KEY in the environment."""

import os

import cv2
import numpy as np
import pytest

from scanner.services.ai_edit import base, framing, gemini, prompts
from tests.scanner.test_restore import textured


def photo(size=(500, 700)):
    """A textured photo (ECC needs something to hold on to)."""
    image = textured(size, seed=3)
    rng = np.random.default_rng(5)
    for _ in range(40):
        x, y = int(rng.integers(0, size[1])), int(rng.integers(0, size[0]))
        cv2.circle(
            image, (x, y), int(rng.integers(4, 18)), [int(v) for v in rng.integers(0, 255, 3)], -1
        )
    return image


# --- Framing --------------------------------------------------------------------------------


def test_a_7_by_5_photo_is_padded_to_the_nearest_ratio_and_comes_back_with_its_size():
    image = photo((500, 700))  # 7:5

    framed = framing.prepare(image)

    assert framed.aspect_ratio == "4:3"
    sent = framing.decode(framed.jpeg)
    assert abs(sent.shape[1] / sent.shape[0] - 4 / 3) < 0.01
    x, y, w, h = framed.rect
    assert (round(w), round(h)) == (700, 500) and y > 0  # padded above and below
    assert sent[2, sent.shape[1] // 2].tolist() == pytest.approx([128, 128, 128], abs=3)

    answer = cv2.resize(sent, None, fx=1.37, fy=1.37)  # the model answers at its own size
    back = framing.back(answer, framed)

    assert back.shape == image.shape
    assert np.abs(back.astype(int) - image).mean() < 6


def test_a_big_photo_is_sent_with_its_longest_side_at_2048():
    framed = framing.prepare(photo((1800, 3000)))
    assert max(framed.size) == 2048


def test_what_is_sent_has_no_metadata():
    data = framing.prepare(photo()).jpeg
    assert data[:2] == b"\xff\xd8"
    assert b"Exif" not in data and b"http://ns.adobe.com/xap" not in data and b"8BIM" not in data


def test_an_answer_moved_a_few_pixels_is_aligned():
    image = photo()
    moved = cv2.warpAffine(image, np.float32([[1, 0, 6], [0, 1, -4]]), image.shape[1::-1])

    aligned, correlation = framing.align(image, moved, 0.6)

    assert correlation > 0.9
    inner = (slice(20, -20), slice(20, -20))
    assert np.abs(aligned[inner].astype(int) - image[inner]).mean() < 6


def test_a_reframed_answer_fails():
    image = photo()
    reframed = cv2.resize(image[150:, 300:], image.shape[1::-1])
    with pytest.raises(framing.AlignmentFailed):
        framing.align(image, cv2.flip(reframed, 1), 0.6)


def test_only_colour_keeps_the_lightness_of_the_photo_and_takes_a_and_b():
    grey = cv2.cvtColor(cv2.cvtColor(photo(), cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR)
    colored = grey.copy()
    colored[..., 2] = np.clip(colored[..., 2].astype(int) + 60, 0, 255)  # redder
    colored = cv2.GaussianBlur(colored, (0, 0), 3)  # and different detail

    out = framing.only_color(grey, colored)

    lab_out, lab_grey, lab_col = (cv2.cvtColor(x, cv2.COLOR_BGR2LAB) for x in (out, grey, colored))
    assert np.abs(lab_out[..., 0].astype(int) - lab_grey[..., 0]).mean() < 2
    assert np.abs(lab_out[..., 1:].astype(int) - lab_col[..., 1:]).mean() < 3


def test_a_restored_monochrome_photo_keeps_its_tone():
    sepia = photo()
    sepia = cv2.cvtColor(cv2.cvtColor(sepia, cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR)
    sepia[..., 0] = (sepia[..., 0] * 0.75).astype(np.uint8)
    colourful = photo()

    out = framing.keep_tone(sepia, colourful)

    lab_out, lab_sepia = (cv2.cvtColor(x, cv2.COLOR_BGR2LAB) for x in (out, sepia))
    assert np.abs(lab_out[..., 1:].astype(int) - lab_sepia[..., 1:]).mean() < 3


# --- Instructions ---------------------------------------------------------------------------


def test_the_instructions_are_fixed_and_say_what_must_not_change():
    restore = prompts.build("restore")
    assert "blanco y negro" in restore and "No aumentes la nitidez" in restore
    assert "conserva el grano" in restore and "Colorea" not in restore
    colour = prompts.build("colorize")
    assert colour.startswith("Colorea") and "No aumentes la nitidez ni retoques la piel" in colour
    assert prompts.PROMPT_VERSION == 2
    with pytest.raises(ValueError):
        prompts.build("restore_colorize")  # always two requests now


def test_the_panel_copies_the_same_instructions():
    from catalog.services import external_prompts

    assert external_prompts.RESTORE == prompts.RESTORE_TEXT
    assert external_prompts.PROMPT_VERSION == prompts.PROMPT_VERSION
    assert external_prompts.colorize("rojo").endswith("Datos de color: rojo")
    assert "imagen restaurada" in external_prompts.COLORIZE


def test_the_hint_only_goes_with_colour_in_one_short_line():
    hint = "el vestido   era\nmarfil " + "x" * 300
    assert "marfil" not in prompts.build("restore", hint=hint)
    text = prompts.build("colorize", hint=hint)
    assert "Datos de color: el vestido era marfil" in text and "\n" not in text
    assert len(prompts.clean_hint(hint)) == prompts.MAX_HINT


# --- «Fiel»: the original's detail, the answer's tone and repairs ------------------------------


def high(image):
    """The fine detail (what a wide blur takes away), in lightness."""
    light = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)[..., 0].astype(np.float32)
    return light - cv2.GaussianBlur(light, (0, 0), 6)


def no_damage(image):
    return np.zeros(image.shape[:2], np.uint8)


def test_faithful_keeps_the_original_detail_when_the_answer_adds_some():
    original = cv2.GaussianBlur(photo(), (0, 0), 3)  # a soft photo
    invented = original.copy()
    rng = np.random.default_rng(9)
    noise = rng.normal(0, 25, original.shape[:2]).astype(np.float32)
    invented = np.clip(invented + noise[..., None], 0, 255).astype(np.uint8)  # «sharper»

    result, patched = framing.faithful(original, invented, no_damage(original))

    assert patched == 0.0
    assert np.abs(high(result) - high(original)).mean() < 1.5
    assert np.abs(high(invented) - high(original)).mean() > 10


def test_faithful_takes_a_global_change_of_contrast_and_colour():
    original = photo()
    lab = cv2.cvtColor(original, cv2.COLOR_BGR2LAB).astype(np.float32)
    lab[..., 0] = np.clip((lab[..., 0] - 128) * 1.3 + 138, 0, 255)  # brighter, more contrast
    lab[..., 2] = np.clip(lab[..., 2] + 20, 0, 255)  # warmer
    answer = cv2.cvtColor(lab.astype(np.uint8), cv2.COLOR_LAB2BGR)

    result, _ = framing.faithful(original, answer, no_damage(original))

    got = cv2.cvtColor(result, cv2.COLOR_BGR2LAB).astype(np.float32)
    assert abs(got[..., 0].mean() - lab[..., 0].mean()) < 3
    assert abs(got[..., 2].mean() - lab[..., 2].mean()) < 3


def test_faithful_takes_the_whole_answer_inside_the_damage():
    original = photo()
    answer = np.full_like(original, 200)
    mask = no_damage(original)
    mask[100:140, 200:400] = 255  # a scratch

    result, patched = framing.faithful(original, answer, mask)

    assert np.abs(result[110:130, 220:380].astype(int) - 200).max() <= 2
    far = result[300:, :].astype(int) - original[300:, :].astype(int)
    assert np.abs(far).mean() > 5  # outside, only the tone moved (not the answer itself)
    assert 2 < patched < 4  # the grown mask, as a share of the photo


def test_faithful_on_a_grey_photo_stays_grey_with_keep_tone():
    original = cv2.cvtColor(cv2.cvtColor(photo(), cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR)
    lab = cv2.cvtColor(original, cv2.COLOR_BGR2LAB)
    lab[..., 1], lab[..., 2] = 140, 150  # the answer came back tinted
    answer = cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)

    result, _ = framing.faithful(original, answer, no_damage(original))
    result = framing.keep_tone(original, result)

    ab = cv2.cvtColor(result, cv2.COLOR_BGR2LAB)[..., 1:].astype(int)
    assert np.abs(ab - 128).mean() < 3


# --- Gemini: prices, answers and errors -------------------------------------------------------


def test_prices_by_model_size_and_batch(settings):
    provider = gemini.Gemini(api_key="k")
    assert provider.price("gemini-3.1-flash-image", "2K", False) == pytest.approx(0.1017, abs=1e-3)
    assert provider.price("gemini-3.1-flash-image", "2K", True) == pytest.approx(0.0508, abs=1e-3)
    assert provider.price("gemini-3-pro-image", "1K", False) > 0.134
    settings.GEMINI_PRICES = '{"gemini-3.1-flash-image": {"2K": 0.2}}'
    assert provider.price("gemini-3.1-flash-image", "2K", False) == pytest.approx(0.2007, abs=1e-3)


def test_the_real_cost_comes_from_the_tokens():
    provider = gemini.Gemini(api_key="k")
    usage = {"input_tokens": 1200, "output_tokens": 1680}
    assert provider.cost("gemini-3.1-flash-image", usage, False) == pytest.approx(0.1014, abs=1e-3)
    assert provider.cost("gemini-3.1-flash-image", usage, True) == pytest.approx(0.0507, abs=1e-3)
    assert provider.cost("gemini-3.1-flash-image", {}, False) is None


def _response(parts, finish="STOP", usage=(1200, 1680)):
    from google.genai import types

    return types.GenerateContentResponse(
        candidates=[
            types.Candidate(content=types.Content(role="model", parts=parts), finish_reason=finish)
        ],
        usage_metadata=types.GenerateContentResponseUsageMetadata(
            prompt_token_count=usage[0], candidates_token_count=usage[1]
        ),
    )


def test_an_answer_with_an_image():
    from google.genai import types

    jpeg = framing.encode_jpeg(photo())
    result = gemini.parse_response(
        _response([types.Part.from_bytes(data=jpeg, mime_type="image/jpeg")])
    )
    assert result.image == jpeg and result.error is None and result.images == 1
    assert result.usage == {"input_tokens": 1200, "output_tokens": 1680}


def test_an_answer_without_an_image_is_refused():
    from google.genai import types

    result = gemini.parse_response(_response([types.Part.from_text(text="no")], "IMAGE_SAFETY"))
    assert isinstance(result.error, base.Refused) and "IMAGE_SAFETY" in str(result.error)


def test_a_line_of_a_batch_file():
    import base64

    jpeg = framing.encode_jpeg(photo())
    data = {
        "candidates": [
            {
                "content": {
                    "parts": [
                        {
                            "inlineData": {
                                "mimeType": "image/jpeg",
                                "data": base64.b64encode(jpeg).decode(),
                            }
                        }
                    ]
                }
            }
        ],
        "usageMetadata": {"promptTokenCount": 1000, "candidatesTokenCount": 1120},
    }
    result = gemini.parse_json_response(data)
    assert result.image == jpeg and result.usage["output_tokens"] == 1120
    assert isinstance(gemini.parse_json_response({"candidates": []}).error, base.Refused)


@pytest.mark.parametrize(
    ("code", "status", "message", "expected"),
    [
        (429, "RESOURCE_EXHAUSTED", "Quota exceeded", base.QuotaExceeded),
        (400, "FAILED_PRECONDITION", "Your prepayment credits are depleted", base.NoCredit),
        (
            400,
            "INVALID_ARGUMENT",
            "API key not valid. Please pass a valid API key.",
            base.AuthError,
        ),
        (403, "PERMISSION_DENIED", "denied", base.AuthError),
        (404, "NOT_FOUND", "models/x is not found", base.AuthError),
        (503, "UNAVAILABLE", "overloaded", base.Transient),
        (400, "INVALID_ARGUMENT", "bad image", base.Refused),
    ],
)
def test_errors_are_typed(code, status, message, expected):
    from google.genai import errors

    exc = errors.APIError(code, {"error": {"code": code, "status": status, "message": message}})
    assert isinstance(gemini.classify(exc), expected)


def test_a_network_error_is_transient():
    assert isinstance(gemini.classify(TimeoutError("read timeout")), base.Transient)


def test_the_key_never_shows_in_an_error(settings):
    from google.genai import errors

    settings.GEMINI_API_KEY = "AIzaSECRET-KEY-123"
    exc = errors.APIError(400, {"error": {"code": 400, "message": "key=AIzaSECRET-KEY-123 bad"}})
    assert "AIzaSECRET-KEY-123" not in str(gemini.classify(exc))


def test_the_request_asks_for_one_image_with_the_frame():
    request = base.Request("k", "m", b"\xff\xd8", "Restore", "4:3", "2K")
    config = gemini.Gemini._config(request)
    assert config.response_modalities == ["IMAGE"]
    assert (config.image_config.aspect_ratio, config.image_config.image_size) == ("4:3", "2K")


@pytest.mark.slow
@pytest.mark.skipif(not os.environ.get("GEMINI_API_KEY"), reason="no GEMINI_API_KEY")
def test_a_real_request_with_a_synthetic_image():
    """Optional: costs a few cents. With the key in the environment of the tests."""
    provider = gemini.Gemini(api_key=os.environ["GEMINI_API_KEY"])
    image = photo((480, 640))
    framed = framing.prepare(image)
    request = base.Request(
        "test",
        "gemini-3.1-flash-image",
        framed.jpeg,
        prompts.build("restore"),
        framed.aspect_ratio,
        "1K",
    )
    result = provider.edit(request)
    back = framing.back(framing.decode(result.image), framed)
    assert back.shape == image.shape
