"""
Script de setup initial a executer une seule fois apres les migrations.

Usage :
    python manage.py shell < scripts/setup_initial.py

Ce script :
  1. Charge les donnees initiales
  2. Cree les groupes et permissions
  3. Cree un compte vendeur generique par point de vente
  4. Affiche un recapitulatif
"""

import os

from django.core.management import call_command

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')

print("\nChargement des donnees initiales...")
call_command('loaddata', 'conseil_vente/fixtures/initial_data.json', verbosity=1)

print("\nCreation des groupes et permissions...")

from django.contrib.auth.models import Group, Permission, User
from django.contrib.contenttypes.models import ContentType

from conseil_vente.models import (
    AlternativeRecommandation,
    Article,
    ClasseSociale,
    ConseilArticle,
    ConseilEffectue,
    Famille,
    ImportCatalogue,
    ParametreApplication,
    PointDeVente,
    Problematique,
    Recommandation,
    RuptureDeclaree,
    SousFamille,
)


def get_perms(modeles, actions=('view', 'add', 'change', 'delete')):
    """Retourne les permissions pour une liste de modeles et d'actions."""
    # for_concrete_model=False : un modèle proxy (RuptureDeclaree) a ses propres permissions
    cts = [ContentType.objects.get_for_model(modele, for_concrete_model=False) for modele in modeles]
    return Permission.objects.filter(
        content_type__in=cts,
        codename__regex='^({})_'.format('|'.join(actions)),
    )


g_catalogue, _ = Group.objects.get_or_create(name='Responsable catalogue')
g_catalogue.permissions.set(
    get_perms(
        [Famille, SousFamille, Article, ImportCatalogue, AlternativeRecommandation],
        actions=('view', 'add', 'change', 'delete'),
    ) | get_perms(
        [ParametreApplication],
        actions=('view', 'change'),
    ) | get_perms(
        [Problematique, ClasseSociale, Recommandation, RuptureDeclaree],
        actions=('view',),
    )
)
print(f"  OK Groupe '{g_catalogue.name}' - {g_catalogue.permissions.count()} permissions")

g_commercial, _ = Group.objects.get_or_create(name='Responsable commercial')
g_commercial.permissions.set(
    get_perms(
        [Problematique, ClasseSociale, Recommandation, PointDeVente, ConseilEffectue, ConseilArticle],
        actions=('view', 'add', 'change', 'delete'),
    ) | get_perms(
        [Famille, SousFamille, Article, AlternativeRecommandation, ParametreApplication, RuptureDeclaree],
        actions=('view',),
    )
)
print(f"  OK Groupe '{g_commercial.name}' - {g_commercial.permissions.count()} permissions")

# Retrait d'un produit indisponible ouvert à toutes les dermo-conseillères.
# La substitution (substituer_produit_indisponible) s'attribue nominativement depuis l'admin.
g_vendeur, _ = Group.objects.get_or_create(name='Vendeur')
g_vendeur.permissions.add(Permission.objects.get(
    content_type__app_label='conseil_vente', codename='retirer_produit_indisponible',
))
print(f"  OK Groupe '{g_vendeur.name}' - interface vendeur + retrait d'un produit indisponible")

g_caissiere, _ = Group.objects.get_or_create(name='Caissière')
print(f"  OK Groupe '{g_caissiere.name}' - interface caisse uniquement (impression des bons)")

print("\nCreation des comptes vendeurs generiques...")

for pdv in PointDeVente.objects.filter(actif=True):
    suffixe = pdv.nom.split('-')[-1].strip().lower().replace(' ', '_')
    username = 'vendeur_' + ''.join(c for c in suffixe if c.isalnum() or c == '_')[:21]

    if not User.objects.filter(username=username).exists():
        user = User.objects.create_user(
            username=username,
            password='JD2026!',
            first_name='Vendeur',
            last_name=pdv.nom,
            is_staff=False,
            is_active=True,
        )
        user.groups.add(g_vendeur)
        print(f"  OK Compte '{username}' cree pour {pdv.nom}")
        print("     Mot de passe par defaut : JD2026! - A CHANGER IMMEDIATEMENT")
    else:
        print(f"  - Compte '{username}' existe deja")

print("\n" + '=' * 52)
print('Setup initial termine\n')
print(f"  Classes sociales   : {ClasseSociale.objects.count()}")
print(f"  Problematiques     : {Problematique.objects.count()}")
print(f"  Points de vente    : {PointDeVente.objects.count()}")
print(f"  Groupes crees      : {Group.objects.count()}")
print(f"  Comptes vendeurs   : {User.objects.filter(groups=g_vendeur).count()}")
print()
print('  Prochaines etapes :')
print('  1. Importer le catalogue via /admin/ > Imports catalogue > Importer')
print('  2. Configurer les recommandations via /admin/ > Recommandations')
print('  3. Changer les mots de passe vendeurs')
print('=' * 52)
