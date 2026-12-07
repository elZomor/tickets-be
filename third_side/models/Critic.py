from django.db import models

from third_side.utils import upload_to_critic_photo


class Critic(models.Model):
    name = models.CharField(max_length=150)
    bio = models.TextField(null=True, blank=True)
    # The reader account behind a writer profile created on a submission.
    user = models.OneToOneField(
        'third_side.ThirdSideUser',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='third_side_critic',
    )
    photo = models.ImageField(upload_to=upload_to_critic_photo, null=True, blank=True)
    photo_url = models.CharField(max_length=300, blank=True, default='')
    # Localized maps {"ar": ..., "en": ...}; `name`/`bio` are the fallback.
    name_i18n = models.JSONField(default=dict, blank=True)
    bio_i18n = models.JSONField(default=dict, blank=True)
    # URL segment per locale (the writer's page lives at /<locale>/writers/<slug>).
    slug_i18n = models.JSONField(default=dict, blank=True)
    # Soft delete: gone from the API and the FE Admin, kept (and restorable)
    # in the Django admin. Only for a writer with no live articles.
    deleted_at = models.DateTimeField(null=True, blank=True)
    deleted_by = models.ForeignKey(
        'third_side.ThirdSideUser',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
    )
    main_category = models.ForeignKey(
        'third_side.Category',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='main_critics',
    )

    def __str__(self):
        return self.name
