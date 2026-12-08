from django.contrib.auth.models import Group
from django.core.cache import cache
from django.test import override_settings
from rest_framework.test import APITestCase

from third_side.models import (
    Article,
    Category,
    Critic,
    Notification,
    ThirdSideUser,
    WriterRequest,
)
from third_side.services.roles import sync_roles

BIO = 'I write about cinema and theatre in Cairo, mostly film festivals.'
ARTICLE = {
    'category_slug': 'cinema',
    'title': 'My piece',
    'language': 'en',
    'content': 'x' * 120,
}


@override_settings(THIRD_SIDE_NOTIFY_EAGER=True)
class WriterRequestTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        sync_roles()
        # Writer groups are fixed (services/writers.WRITER_GROUPS), not
        # NavGroups: production has none.
        cls.cinema = Category.objects.create(name='Cinema', slug='cinema')
        Category.objects.create(name='Poetry', slug='poetry')
        # Live Literature has an Arabic slug; it matches by its English URL slug.
        cls.literature = Category.objects.create(
            name='Literature', slug='الأدب', url_slug={'en': 'literature'}
        )
        cls.reader = ThirdSideUser.objects.create_user(
            'r@example.com', 'pw-12345678', name='Mona', email_verified=True
        )
        cls.staff = ThirdSideUser.objects.create_user('s@example.com', 'pw-12345678')
        cls.staff.groups.add(Group.objects.get(name='Content Manager'))
        cls.writer = ThirdSideUser.objects.create_user('w@example.com', 'pw-12345678')
        cls.writer.groups.add(Group.objects.get(name='Writer'))

    def setUp(self):
        cache.clear()

    def ask(self, **kwargs):
        body = {'bio': BIO, 'group_slug': 'visual', 'category_slug': 'cinema'}
        body.update(kwargs)
        return self.client.post('/third_side/writer-request', body, format='json')

    def submit(self):
        return self.client.post('/third_side/submissions', ARTICLE, format='json')

    def test_new_reader_has_no_request_and_cannot_submit(self):
        self.client.force_authenticate(self.reader)
        data = self.client.get('/third_side/writer-request').data
        self.assertEqual(data, {'status': 'none', 'request': None})
        self.assertEqual(
            self.client.get('/third_side/profile/me').data['writer_status'], 'none'
        )
        response = self.submit()
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.data['code'], 'writer_not_approved')

    def test_request_with_category_then_pending_blocks_submit(self):
        self.client.force_authenticate(self.reader)
        response = self.ask()
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['status'], 'pending')
        self.assertEqual(response.data['request']['category_slug'], 'cinema')
        self.assertEqual(self.ask().status_code, 409)
        self.assertEqual(self.submit().status_code, 403)

    def test_request_with_other_major(self):
        self.client.force_authenticate(self.reader)
        response = self.ask(category_slug=None, other_major='Dance criticism')
        self.assertEqual(response.status_code, 201, response.data)
        row = WriterRequest.objects.get(user=self.reader)
        self.assertIsNone(row.category)
        self.assertEqual(row.other_major, 'Dance criticism')
        self.assertEqual(row.group, 'visual')

    def test_validation(self):
        self.client.force_authenticate(self.reader)
        for bad in (
            {'bio': 'short'},
            {'group_slug': 'nope'},
            {'category_slug': 'poetry'},  # not a writer-group category
            {'category_slug': 'الأدب'},  # written, not visual
            {'category_slug': None},  # neither category nor other
            {'other_major': 'Both'},  # both
        ):
            self.assertEqual(self.ask(**bad).status_code, 400, bad)
        self.assertFalse(WriterRequest.objects.exists())

    def test_request_matches_category_by_english_url_slug(self):
        self.client.force_authenticate(self.reader)
        response = self.client.post(
            '/third_side/writer-request?lang=ar',
            {'bio': BIO, 'group_slug': 'written', 'category_slug': 'الأدب'},
            format='json',
        )
        self.assertEqual(response.status_code, 201, response.data)
        body = response.data['request']
        self.assertEqual(body['group_slug'], 'written')
        self.assertEqual(body['group_name'], 'فنون كتابية')
        row = WriterRequest.objects.get(user=self.reader)
        self.assertEqual(row.category, self.literature)

    def test_unverified_cannot_ask(self):
        reader = ThirdSideUser.objects.create_user('u@example.com', 'pw-12345678')
        self.client.force_authenticate(reader)
        response = self.ask()
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.data['code'], 'email_not_verified')

    def test_approve_creates_writer_and_unlocks_submit(self):
        self.client.force_authenticate(self.reader)
        request_id = self.ask().data['request']['id']
        self.client.force_authenticate(self.staff)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                f'/third_side/writer-requests/{request_id}/approve', {}, format='json'
            )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['status'], 'approved')
        self.assertEqual(response.data['reviewed_by_name'], self.staff.display_name)
        critic = Critic.objects.get(user=self.reader)
        self.assertEqual(critic.main_category, self.cinema)
        self.assertEqual(critic.bio, BIO)
        note = Notification.objects.get(recipient=self.reader, type='writer_request')
        self.assertEqual(note.params['status'], 'approved')
        self.assertEqual(note.params['paths']['en'], '/en/join-writers')
        # Decided once only.
        again = self.client.post(f'/third_side/writer-requests/{request_id}/reject')
        self.assertEqual(again.status_code, 409)

        self.client.force_authenticate(self.reader)
        self.assertEqual(self.ask().status_code, 409)
        response = self.submit()
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(Article.objects.get().critic, critic)

    def test_reject_then_reapply(self):
        self.client.force_authenticate(self.reader)
        first = self.ask().data['request']['id']
        self.client.force_authenticate(self.staff)
        response = self.client.post(
            f'/third_side/writer-requests/{first}/reject',
            {'note': 'Send writing samples'},
            format='json',
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Critic.objects.filter(user=self.reader).exists())

        self.client.force_authenticate(self.reader)
        data = self.client.get('/third_side/writer-request').data
        self.assertEqual(data['status'], 'rejected')
        self.assertEqual(data['request']['review_note'], 'Send writing samples')
        self.assertEqual(self.submit().status_code, 403)
        second = self.ask(category_slug=None, other_major='Music')
        self.assertEqual(second.status_code, 201)
        self.assertEqual(second.data['status'], 'pending')

        self.client.force_authenticate(self.staff)
        rows = self.client.get('/third_side/writer-requests?status=pending').data
        self.assertEqual(
            [r['id'] for r in rows['results']], [second.data['request']['id']]
        )
        self.assertEqual(rows['results'][0]['previous'], 1)
        history = self.client.get(
            f"/third_side/writer-requests/{second.data['request']['id']}/history"
        ).data
        self.assertEqual([r['id'] for r in history], [first])

    def test_existing_writers_are_grandfathered(self):
        Critic.objects.create(name='Old', user=self.reader)
        self.client.force_authenticate(self.reader)
        self.assertEqual(
            self.client.get('/third_side/writer-request').data['status'], 'approved'
        )
        self.assertEqual(self.submit().status_code, 201)
        self.client.force_authenticate(self.writer)
        self.assertEqual(
            self.client.get('/third_side/profile/me').data['writer_status'], 'approved'
        )

    def test_staff_only(self):
        self.client.force_authenticate(self.reader)
        self.assertEqual(
            self.client.get('/third_side/writer-requests').status_code, 403
        )
        self.client.force_authenticate(self.writer)
        self.assertEqual(
            self.client.get('/third_side/writer-requests').status_code, 403
        )
        self.client.force_authenticate(self.staff)
        self.assertEqual(
            self.client.get('/third_side/writer-requests').status_code, 200
        )
