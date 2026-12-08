"""Joining the writers: a reader asks (WriterRequest), staff approve or reject.

Only approved writers may submit articles. Accounts that already write for the
site (a linked Critic, any staff group, superusers) count as approved without a
request.
"""

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from third_side.i18n import LOCALE_CHOICES, slugify_name
from third_side.models import Category, Critic, WriterRequest
from third_side.models.WriterRequest import WriterRequestStatus

NONE = 'none'

# The main categories a reader picks from when asking to join (and on the
# submit page). Fixed, not the BE nav groups: the FE duplicates this list as
# SUBMIT_GROUPS in app/[locale]/[category]/page.tsx. A member matches a
# Category by slug or English URL slug (live Literature has an Arabic slug).
WRITER_GROUPS = {
    'visual': {
        'label': {'ar': 'فنون مرئية', 'en': 'Visual Arts'},
        'members': ('theater', 'cinema'),
    },
    'written': {
        'label': {'ar': 'فنون كتابية', 'en': 'Written Arts'},
        'members': ('literature',),
    },
}


def group_categories(group):
    """Categories offered under a writer group (empty for an unknown one)."""
    members = WRITER_GROUPS.get(group, {}).get('members', ())
    if not members:
        return Category.objects.none()
    return Category.objects.filter(Q(slug__in=members) | Q(url_slug__en__in=members))


def latest_request(user):
    return (
        WriterRequest.objects.filter(user=user)
        .select_related('category')
        .order_by('-created_at', '-id')
        .first()
    )


def writer_status(user):
    """'approved' | 'pending' | 'rejected' | 'none' for a signed-in user."""
    if not getattr(user, 'is_authenticated', False):
        return NONE
    if user.is_superuser or user.groups.exists():
        return WriterRequestStatus.APPROVED.value
    critic = Critic.objects.filter(user=user).first()
    if critic and critic.deleted_at is None:
        return WriterRequestStatus.APPROVED.value
    request = latest_request(user)
    if critic and (request is None or request.created_at < critic.deleted_at):
        return NONE  # removed from the writers: may ask again
    return request.status if request else NONE


def writer_for(user):
    """The Critic profile a writer's articles are filed under."""
    critic = Critic.objects.filter(user=user).first()
    if critic:
        if critic.deleted_at is not None:  # back from a soft delete
            critic.deleted_at = None
            critic.deleted_by = None
            critic.save(update_fields=['deleted_at', 'deleted_by'])
        return critic
    name = user.display_name
    critic = Critic.objects.create(user=user, name=name)
    base = slugify_name(name) or 'writer'
    critic.name_i18n = {code: name for code, _ in LOCALE_CHOICES}
    critic.slug_i18n = {code: f'{base}-{critic.pk}' for code, _ in LOCALE_CHOICES}
    critic.save(update_fields=['name_i18n', 'slug_i18n'])
    return critic


def _review(request, reviewer, status, note):
    request.status = status
    request.review_note = (note or '').strip()
    request.reviewed_by = reviewer
    request.reviewed_at = timezone.now()
    request.save(update_fields=['status', 'review_note', 'reviewed_by', 'reviewed_at'])
    from third_side import tasks
    from third_side.services.notify import enqueue

    enqueue(tasks.notify_writer_request, request.pk, str(status))


def approve(request, reviewer, note=''):
    """Approve: the reader gets a writer profile and may submit articles."""
    with transaction.atomic():
        _review(request, reviewer, WriterRequestStatus.APPROVED, note)
        critic = writer_for(request.user)
        fields = []
        if not critic.bio:
            critic.bio = request.bio
            fields.append('bio')
        if not critic.bio_i18n:
            critic.bio_i18n = {code: request.bio for code, _ in LOCALE_CHOICES}
            fields.append('bio_i18n')
        if request.category_id and not critic.main_category_id:
            critic.main_category_id = request.category_id
            fields.append('main_category')
        if fields:
            critic.save(update_fields=fields)
    return request


def reject(request, reviewer, note=''):
    _review(request, reviewer, WriterRequestStatus.REJECTED, note)
    return request
