import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('pc_store', '0030_playback_rechecks'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='RadioStationFeedback',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('station', models.CharField(max_length=64)),
                ('artist', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, to='pc_store.artist')),
                ('track', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, to='pc_store.track')),
                ('user', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to=settings.AUTH_USER_MODEL)),
            ],
            options={
                'constraints': [
                    models.CheckConstraint(
                        condition=models.Q(track__isnull=False, artist__isnull=True) | models.Q(track__isnull=True, artist__isnull=False),
                        name='radio_station_one_target',
                    ),
                    models.UniqueConstraint(fields=('user', 'station', 'track'), name='radio_station_unique_track'),
                    models.UniqueConstraint(fields=('user', 'station', 'artist'), name='radio_station_unique_artist'),
                ],
            },
        ),
    ]
