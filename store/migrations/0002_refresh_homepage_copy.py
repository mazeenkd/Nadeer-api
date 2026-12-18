from django.db import migrations, models


def refresh_copy(apps, schema_editor):
    settings = apps.get_model("store", "SiteSettings")
    database = schema_editor.connection.alias
    settings.objects.using(database).filter(
        hero_title="أصالة تليق بك"
    ).update(hero_title="نضارة تليق بك")
    settings.objects.using(database).filter(
        hero_subtitle="قشابيات جزائرية بلمسة عصرية"
    ).update(hero_subtitle="قشابيات بلمسة عصرية")


class Migration(migrations.Migration):
    dependencies = [("store", "0001_initial")]

    operations = [
        migrations.AlterField(
            model_name="sitesettings",
            name="hero_title",
            field=models.CharField(default="نضارة تليق بك", max_length=90),
        ),
        migrations.AlterField(
            model_name="sitesettings",
            name="hero_subtitle",
            field=models.CharField(default="قشابيات بلمسة عصرية", max_length=150),
        ),
        migrations.RunPython(refresh_copy, reverse_code=migrations.RunPython.noop),
    ]
