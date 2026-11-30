from django.db import migrations

# The Lab is a section like Events: a Category row so it shows under
# FE Admin > Sections. Its page is built in the FE (matched by the url_slug
# segment, same as LAB_SEGMENT in services/lab.py), not from category articles.
URL_SLUG = {'ar': 'مختبر-الضلع', 'en': 'lab'}
NAME_I18N = {'ar': 'مختبر الضلع', 'en': 'Third Side Lab'}


def seed(apps, schema_editor):
    Category = apps.get_model('third_side', 'Category')
    if Category.objects.filter(slug='lab').exists():
        return
    festivals = Category.objects.filter(slug='festivals').first()
    if festivals:
        order = festivals.order + 1
    else:
        last = Category.objects.order_by('-order').first()
        order = (last.order + 1) if last else 0
    Category.objects.create(
        name='Third Side Lab',
        slug='lab',
        order=order,
        show_in_nav=True,
        url_slug=URL_SLUG,
        name_i18n=NAME_I18N,
    )


def unseed(apps, schema_editor):
    apps.get_model('third_side', 'Category').objects.filter(slug='lab').delete()


class Migration(migrations.Migration):
    dependencies = [
        ('third_side', '0041_category_intro'),
    ]

    operations = [
        migrations.RunPython(seed, unseed),
    ]
