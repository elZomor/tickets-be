from django.core.cache import cache
from django.utils import timezone
from rest_framework.test import APITestCase

from third_side.models import (
    Article,
    Category,
    Critic,
    ThirdSideUser,
    WriterRequest,
)
from third_side.services import writers


class CriticAdminTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        cls.editor = ThirdSideUser.objects.create_user(
            'e@example.com', 'pw', is_superuser=True
        )
        cls.reader = ThirdSideUser.objects.create_user('r@example.com', 'pw')
        cls.category = Category.objects.create(
            name='Cinema', slug='cinema', name_i18n={'en': 'Cinema'}
        )

    def setUp(self):
        cache.clear()  # throttle counters live in the cache
        self.client.force_authenticate(self.editor)

    def test_create_with_both_languages(self):
        response = self.client.post(
            '/third_side/critics',
            {
                'name_i18n': {'ar': 'حاتم حافظ', 'en': 'Hatem Hafez'},
                'bio_i18n': {'ar': 'ناقد', 'en': ' Critic '},
                'main_category': 'cinema',
                'photo_url': '/mock/hatem.jpg',
            },
            format='json',
        )
        self.assertEqual(response.status_code, 201, response.data)
        critic = Critic.objects.get(pk=response.data['id'])
        self.assertEqual(critic.name, 'Hatem Hafez')
        self.assertEqual(critic.bio_i18n, {'ar': 'ناقد', 'en': 'Critic'})
        self.assertEqual(critic.slug_i18n, {'ar': 'حاتم-حافظ', 'en': 'hatem-hafez'})
        self.assertEqual(critic.main_category, self.category)
        self.assertIsNone(response.data['account'])
        self.assertEqual(response.data['article_count'], 0)

        # A writer made by the editors is public right away, in each language.
        self.client.force_authenticate(None)
        names = {
            c['id']: c['name']
            for c in self.client.get('/third_side/critics?lang=ar').data['results']
        }
        self.assertEqual(names[critic.pk], 'حاتم حافظ')
        found = self.client.get('/third_side/critics/by-slug/hatem-hafez?lang=en')
        self.assertEqual(found.data['bio'], 'Critic')
        self.assertEqual(found.data['photo'], '/mock/hatem.jpg')

    def test_name_is_required(self):
        response = self.client.post(
            '/third_side/critics', {'name_i18n': {'en': '  '}}, format='json'
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn('name_i18n', response.data)

    def test_doc_and_update(self):
        critic = Critic.objects.create(
            name='Old', name_i18n={'en': 'Old'}, slug_i18n={'en': 'old'}
        )
        doc = self.client.get(f'/third_side/critics/{critic.pk}/doc')
        self.assertEqual(doc.status_code, 200)
        self.assertEqual(doc.data['name_i18n'], {'en': 'Old'})

        response = self.client.patch(
            f'/third_side/critics/{critic.pk}',
            {'name_i18n': {'ar': 'جديد', 'en': 'New Name'}},
            format='json',
        )
        self.assertEqual(response.status_code, 200, response.data)
        critic.refresh_from_db()
        self.assertEqual(critic.name, 'New Name')
        self.assertEqual(critic.slug_i18n, {'ar': 'جديد', 'en': 'new-name'})

    def test_same_name_gets_a_distinct_slug(self):
        Critic.objects.create(
            name='Sara',
            name_i18n={'en': 'Sara'},
            slug_i18n={'en': 'sara', 'ar': 'sara'},
        )
        response = self.client.post(
            '/third_side/critics', {'name_i18n': {'en': 'Sara'}}, format='json'
        )
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(
            response.data['slug_i18n']['en'], f"sara-{response.data['id']}"
        )

    def test_writer_with_live_articles_cannot_be_deleted(self):
        critic = Critic.objects.create(name='Busy', name_i18n={'en': 'Busy'})
        article = Article.objects.create(
            title='A', slug='a', critic=critic, category=self.category
        )
        response = self.client.delete(f'/third_side/critics/{critic.pk}')
        self.assertEqual(response.status_code, 400)
        critic.refresh_from_db()
        self.assertIsNone(critic.deleted_at)

        # Once its articles are (soft) deleted, the writer can go too.
        self.assertEqual(
            self.client.delete(f'/third_side/articles/{article.pk}').status_code, 204
        )
        self.assertEqual(
            self.client.delete(f'/third_side/critics/{critic.pk}').status_code, 204
        )

    def test_delete_is_soft(self):
        critic = Critic.objects.create(
            name='Idle', name_i18n={'en': 'Idle'}, slug_i18n={'en': 'idle'}
        )
        response = self.client.delete(f'/third_side/critics/{critic.pk}')
        self.assertEqual(response.status_code, 204)
        critic.refresh_from_db()  # kept, for the Django admin
        self.assertIsNotNone(critic.deleted_at)
        self.assertEqual(critic.deleted_by, self.editor)
        self.assertEqual(
            self.client.get(f'/third_side/critics/{critic.pk}/doc').status_code, 404
        )
        staff = self.client.get('/third_side/critics?staff=1').data['results']
        self.assertNotIn(critic.pk, [c['id'] for c in staff])
        self.client.force_authenticate(None)
        self.assertEqual(
            self.client.get('/third_side/critics/by-slug/idle').status_code, 404
        )

    def test_deleted_writer_cannot_get_new_articles_or_follows(self):
        critic = Critic.objects.create(
            name='Gone', name_i18n={'en': 'Gone'}, deleted_at=timezone.now()
        )
        response = self.client.post(
            '/third_side/articles',
            {'category': self.category.pk, 'critic': critic.pk, 'status': 'DRAFT'},
            format='json',
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn('critic', response.data)
        self.client.force_authenticate(self.reader)
        response = self.client.put(f'/third_side/follows/critic/{critic.pk}')
        self.assertEqual(response.status_code, 404)

    def test_a_deleted_reader_writer_must_ask_again(self):
        critic = writers.writer_for(self.reader)
        self.assertEqual(writers.writer_status(self.reader), 'approved')
        self.client.delete(f'/third_side/critics/{critic.pk}')
        self.assertEqual(writers.writer_status(self.reader), 'none')
        # A new request, approved, brings the same profile back.
        request = WriterRequest.objects.create(
            user=self.reader, bio='b' * 50, other_major='Dance'
        )
        self.assertEqual(writers.writer_status(self.reader), 'pending')
        writers.approve(request, self.editor)
        critic.refresh_from_db()
        self.assertIsNone(critic.deleted_at)
        self.assertEqual(writers.writer_status(self.reader), 'approved')

    def test_readers_cannot_write_or_read_doc(self):
        critic = Critic.objects.create(name='X', name_i18n={'en': 'X'})
        self.client.force_authenticate(self.reader)
        self.assertEqual(
            self.client.get(f'/third_side/critics/{critic.pk}/doc').status_code, 403
        )
        response = self.client.post(
            '/third_side/critics', {'name_i18n': {'en': 'Y'}}, format='json'
        )
        self.assertEqual(response.status_code, 403)
