from django.db import migrations, models


def renseigner_codes_classes(apps, schema_editor):
    """Attribue un code provisoire (CS<id>) aux classes sociales existantes."""
    ClasseSociale = apps.get_model('conseil_vente', 'ClasseSociale')
    for classe in ClasseSociale.objects.filter(code__isnull=True):
        classe.code = f'CS{classe.pk}'
        classe.save(update_fields=['code'])


def marquer_anciens_bons_imprimes(apps, schema_editor):
    """Avant la caisse, le vendeur imprimait lui-même : les anciens bons ne sont plus en attente."""
    ConseilEffectue = apps.get_model('conseil_vente', 'ConseilEffectue')
    ConseilEffectue.objects.update(statut='imprime')


def creer_groupe_caissiere(apps, schema_editor):
    Group = apps.get_model('auth', 'Group')
    Group.objects.get_or_create(name='Caissière')


class Migration(migrations.Migration):

    dependencies = [
        ('auth', '0012_alter_user_first_name_max_length'),
        ('conseil_vente', '0003_article_image_upload'),
    ]

    operations = [
        # Code classe sociale : ajout nullable, remplissage, puis unique obligatoire
        migrations.AddField(
            model_name='classesociale',
            name='code',
            field=models.CharField(max_length=20, null=True),
        ),
        migrations.RunPython(renseigner_codes_classes, migrations.RunPython.noop),
        migrations.AlterField(
            model_name='classesociale',
            name='code',
            field=models.CharField(help_text='Code court imprimé sur le bon de commande à la place du libellé', max_length=20, unique=True),
        ),

        # Suivi des bons de commande en caisse
        migrations.AddField(
            model_name='conseileffectue',
            name='statut',
            field=models.CharField(choices=[('en_attente', 'En attente'), ('imprime', 'Imprimé'), ('encaisse', 'Encaissé')], db_index=True, default='en_attente', max_length=20),
        ),
        migrations.AddField(
            model_name='conseileffectue',
            name='date_impression',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='conseileffectue',
            name='date_encaissement',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='conseileffectue',
            name='traite_par',
            field=models.CharField(blank=True, help_text='Compte caisse ayant imprimé / encaissé le bon', max_length=100),
        ),
        migrations.RunPython(marquer_anciens_bons_imprimes, migrations.RunPython.noop),
        migrations.RunPython(creer_groupe_caissiere, migrations.RunPython.noop),
    ]
