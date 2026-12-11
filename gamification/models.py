from django.conf import settings
from django.db import models
from django.utils import timezone


class ScoreEvent(models.Model):
    """Points earned by a collaborator for something that turned out right.

    Unique per (user, reason, reference): nothing scores twice. Revoking deletes the row.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="score_events"
    )
    reason = models.CharField(max_length=40, db_index=True)
    points = models.IntegerField()
    ref_type = models.CharField(max_length=40, blank=True)
    ref_id = models.CharField(max_length=40, blank=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "reason", "ref_type", "ref_id"], name="unique_score_event"
            )
        ]

    def __str__(self):
        return f"{self.user} {self.reason} {self.points:+d}"


class Achievement(models.Model):
    """A badge unlocked by a collaborator (recorded so it is announced only once)."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="achievements"
    )
    code = models.CharField(max_length=40)
    unlocked_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["unlocked_at", "id"]
        constraints = [models.UniqueConstraint(fields=["user", "code"], name="unique_achievement")]

    def __str__(self):
        return f"{self.user} {self.code}"


class QuizAttempt(models.Model):
    """One family quiz (spec section 5.14): 10 questions with 4 options.

    `questions` keeps, per question, what is shown (text, images, options) and the index of
    the right option, which never reaches the browser before answering. `scored` is decided
    when it starts (only the first quizzes of each type per day give points).

    `timings` keeps, per question, when it was first shown and how long the answer took
    (measured on the server). `points` are the quiz points earned by the answers, without
    the perfect-score bonus: 1 per right answer, or 3/2/1 by speed in timed kinds.
    """

    class Kind(models.TextChoices):
        FACES = "faces", "faces"
        NICKNAMES = "nicknames", "nicknames"
        DATES = "dates", "dates"
        KINSHIP = "kinship", "kinship"
        LOCATIONS = "locations", "locations"
        HIDDEN = "hidden", "hidden"
        EMOJIS = "emojis", "emojis"
        AGES = "ages", "ages"  # docs/spec/life-dates.md
        ANECDOTES = "anecdotes", "anecdotes"  # docs/spec/anecdotes.md
        EYES = "eyes", "eyes"  # docs/spec/quiz-eyes.md
        EYES_GROWN = "eyes_grown", "eyes_grown"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="quiz_attempts"
    )
    kind = models.CharField(max_length=20, choices=Kind.choices)
    questions = models.JSONField(default=list)
    # Option index chosen for each question (a list of them when matching emojis or eyes).
    answers = models.JSONField(default=list)
    correct = models.PositiveSmallIntegerField(default=0)
    timings = models.JSONField(default=list)  # [{"shown": iso datetime, "seconds": float}]
    points = models.PositiveSmallIntegerField(default=0)
    scored = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"{self.user} {self.kind} {self.correct}/{len(self.questions)}"

    @property
    def is_finished(self):
        return self.finished_at is not None


class Celebration(models.Model):
    """A full-screen celebration of a new level or badge (docs/spec/celebrations.md): shown
    once inside the app and accepted by the collaborator."""

    class Kind(models.TextChoices):
        LEVEL = "level", "level"
        ACHIEVEMENT = "achievement", "achievement"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="celebrations"
    )
    kind = models.CharField(max_length=12, choices=Kind.choices)
    level = models.PositiveSmallIntegerField(null=True, blank=True)
    code = models.CharField(max_length=40, blank=True)
    launch = models.BooleanField(default=False)  # the first of the new levels (up to 21)
    created_at = models.DateTimeField(default=timezone.now)
    seen_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["created_at", "pk"]
        indexes = [models.Index(fields=["user", "seen_at"], name="celebration_pending")]

    def __str__(self):
        return f"{self.user_id} {self.kind} {self.level or self.code}"


class NewLevelsAnnouncement(models.Model):
    """The one-off notice of the levels up to 21, sent once per collaborator."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+"
    )
    level = models.PositiveSmallIntegerField()
    sent_at = models.DateTimeField(default=timezone.now)

    def __str__(self):
        return f"{self.user_id} level {self.level}"
