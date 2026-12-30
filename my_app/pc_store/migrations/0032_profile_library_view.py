from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('pc_store', '0031_station_feedback')]

    operations = [
        migrations.AddField(
            model_name='profile',
            name='library_view',
            field=models.CharField(choices=[('covers', 'Обложки'), ('list', 'Список')], default='covers', max_length=6),
        ),
    ]
