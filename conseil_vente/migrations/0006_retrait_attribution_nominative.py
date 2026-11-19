from django.db import migrations


def retirer_droit_du_groupe_vendeur(apps, schema_editor):
    """
    Le retrait d'un produit indisponible devient un droit nominatif, comme la substitution :
    le groupe Vendeur ne le donne plus d'office. Il s'attribue utilisatrice par utilisatrice.
    """
    Group = apps.get_model('auth', 'Group')
    Permission = apps.get_model('auth', 'Permission')
    permission = Permission.objects.filter(
        content_type__app_label='conseil_vente', codename='retirer_produit_indisponible',
    ).first()
    vendeur = Group.objects.filter(name='Vendeur').first()
    if permission and vendeur:
        vendeur.permissions.remove(permission)


def rendre_droit_au_groupe_vendeur(apps, schema_editor):
    Group = apps.get_model('auth', 'Group')
    Permission = apps.get_model('auth', 'Permission')
    permission = Permission.objects.filter(
        content_type__app_label='conseil_vente', codename='retirer_produit_indisponible',
    ).first()
    vendeur = Group.objects.filter(name='Vendeur').first()
    if permission and vendeur:
        vendeur.permissions.add(permission)


class Migration(migrations.Migration):

    dependencies = [
        ('conseil_vente', '0005_produits_indisponibles'),
    ]

    operations = [
        migrations.RunPython(retirer_droit_du_groupe_vendeur, rendre_droit_au_groupe_vendeur),
    ]
