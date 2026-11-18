import django.core.validators
import django.db.models.deletion
from django.db import migrations, models


def _permission(apps, modele, codename, nom):
    """
    Les permissions des nouveaux modèles ne sont créées qu'au signal post_migrate :
    on les crée ici pour pouvoir les attribuer dans la même migration.
    """
    ContentType = apps.get_model('contenttypes', 'ContentType')
    Permission = apps.get_model('auth', 'Permission')
    content_type, _ = ContentType.objects.get_or_create(app_label='conseil_vente', model=modele)
    permission, _ = Permission.objects.get_or_create(
        content_type=content_type, codename=codename, defaults={'name': nom},
    )
    return permission


def attribuer_droits(apps, schema_editor):
    Group = apps.get_model('auth', 'Group')

    # Décision 5 : le retrait d'un produit indisponible est ouvert à toutes les dermo-conseillères
    vendeur, _ = Group.objects.get_or_create(name='Vendeur')
    vendeur.permissions.add(_permission(
        apps, 'conseileffectue', 'retirer_produit_indisponible',
        'Peut retirer un produit indisponible',
    ))

    # Création de la permission de substitution : elle s'attribue ensuite nominativement (décision 6)
    _permission(
        apps, 'conseileffectue', 'substituer_produit_indisponible',
        'Peut substituer un produit indisponible par une alternative validée',
    )

    # Décision 1 : le Responsable catalogue gère les alternatives (et leur paramètre)
    catalogue, _ = Group.objects.get_or_create(name='Responsable catalogue')
    for action, libelle in [('view', 'view'), ('add', 'add'), ('change', 'change'), ('delete', 'delete')]:
        catalogue.permissions.add(_permission(
            apps, 'alternativerecommandation', f'{action}_alternativerecommandation',
            f'Can {libelle} Alternative',
        ))
    for action in ('view', 'change'):
        catalogue.permissions.add(_permission(
            apps, 'parametreapplication', f'{action}_parametreapplication',
            f'Can {action} Paramètres',
        ))
    # Lecture des recommandations (choix du produit à remplacer), des articles (autocomplete)
    # et des ruptures déclarées (pour prioriser la saisie)
    for modele in ('recommandation', 'problematique', 'classesociale', 'article', 'rupturedeclaree'):
        catalogue.permissions.add(_permission(apps, modele, f'view_{modele}', f'Can view {modele}'))

    # La direction commerciale consulte les alternatives, le paramètre et les ruptures
    commercial, _ = Group.objects.get_or_create(name='Responsable commercial')
    for modele in ('alternativerecommandation', 'parametreapplication', 'rupturedeclaree'):
        commercial.permissions.add(_permission(apps, modele, f'view_{modele}', f'Can view {modele}'))


class Migration(migrations.Migration):

    dependencies = [
        ('auth', '0012_alter_user_first_name_max_length'),
        ('contenttypes', '0002_remove_content_type_name'),
        ('conseil_vente', '0004_classe_code_et_caisse'),
    ]

    operations = [
        migrations.CreateModel(
            name='ParametreApplication',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('nb_max_alternatives', models.PositiveSmallIntegerField(blank=True, help_text='Laisser vide pour ne fixer aucune limite.', null=True, validators=[django.core.validators.MinValueValidator(1)], verbose_name="Nombre maximum d'alternatives par produit")),
            ],
            options={
                'verbose_name': 'Paramètres',
                'verbose_name_plural': 'Paramètres',
            },
        ),
        migrations.CreateModel(
            name='AlternativeRecommandation',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('ordre', models.PositiveSmallIntegerField(default=0, help_text='Ordre de préférence (0 = proposée en premier)')),
                ('article', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='alternative_dans', to='conseil_vente.article')),
                ('recommandation', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='alternatives', to='conseil_vente.recommandation')),
            ],
            options={
                'verbose_name': 'Alternative',
                'verbose_name_plural': 'Alternatives',
                'ordering': ['recommandation', 'ordre', 'id'],
                'unique_together': {('recommandation', 'article')},
            },
        ),
        migrations.AlterModelOptions(
            name='conseileffectue',
            options={
                'ordering': ['-date_conseil'],
                'permissions': [
                    ('retirer_produit_indisponible', 'Peut retirer un produit indisponible'),
                    ('substituer_produit_indisponible', 'Peut substituer un produit indisponible par une alternative validée'),
                ],
                'verbose_name': 'Conseil effectué',
                'verbose_name_plural': 'Conseils effectués',
            },
        ),
        migrations.AlterField(
            model_name='conseilarticle',
            name='article',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='dans_conseils', to='conseil_vente.article', verbose_name='Produit prévu'),
        ),
        # Les lignes existantes prennent le statut « conseillé » par défaut
        migrations.AddField(
            model_name='conseilarticle',
            name='statut',
            field=models.CharField(choices=[('conseille', 'Conseillé'), ('remplace', 'Remplacé'), ('retire', 'Retiré')], db_index=True, default='conseille', max_length=20),
        ),
        migrations.AddField(
            model_name='conseilarticle',
            name='article_substitut',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name='substitue_dans_conseils', to='conseil_vente.article', verbose_name='Produit vendu à la place'),
        ),
        migrations.AddConstraint(
            model_name='conseilarticle',
            constraint=models.CheckConstraint(condition=models.Q(models.Q(('article_substitut__isnull', False), ('statut', 'remplace')), models.Q(models.Q(('statut', 'remplace'), _negated=True), ('article_substitut__isnull', True)), _connector='OR'), name='substitut_si_et_seulement_si_remplace'),
        ),
        migrations.CreateModel(
            name='RuptureDeclaree',
            fields=[],
            options={
                'verbose_name': 'Rupture déclarée',
                'verbose_name_plural': 'Ruptures déclarées',
                'proxy': True,
                'indexes': [],
                'constraints': [],
            },
            bases=('conseil_vente.conseilarticle',),
        ),
        migrations.RunPython(attribuer_droits, migrations.RunPython.noop),
    ]
