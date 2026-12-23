"""Django settings for PhotoTag. Every deployment-specific value comes from the environment."""

import os
from pathlib import Path

import dj_database_url
from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent


def env(name, default=None):
    return os.environ.get(name, default)


def env_bool(name, default=False):
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def env_list(name, default=""):
    return [item.strip() for item in env(name, default).split(",") if item.strip()]


DEBUG = env_bool("DJANGO_DEBUG", False)

SECRET_KEY = env("DJANGO_SECRET_KEY")
if not SECRET_KEY:
    if DEBUG:
        SECRET_KEY = "insecure-development-key"
    else:
        raise ImproperlyConfigured("DJANGO_SECRET_KEY is required")

# localhost is always allowed so the container healthcheck can reach /healthz.
ALLOWED_HOSTS = [*env_list("DJANGO_ALLOWED_HOSTS"), "localhost", "127.0.0.1"]
CSRF_TRUSTED_ORIGINS = env_list("DJANGO_CSRF_TRUSTED_ORIGINS")

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "axes",
    "accounts",
    "catalog",
    "scanner",
    "exporter",
    "notifications",
    "gamification",
    "videos",
]

MIDDLEWARE = [
    # First, so it is the last to touch the response: image responses lose their Vary.
    "phototag.middleware.ImageVaryMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    # Language from the django_language cookie, else the browser's Accept-Language.
    "django.middleware.locale.LocaleMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    # Every view requires a session unless decorated with @login_not_required.
    "django.contrib.auth.middleware.LoginRequiredMiddleware",
    "accounts.middleware.ForcePasswordChangeMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "axes.middleware.AxesMiddleware",
    "phototag.middleware.HtmxMiddleware",
    # «HX-Trigger: celebration» when the request earned a level or a badge (celebrations.md).
    "gamification.middleware.CelebrationTriggerMiddleware",
    # Fills in the version of the face avatars of a page with one query.
    "catalog.middleware.FaceVersionMiddleware",
    # Which feature each successful request used, once per user, feature and day.
    "catalog.middleware.FeatureUsageMiddleware",
]

ROOT_URLCONF = "phototag.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.template.context_processors.i18n",
                "catalog.context_processors.navigation",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "phototag.wsgi.application"

# Database: PostgreSQL in deployment; SQLite fallback for local development and tests.
DATABASES = {
    "default": dj_database_url.config(
        default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}",
        conn_max_age=60,
        conn_health_checks=True,
    )
}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Authentication
AUTH_USER_MODEL = "accounts.User"
AUTHENTICATION_BACKENDS = [
    "axes.backends.AxesStandaloneBackend",
    "django.contrib.auth.backends.ModelBackend",
]
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "/"
LOGOUT_REDIRECT_URL = "login"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 10},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# Login throttling: lock out after 5 failures for 30 minutes.
AXES_FAILURE_LIMIT = 5
AXES_COOLOFF_TIME = 0.5  # hours
AXES_RESET_ON_SUCCESS = True
AXES_ENABLE_ACCESS_FAILURE_LOG = True  # keep failed sign-ins for the audit screen
AXES_LOCKOUT_PARAMETERS = ["username", "ip_address"]
AXES_LOCKOUT_TEMPLATE = "accounts/lockout.html"
# Tailscale Funnel overwrites X-Forwarded-For with the client address.
AXES_IPWARE_META_PRECEDENCE_ORDER = ["HTTP_X_FORWARDED_FOR", "REMOTE_ADDR"]

# Sessions and cookies
SESSION_COOKIE_AGE = int(env("SESSION_COOKIE_AGE", str(30 * 24 * 3600)))
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_HTTPONLY = True
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG

# Behind Tailscale Funnel: TLS terminates at the tailscale container.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
USE_X_FORWARDED_HOST = True
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"
SECURE_HSTS_SECONDS = 0 if DEBUG else int(env("SECURE_HSTS_SECONDS", "3600"))
SECURE_SSL_REDIRECT = False  # Funnel only serves HTTPS; it talks plain HTTP to web internally.
SILENCED_SYSTEM_CHECKS = ["security.W008"]  # see SECURE_SSL_REDIRECT

# Internationalization
LANGUAGE_CODE = "es"
LANGUAGES = [("es", "Español"), ("en", "English")]
LOCALE_PATHS = [BASE_DIR / "locale"]
LANGUAGE_COOKIE_AGE = 365 * 24 * 3600
LANGUAGE_COOKIE_HTTPONLY = True
LANGUAGE_COOKIE_SAMESITE = "Lax"
LANGUAGE_COOKIE_SECURE = not DEBUG
TIME_ZONE = env("TZ", "Europe/Madrid")
USE_I18N = True
USE_TZ = True

# Static files
STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": (
            "django.contrib.staticfiles.storage.StaticFilesStorage"
            if DEBUG
            else "whitenoise.storage.CompressedManifestStaticFilesStorage"
        )
    },
}

# Data directories
DATA_DIR = Path(env("DATA_DIR", "/data"))
SCANS_INBOX_DIR = DATA_DIR / "scans" / "inbox"
# The archive in Google Drive (docs/spec/drive-storage.md): the «storage» service mounts it
# with rclone in HOST_ARCHIVE_MOUNT, seen here as ARCHIVE_DIR. With STORAGE_ENABLED the
# photos and the original scans live there; off, in the NAS folders as before. The marker
# file at its root says the mount is there: without it nothing is written in the archive.
STORAGE_ENABLED = env_bool("STORAGE_ENABLED", False)
ARCHIVE_DIR = Path(env("ARCHIVE_DIR", str(DATA_DIR / "archive")))
ARCHIVE_MARKER = ".phototag-archive"
_ARCHIVE_ROOT = ARCHIVE_DIR if STORAGE_ENABLED else DATA_DIR
SCANS_PROCESSED_DIR = Path(env("SCANS_PROCESSED_DIR", str(_ARCHIVE_ROOT / "scans" / "processed")))
# Originals of deleted scans (kept).
SCANS_DELETED_DIR = Path(env("SCANS_DELETED_DIR", str(_ARCHIVE_ROOT / "scans" / "deleted")))
PHOTOS_DIR = Path(env("PHOTOS_DIR", str(_ARCHIVE_ROOT / "photos")))
# Thumbnails and scan previews are asked for all the time and can be made again: always on
# the local SSD (HOST_LOCAL_DIR), never in the archive.
LOCAL_DIR = DATA_DIR / "local"
THUMBS_DIR = Path(env("THUMBS_DIR", str(LOCAL_DIR / "thumbs")))
PREVIEWS_DIR = Path(env("PREVIEWS_DIR", str(LOCAL_DIR / "previews")))
# Before/after of «Recuperar bordes» (docs/spec/rounded-corners.md), made again on demand.
CORNERS_PREVIEWS_DIR = Path(env("CORNERS_PREVIEWS_DIR", str(LOCAL_DIR / "corners")))
EXPORT_DIR = DATA_DIR / "export"  # the family websites, in EXPORT_DIR/webs (family-sites.md)
BACKUPS_DIR = DATA_DIR / "backups"
VIDEOS_DIR = DATA_DIR / "videos"  # memory videos and their thumbnails (docs/spec/videos.md)
# Images that can be made again at any time: face avatars, veto-blurred photos.
CACHE_DIR = DATA_DIR / "cache"
IMAGE_CACHE_MAX_MB = int(env("IMAGE_CACHE_MAX_MB", "1024"))
# Versioned images kept by the service worker of the installed app (docs/spec/ui.md).
SW_IMAGE_CACHE_ENTRIES = int(env("SW_IMAGE_CACHE_ENTRIES", "1500"))

# Scanner
POLL_INTERVAL_SECONDS = int(env("POLL_INTERVAL_SECONDS", "60"))
MIN_PHOTO_AREA_RATIO = float(env("MIN_PHOTO_AREA_RATIO", "0.03"))
CROP_INSET_PX = int(env("CROP_INSET_PX", "4"))
FACE_SCORE_THRESHOLD = float(env("FACE_SCORE_THRESHOLD", "0.7"))
# Every ONNX model (models/remote.json): never in the repository nor in the image. In the
# NAS, a folder filled by the one-off «models» service on each deployment and mounted
# read-only in web and worker (/data/models, docs/spec/restore-ai.md); locally, the
# git-ignored models/ of the checkout (python scripts/fetch_models.py models/remote.json models).
REMOTE_MODELS_DIR = Path(env("REMOTE_MODELS_DIR", str(BASE_DIR / "models")))
YUNET_MODEL_PATH = Path(
    env("YUNET_MODEL_PATH", str(REMOTE_MODELS_DIR / "face_detection_yunet_2023mar.onnx"))
)
# 400 for gallery tiles, 800 for stretched or zoomed tiles and cards, 1600 for the photo
# page. The first one stays 400: scene.py reads THUMBNAIL_SIZES[0].
THUMBNAIL_SIZES = (400, 800, 1600)

# Network scanner (eSCL/AirScan, e.g. HP DeskJet 2700) driven from the web by the worker.
# Empty SCANNER_URL hides the feature. Example: http://192.168.1.50/eSCL
SCANNER_URL = env("SCANNER_URL", "")
SCAN_RESOLUTIONS = (300, 600)
SCAN_DEFAULT_RESOLUTION = 600
SCAN_TIMEOUT_SECONDS = int(env("SCAN_TIMEOUT_SECONDS", "300"))
SCANNER_POLL_SECONDS = int(env("SCANNER_POLL_SECONDS", "2"))
SANE_CONFIG_DIR = Path(env("SANE_CONFIG_DIR", "/tmp/phototag-sane"))

# Orientation (photos placed sideways/upside down) and near-duplicate detection.
ORIENTATION_MIN_SCORE = float(env("ORIENTATION_MIN_SCORE", "0.8"))
ORIENTATION_MARGIN = float(env("ORIENTATION_MARGIN", "1.5"))
ROTATION_POLL_SECONDS = int(env("ROTATION_POLL_SECONDS", "5"))
DUPLICATE_MAX_DISTANCE = int(env("DUPLICATE_MAX_DISTANCE", "6"))
# Sharing / downloading several photos at once.
SHARE_MAX_PHOTOS = int(env("SHARE_MAX_PHOTOS", "20"))

# Web uploads (written to the scans inbox for the worker).
UPLOAD_MAX_MB = int(env("UPLOAD_MAX_MB", "50"))
# Files the web receives for the worker (voice stories, docs/spec/voice-stories.md): a
# folder of the scans volume the web can write, like the inbox.
INCOMING_DIR = DATA_DIR / "scans" / "incoming"
STORIES_INCOMING_DIR = INCOMING_DIR / "stories"
STORY_MAX_SECONDS = int(env("STORY_MAX_SECONDS", "600"))
STORY_MAX_UPLOAD_MB = int(env("STORY_MAX_UPLOAD_MB", "30"))
# Visits (docs/spec/visits.md): interviews recorded with the phone, photo by photo. The web
# receives the chunks in INCOMING_DIR/visits; the worker joins, cuts and transcribes them.
VISITS_INCOMING_DIR = INCOMING_DIR / "visits"
VISIT_DEFAULT_PHOTOS = int(env("VISIT_DEFAULT_PHOTOS", "8"))
VISIT_MINUTES_PER_PHOTO = int(env("VISIT_MINUTES_PER_PHOTO", "3"))
# kbps the phone records at, and kbps of the recording kept.
VISIT_AUDIO_BITRATE = int(env("VISIT_AUDIO_BITRATE", "32"))
VISIT_STORED_BITRATE = int(env("VISIT_STORED_BITRATE", "48"))
VISIT_STORY_MIN_SECONDS = int(env("VISIT_STORY_MIN_SECONDS", "20"))
# Who reads the transcripts (names always masked): free (the OpenAI-compatible engine of
# TEXT_AI_*), gemini (paid) or off. It never falls back to another one.
VISIT_EXTRACTION_ENGINE = env("VISIT_EXTRACTION_ENGINE", "free").strip().lower()
# The local recogniser of unknown names (spaCy), in the image.
VISIT_NER_MODEL = env("VISIT_NER_MODEL", "es_core_news_md")
# Dictating anecdotes with the local `stt` service (docs/spec/anecdote-voice-and-question.md):
# empty STT_URL, no «Dictar» button.
STT_URL = env("STT_URL", "http://stt:8000")
STT_MAX_SECONDS = int(env("STT_MAX_SECONDS", "240"))
# Narrated anecdotes (docs/spec/anecdote-videos.md): every new one is told aloud.
ANECDOTE_NARRATION_MIN_SECONDS = int(env("ANECDOTE_NARRATION_MIN_SECONDS", "10"))
ANECDOTE_NARRATION_MAX_SECONDS = int(env("ANECDOTE_NARRATION_MAX_SECONDS", "240"))
STT_MAX_UPLOAD_MB = int(env("STT_MAX_UPLOAD_MB", "15"))
# Then and now (docs/spec/then-and-now.md): photos taken today from the same spot.
NOW_INCOMING_DIR = INCOMING_DIR / "now"
THEN_NOW_MIN_INLIERS = int(env("THEN_NOW_MIN_INLIERS", "25"))
THEN_NOW_MAX_UPLOAD_MB = int(env("THEN_NOW_MAX_UPLOAD_MB", "25"))
# Restoring photos (docs/spec/restore.md): classic image processing, no AI.
RESTORE_MAX_CHROMA_GAIN = float(env("RESTORE_MAX_CHROMA_GAIN", "1.3"))
RESTORE_DUST_MAX_AREA = float(env("RESTORE_DUST_MAX_AREA", "0.0002"))
# Restoring with AI (docs/spec/restore-ai.md): local ONNX models in the worker, at night.
RESTORE_AI_ENABLED = env_bool("RESTORE_AI_ENABLED", True)
RESTORE_AI_FACE_ENGINE = env("RESTORE_AI_FACE_ENGINE", "codeformer")
RESTORE_AI_FACE_MIN_PX = int(env("RESTORE_AI_FACE_MIN_PX", "24"))
RESTORE_AI_FACE_MAX = int(env("RESTORE_AI_FACE_MAX", "20"))
RESTORE_AI_MAX_SECONDS = int(env("RESTORE_AI_MAX_SECONDS", "1200"))
RESTORE_AI_HOURS = env("RESTORE_AI_HOURS", "1-7")
RESTORE_AI_NIGHTLY_MAX = int(env("RESTORE_AI_NIGHTLY_MAX", "60"))
# Eye colour of the coloured versions (docs/spec/eye-color.md): local, in the worker, and
# only when an administrator asks for it.
EYE_MIN_IRIS_PX = float(env("EYE_MIN_IRIS_PX", "3"))
EYE_SAMPLE_MIN_IRIS_PX = float(env("EYE_SAMPLE_MIN_IRIS_PX", "6"))
EYE_FIX_POLL_SECONDS = int(env("EYE_FIX_POLL_SECONDS", "5"))
EYE_FIX_BATCH_CHUNK = int(env("EYE_FIX_BATCH_CHUNK", "20"))
# Eye strips of the eye games cut each night (docs/spec/quiz-eyes.md, 1).
EYE_CROPS_PER_NIGHT = int(env("EYE_CROPS_PER_NIGHT", "500"))
# Restoring and colorizing with Google's AI (docs/spec/ai-editing-gemini.md): a paid,
# optional engine. Only the worker gets these; without a key the engine does not exist.
GEMINI_API_KEY = env("GEMINI_API_KEY", "")
GEMINI_MODEL = env("GEMINI_MODEL", "gemini-3.1-flash-image")
GEMINI_MODEL_PRO = env("GEMINI_MODEL_PRO", "gemini-3-pro-image")
GEMINI_MONTHLY_BUDGET_USD = float(env("GEMINI_MONTHLY_BUDGET_USD", "5"))
GEMINI_RESTORE_SIZE = env("GEMINI_RESTORE_SIZE", "1K")
GEMINI_COLORIZE_SIZE = env("GEMINI_COLORIZE_SIZE", "1K")
GEMINI_BATCH_HOUR = int(env("GEMINI_BATCH_HOUR", "1"))
GEMINI_BATCH_POLL_MINUTES = int(env("GEMINI_BATCH_POLL_MINUTES", "15"))
GEMINI_BATCH_TIMEOUT_HOURS = float(env("GEMINI_BATCH_TIMEOUT_HOURS", "36"))
GEMINI_ALIGN_MIN = float(env("GEMINI_ALIGN_MIN", "0.6"))
GEMINI_PRICES = env("GEMINI_PRICES", "")
# The text model of the anecdotes' game questions (docs/spec/anecdote-voice-and-question.md).
GEMINI_TEXT_MODEL = env("GEMINI_TEXT_MODEL", "gemini-3.1-flash-lite")
# The text engine (docs/spec/anecdote-voice-and-question.md, «Motor de texto»): openai (any
# OpenAI-compatible endpoint, like OmniRoute), gemini or off. Worker only; the key is secret.
TEXT_AI_ENGINE = env("TEXT_AI_ENGINE", "gemini")
TEXT_AI_BASE_URL = env("TEXT_AI_BASE_URL", "")
TEXT_AI_API_KEY = env("TEXT_AI_API_KEY", "")
TEXT_AI_MODEL = env("TEXT_AI_MODEL", "")
TEXT_AI_REASONING_EFFORT = env("TEXT_AI_REASONING_EFFORT", "low")
TEXT_AI_TIMEOUT = float(env("TEXT_AI_TIMEOUT", "30"))
TEXT_AI_DAILY_MAX = int(env("TEXT_AI_DAILY_MAX", "200"))
# `person_sex_guess --apply` asks the text engine about the first names still undecided
# (people.md, «Sexo»): empty = off; only «gemini» (the paid engine) is accepted.
PERSON_SEX_AI = env("PERSON_SEX_AI", "")
# Rounded corners (docs/spec/rounded-corners.md): above these shares of the photo the
# lid left inside a crop is not filled and the scan goes to review.
CORNERS_MAX_AREA = float(env("CORNERS_MAX_AREA", "0.04"))
CORNERS_MAX_REGION = float(env("CORNERS_MAX_REGION", "0.025"))
# How often the worker answers the requests left by web («Sugerir con IA»).
TEXT_AI_POLL_SECONDS = int(env("TEXT_AI_POLL_SECONDS", "5"))
# Versions made outside (docs/spec/external-versions.md): images edited in an AI chat,
# uploaded by an administrator and aligned with the original. The web receives them in
# INCOMING_DIR/external (it can write there); the worker processes them.
EXTERNAL_VERSION_MAX_UPLOAD_MB = int(env("EXTERNAL_VERSION_MAX_UPLOAD_MB", "25"))
EXTERNAL_VERSION_MAX_PIXELS = int(env("EXTERNAL_VERSION_MAX_PIXELS", "40000000"))
EXTERNAL_VERSION_ALIGN_MIN = float(env("EXTERNAL_VERSION_ALIGN_MIN", "0.6"))
# Scanning with the phone (docs/spec/mobile-scan.md): largest side of the fused image, days
# the shots are kept, memory of one batch and the glare thresholds (HSV value, saturation).
MOBILE_SCAN_MAX_SIDE = int(env("MOBILE_SCAN_MAX_SIDE", "6000"))
MOBILE_SCAN_KEEP_SHOTS_DAYS = int(env("MOBILE_SCAN_KEEP_SHOTS_DAYS", "30"))
MOBILE_SCAN_MAX_MEMORY_MB = int(env("MOBILE_SCAN_MAX_MEMORY_MB", "1500"))
MOBILE_SCAN_GLARE_V = float(env("MOBILE_SCAN_GLARE_V", "0.90"))
MOBILE_SCAN_GLARE_S = float(env("MOBILE_SCAN_GLARE_S", "0.18"))
# The web receives the shots in incoming/mobile; the worker keeps them in scans/mobile.
MOBILE_INCOMING_DIR = INCOMING_DIR / "mobile"
MOBILE_SHOTS_DIR = DATA_DIR / "scans" / "mobile"
# Life dates (docs/spec/life-dates.md): optional apparent-age model to date photos, the
# birthday videos and how many days «Próximos cumpleaños» covers.
LIFE_DATES_AGE_MODEL = env_bool("LIFE_DATES_AGE_MODEL", True)
AGE_MODEL_PATH = Path(env("AGE_MODEL_PATH", str(REMOTE_MODELS_DIR / "age_buckets.onnx")))
VIDEO_BIRTHDAY_ENABLED = env_bool("VIDEO_BIRTHDAY_ENABLED", True)
BIRTHDAY_UPCOMING_DAYS = int(env("BIRTHDAY_UPCOMING_DAYS", "7"))
UPLOAD_MAX_FILES = int(env("UPLOAD_MAX_FILES", "20"))
DATA_UPLOAD_MAX_NUMBER_FILES = UPLOAD_MAX_FILES

# Identity suggestions (SFace). Suggestions only: identities are always voted.
SFACE_MODEL_PATH = Path(
    env("SFACE_MODEL_PATH", str(REMOTE_MODELS_DIR / "face_recognition_sface_2021dec.onnx"))
)
FACE_MATCH_THRESHOLD = float(env("FACE_MATCH_THRESHOLD", "0.363"))
# Deleted people stay in the bin this many days (docs/spec/delete-persons.md).
DELETED_PERSON_KEEP_DAYS = int(env("DELETED_PERSON_KEEP_DAYS", "30"))
# «Limpiar caras» (faces-cleanup): the photo's edit view suggests it from this many active
# faces with no person, not ignored (a crowd, a school performance).
FACES_CLEANUP_THRESHOLD = int(env("FACES_CLEANUP_THRESHOLD", "12"))
FACE_MATCH_STRONG = float(env("FACE_MATCH_STRONG", "0.5"))
# «Puede que aparezca en» (fix-face-candidates-quality.md): only faces that look like faces
# (detector score, size, sharpness, frontal eyes), the mean of a person's top-k references,
# and only for the best person by a margin. Tuned with `manage.py face_candidates_eval`.
FACE_CANDIDATE_THRESHOLD = float(env("FACE_CANDIDATE_THRESHOLD", "0.35"))
FACE_CANDIDATE_MARGIN = float(env("FACE_CANDIDATE_MARGIN", "0.05"))
FACE_CANDIDATE_MIN_SCORE = float(env("FACE_CANDIDATE_MIN_SCORE", "0.85"))
FACE_CANDIDATE_MIN_PX = int(env("FACE_CANDIDATE_MIN_PX", "40"))
# Empty: the value measured by `face_candidates_eval --write-sharpness` (none: no limit).
_min_sharpness = env("FACE_CANDIDATE_MIN_SHARPNESS", "")
FACE_CANDIDATE_MIN_SHARPNESS = float(_min_sharpness) if _min_sharpness else None
FACE_CANDIDATE_TOP_K = int(env("FACE_CANDIDATE_TOP_K", "5"))
# Drop a «face» above FACE_MATCH_THRESHOLD for this many people as junk; 0: off. Off by
# default: in a family everyone looks a little alike, and it dropped 46 % of the real
# faces on the NAS data (face_candidates_eval, 2026-12-17).
FACE_CANDIDATE_JUNK_PEOPLE = int(env("FACE_CANDIDATE_JUNK_PEOPLE", "0"))
# «¿De cuándo es esta foto?» (photo-date-estimate.md): the most alike dated faces of each
# person and the weight of each source in the mixture. Tune with `date_estimate_eval --grid`.
DATE_EST_TOP_K = int(env("DATE_EST_TOP_K", "5"))
DATE_EST_W_LOOK = float(env("DATE_EST_W_LOOK", "1.0"))
DATE_EST_W_AGE = float(env("DATE_EST_W_AGE", "0.5"))
DATE_EST_W_SCAN = float(env("DATE_EST_W_SCAN", "1.0"))
DATE_EST_W_PRINT = float(env("DATE_EST_W_PRINT", "0.3"))
DATE_EST_W_FIRST_SEEN = float(env("DATE_EST_W_FIRST_SEEN", "0.5"))
EMBEDDING_POLL_SECONDS = int(env("EMBEDDING_POLL_SECONDS", "60"))

# Event, year and location suggestions from similar photos (MobileNetV2 scene fingerprints,
# print features, same scan and same people). Suggestions only: values are always voted.
SCENE_MODEL_PATH = Path(env("SCENE_MODEL_PATH", str(REMOTE_MODELS_DIR / "mobilenetv2-7.onnx")))
# DINOv2-small (ONNX, onnxruntime): scene, background and clothing fingerprints for event
# matching (docs/spec/event-matching.md).
DINO_MODEL_PATH = Path(env("DINO_MODEL_PATH", str(REMOTE_MODELS_DIR / "scene_dinov2_small.onnx")))
# Face points for the face morphing of memory videos (MediaPipe Face Mesh, ONNX).
FACE_MESH_MODEL_PATH = Path(
    env("FACE_MESH_MODEL_PATH", str(REMOTE_MODELS_DIR / "face_landmarks.onnx"))
)
SCENE_MATCH_THRESHOLD = float(env("SCENE_MATCH_THRESHOLD", "0.5"))
SCENE_MATCH_STRONG = float(env("SCENE_MATCH_STRONG", "0.75"))
# «Puede que también sean de este evento»: years allowed around the event's own ones.
EVENT_CANDIDATE_YEAR_MARGIN = int(env("EVENT_CANDIDATE_YEAR_MARGIN", "0"))
# Colour mode of each photo (docs/spec/colorize.md): thresholds to calibrate with
# `classify_color --report`.
COLOR_GRAYSCALE_MAX_CHROMA = float(env("COLOR_GRAYSCALE_MAX_CHROMA", "6"))
COLOR_MONO_MAX_HUE_SPREAD = float(env("COLOR_MONO_MAX_HUE_SPREAD", "15"))
COLOR_SEPIA_HUE_MIN = float(env("COLOR_SEPIA_HUE_MIN", "30"))
COLOR_SEPIA_HUE_MAX = float(env("COLOR_SEPIA_HUE_MAX", "95"))
# Colorizing monochrome photos (docs/spec/colorize.md 3): default engine and its models.
COLORIZE_ENGINE = env("COLORIZE_ENGINE", "zhang2016")
COLORIZE_MODELS_DIR = Path(env("COLORIZE_MODELS_DIR", str(REMOTE_MODELS_DIR)))
COLORIZE_JOB_TIMEOUT_SECONDS = int(env("COLORIZE_JOB_TIMEOUT_SECONDS", "180"))
# More engines and resource control (docs/spec/colorize-engines.md).
COLORIZE_ENGINES = [
    name.strip()
    for name in env("COLORIZE_ENGINES", "zhang2016,ddcolor,zhang2017,deoldify,blend").split(",")
    if name.strip()
]
COLORIZE_MAX_SECONDS = int(env("COLORIZE_MAX_SECONDS", "180"))
COLORIZE_MAX_MEMORY_MB = int(env("COLORIZE_MAX_MEMORY_MB", "3000"))
COLORIZE_THREADS = int(env("COLORIZE_THREADS", "3"))
COLORIZE_DEOLDIFY_RENDER_FACTOR = int(env("COLORIZE_DEOLDIFY_RENDER_FACTOR", "35"))
COLORIZE_BLEND_WEIGHT = float(env("COLORIZE_BLEND_WEIGHT", "0.5"))
# Users are offered an engine only once it has been measured within the limits.
COLORIZE_REQUIRE_BENCHMARK = True
# Tagging several photos at once from the gallery (administrators).
BATCH_MAX_PHOTOS = int(env("BATCH_MAX_PHOTOS", "200"))
# Accepted events a photo may have at once (docs/spec/multiple-events.md).
PHOTO_MAX_EVENTS = max(1, int(env("PHOTO_MAX_EVENTS", "3")))

# Accounts
SUPERADMIN_USERNAME = env("SUPERADMIN_USERNAME", "admin")
SUPERADMIN_PASSWORD = env("SUPERADMIN_PASSWORD")
DEFAULT_USER_PASSWORD = env("DEFAULT_USER_PASSWORD")

# Voting defaults (can be overridden from the administration screen)
VOTE_MIN_APPROVALS = int(env("VOTE_MIN_APPROVALS", "2"))
VOTE_APPROVAL_RATIO = float(env("VOTE_APPROVAL_RATIO", "0.66"))

# Memory videos (docs/spec/videos.md). One job at a time, rendered by the worker with ffmpeg.
FFMPEG_PATH = env("FFMPEG_PATH", "ffmpeg")
FFPROBE_PATH = env("FFPROBE_PATH", "ffprobe")
VIDEO_POLL_SECONDS = int(env("VIDEO_POLL_SECONDS", "10"))
VIDEO_JOB_TIMEOUT_SECONDS = int(env("VIDEO_JOB_TIMEOUT_SECONDS", "900"))
VIDEO_MAX_DURATION_SECONDS = int(env("VIDEO_MAX_DURATION_SECONDS", "300"))
VIDEO_MAX_FRAMES = int(env("VIDEO_MAX_FRAMES", "60"))
# Person videos: minimum face height in photo pixels and maximum eye-nose asymmetry.
VIDEO_MIN_FACE_PX = int(env("VIDEO_MIN_FACE_PX", "80"))
VIDEO_MAX_YAW_RATIO = float(env("VIDEO_MAX_YAW_RATIO", "0.35"))
# How close faces are in person videos: distance between the eyes, as a share of the
# canvas width (0.28 = only the face, 0.18 = head and shoulders).
VIDEO_FACE_EYE_DISTANCE = float(env("VIDEO_FACE_EYE_DISTANCE", "0.18"))
# Videos made by hand: minimum photos (events, themes, «Todas sus fotos») and minimum
# years of faces («Paso de los años»). Automatic videos keep the stricter minimums below.
VIDEO_MANUAL_MIN_PHOTOS = int(env("VIDEO_MANUAL_MIN_PHOTOS", "2"))
VIDEO_MANUAL_MIN_YEARS = int(env("VIDEO_MANUAL_MIN_YEARS", "2"))
# Automatic event videos: minimum photos. pHash distance for two photos to be the same.
VIDEO_EVENT_MIN_PHOTOS = int(env("VIDEO_EVENT_MIN_PHOTOS", "8"))
VIDEO_DUPLICATE_HAMMING = int(env("VIDEO_DUPLICATE_HAMMING", "6"))
# Theme videos (an event type over the years), by chapters of a year or a decade.
# VIDEO_THEME_MIN_YEARS and the photos per chapter only apply to automatic ones.
VIDEO_THEME_MIN_YEARS = int(env("VIDEO_THEME_MIN_YEARS", "3"))
VIDEO_THEME_MIN_PER_CHAPTER = int(env("VIDEO_THEME_MIN_PER_CHAPTER", "1"))
VIDEO_THEME_MAX_PER_CHAPTER = int(env("VIDEO_THEME_MAX_PER_CHAPTER", "5"))
VIDEO_THEME_MAX_CHAPTERS = int(env("VIDEO_THEME_MAX_CHAPTERS", "30"))
# Music from Navidrome (Subsonic API, read only). Without NAVIDROME_URL videos have no music.
# Automatic videos (docs/spec/videos.md, 9): one at a time, at night, within a space limit.
VIDEO_AUTO_ENABLED = env_bool("VIDEO_AUTO_ENABLED", True)
VIDEO_AUTO_WINDOW = env("VIDEO_AUTO_WINDOW", "02:00-06:00")
VIDEO_AUTO_MAX_PER_NIGHT = int(env("VIDEO_AUTO_MAX_PER_NIGHT", "1"))
# Variety of the automatic videos (docs/spec/videos.md, 9): days before the same source gets
# another one, and how much it must have changed (new photos, or a share more).
VIDEO_AUTO_COOLDOWN_DAYS = int(env("VIDEO_AUTO_COOLDOWN_DAYS", "30"))
VIDEO_AUTO_MIN_NEW_PHOTOS = int(env("VIDEO_AUTO_MIN_NEW_PHOTOS", "5"))
VIDEO_AUTO_MIN_NEW_RATIO = float(env("VIDEO_AUTO_MIN_NEW_RATIO", "0.2"))
VIDEO_AUTO_PERSON_MIN_YEARS = int(env("VIDEO_AUTO_PERSON_MIN_YEARS", "5"))
VIDEO_AUTO_MAX_BYTES = int(env("VIDEO_AUTO_MAX_BYTES", str(2 * 1024**3)))
VIDEO_CLEANUP_FREE_RATIO = float(env("VIDEO_CLEANUP_FREE_RATIO", "0.10"))
VIDEO_AUTO_POLL_SECONDS = 300
# Anecdote videos (docs/spec/anecdote-videos.md): the riddle's pause, how many a night and
# the music tags tried in order.
ANECDOTE_VIDEO_PAUSE_SECONDS = int(env("ANECDOTE_VIDEO_PAUSE_SECONDS", "5"))
VIDEO_ANECDOTE_AUTO_PER_NIGHT = int(env("VIDEO_ANECDOTE_AUTO_PER_NIGHT", "3"))
# Anecdotes as a guessing game (docs/spec/anecdotes.md): off, they are stories to watch,
# nothing hidden, with a title and «story» videos. Read only through anecdotes.game_enabled().
ANECDOTE_GAME = env_bool("ANECDOTE_GAME", False)
# How the protagonists' names are covered in the voice: «tone» (a soft tone) or «mute».
ANECDOTE_NAME_COVER = env("ANECDOTE_NAME_COVER", "tone").strip().lower()
if ANECDOTE_NAME_COVER not in ("tone", "mute"):
    ANECDOTE_NAME_COVER = "tone"
# The tones of an anecdote (docs/spec/anecdote-videos.md, 3.5): each one is a music tag of
# the same name, guessed by the text AI or chosen by hand, and picks the video's music.
ANECDOTE_MOODS = [
    mood.strip()
    for mood in env("ANECDOTE_MOODS", "Divertido,Emotivo,Nostálgico,Tierno,Aventura").split(",")
    if mood.strip()
]
# The fallback music tags when the tone has no songs, tried in order.
VIDEO_ANECDOTE_MUSIC_TAGS = [
    tag.strip() for tag in env("VIDEO_ANECDOTE_MUSIC_TAGS", "Anécdota").split(",") if tag.strip()
]
NAVIDROME_URL = env("NAVIDROME_URL", "").rstrip("/")
NAVIDROME_USER = env("NAVIDROME_USER", "")
NAVIDROME_PASSWORD = env("NAVIDROME_PASSWORD", "")
NAVIDROME_PLAYLIST = env("NAVIDROME_PLAYLIST", "PhotoTag")
NAVIDROME_PLAYLIST_SHAREABLE = env("NAVIDROME_PLAYLIST_SHAREABLE", "")
NAVIDROME_TIMEOUT_SECONDS = 10
# Downloading a video's song, connection and every read: the NAS disk may be waking up.
NAVIDROME_DOWNLOAD_TIMEOUT_SECONDS = int(env("NAVIDROME_DOWNLOAD_TIMEOUT_SECONDS", "60"))
NAVIDROME_CACHE_SECONDS = 600
NAVIDROME_MAX_SONG_MB = int(env("NAVIDROME_MAX_SONG_MB", "200"))
# Tagged music for the videos (docs/spec/music-tags.md): Jamendo importer and tag folders.
# The web searches Jamendo for the preview; the worker downloads to MUSIC_DIR.
JAMENDO_CLIENT_ID = env("JAMENDO_CLIENT_ID", "").strip()
JAMENDO_API_URL = "https://api.jamendo.com/v3.0"
JAMENDO_TIMEOUT_SECONDS = 20
MUSIC_DIR = DATA_DIR / "music"
MUSIC_IMPORT_MAX_BYTES = int(env("MUSIC_IMPORT_MAX_BYTES", str(5 * 1024**3)))
MUSIC_IMPORT_LICENSES = env_list("MUSIC_IMPORT_LICENSES", "cc0,by,by-sa,by-nc,by-nc-sa")
MUSIC_IMPORT_DELAY_SECONDS = float(env("MUSIC_IMPORT_DELAY_SECONDS", "2"))
MUSIC_LINK_POLL_MINUTES = 15
NAVIDROME_SCAN_WAIT_HOURS = int(env("NAVIDROME_SCAN_WAIT_HOURS", "24"))
VIDEO_PERSON_MUSIC_TAGS = env_list("VIDEO_PERSON_MUSIC_TAGS", "Emotivo")
# Roboto from the Debian package fonts-roboto; Pillow's default font is used if missing.
VIDEO_FONT_PATH = Path(
    env("VIDEO_FONT_PATH", "/usr/share/fonts/truetype/roboto/unhinted/RobotoTTF/Roboto-Regular.ttf")
)
VIDEO_FONT_BOLD_PATH = Path(
    env(
        "VIDEO_FONT_BOLD_PATH",
        "/usr/share/fonts/truetype/roboto/unhinted/RobotoTTF/Roboto-Bold.ttf",
    )
)

# Push notifications (Web Push / VAPID). Without keys the feature is disabled.
VAPID_PUBLIC_KEY = env("VAPID_PUBLIC_KEY", "")
VAPID_PRIVATE_KEY = env("VAPID_PRIVATE_KEY", "")
VAPID_SUBJECT = env("VAPID_SUBJECT", "mailto:admin@example.com")
# Anecdotes playable by a user needed to offer that quiz kind (docs/spec/anecdotes.md).
QUIZ_ANECDOTES_MIN = int(env("QUIZ_ANECDOTES_MIN", "10"))
# Days before an eye strip seen in a game can come back (docs/spec/quiz-eyes.md).
QUIZ_EYES_SEEN_DAYS = int(env("QUIZ_EYES_SEEN_DAYS", "60"))

# What's new in each release for the family (docs/spec/whats-new.md), in the repository.
WHATS_NEW_FILE = BASE_DIR / "phototag" / "whats_new.json"
# Which features are used and why not (docs/spec/feature-usage.md): the catalogue is in
# the repository; the detail is kept USAGE_DETAIL_DAYS, then only monthly totals.
FEATURES_FILE = BASE_DIR / "phototag" / "features.json"
USAGE_TRACKING = env_bool("USAGE_TRACKING", True)
USAGE_ASK = env_bool("USAGE_ASK", True)
USAGE_ASK_AFTER_DAYS = int(env("USAGE_ASK_AFTER_DAYS", "21"))
USAGE_ASK_INTERVAL_DAYS = int(env("USAGE_ASK_INTERVAL_DAYS", "7"))
USAGE_DETAIL_DAYS = int(env("USAGE_DETAIL_DAYS", "180"))
NOTIFY_POLL_MINUTES = int(env("NOTIFY_POLL_MINUTES", "10"))
# Validity of the signed URLs of notification images (docs/spec/rich-notifications.md).
NOTIFY_IMAGE_TTL_HOURS = int(env("NOTIFY_IMAGE_TTL_HOURS", "72"))
NOTIFY_MIN_INTERVAL_MINUTES = int(env("NOTIFY_MIN_INTERVAL_MINUTES", "60"))
NOTIFY_QUIET_HOURS = env("NOTIFY_QUIET_HOURS", "22-9")
# «Retos para subir de nivel»: at most one every N days, to collaborators idle for 2 days.
NOTIFY_CHALLENGE_DAYS = int(env("NOTIFY_CHALLENGE_DAYS", "3"))

# Backups
BACKUP_RETENTION_DAYS = int(env("BACKUP_RETENTION_DAYS", "14"))
BACKUP_HOUR = int(env("BACKUP_HOUR", "3"))
# Copy of each dump outside the NAS with rclone (docs/spec/remote-backup.md), worker only.
# The remote itself is configured with RCLONE_CONFIG_* variables, read by rclone. Nothing is
# uploaded until BACKUP_REMOTE_ENABLED is on (it can be configured and tested before).
BACKUP_REMOTE_ENABLED = env_bool("BACKUP_REMOTE_ENABLED", False)
BACKUP_REMOTE = env("BACKUP_REMOTE", "").strip()
BACKUP_REMOTE_KEEP = max(1, int(env("BACKUP_REMOTE_KEEP", "2")))
BACKUP_REMOTE_TIMEOUT_SECONDS = int(env("BACKUP_REMOTE_TIMEOUT_SECONDS", "600"))

# Archive in Google Drive (docs/spec/drive-storage.md). The worker reads the state of the
# mount from rclone's remote control (internal network only) and runs the checks with the
# rclone remotes of the RCLONE_CONFIG_* variables: STORAGE_REMOTE is the encrypted archive,
# STORAGE_ACCOUNT_REMOTE the Google account (for its space).
STORAGE_REMOTE = env("STORAGE_REMOTE", "gcrypt:archive").strip()
STORAGE_ACCOUNT_REMOTE = env("STORAGE_ACCOUNT_REMOTE", "gdrive:").strip()
STORAGE_RC_URL = env("STORAGE_RC_URL", "http://storage:5572").rstrip("/")
STORAGE_RC_USER = env("STORAGE_RC_USER", "")
STORAGE_RC_PASS = env("STORAGE_RC_PASS", "")
STORAGE_CACHE_MAX_SIZE = env("STORAGE_CACHE_MAX_SIZE", "25G")
STORAGE_CHECK_WEEKDAY = int(env("STORAGE_CHECK_WEEKDAY", "6"))  # 0 = Monday
DISK_WARN_PERCENT = int(env("DISK_WARN_PERCENT", "85"))
# Nightly copy to the USB disks, in clear. Without HOST_LOCAL_COPY_DIR it does nothing.
LOCAL_COPY_DIR = Path(env("LOCAL_COPY_DIR", str(DATA_DIR / "local-copy")))
LOCAL_COPY_ENABLED = bool(env("HOST_LOCAL_COPY_DIR", "").strip())
LOCAL_COPY_HOUR = int(env("LOCAL_COPY_HOUR", "4"))
LOCAL_COPY_TRASH_DAYS = int(env("LOCAL_COPY_TRASH_DAYS", "30"))
LOCAL_COPY_MAX_DELETE = int(env("LOCAL_COPY_MAX_DELETE", "200"))

# Logging: one structured key=value line per event on stdout.
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "structured": {
            "format": "ts=%(asctime)s level=%(levelname)s logger=%(name)s msg=%(message)s",
        },
    },
    "handlers": {
        "stdout": {"class": "logging.StreamHandler", "formatter": "structured"},
    },
    "root": {"handlers": ["stdout"], "level": env("LOG_LEVEL", "INFO")},
    "loggers": {
        "django": {"handlers": ["stdout"], "level": "INFO", "propagate": False},
        "apscheduler": {"handlers": ["stdout"], "level": "WARNING", "propagate": False},
    },
}
