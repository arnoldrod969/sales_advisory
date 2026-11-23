from django.db import migrations

ANCIEN_LIBELLE  = 'Peut substituer un produit indisponible par une alternative validée'
NOUVEAU_LIBELLE = 'Peut remplacer un produit indisponible par un produit du catalogue'


def _renommer(apps, libelle):
    """Django ne met pas à jour le libellé d'une permission existante : on le fait ici pour l'admin."""
    Permission = apps.get_model('auth', 'Permission')
    Permission.objects.filter(
        content_type__app_label='conseil_vente', codename='substituer_produit_indisponible',
    ).update(name=libelle)


def nouveau_libelle(apps, schema_editor):
    _renommer(apps, NOUVEAU_LIBELLE)


def ancien_libelle(apps, schema_editor):
    _renommer(apps, ANCIEN_LIBELLE)


class Migration(migrations.Migration):
    """
    Substitution libre : la dermo-conseillère choisit le produit de remplacement dans tout le
    catalogue actif. Les alternatives saisies au back-office restent, comme simples suggestions.
    """

    dependencies = [
        ('conseil_vente', '0006_retrait_attribution_nominative'),
    ]

    operations = [
        migrations.AlterModelOptions(
            name='conseileffectue',
            options={
                'ordering': ['-date_conseil'],
                'permissions': [
                    ('retirer_produit_indisponible', 'Peut retirer un produit indisponible'),
                    ('substituer_produit_indisponible', NOUVEAU_LIBELLE),
                ],
                'verbose_name': 'Conseil effectué',
                'verbose_name_plural': 'Conseils effectués',
            },
        ),
        migrations.RunPython(nouveau_libelle, ancien_libelle),
    ]
