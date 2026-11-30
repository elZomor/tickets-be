from django.core.management.base import BaseCommand

from third_side.models import ArticleTranslation
from third_side.services.translations import lexical_excerpt


class Command(BaseCommand):
    help = (
        'Fill blank article excerpts from the start of the text. '
        'Dry run unless --apply is given.'
    )

    def add_arguments(self, parser):
        parser.add_argument('--apply', action='store_true', help='Write the changes.')

    def handle(self, *args, **options):
        changed = 0
        for row in ArticleTranslation.objects.filter(excerpt='').exclude(content=None):
            excerpt = lexical_excerpt(row.content)
            if not excerpt:
                continue
            changed += 1
            self.stdout.write(f'{row.article_id}/{row.locale}: {excerpt}')
            if options['apply']:
                ArticleTranslation.objects.filter(pk=row.pk).update(excerpt=excerpt)
        verb = 'Updated' if options['apply'] else 'Would update'
        self.stdout.write(f'{verb} {changed} translation(s).')
