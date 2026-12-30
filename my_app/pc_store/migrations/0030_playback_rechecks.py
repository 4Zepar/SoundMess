from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [('pc_store', '0029_library_pin_order')]

    operations = [
        migrations.CreateModel(
            name='PlaybackFailure',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('listener_key', models.CharField(max_length=64)),
                ('reason', models.CharField(max_length=12)),
                ('reported_at', models.DateTimeField(db_index=True)),
                ('track', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to='pc_store.track')),
            ],
            options={
                'constraints': [models.UniqueConstraint(
                    fields=('track', 'listener_key'), name='unique_playback_failure_listener',
                )],
            },
        ),
    ]
