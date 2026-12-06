"""Join the writers: readers ask (writer-request), staff decide (writer-requests).

See services/writers.py for who counts as an approved writer.
"""

from django.db import IntegrityError, transaction
from django.db.models import Count, F, Q
from rest_framework import mixins, serializers, status
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.viewsets import GenericViewSet

from third_side.auth import ThirdSideJWTAuthentication
from third_side.i18n import clean_locale, localize
from third_side.models import Category, NavGroup, WriterRequest
from third_side.models.WriterRequest import WriterRequestStatus
from third_side.permissions import EmailVerified, RequirePerm, model_perms
from third_side.services import writers
from third_side.services.media_urls import file_url

MIN_BIO = 40
MAX_BIO = 2000


class WriterRequestCreateSerializer(serializers.Serializer):
    bio = serializers.CharField(min_length=MIN_BIO, max_length=MAX_BIO)
    group_slug = serializers.SlugField(allow_unicode=True)
    # One of the group's categories, or free text when it is not listed.
    category_slug = serializers.SlugField(
        allow_unicode=True, required=False, allow_null=True, allow_blank=True
    )
    other_major = serializers.CharField(
        max_length=120, required=False, allow_blank=True, default=''
    )

    def validate_bio(self, value):
        value = value.strip()
        if len(value) < MIN_BIO:
            raise serializers.ValidationError(
                f'Write at least {MIN_BIO} characters about yourself'
            )
        return value

    def validate(self, data):
        group = NavGroup.objects.filter(slug=data['group_slug']).first()
        if group is None:
            raise serializers.ValidationError({'group_slug': 'Unknown group'})
        category_slug = data.get('category_slug') or ''
        other = (data.get('other_major') or '').strip()
        if bool(category_slug) == bool(other):
            raise serializers.ValidationError(
                {'category_slug': 'Pick a category or describe your major'}
            )
        category = None
        if category_slug:
            category = Category.objects.filter(slug=category_slug, group=group).first()
            if category is None:
                raise serializers.ValidationError({'category_slug': 'Unknown category'})
        return {
            'bio': data['bio'],
            'group': group,
            'category': category,
            'other_major': other,
        }


def _lang(request):
    return clean_locale(request.query_params.get('lang') if request else None)


class WriterRequestSerializer(serializers.ModelSerializer):
    """The reader's own request."""

    group_slug = serializers.CharField(source='group.slug', default=None)
    group_name = serializers.SerializerMethodField()
    category_slug = serializers.CharField(source='category.slug', default=None)
    category_name = serializers.SerializerMethodField()

    class Meta:
        model = WriterRequest
        fields = [
            'id',
            'bio',
            'group_slug',
            'group_name',
            'category_slug',
            'category_name',
            'other_major',
            'status',
            'review_note',
            'created_at',
            'reviewed_at',
        ]

    def get_group_name(self, obj) -> str:
        group = obj.group
        if group is None:
            return ''
        return localize(group.label, _lang(self.context.get('request')), group.slug)

    def get_category_name(self, obj) -> str:
        category = obj.category
        if category is None:
            return ''
        return localize(
            category.name_i18n, _lang(self.context.get('request')), category.name
        )


class WriterRequestAdminSerializer(WriterRequestSerializer):
    user = serializers.SerializerMethodField()
    reviewed_by_name = serializers.SerializerMethodField()
    previous = serializers.IntegerField(read_only=True, default=0)

    class Meta(WriterRequestSerializer.Meta):
        fields = WriterRequestSerializer.Meta.fields + [
            'user',
            'reviewed_by_name',
            'previous',
        ]

    def get_user(self, obj) -> dict:
        user = obj.user
        avatar = (
            file_url(user.avatar.name, self.context.get('request'))
            if user.avatar
            else None
        )
        return {
            'id': user.pk,
            'name': user.display_name,
            'email': user.email,
            'avatar': avatar,
            'joined': user.created_at,
        }

    def get_reviewed_by_name(self, obj) -> str:
        return obj.reviewed_by.display_name if obj.reviewed_by else ''


class MyWriterRequestView(APIView):
    """GET writer-request: {status, request} (latest request or null).
    POST writer-request {bio, group_slug, category_slug | other_major}."""

    authentication_classes = [ThirdSideJWTAuthentication]

    def get_permissions(self):
        if self.request.method == 'POST':
            return [IsAuthenticated(), EmailVerified()]
        return [IsAuthenticated()]

    @property
    def throttle_scope(self):
        return (
            'third_side_submit'
            if getattr(self.request, 'method', None) == 'POST'
            else 'third_side_read'
        )

    def _body(self, request):
        latest = writers.latest_request(request.user)
        return {
            'status': writers.writer_status(request.user),
            'request': (
                WriterRequestSerializer(latest, context={'request': request}).data
                if latest
                else None
            ),
        }

    def get(self, request):
        return Response(self._body(request))

    def post(self, request):
        current = writers.writer_status(request.user)
        if current in (WriterRequestStatus.APPROVED, WriterRequestStatus.PENDING):
            return Response(
                {'detail': 'You already have a request', 'code': f'already_{current}'},
                status=status.HTTP_409_CONFLICT,
            )
        serializer = WriterRequestCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            with transaction.atomic():
                WriterRequest.objects.create(
                    user=request.user, **serializer.validated_data
                )
        except IntegrityError:  # a pending one slipped in concurrently
            return Response(
                {'detail': 'You already have a request', 'code': 'already_pending'},
                status=status.HTTP_409_CONFLICT,
            )
        return Response(self._body(request), status=status.HTTP_201_CREATED)


class WriterRequestViewSet(
    mixins.ListModelMixin, mixins.RetrieveModelMixin, GenericViewSet
):
    """Staff: writer-requests (?status=&search=), {id}, {id}/history,
    POST {id}/approve|reject {note}."""

    authentication_classes = [ThirdSideJWTAuthentication]
    permission_classes = [IsAuthenticated, RequirePerm]
    required_perms = {
        **model_perms('writerrequest'),
        'history': 'view_writerrequest',
        'approve': 'change_writerrequest',
        'reject': 'change_writerrequest',
    }
    serializer_class = WriterRequestAdminSerializer
    throttle_scope = 'third_side_write'

    def get_queryset(self):
        queryset = (
            WriterRequest.objects.select_related(
                'user', 'group', 'category', 'reviewed_by'
            )
            .annotate(
                previous=Count(
                    'user__writer_requests',
                    filter=Q(user__writer_requests__created_at__lt=F('created_at')),
                )
            )
            .order_by('-created_at', '-id')
        )
        params = self.request.query_params
        if params.get('status') in WriterRequestStatus.values:
            queryset = queryset.filter(status=params['status'])
        search = (params.get('search') or '').strip()
        if search:
            queryset = queryset.filter(
                Q(user__name__icontains=search) | Q(user__email__icontains=search)
            )
        return queryset

    @action(detail=True, methods=['get'])
    def history(self, request, pk=None):
        row = self.get_object()
        rows = self.get_queryset().filter(user_id=row.user_id).exclude(pk=row.pk)
        return Response(self.get_serializer(rows, many=True).data)

    def _decide(self, request, decide):
        row = self.get_object()
        if row.status != WriterRequestStatus.PENDING:
            return Response(
                {'detail': 'This request was already reviewed'},
                status=status.HTTP_409_CONFLICT,
            )
        decide(row, request.user, request.data.get('note', ''))
        return Response(self.get_serializer(self.get_queryset().get(pk=row.pk)).data)

    @action(detail=True, methods=['post'])
    def approve(self, request, pk=None):
        return self._decide(request, writers.approve)

    @action(detail=True, methods=['post'])
    def reject(self, request, pk=None):
        return self._decide(request, writers.reject)
