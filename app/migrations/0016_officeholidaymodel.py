from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('app', '0015_customermodel_resigned_date_staffmodel_resigned_date'),
    ]

    operations = [
        migrations.CreateModel(
            name='OfficeHolidayModel',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('date', models.DateField(unique=True)),
                ('name', models.CharField(blank=True, default='', max_length=20)),
            ],
            options={
                'ordering': ['date'],
            },
        ),
    ]
