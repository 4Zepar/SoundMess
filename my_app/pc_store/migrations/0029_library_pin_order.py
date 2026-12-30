from django.db import migrations, models


def preserve_pin_order(apps, schema_editor):
    pins = apps.get_model('pc_store', 'LibraryPin').objects.using(schema_editor.connection.alias)
    pins.update(position=models.F('pk'))


class Migration(migrations.Migration):
    dependencies = [('pc_store', '0028_library_pins')]
    operations = [
        migrations.AddField('librarypin', 'position', models.PositiveBigIntegerField(default=0)),
        migrations.RunPython(preserve_pin_order, migrations.RunPython.noop),
        migrations.AlterModelOptions('librarypin', {'ordering': ['-position', '-pk']}),
    ]
