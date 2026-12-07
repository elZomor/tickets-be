from django.db import transaction
from django.db.models import Count, Q
from django.http import Http404
from django.utils import timezone
from rest_framework import mixins, status
from rest_framework.decorators import action
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.viewsets import GenericViewSet

from third_side.auth import ThirdSideJWTAuthentication
from third_side.views.audit_mixin import AuditedMixin
from third_side.models.ActivityLog import ActivityAction
from third_side.services import audit
from third_side.models import Critic
from third_side.models.Article import live_q
from third_side.permissions import RequirePerm, has_perm, model_perms
from third_side.read_serializers import CriticReadSerializer
from third_side.serializers import CriticWriteSerializer


class CriticViewSet(
    AuditedMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.CreateModelMixin,
    mixins.UpdateModelMixin,
    mixins.DestroyModelMixin,
    GenericViewSet,
):
    """Writers. Public reads are localized with ?lang=; their articles are
    GET /articles?critic=<id>."""

    authentication_classes = [ThirdSideJWTAuthentication]
    required_perms = model_perms('critic')

    def _is_public_read(self):
        # self.action is set after the authenticators are picked: use the route.
        if getattr(self.request, 'method', None) != 'GET':
            return False
        return getattr(self, 'action_map', {}).get('get') != 'doc'

    def get_serializer_class(self):
        if self._is_public_read():
            return CriticReadSerializer
        return CriticWriteSerializer

    def get_queryset(self):
        return (
            Critic.objects.filter(deleted_at__isnull=True)
            .select_related('main_category', 'user')
            .annotate(
                article_count=Count(
                    'articles',
                    filter=live_q('articles__') & Q(articles__is_hidden=False),
                )
            )
            .order_by('name', 'id')
        )

    def filter_queryset(self, queryset):
        # Reader accounts that submitted but have nothing published are not
        # public writers yet. The admin asks with ?staff=1 to pick any author.
        if self.action in ('list', 'by_slug') and not self._staff_listing():
            queryset = queryset.filter(Q(user__isnull=True) | Q(article_count__gt=0))
        return super().filter_queryset(queryset)

    def _staff_listing(self):
        """True for ?staff=1 from a signed-in user who writes or manages critics.

        Reads are anonymous, so the token is checked here, and a bad one just
        means the public list.
        """
        if self.action != 'list' or self.request.query_params.get('staff') != '1':
            return False
        try:
            auth = ThirdSideJWTAuthentication().authenticate(self.request)
        except AuthenticationFailed:
            return False
        user = auth[0] if auth else None
        return has_perm(user, 'view_critic') or has_perm(user, 'add_article')

    def get_authenticators(self):
        if self._is_public_read():
            return []
        return super().get_authenticators()

    def get_permissions(self):
        if self._is_public_read():
            return [AllowAny()]
        return [IsAuthenticated(), RequirePerm()]

    @action(detail=True, methods=['get'])
    def doc(self, request, pk=None):
        """One writer in the shape the admin form edits (every locale)."""
        return Response(self.get_serializer(self.get_object()).data)

    def destroy(self, request, *args, **kwargs):
        """Soft delete, for a writer whose articles are all deleted (or none).

        A linked reader stops being a writer; approving a new request restores
        the profile. The Django admin keeps and can restore it.
        """
        critic = self.get_object()
        if critic.articles.filter(deleted_at__isnull=True).exists():
            return Response(
                {'detail': 'This writer still has articles. Move them first.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        with transaction.atomic():
            before = audit.snapshot(critic)
            critic.deleted_at = timezone.now()
            critic.deleted_by = request.user
            critic.save(update_fields=['deleted_at', 'deleted_by'])
            audit.record(
                request,
                ActivityAction.DELETE,
                critic,
                before,
                {},
                pk=critic.pk,
                repr_=audit.object_repr(critic),
            )
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=False, methods=['get'], url_path=r'by-slug/(?P<slug>[^/]+)')
    def by_slug(self, request, slug=None):
        """A writer by their URL segment in ANY locale."""
        for critic in self.get_queryset():
            if slug in critic.slug_i18n.values():
                return Response(self.get_serializer(critic).data)
        raise Http404
