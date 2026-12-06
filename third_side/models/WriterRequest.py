from django.db import models
from django.db.models import Q


class WriterRequestStatus(models.TextChoices):
    PENDING = 'pending', 'Pending'
    APPROVED = 'approved', 'Approved'
    REJECTED = 'rejected', 'Rejected'


class WriterRequest(models.Model):
    """A reader asking to join the writers. Only approved readers may submit
    articles (services/writers.py). A rejected reader may ask again, so a user
    can have several rows; at most one is pending."""

    user = models.ForeignKey(
        'third_side.ThirdSideUser',
        on_delete=models.CASCADE,
        related_name='writer_requests',
    )
    bio = models.TextField()
    # First major: a group and either one of its categories or free text.
    group = models.ForeignKey(
        'third_side.NavGroup',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
    )
    category = models.ForeignKey(
        'third_side.Category',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
    )
    other_major = models.CharField(max_length=120, blank=True, default='')
    status = models.CharField(
        max_length=10,
        choices=WriterRequestStatus.choices,
        default=WriterRequestStatus.PENDING,
    )
    review_note = models.TextField(blank=True, default='')
    reviewed_by = models.ForeignKey(
        'third_side.ThirdSideUser',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-id']
        constraints = [
            models.UniqueConstraint(
                fields=['user'],
                condition=Q(status='pending'),
                name='uniq_pending_writer_request',
            )
        ]

    def __str__(self):
        return f'{self.user_id} {self.status}'
