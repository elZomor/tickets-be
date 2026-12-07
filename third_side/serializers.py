from django.db import transaction
from django.utils import timezone
from rest_framework import serializers

from third_side.i18n import (
    LOCALES,
    RETIRED_LOCALES,
    slug_from_title,
    slugify_name,
    unique_slug,
)
from third_side.models.FestivalPost import (
    IMAGE_TYPES,
    VIDEO_TYPES,
    FestivalPostType,
)
from third_side.services.festivals import shown_translation
from third_side.services.media_urls import file_url, to_key, to_url
from third_side.services.translations import sync_translations

from third_side.models import (
    ActivityLog,
    Article,
    Category,
    Comment,
    Critic,
    FestivalPost,
    FestivalPostMedia,
    Rating,
    ModerationAction,
    Report,
    Tag,
    ThirdSideUser,
)
from third_side.models.Article import ArticleStatus
from third_side.models.ModerationAction import STRIKE_ACTIONS
from third_side.models.Report import ReportReason


MAX_CRITIC_BIO_CHARS = 4000


class CriticWriteSerializer(serializers.ModelSerializer):
    """A writer as the admin edits it (also GET critics/<id>/doc).

    `name_i18n` / `bio_i18n` are {ar, en} maps; `name` is the fallback, set from
    them. `photo_url` comes from POST media and is stored by key; it replaces
    an uploaded `photo` file. URL segments (`slug_i18n`) follow the names, by
    the frontend's writerSlug rule.
    """

    name = serializers.CharField(read_only=True)
    photo_url = serializers.CharField(required=False, allow_blank=True)
    main_category = serializers.SlugRelatedField(
        slug_field='slug',
        queryset=Category.objects.all(),
        allow_null=True,
        required=False,
    )
    slug_i18n = serializers.JSONField(read_only=True)
    account = serializers.SerializerMethodField()
    article_count = serializers.SerializerMethodField()

    class Meta:
        model = Critic
        fields = [
            'id',
            'name',
            'name_i18n',
            'bio_i18n',
            'slug_i18n',
            'photo_url',
            'main_category',
            'account',
            'article_count',
        ]

    def validate_name_i18n(self, value):
        cleaned = _clean_text_map(value, 'name_i18n')
        if not cleaned:
            raise serializers.ValidationError('A name is required.')
        for text in cleaned.values():
            if len(text) > Critic._meta.get_field('name').max_length:
                raise serializers.ValidationError('This name is too long.')
        return cleaned

    def validate_bio_i18n(self, value):
        cleaned = _clean_text_map(value, 'bio_i18n')
        if any(len(text) > MAX_CRITIC_BIO_CHARS for text in cleaned.values()):
            raise serializers.ValidationError(
                f'Ensure each bio has no more than {MAX_CRITIC_BIO_CHARS} characters.'
            )
        return cleaned

    def validate_photo_url(self, value):
        key = to_key(value.strip())
        limit = Critic._meta.get_field('photo_url').max_length
        if len(key) > limit:
            raise serializers.ValidationError(
                f'Ensure this field has no more than {limit} characters.'
            )
        return key

    def validate(self, attrs):
        names = attrs.get('name_i18n')
        if names:
            attrs['name'] = next(
                names[code] for code in ('en', *LOCALES) if names.get(code)
            )
        elif self.instance is None:
            raise serializers.ValidationError({'name_i18n': 'A name is required.'})
        return attrs

    def _save(self, critic, validated_data):
        if 'photo_url' in validated_data:
            critic.photo = None  # the picked image wins over an uploaded file
        for field, value in validated_data.items():
            setattr(critic, field, value)
        critic.save()
        if 'name_i18n' in validated_data:
            critic.slug_i18n = _critic_slugs(critic)
            critic.save(update_fields=['slug_i18n'])
        return critic

    def create(self, validated_data):
        return self._save(Critic(), validated_data)

    def update(self, instance, validated_data):
        return self._save(instance, validated_data)

    def get_account(self, obj):
        if not obj.user_id:
            return None
        return {'email': obj.user.email, 'name': obj.user.display_name}

    def get_article_count(self, obj) -> int:
        return obj.articles.filter(deleted_at__isnull=True).count()

    def to_representation(self, instance):
        data = super().to_representation(instance)
        request = self.context.get('request')
        if instance.photo:
            data['photo_url'] = file_url(instance.photo.name, request)
        else:
            data['photo_url'] = to_url(instance.photo_url, request) or ''
        return data


def _critic_slugs(critic):
    """{locale: segment} from the names; another writer's segment gets -<id>."""
    taken = set()
    for slugs in Critic.objects.exclude(pk=critic.pk).values_list(
        'slug_i18n', flat=True
    ):
        taken.update((slugs or {}).values())
    slugs = {}
    for code in LOCALES:
        name = critic.name_i18n.get(code) or critic.name
        base = slugify_name(name) or 'writer'
        slugs[code] = base if base not in taken else f'{base}-{critic.pk}'
    return slugs


class ArticleSerializer(serializers.ModelSerializer):
    """Editor writes. `doc` carries the per-language text in the shape the admin
    editor produces ({title, slug, content, isOriginalLanguage, aiGenerated}, each
    keyed by locale); it is upserted into ArticleTranslation, and the article's own
    title/slug follow its original language."""

    category_name = serializers.SerializerMethodField()
    critic_name = serializers.SerializerMethodField()
    editor = serializers.PrimaryKeyRelatedField(
        queryset=ThirdSideUser.objects.with_perm('review_article'),
        allow_null=True,
        required=False,
    )
    critic = serializers.PrimaryKeyRelatedField(
        queryset=Critic.objects.filter(deleted_at__isnull=True)
    )
    editor_name = serializers.SerializerMethodField()
    created_by = serializers.PrimaryKeyRelatedField(read_only=True)
    doc = serializers.DictField(write_only=True, required=False)
    tags = serializers.SlugRelatedField(
        many=True, slug_field='slug', queryset=Tag.objects.all(), required=False
    )

    class Meta:
        model = Article
        fields = [
            'id',
            'title',
            'slug',
            'category',
            'category_name',
            'critic',
            'critic_name',
            'editor',
            'editor_name',
            'cover_url',
            'content',
            'status',
            'published_at',
            'created_by',
            'is_hidden',
            'noindex',
            'canonical_url',
            'tags',
            'share_count',
            'doc',
        ]
        extra_kwargs = {'title': {'required': False}, 'slug': {'required': False}}

    def validate(self, attrs):
        doc = attrs.get('doc')
        if doc is not None:
            titles = doc.get('title') or {}
            # The slug follows the title; whatever the client sent is ignored.
            slugs = {lang: slug_from_title(titles.get(lang)) for lang in LOCALES}
            doc['slug'] = slugs
            ready = [lang for lang in LOCALES if titles.get(lang) and slugs[lang]]
            if not ready:
                raise serializers.ValidationError(
                    {'doc': 'At least one language needs a title with letters in it.'}
                )
            ticks = doc.get('isOriginalLanguage') or {}
            original = next((lang for lang in ready if ticks.get(lang)), ready[0])
            attrs.setdefault('title', titles[original])
            attrs.setdefault(
                'slug',
                unique_slug(
                    slugs[original],
                    lambda slug: Article.objects.filter(slug=slug)
                    .exclude(pk=getattr(self.instance, 'pk', None))
                    .exists(),
                ),
            )
        elif self.instance is None and not (attrs.get('title') and attrs.get('slug')):
            raise serializers.ValidationError('A title and a slug are required.')
        self._check_publishing(attrs)
        slug = attrs.get('slug')
        if (
            slug
            and Article.objects.filter(slug=slug)
            .exclude(pk=getattr(self.instance, 'pk', None))
            .exists()
        ):
            raise serializers.ValidationError({'slug': 'This slug is already used.'})
        return attrs

    def validate_cover_url(self, value):
        return to_key(value)

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data['cover_url'] = to_url(data['cover_url'], self.context.get('request'))
        return data

    def _check_publishing(self, attrs):
        """Publishing stamps the time; scheduling needs a future time."""
        current = self.instance
        state = attrs.get('status', current.status if current else None)
        when = attrs.get('published_at', current.published_at if current else None)
        if state == ArticleStatus.PUBLISHED and when is None:
            attrs['published_at'] = timezone.now()
        elif state == ArticleStatus.SCHEDULED:
            if when is None:
                raise serializers.ValidationError(
                    {'published_at': 'Choose when to publish.'}
                )
            was_scheduled = current and current.status == ArticleStatus.SCHEDULED
            moved = current is None or current.published_at != when
            if when <= timezone.now() and (moved or not was_scheduled):
                raise serializers.ValidationError(
                    {'published_at': 'The scheduled time must be in the future.'}
                )

    @transaction.atomic
    def create(self, validated_data):
        doc = validated_data.pop('doc', None)
        article = super().create(validated_data)
        if doc:
            sync_translations(article, doc)
        return article

    @transaction.atomic
    def update(self, instance, validated_data):
        doc = validated_data.pop('doc', None)
        article = super().update(instance, validated_data)
        if doc:
            sync_translations(article, doc)
        return article

    @staticmethod
    def get_category_name(obj):
        return obj.category.name if obj.category else None

    @staticmethod
    def get_critic_name(obj):
        return obj.critic.name if obj.critic else None

    @staticmethod
    def get_editor_name(obj):
        return obj.editor.display_name if obj.editor else None


class RatingSerializer(serializers.ModelSerializer):
    user = serializers.PrimaryKeyRelatedField(read_only=True)

    class Meta:
        model = Rating
        fields = ['id', 'user', 'article', 'value']


COMMENT_MAX_LENGTH = 2000


class CommentSerializer(serializers.ModelSerializer):
    user = serializers.PrimaryKeyRelatedField(read_only=True)
    author_name = serializers.SerializerMethodField()
    likes_count = serializers.SerializerMethodField()
    liked_by_me = serializers.SerializerMethodField()

    class Meta:
        model = Comment
        fields = [
            'id',
            'user',
            'author_name',
            'article',
            'text',
            'created_at',
            'is_hidden',
            'likes_count',
            'liked_by_me',
        ]
        read_only_fields = ['created_at', 'is_hidden']

    def validate_text(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError('Comment cannot be empty')
        if len(value) > COMMENT_MAX_LENGTH:
            raise serializers.ValidationError(
                f'Comment is limited to {COMMENT_MAX_LENGTH} characters'
            )
        return value

    @staticmethod
    def get_author_name(obj) -> str:
        return obj.user.display_name

    @staticmethod
    def get_likes_count(obj) -> int:
        annotated = getattr(obj, 'likes_total', None)
        return annotated if annotated is not None else obj.likes.count()

    def get_liked_by_me(self, obj) -> bool:
        request = self.context.get('request')
        user = getattr(request, 'user', None)
        if not user or not user.is_authenticated:
            return False
        liked = getattr(obj, 'liked_ids', None)
        if liked is not None:
            return obj.pk in liked
        return obj.likes.filter(user=user).exists()


class ReportSerializer(serializers.ModelSerializer):
    """What a reader sends and gets back; nothing about the target's author."""

    reporter = serializers.PrimaryKeyRelatedField(read_only=True)
    content_type = serializers.ChoiceField(
        choices=['article', 'comment'], write_only=True
    )
    reason = serializers.ChoiceField(
        choices=ReportReason.choices, required=False, allow_blank=True
    )
    note = serializers.CharField(
        required=False, allow_blank=True, allow_null=True, max_length=500
    )
    target_type = serializers.SerializerMethodField()

    class Meta:
        model = Report
        fields = [
            'id',
            'reporter',
            'content_type',
            'object_id',
            'target_type',
            'reason',
            'note',
            'created_at',
            'reviewed_by',
            'reviewed_at',
        ]
        read_only_fields = ['reviewed_by', 'reviewed_at']

    @staticmethod
    def get_target_type(obj):
        return obj.content_type.model


class ModerationActionSerializer(serializers.ModelSerializer):
    moderator_name = serializers.SerializerMethodField()

    class Meta:
        model = ModerationAction
        fields = ['id', 'action', 'note', 'email_sent', 'created_at', 'moderator_name']

    @staticmethod
    def get_moderator_name(obj):
        return obj.moderator.display_name if obj.moderator else ''


def report_target_author(report):
    """The account behind the reported article or comment, if it still exists."""
    target = report.target
    if target is None:
        return None
    return target.user if report.content_type.model == 'comment' else target.created_by


class ReportAdminSerializer(ReportSerializer):
    """Moderator view: the target, its author, the other reports and history."""

    reporter = serializers.SerializerMethodField()
    reviewed_by = serializers.SerializerMethodField()
    target_info = serializers.SerializerMethodField()
    author = serializers.SerializerMethodField()
    report_count = serializers.SerializerMethodField()
    reports = serializers.SerializerMethodField()
    author_history = serializers.SerializerMethodField()

    class Meta(ReportSerializer.Meta):
        fields = ReportSerializer.Meta.fields + [
            'target_info',
            'author',
            'report_count',
            'reports',
            'author_history',
        ]
        read_only_fields = fields

    @staticmethod
    def get_reporter(obj):
        return {'id': obj.reporter_id, 'name': obj.reporter.display_name}

    @staticmethod
    def get_reviewed_by(obj):
        return obj.reviewed_by.display_name if obj.reviewed_by else None

    @staticmethod
    def get_target_info(obj):
        target = obj.target
        if target is None:
            return {'exists': False}
        if obj.content_type.model == 'comment':
            article = target.article
            return {
                'exists': True,
                'is_hidden': target.is_hidden,
                'text': target.text[:500],
                'article_id': article.pk,
                'article_title': article.title,
                'article_slug': article.slug,
            }
        return {
            'exists': True,
            'is_hidden': target.is_hidden,
            'text': '',
            'article_id': target.pk,
            'article_title': target.title,
            'article_slug': target.slug,
        }

    @staticmethod
    def get_author(obj):
        author = report_target_author(obj)
        if author is None:
            return None
        return {
            'id': author.pk,
            'name': author.display_name,
            'email': author.email,
            'language': author.language,
            'is_active': author.is_active,
        }

    @staticmethod
    def _siblings(obj):
        return Report.objects.filter(
            content_type=obj.content_type, object_id=obj.object_id
        )

    def get_report_count(self, obj):
        return self._siblings(obj).count()

    def get_reports(self, obj):
        # Only the detail view lists them; the table needs the count.
        if not self.context.get('detail'):
            return []
        return [
            {
                'id': r.pk,
                'reporter': r.reporter.display_name,
                'reason': r.reason,
                'note': r.note or '',
                'created_at': r.created_at,
                'reviewed_at': r.reviewed_at,
            }
            for r in self._siblings(obj).select_related('reporter')
        ]

    def get_author_history(self, obj):
        if not self.context.get('detail'):
            return {'strikes': 0, 'actions': []}
        author = report_target_author(obj)
        if author is None:
            return {'strikes': 0, 'actions': []}
        actions = ModerationAction.objects.filter(author=author).select_related(
            'moderator'
        )
        return {
            'strikes': actions.filter(action__in=STRIKE_ACTIONS).count(),
            'actions': ModerationActionSerializer(actions[:10], many=True).data,
        }


class ProfileUpdateSerializer(serializers.ModelSerializer):
    """PATCH /profile/me: the reader's own details, all optional."""

    name = serializers.CharField(min_length=2, max_length=150, required=False)
    bio = serializers.CharField(max_length=500, allow_blank=True, required=False)
    date_of_birth = serializers.DateField(allow_null=True, required=False)

    class Meta:
        model = ThirdSideUser
        fields = [
            'name',
            'date_of_birth',
            'gender',
            'governorate',
            'bio',
            'newsletter_opt_in',
        ]

    def validate_name(self, value):
        return value.strip()

    def validate_bio(self, value):
        return value.strip()

    def validate_date_of_birth(self, value):
        if value is None:
            return value
        today = timezone.localdate()
        age = (
            today.year
            - value.year
            - ((today.month, today.day) < (value.month, value.day))
        )
        if age < 13 or age > 120:
            raise serializers.ValidationError('Enter a valid date of birth')
        return value


class ProfileSerializer(serializers.ModelSerializer):
    """The signed-in reader: GET /profile/me."""

    name = serializers.SerializerMethodField()
    avatar = serializers.SerializerMethodField()
    groups = serializers.SlugRelatedField(many=True, slug_field='name', read_only=True)
    permissions = serializers.SerializerMethodField()
    writer_status = serializers.SerializerMethodField()

    class Meta:
        model = ThirdSideUser
        fields = [
            'id',
            'name',
            'email',
            'avatar',
            'groups',
            'permissions',
            'email_verified',
            'language',
            'date_of_birth',
            'gender',
            'governorate',
            'bio',
            'newsletter_opt_in',
            'writer_status',
        ]
        read_only_fields = fields

    @staticmethod
    def get_writer_status(obj) -> str:
        from third_side.services.writers import writer_status

        return writer_status(obj)

    @staticmethod
    def get_permissions(obj) -> list[str]:
        return obj.permission_codenames()

    @staticmethod
    def get_name(obj) -> str:
        return obj.display_name

    def get_avatar(self, obj) -> str | None:
        if not obj.avatar:
            return None
        return file_url(obj.avatar.name, self.context.get('request'))


def _clean_text_map(value, field):
    """{locale: text} with only the known locales and non-empty strings."""
    if value in (None, ''):
        return {}
    if not isinstance(value, dict):
        raise serializers.ValidationError({field: 'Expected {locale: text}.'})
    cleaned = {}
    for locale, text in value.items():
        if locale in RETIRED_LOCALES:
            continue
        if locale not in LOCALES:
            raise serializers.ValidationError({field: f'Unknown language "{locale}".'})
        if not isinstance(text, str):
            raise serializers.ValidationError({field: 'Texts must be strings.'})
        if text.strip():
            cleaned[locale] = text.strip()
    return cleaned


class FestivalPostMediaWriteSerializer(serializers.ModelSerializer):
    """One image of an image post; `image_url` comes from POST /media."""

    class Meta:
        model = FestivalPostMedia
        fields = ['image_url', 'alt_i18n', 'order']
        extra_kwargs = {'order': {'required': False}}

    def to_representation(self, instance):
        data = super().to_representation(instance)
        request = self.context.get('request')
        # Images uploaded through the Django admin have a file, not a URL.
        if not data['image_url'] and instance.image:
            data['image_url'] = instance.image.name
        data['image_url'] = to_url(data['image_url'], request)
        return data

    def validate_image_url(self, value):
        return to_key(value)

    def validate_alt_i18n(self, value):
        return _clean_text_map(value, 'alt_i18n')


class FestivalPostWriteSerializer(serializers.ModelSerializer):
    """Editor writes (and the editor's read via /festival-posts/<id>/doc).

    Only the fields that apply to the post's `type` are kept: switching type
    clears the rest, so a post never carries stale data.
    """

    media = FestivalPostMediaWriteSerializer(many=True, required=False)
    article_title = serializers.SerializerMethodField()

    class Meta:
        model = FestivalPost
        fields = [
            'id',
            'festival',
            'type',
            'published_at',
            'is_published',
            'original_language',
            'title_i18n',
            'body_i18n',
            'caption_i18n',
            'article',
            'article_title',
            'video_kind',
            'video_url',
            'poster_url',
            'media',
        ]

    def validate_poster_url(self, value):
        return to_key(value)

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data['poster_url'] = to_url(data['poster_url'], self.context.get('request'))
        return data

    def get_article_title(self, obj) -> str | None:
        if not obj.article_id:
            return None
        translation = shown_translation(obj.article, obj.original_language)
        return translation.title if translation else obj.article.title

    def _current(self, attrs, field, default=None):
        if field in attrs:
            return attrs[field]
        return getattr(self.instance, field, default) if self.instance else default

    def validate(self, attrs):
        kind = self._current(attrs, 'type')
        errors = {}
        for field in ('title_i18n', 'body_i18n', 'caption_i18n'):
            attrs[field] = _clean_text_map(self._current(attrs, field, {}), field)

        # Keep only what this type uses.
        if kind != FestivalPostType.TITLED_TEXT:
            attrs['title_i18n'] = {}
        if kind not in (FestivalPostType.TEXT, FestivalPostType.TITLED_TEXT):
            attrs['body_i18n'] = {}
        if kind not in (FestivalPostType.IMAGE_CAPTION, FestivalPostType.VIDEO_CAPTION):
            attrs['caption_i18n'] = {}
        if kind != FestivalPostType.ARTICLE:
            attrs['article'] = None
        if kind not in VIDEO_TYPES:
            attrs.update(video_kind='embed', video_url='', poster_url='')
        if kind not in IMAGE_TYPES:
            attrs['media'] = []

        if kind == FestivalPostType.TITLED_TEXT and not attrs['title_i18n']:
            errors['title_i18n'] = 'A titled text post needs a title.'
        if (
            kind in (FestivalPostType.TEXT, FestivalPostType.TITLED_TEXT)
            and not attrs['body_i18n']
        ):
            errors['body_i18n'] = 'A text post needs a body.'
        if kind in VIDEO_TYPES and not self._current(attrs, 'video_url', ''):
            errors['video_url'] = 'A video post needs a video URL.'
        if kind == FestivalPostType.ARTICLE and not attrs.get('article'):
            errors['article'] = 'An article post needs an article.'
        if kind in IMAGE_TYPES:
            media = attrs.get('media')
            if media is None and self.instance is not None:
                media = list(self.instance.media.all())
            if not media:
                errors['media'] = 'An image post needs at least one image.'
        if errors:
            raise serializers.ValidationError(errors)
        return attrs

    @staticmethod
    def _save_media(post, items):
        post.media.all().delete()
        FestivalPostMedia.objects.bulk_create(
            [
                FestivalPostMedia(
                    post=post,
                    image_url=item['image_url'],
                    alt_i18n=item.get('alt_i18n', {}),
                    order=item.get('order', index),
                )
                for index, item in enumerate(items)
            ]
        )

    @transaction.atomic
    def create(self, validated_data):
        media = validated_data.pop('media', [])
        post = super().create(validated_data)
        self._save_media(post, media)
        return post

    @transaction.atomic
    def update(self, instance, validated_data):
        media = validated_data.pop('media', None)
        post = super().update(instance, validated_data)
        if media is not None:
            self._save_media(post, media)
        return post


class ActivityLogListSerializer(serializers.ModelSerializer):
    """A row of the activity log; the values themselves are in the detail."""

    changed_fields = serializers.SerializerMethodField()

    class Meta:
        model = ActivityLog
        fields = [
            'id',
            'created_at',
            'actor',
            'actor_name',
            'actor_email',
            'action',
            'object_type',
            'object_id',
            'object_repr',
            'changed_fields',
        ]

    def get_changed_fields(self, obj) -> list:
        return list(obj.changes)


class ActivityLogDetailSerializer(ActivityLogListSerializer):
    class Meta(ActivityLogListSerializer.Meta):
        fields = ActivityLogListSerializer.Meta.fields + ['changes', 'ip_address']


class TagWriteSerializer(serializers.ModelSerializer):
    """A new tag from the editor: only its names; the slugs follow from them.

    `name` is {ar, en, ro}; at least one is needed and a missing language
    reuses the first given one. The tag's slug comes from the English name
    (which is the Arabic one when no English was given).
    """

    class Meta:
        model = Tag
        fields = ['slug', 'name', 'url_slug']
        read_only_fields = ['slug', 'url_slug']

    def validate_name(self, value):
        if not isinstance(value, dict) or not set(value) <= set(LOCALES):
            raise serializers.ValidationError(
                'Give the name per language: ' + ', '.join(LOCALES) + '.'
            )
        names = {
            lang: str(value[lang]).strip()
            for lang in LOCALES
            if str(value.get(lang) or '').strip()
        }
        if not names:
            raise serializers.ValidationError(
                'A tag needs a name in at least one language.'
            )
        first = next(names[lang] for lang in LOCALES if lang in names)
        return {lang: names.get(lang, first) for lang in LOCALES}

    def create(self, validated_data):
        names = validated_data['name']
        slug = slug_from_title(names['en'])
        if not slug:
            raise serializers.ValidationError({'name': 'A tag name needs letters.'})
        if Tag.objects.filter(slug=slug).exists():
            raise serializers.ValidationError(
                {'name': 'A tag with this name already exists.'}
            )
        return Tag.objects.create(
            slug=slug,
            name=names,
            url_slug={lang: slug_from_title(names[lang]) or slug for lang in LOCALES},
        )
