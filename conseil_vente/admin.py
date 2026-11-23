from django.contrib import admin
from django import forms
from django.core.files.storage import default_storage
from django.core.files.base import ContentFile
from django.utils.html import format_html
from django.utils.safestring import mark_safe
from django.urls import path, reverse
from django.shortcuts import redirect, render
from django.contrib import messages
from django.contrib.admin.helpers import ActionForm
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin
from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied, ValidationError
from django.forms.models import BaseInlineFormSet
from django.http import HttpRequest
from django.conf import settings
from django.db import transaction
from django.db.models import Count, Exists, OuterRef, Prefetch, Q
from urllib.parse import urlencode
import os
import subprocess
import sys
import tempfile
from pathlib import Path
import zipfile

from .models import (
    Famille, SousFamille, Article,
    Problematique, ClasseSociale, Recommandation,
    PointDeVente, ConseilEffectue, ConseilArticle,
    ImportCatalogue, AffectationPDV,
    AlternativeRecommandation, ParametreApplication, RuptureDeclaree,
)

# ─── En-tête admin ────────────────────────────────────────────────────────────
admin.site.site_header = 'JD Cosmetics — Outil conseil vente'
admin.site.site_title  = 'Admin JD Conseil'
admin.site.index_title = 'Tableau de bord'


# ─── HELPERS ──────────────────────────────────────────────────────────────────

def badge(texte, couleur):
    """Génère un badge coloré HTML pour les list_display."""
    couleurs = {
        'vert':   ('#d4edda', '#155724'),
        'rouge':  ('#f8d7da', '#721c24'),
        'orange': ('#fff3cd', '#856404'),
        'gris':   ('#e2e3e5', '#383d41'),
        'bleu':   ('#cce5ff', '#004085'),
    }
    bg, fg = couleurs.get(couleur, couleurs['gris'])
    return format_html(
        '<span style="background:{};color:{};padding:2px 8px;border-radius:12px;'
        'font-size:11px;font-weight:500">{}</span>',
        bg, fg, texte
    )


def format_fcfa(montant):
    """Formate un montant en FCFA sans décimales, milliers séparés par une espace."""
    return f'{int(montant or 0):,}'.replace(',', ' ')


def get_article_image_url(article):
    """Construit l'URL d'image article en testant les extensions disponibles."""
    if getattr(article, 'image_upload', None):
        try:
            return article.image_upload.url
        except ValueError:
            pass

    if not article.image_nom:
        return None

    images_dir = getattr(settings, 'NIRGESCOM_IMAGES_DIR', None)
    images_url = getattr(settings, 'NIRGESCOM_IMAGES_URL', '/media/nirgescom/')
    extensions = getattr(settings, 'NIRGESCOM_IMAGE_EXTENSIONS', ['.jpg', '.JPG', '.png', '.PNG'])

    nom = article.image_nom
    for ext in extensions:
        if nom.lower().endswith(ext.lower()):
            return f'{images_url.rstrip("/")}/{nom}'

    if images_dir:
        for ext in extensions:
            chemin = os.path.join(images_dir, f'{nom}{ext}')
            if os.path.exists(chemin):
                return f'{images_url.rstrip("/")}/{nom}{ext}'

    return None


# ─── CATALOGUE ────────────────────────────────────────────────────────────────

class SousFamilleInline(admin.TabularInline):
    model       = SousFamille
    extra       = 0
    fields      = ('code', 'nom', 'actif')
    readonly_fields = ('code',)
    can_delete  = False
    show_change_link = True


@admin.register(Famille)
class FamilleAdmin(admin.ModelAdmin):
    list_display  = ('code', 'nom', 'nb_sous_familles', 'nb_articles')
    search_fields = ('code', 'nom')
    ordering      = ('code',)
    inlines       = [SousFamilleInline]

    def nb_sous_familles(self, obj):
        n = obj.sous_familles.count()
        return format_html('<b>{}</b>', n)
    nb_sous_familles.short_description = 'Sous-familles'

    def nb_articles(self, obj):
        n = Article.objects.filter(sous_famille__famille=obj).count()
        return n
    nb_articles.short_description = 'Articles'


@admin.register(SousFamille)
class SousFamilleAdmin(admin.ModelAdmin):
    list_display  = ('code', 'nom', 'famille', 'nb_articles', 'statut_actif')
    list_filter   = ('famille', 'actif')
    search_fields = ('code', 'nom', 'famille__nom')
    ordering      = ('code',)

    def nb_articles(self, obj):
        return obj.articles.filter(actif=True).count()
    nb_articles.short_description = 'Articles actifs'

    def statut_actif(self, obj):
        return badge('Actif', 'vert') if obj.actif else badge('Inactif', 'gris')
    statut_actif.short_description = 'Statut'


@admin.register(Article)
class ArticleAdmin(admin.ModelAdmin):
    change_list_template = 'admin/conseil_vente/article/change_list.html'
    list_display   = (
        'ref_nirgescom', 'designation_tronquee', 'sous_famille',
        'prix_vente_fcfa', 'apercu_image', 'statut_actif'
    )
    list_filter    = ('actif', 'sous_famille__famille', 'sous_famille')
    search_fields  = ('ref_nirgescom', 'designation')
    ordering       = ('designation',)
    actions        = ('supprimer_articles_selectionnes',)
    # ref_nirgescom n'est pas listé ici : il doit rester saisissable à la création
    # et n'est verrouillé qu'ensuite (voir get_readonly_fields).
    readonly_fields = (
        'date_import', 'apercu_image_detail',
        'prix_achat_affiche', 'prix_revient_affiche'
    )

    fieldsets = (
        ('Identification', {
            'fields': ('ref_nirgescom', 'designation', 'sous_famille', 'actif')
        }),
        ('Prix', {
            'fields': ('prix_detail', 'prix_achat_affiche', 'prix_revient_affiche'),
            'description': '⚠️ Prix d\'achat et de revient visibles uniquement par les administrateurs.'
        }),
        ('Image', {
            'fields': ('image_nom', 'image_upload', 'apercu_image_detail'),
            'description': 'Téléversez une image ici ou utilisez l\'outil d\'upload groupé depuis la liste des articles.'
        }),
        ('Métadonnées', {
            'fields': ('date_import',),
            'classes': ('collapse',)
        }),
    )

    def get_fieldsets(self, request, obj=None):
        """Masque les prix sensibles pour les non-superusers."""
        fieldsets = super().get_fieldsets(request, obj)
        if not request.user.is_superuser:
            return [
                (name, opts) for name, opts in fieldsets
                if name != 'Prix' or True  # on garde Prix mais on cache les champs sensibles
            ]
        return fieldsets

    def get_readonly_fields(self, request, obj=None):
        readonly = list(super().get_readonly_fields(request, obj))
        if obj:
            readonly += ['ref_nirgescom']
        if not request.user.is_superuser:
            readonly += ['prix_achat_affiche', 'prix_revient_affiche']
        return readonly

    def designation_tronquee(self, obj):
        d = obj.designation
        return d[:60] + '…' if len(d) > 60 else d
    designation_tronquee.short_description = 'Désignation'

    def prix_vente_fcfa(self, obj):
        montant = f'{int(obj.prix_detail):,}'.replace(',', ' ')
        return format_html('<b>{} FCFA</b>', montant)
    prix_vente_fcfa.short_description = 'Prix vente'

    def prix_achat_affiche(self, obj):
        if obj.prix_achat:
            montant = f'{int(obj.prix_achat):,}'.replace(',', ' ')
            return format_html('{} FCFA', montant)
        return '—'
    prix_achat_affiche.short_description = 'Prix achat (confidentiel)'

    def prix_revient_affiche(self, obj):
        if obj.prix_revient:
            montant = f'{int(obj.prix_revient):,}'.replace(',', ' ')
            return format_html('{} FCFA', montant)
        return '—'
    prix_revient_affiche.short_description = 'Prix revient (confidentiel)'

    def apercu_image(self, obj):
        if not obj.image_nom and not obj.image_upload:
            return '—'
        img_url = self._get_image_url(obj)
        if img_url:
            return format_html(
                '<img src="{}" style="height:36px;width:36px;object-fit:cover;'
                'border-radius:4px;border:1px solid #dee2e6">',
                img_url
            )
        return format_html(
            '<span style="font-size:11px;color:#6c757d">{}</span>',
            obj.image_nom[:15]
        )
    apercu_image.short_description = 'Image'

    def apercu_image_detail(self, obj):
        if not obj.image_nom and not obj.image_upload:
            return 'Aucune image'
        img_url = self._get_image_url(obj)
        if img_url:
            return format_html(
                '<img src="{}" style="max-height:200px;max-width:200px;'
                'object-fit:contain;border-radius:8px;border:1px solid #dee2e6;padding:4px">',
                img_url
            )
        return format_html('Fichier : <code>{}</code> (image non trouvée dans le répertoire)', obj.image_nom or 'upload indisponible')
    apercu_image_detail.short_description = 'Aperçu image'

    def _get_image_url(self, obj):
        return get_article_image_url(obj)

    def statut_actif(self, obj):
        return badge('Actif', 'vert') if obj.actif else badge('Inactif', 'gris')
    statut_actif.short_description = 'Statut'

    def supprimer_articles_selectionnes(self, request, queryset):
        nb = queryset.count()
        if nb == 0:
            self.message_user(request, 'Aucun article sélectionné.', level=messages.WARNING)
            return

        with transaction.atomic():
            queryset.delete()

        self.message_user(request, f'{nb} article(s) supprimé(s) avec succès.', level=messages.SUCCESS)
    supprimer_articles_selectionnes.short_description = 'Supprimer les articles sélectionnés'

    def get_urls(self):
        urls = super().get_urls()
        custom = [
            path(
                'supprimer-catalogue/',
                self.admin_site.admin_view(self.supprimer_catalogue_view),
                name='conseil_vente_article_supprimer_catalogue',
            ),
            path(
                'upload-images/',
                self.admin_site.admin_view(self.upload_images_view),
                name='conseil_vente_article_upload_images',
            ),
        ]
        return custom + urls

    def supprimer_catalogue_view(self, request: HttpRequest):
        """Supprime tout le catalogue article apres confirmation explicite."""
        context = {
            **self.admin_site.each_context(request),
            'title': 'Suppression massive du catalogue',
            'opts': self.model._meta,
        }

        if request.method == 'POST':
            confirmation = request.POST.get('confirmation', '').strip().upper()
            if confirmation != 'SUPPRIMER':
                self.message_user(
                    request,
                    'Tapez SUPPRIMER pour confirmer la suppression massive du catalogue.',
                    level=messages.WARNING,
                )
                return render(request, 'admin/conseil_vente/article/supprimer_catalogue.html', context)

            nb = Article.objects.count()
            with transaction.atomic():
                Article.objects.all().delete()

            self.message_user(request, f'{nb} article(s) supprimé(s) du catalogue.', level=messages.SUCCESS)
            return redirect('admin:conseil_vente_article_changelist')

        return render(request, 'admin/conseil_vente/article/supprimer_catalogue.html', context)

    def upload_images_view(self, request: HttpRequest):
        """Associe en lot des images aux articles via image_nom ou reference article."""
        context = {
            **self.admin_site.each_context(request),
            'title': 'Upload groupé des images articles',
            'opts': self.model._meta,
            'upload_url': reverse('admin:conseil_vente_article_upload_images'),
        }

        if request.method == 'POST':
            fichiers = request.FILES.getlist('images')
            archive = request.FILES.get('archive_zip')
            if not fichiers and archive is None:
                self.message_user(request, 'Sélectionnez des images ou un fichier ZIP.', level=messages.WARNING)
                return render(request, 'admin/conseil_vente/article/upload_images.html', context)

            articles = list(Article.objects.all())
            index_image_nom = {}
            index_ref = {}

            for article in articles:
                if article.image_nom:
                    stem = Path(article.image_nom).stem.strip().lower()
                    if stem:
                        index_image_nom.setdefault(stem, article)
                ref = article.ref_nirgescom.strip().lower().rstrip('-')
                if ref:
                    index_ref.setdefault(ref, article)

            uploads = []
            uploads.extend((fichier.name, fichier) for fichier in fichiers)

            if archive is not None:
                if not archive.name.lower().endswith('.zip'):
                    self.message_user(request, 'Le fichier archive doit être au format .zip.', level=messages.ERROR)
                    return render(request, 'admin/conseil_vente/article/upload_images.html', context)
                try:
                    with zipfile.ZipFile(archive) as zf:
                        for info in zf.infolist():
                            if info.is_dir():
                                continue
                            nom = Path(info.filename).name
                            if not nom:
                                continue
                            suffixe = Path(nom).suffix.lower()
                            if suffixe not in {'.jpg', '.jpeg', '.png'}:
                                continue
                            uploads.append((nom, ContentFile(zf.read(info.filename), name=nom)))
                except zipfile.BadZipFile:
                    self.message_user(request, 'Archive ZIP invalide.', level=messages.ERROR)
                    return render(request, 'admin/conseil_vente/article/upload_images.html', context)

            traites = 0
            sans_match = []
            doublons = []
            deja_vus = set()

            for nom_fichier, fichier in uploads:
                stem = Path(nom_fichier).stem.strip().lower()
                if stem in deja_vus:
                    doublons.append(nom_fichier)
                    continue
                deja_vus.add(stem)

                article = index_image_nom.get(stem) or index_ref.get(stem)
                if article is None:
                    sans_match.append(nom_fichier)
                    continue

                if article.image_upload:
                    try:
                        if default_storage.exists(article.image_upload.name):
                            default_storage.delete(article.image_upload.name)
                    except Exception:
                        pass

                article.image_upload.save(nom_fichier, fichier, save=True)
                traites += 1

            if traites:
                self.message_user(request, f'{traites} image(s) associée(s) avec succès.', level=messages.SUCCESS)
            if sans_match:
                apercu = ', '.join(sans_match[:8])
                suffixe = '' if len(sans_match) <= 8 else f' ... (+{len(sans_match) - 8})'
                self.message_user(
                    request,
                    f'Aucune correspondance trouvée pour : {apercu}{suffixe}',
                    level=messages.WARNING,
                )
            if doublons:
                apercu = ', '.join(doublons[:8])
                suffixe = '' if len(doublons) <= 8 else f' ... (+{len(doublons) - 8})'
                self.message_user(
                    request,
                    f'Fichiers dupliqués ignorés : {apercu}{suffixe}',
                    level=messages.WARNING,
                )

            return redirect('admin:conseil_vente_article_upload_images')

        return render(request, 'admin/conseil_vente/article/upload_images.html', context)


# ─── CONSEIL ─────────────────────────────────────────────────────────────────

@admin.register(Problematique)
class ProblematiqueAdmin(admin.ModelAdmin):
    list_display  = ('icone', 'libelle', 'ordre', 'nb_recommandations')
    search_fields = ('libelle',)
    ordering      = ('ordre', 'libelle')

    def nb_recommandations(self, obj):
        return obj.recommandations.count()
    nb_recommandations.short_description = 'Recommandations'


@admin.register(ClasseSociale)
class ClasseSocialeAdmin(admin.ModelAdmin):
    list_display  = ('code', 'libelle', 'ordre', 'description')
    search_fields = ('code', 'libelle')
    ordering      = ('ordre',)


class RecommandationInline(admin.TabularInline):
    model   = Recommandation
    extra   = 3
    fields  = ('article', 'ordre')
    ordering = ('ordre',)
    autocomplete_fields = ('article',)


class AlternativeInlineFormSet(BaseInlineFormSet):
    """Refuse un total d'alternatives supérieur au maximum fixé dans les paramètres."""

    def clean(self):
        super().clean()
        nb_max = ParametreApplication.get().nb_max_alternatives
        if not nb_max:
            return
        nb = 0
        for form in self.forms:
            cleaned_data = getattr(form, 'cleaned_data', None)
            if not cleaned_data:
                continue
            if self.can_delete and self._should_delete_form(form):
                continue
            if cleaned_data.get('article'):
                nb += 1
        if nb > nb_max:
            raise ValidationError(
                f"{nb} alternatives saisies : le maximum fixé dans les paramètres est {nb_max} par produit."
            )


class AlternativeRecommandationInline(admin.TabularInline):
    model               = AlternativeRecommandation
    fk_name             = 'recommandation'
    formset             = AlternativeInlineFormSet
    extra               = 1
    fields              = ('article', 'prix_alternative', 'ordre')
    readonly_fields     = ('prix_alternative',)
    autocomplete_fields = ('article',)
    ordering            = ('ordre', 'id')
    verbose_name        = 'Alternative suggérée (proposée en premier si ce produit est indisponible)'
    verbose_name_plural = 'Alternatives suggérées (proposées en premier si ce produit est indisponible)'

    def get_max_num(self, request, obj=None, **kwargs):
        # None = illimité (valeur par défaut de Django)
        return ParametreApplication.get().nb_max_alternatives

    def get_extra(self, request, obj=None, **kwargs):
        nb_max = ParametreApplication.get().nb_max_alternatives
        if nb_max and obj is not None and obj.alternatives.count() >= nb_max:
            return 0
        return self.extra

    def prix_alternative(self, obj):
        if obj and obj.article_id:
            return f'{format_fcfa(obj.article.prix_detail)} FCFA'
        return '—'
    prix_alternative.short_description = 'Prix'


class AAlternativesFilter(admin.SimpleListFilter):
    """Liste de contrôle : produits recommandés avec ou sans alternative."""
    title          = 'a des alternatives'
    parameter_name = 'a_alternatives'

    def lookups(self, request, model_admin):
        return (('oui', 'Oui'), ('non', 'Non'))

    def queryset(self, request, queryset):
        existe = Exists(AlternativeRecommandation.objects.filter(recommandation=OuterRef('pk')))
        if self.value() == 'oui':
            return queryset.filter(existe)
        if self.value() == 'non':
            return queryset.filter(~existe)
        return queryset


@admin.register(Recommandation)
class RecommandationAdmin(admin.ModelAdmin):
    change_list_template = 'admin/conseil_vente/recommandation/change_list.html'
    list_display        = ('problematique', 'classe_sociale', 'article_nom', 'article_prix', 'ordre', 'nb_alternatives')
    list_filter         = ('problematique', 'classe_sociale', AAlternativesFilter)
    search_fields       = ('article__designation', 'problematique__libelle')
    ordering            = ('problematique', 'classe_sociale', 'ordre')
    autocomplete_fields = ('article',)
    inlines             = [AlternativeRecommandationInline]

    def get_queryset(self, request):
        return (
            super().get_queryset(request)
            .select_related('problematique', 'classe_sociale', 'article')
            .annotate(nb_alternatives_total=Count('alternatives', distinct=True))
        )

    def get_inlines(self, request, obj):
        # À la création, la recommandation n'existe pas encore : les règles des alternatives
        # (AlternativeRecommandation.clean) ne pourraient pas s'appliquer.
        return self.inlines if obj is not None else []

    def nb_alternatives(self, obj):
        nb = obj.nb_alternatives_total
        return badge(str(nb), 'vert') if nb else badge('Aucune', 'orange')
    nb_alternatives.short_description = 'Alternatives'
    nb_alternatives.admin_order_field = 'nb_alternatives_total'

    def changelist_view(self, request, extra_context=None):
        extra_context = extra_context or {}
        alternative_admin = self.admin_site._registry.get(AlternativeRecommandation)
        extra_context['peut_saisir_alternatives'] = bool(
            alternative_admin and alternative_admin.peut_saisir_en_masse(request)
        )
        return super().changelist_view(request, extra_context=extra_context)

    def get_urls(self):
        urls = super().get_urls()
        custom = [
            path(
                'affectation-multiple/',
                self.admin_site.admin_view(self.affectation_multiple_view),
                name='conseil_vente_recommandation_affectation_multiple',
            ),
        ]
        return custom + urls

    def affectation_multiple_view(self, request: HttpRequest):
        """Permet d'affecter plusieurs produits a une combinaison problematique x classe sociale."""
        if not self.has_view_or_change_permission(request):
            raise PermissionDenied
        if request.method == 'POST' and not (
            self.has_add_permission(request)
            and self.has_change_permission(request)
            and self.has_delete_permission(request)
        ):
            raise PermissionDenied

        problematiques = Problematique.objects.order_by('ordre', 'libelle')
        classes_sociales = ClasseSociale.objects.order_by('ordre', 'libelle')
        familles = Famille.objects.order_by('code')
        sous_familles = SousFamille.objects.select_related('famille').filter(actif=True).order_by('code')

        if request.method == 'POST':
            problematique_id = request.POST.get('problematique_id')
            classe_sociale_id = request.POST.get('classe_sociale_id')
        else:
            problematique_id = request.GET.get('problematique_id')
            classe_sociale_id = request.GET.get('classe_sociale_id')

        recommandations_existantes = []
        articles_payload = []
        resume_selection = None

        if problematique_id and classe_sociale_id:
            resume_selection = {
                'problematique': Problematique.objects.filter(pk=problematique_id).first(),
                'classe_sociale': ClasseSociale.objects.filter(pk=classe_sociale_id).first(),
            }

            recommandations_existantes = list(
                Recommandation.objects
                .filter(
                    problematique_id=problematique_id,
                    classe_sociale_id=classe_sociale_id,
                )
                .select_related('article__sous_famille__famille')
                .order_by('ordre', 'article__designation')
            )

            articles = (
                Article.objects
                .filter(actif=True)
                .select_related('sous_famille__famille')
                .order_by('designation')
            )
            articles_selectionnes = {recommandation.article_id for recommandation in recommandations_existantes}

            for article in articles:
                articles_payload.append({
                    'id': article.id,
                    'designation': article.designation,
                    'ref_nirgescom': article.ref_nirgescom,
                    'prix_detail': f'{int(article.prix_detail):,}'.replace(',', ' '),
                    'famille_id': article.sous_famille.famille_id if article.sous_famille else '',
                    'famille_nom': article.sous_famille.famille.nom if article.sous_famille else 'Sans famille',
                    'sous_famille_id': article.sous_famille_id or '',
                    'sous_famille_nom': article.sous_famille.nom if article.sous_famille else 'Sans sous-famille',
                    'image_url': get_article_image_url(article),
                    'selectionne': article.id in articles_selectionnes,
                })

        if request.method == 'POST':
            if not problematique_id or not classe_sociale_id:
                self.message_user(
                    request,
                    'Sélectionnez une problématique et une classe sociale.',
                    level=messages.WARNING,
                )
            else:
                article_ids = []
                for value in request.POST.getlist('article_ids'):
                    try:
                        article_ids.append(int(value))
                    except (TypeError, ValueError):
                        continue

                article_ids = list(dict.fromkeys(article_ids))  # doublons ignorés, ordre conservé

                with transaction.atomic():
                    # On conserve les recommandations déjà en place (et donc leurs alternatives) :
                    # seules les lignes décochées sont supprimées, l'ordre des autres est mis à jour.
                    existantes = {
                        recommandation.article_id: recommandation
                        for recommandation in Recommandation.objects.select_for_update().filter(
                            problematique_id=problematique_id,
                            classe_sociale_id=classe_sociale_id,
                        )
                    }
                    Recommandation.objects.filter(
                        pk__in=[r.pk for a_id, r in existantes.items() if a_id not in article_ids]
                    ).delete()

                    nouvelles = []
                    for index, article_id in enumerate(article_ids, start=1):
                        recommandation = existantes.get(article_id)
                        if recommandation is None:
                            nouvelles.append(Recommandation(
                                problematique_id=problematique_id,
                                classe_sociale_id=classe_sociale_id,
                                article_id=article_id,
                                ordre=index,
                            ))
                        elif recommandation.ordre != index:
                            recommandation.ordre = index
                            recommandation.save(update_fields=['ordre'])
                    Recommandation.objects.bulk_create(nouvelles)

                    # Une alternative qui devient elle-même recommandée dans la combinaison n'a plus de sens
                    nb_conflits = AlternativeRecommandation.objects.filter(
                        recommandation__problematique_id=problematique_id,
                        recommandation__classe_sociale_id=classe_sociale_id,
                        article_id__in=article_ids,
                    ).count()

                self.message_user(
                    request,
                    f'{len(article_ids)} produit(s) enregistrés pour cette combinaison.',
                    level=messages.SUCCESS,
                )
                if nb_conflits:
                    self.message_user(
                        request,
                        f'{nb_conflits} alternative(s) de cette combinaison sont désormais des produits '
                        f'recommandés : vérifiez-les dans la saisie des alternatives.',
                        level=messages.WARNING,
                    )
                return redirect(
                    f'{reverse("admin:conseil_vente_recommandation_affectation_multiple")}'
                    f'?problematique_id={problematique_id}&classe_sociale_id={classe_sociale_id}'
                )

        context = {
            **self.admin_site.each_context(request),
            'opts': self.model._meta,
            'title': 'Affectation multiple des recommandations',
            'problematiques': problematiques,
            'classes_sociales': classes_sociales,
            'familles': familles,
            'sous_familles': sous_familles,
            'problematique_id': str(problematique_id or ''),
            'classe_sociale_id': str(classe_sociale_id or ''),
            'articles': articles_payload,
            'recommandations_existantes': recommandations_existantes,
            'resume_selection': resume_selection,
        }
        return render(request, 'admin/conseil_vente/recommandation/affectation_multiple.html', context)

    def article_nom(self, obj):
        return obj.article.designation[:50]
    article_nom.short_description = 'Article'

    def article_prix(self, obj):
        montant = f'{int(obj.article.prix_detail):,}'.replace(',', ' ')
        return format_html('{} FCFA', montant)
    article_prix.short_description = 'Prix'


# ─── ALTERNATIVES (PRODUITS INDISPONIBLES) ───────────────────────────────────

@admin.register(AlternativeRecommandation)
class AlternativeRecommandationAdmin(admin.ModelAdmin):
    change_list_template = 'admin/conseil_vente/alternativerecommandation/change_list.html'
    list_display        = (
        'produit_recommande', 'combinaison', 'prix_produit',
        'alternative', 'prix_alternative', 'ordre', 'statut_alternative',
    )
    list_filter         = ('recommandation__problematique', 'recommandation__classe_sociale', 'article__actif')
    search_fields       = (
        'article__designation', 'article__ref_nirgescom',
        'recommandation__article__designation', 'recommandation__article__ref_nirgescom',
    )
    autocomplete_fields = ('recommandation', 'article')
    ordering            = (
        'recommandation__problematique', 'recommandation__classe_sociale',
        'recommandation__ordre', 'ordre', 'id',
    )
    list_select_related = (
        'recommandation__problematique', 'recommandation__classe_sociale',
        'recommandation__article', 'article',
    )

    def produit_recommande(self, obj):
        return obj.recommandation.article.designation[:50]
    produit_recommande.short_description = 'Produit recommandé'
    produit_recommande.admin_order_field = 'recommandation__article__designation'

    def combinaison(self, obj):
        return f'{obj.recommandation.problematique} × {obj.recommandation.classe_sociale}'
    combinaison.short_description = 'Combinaison'

    def prix_produit(self, obj):
        return f'{format_fcfa(obj.recommandation.article.prix_detail)} FCFA'
    prix_produit.short_description = 'Prix produit'

    def alternative(self, obj):
        return obj.article.designation[:50]
    alternative.short_description = 'Alternative'
    alternative.admin_order_field = 'article__designation'

    def prix_alternative(self, obj):
        return f'{format_fcfa(obj.article.prix_detail)} FCFA'
    prix_alternative.short_description = 'Prix alternative'

    def statut_alternative(self, obj):
        return badge('Actif', 'vert') if obj.article.actif else badge('Inactif (non proposé)', 'gris')
    statut_alternative.short_description = 'Article'

    # ── Saisie en masse ───────────────────────────────────────────────────────

    def peut_saisir_en_masse(self, request):
        return self.has_add_permission(request) and self.has_change_permission(request)

    def changelist_view(self, request, extra_context=None):
        extra_context = extra_context or {}
        extra_context['peut_saisir_alternatives'] = self.peut_saisir_en_masse(request)
        extra_context['url_sans_alternative'] = (
            f'{reverse("admin:conseil_vente_recommandation_changelist")}?a_alternatives=non'
        )
        return super().changelist_view(request, extra_context=extra_context)

    def get_urls(self):
        urls = super().get_urls()
        custom = [
            path(
                'saisie-masse/',
                self.admin_site.admin_view(self.saisie_masse_view),
                name='conseil_vente_alternativerecommandation_saisie_masse',
            ),
        ]
        return custom + urls

    @staticmethod
    def _entier(valeur):
        try:
            return int(valeur)
        except (TypeError, ValueError):
            return None

    def saisie_masse_view(self, request: HttpRequest):
        """
        Saisie des alternatives de tous les produits recommandés d'une combinaison
        problématique × classe sociale. Les règles métier sont celles du modèle
        (AlternativeRecommandation.full_clean) ; tout est enregistré ou rien.
        """
        if not self.peut_saisir_en_masse(request):
            raise PermissionDenied
        peut_supprimer = self.has_delete_permission(request)

        donnees = request.POST if request.method == 'POST' else request.GET
        problematique = Problematique.objects.filter(pk=self._entier(donnees.get('problematique_id'))).first()
        classe_sociale = ClasseSociale.objects.filter(pk=self._entier(donnees.get('classe_sociale_id'))).first()
        nb_max = ParametreApplication.get().nb_max_alternatives

        recommandations = []
        if problematique and classe_sociale:
            recommandations = list(
                Recommandation.objects
                .filter(problematique=problematique, classe_sociale=classe_sociale)
                .select_related('article__sous_famille__famille', 'problematique', 'classe_sociale')
                .prefetch_related(Prefetch(
                    'alternatives',
                    queryset=AlternativeRecommandation.objects.order_by('ordre', 'id'),
                ))
                .order_by('ordre', 'article__designation')
            )

        # Liste ordonnée des articles alternatifs par recommandation (état en base par défaut)
        saisie = {
            reco.id: [alternative.article_id for alternative in reco.alternatives.all()]
            for reco in recommandations
        }
        erreurs = {}

        if request.method == 'POST':
            if not recommandations:
                self.message_user(
                    request,
                    'Sélectionnez une problématique et une classe sociale qui ont des produits recommandés.',
                    level=messages.WARNING,
                )
            else:
                ids_postes = {self._entier(v) for v in request.POST.getlist('recommandation_ids')}
                saisie_postee = {}
                for reco in recommandations:
                    if reco.id not in ids_postes:
                        continue
                    article_ids = [
                        self._entier(v) for v in request.POST.getlist(f'alternatives_{reco.id}')
                    ]
                    saisie_postee[reco.id] = list(dict.fromkeys(a for a in article_ids if a is not None))

                erreurs, bilan = self._enregistrer_alternatives(recommandations, saisie_postee, peut_supprimer)
                if not erreurs:
                    self.message_user(
                        request,
                        f"Alternatives enregistrées : {bilan['ajouts']} ajout(s), "
                        f"{bilan['suppressions']} retrait(s), {bilan['reordonnees']} changement(s) d'ordre.",
                        level=messages.SUCCESS,
                    )
                    return redirect(
                        f'{reverse("admin:conseil_vente_alternativerecommandation_saisie_masse")}?'
                        + urlencode({'problematique_id': problematique.pk, 'classe_sociale_id': classe_sociale.pk})
                    )
                saisie.update(saisie_postee)
                self.message_user(
                    request,
                    "Rien n'a été enregistré : corrigez les erreurs signalées ci-dessous.",
                    level=messages.ERROR,
                )

        # Articles à afficher : produits recommandés + alternatives (y compris inactives, déjà en base)
        ids_affiches = {reco.article_id for reco in recommandations}
        for article_ids in saisie.values():
            ids_affiches.update(article_ids)
        articles_affiches = Article.objects.in_bulk(ids_affiches)
        ids_existants = {
            reco.id: {alternative.article_id for alternative in reco.alternatives.all()}
            for reco in recommandations
        }

        lignes = []
        for reco in recommandations:
            alternatives = []
            for article_id in saisie.get(reco.id, []):
                article = articles_affiches.get(article_id)
                if article is None:
                    continue
                alternatives.append({
                    'id': article.id,
                    'designation': article.designation,
                    'ref_nirgescom': article.ref_nirgescom,
                    'prix_detail': format_fcfa(article.prix_detail),
                    'actif': article.actif,
                    'existante': article_id in ids_existants[reco.id],
                })
            lignes.append({
                'recommandation': reco,
                'article': reco.article,
                'prix_detail': format_fcfa(reco.article.prix_detail),
                'image_url': get_article_image_url(reco.article),
                'alternatives': alternatives,
                'erreurs': erreurs.get(reco.id, []),
            })

        # Catalogue proposé à la recherche : articles actifs non recommandés dans la combinaison
        catalogue = []
        if recommandations:
            articles = (
                Article.objects
                .filter(actif=True)
                .exclude(pk__in=[reco.article_id for reco in recommandations])
                .select_related('sous_famille')
                .order_by('designation')
            )
            catalogue = [
                {
                    'id': article.id,
                    'designation': article.designation,
                    'ref': article.ref_nirgescom,
                    'prix': format_fcfa(article.prix_detail),
                    'sous_famille': article.sous_famille.nom if article.sous_famille else '',
                }
                for article in articles
            ]

        url_sans_alternative = None
        if problematique and classe_sociale:
            url_sans_alternative = (
                f'{reverse("admin:conseil_vente_recommandation_changelist")}?'
                + urlencode({
                    'a_alternatives': 'non',
                    'problematique__id__exact': problematique.pk,
                    'classe_sociale__id__exact': classe_sociale.pk,
                })
            )

        context = {
            **self.admin_site.each_context(request),
            'opts': self.model._meta,
            'title': 'Saisie en masse des alternatives',
            'problematiques': Problematique.objects.order_by('ordre', 'libelle'),
            'classes_sociales': ClasseSociale.objects.order_by('ordre', 'libelle'),
            'problematique': problematique,
            'classe_sociale': classe_sociale,
            'problematique_id': str(problematique.pk) if problematique else '',
            'classe_sociale_id': str(classe_sociale.pk) if classe_sociale else '',
            'lignes': lignes,
            'nb_sans_alternative': sum(1 for ligne in lignes if not ligne['alternatives']),
            'catalogue': catalogue,
            'nb_max': nb_max,
            'peut_supprimer': peut_supprimer,
            'url_sans_alternative': url_sans_alternative,
            'url_sans_alternative_global': (
                f'{reverse("admin:conseil_vente_recommandation_changelist")}?a_alternatives=non'
            ),
        }
        return render(request, 'admin/conseil_vente/alternativerecommandation/saisie_masse.html', context)

    def _enregistrer_alternatives(self, recommandations, saisie, peut_supprimer):
        """
        Applique la saisie {recommandation_id: [article_id, ...] ordonnés}.
        Retourne (erreurs par recommandation, bilan). En cas d'erreur, rien n'est enregistré.
        """
        erreurs = {}
        bilan = {'ajouts': 0, 'suppressions': 0, 'reordonnees': 0}
        ids_demandes = {a for article_ids in saisie.values() for a in article_ids}
        articles = Article.objects.in_bulk(ids_demandes)

        with transaction.atomic():
            for reco in recommandations:
                if reco.id not in saisie:
                    continue
                voulues = saisie[reco.id]
                existantes = {
                    alternative.article_id: alternative
                    for alternative in AlternativeRecommandation.objects.select_for_update().filter(recommandation=reco)
                }

                a_supprimer = [alt for article_id, alt in existantes.items() if article_id not in voulues]
                if a_supprimer and not peut_supprimer:
                    erreurs.setdefault(reco.id, []).append(
                        "Vous n'avez pas le droit de retirer une alternative existante."
                    )
                    continue
                for alternative in a_supprimer:
                    alternative.delete()
                    bilan['suppressions'] += 1

                for ordre, article_id in enumerate(voulues):
                    alternative = existantes.get(article_id)
                    if alternative is not None:
                        if alternative.ordre != ordre:
                            alternative.ordre = ordre
                            alternative.save(update_fields=['ordre'])
                            bilan['reordonnees'] += 1
                        continue

                    article = articles.get(article_id)
                    if article is None:
                        erreurs.setdefault(reco.id, []).append(f'Article introuvable (id {article_id}).')
                        continue
                    alternative = AlternativeRecommandation(
                        recommandation=reco, article=article, ordre=ordre,
                    )
                    try:
                        alternative.full_clean()
                    except ValidationError as e:
                        erreurs.setdefault(reco.id, []).extend(
                            f'{article.designation} : {message}' for message in e.messages
                        )
                        continue
                    alternative.save()
                    bilan['ajouts'] += 1

            if erreurs:
                transaction.set_rollback(True)

        return erreurs, bilan


@admin.register(ParametreApplication)
class ParametreApplicationAdmin(admin.ModelAdmin):
    """Ligne unique : pas d'ajout si elle existe, pas de suppression, la liste ouvre directement la fiche."""
    fields = ('nb_max_alternatives',)

    def has_add_permission(self, request):
        return super().has_add_permission(request) and not ParametreApplication.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False

    def changelist_view(self, request, extra_context=None):
        if not self.has_view_or_change_permission(request):
            raise PermissionDenied
        parametres = ParametreApplication.get()
        return redirect(reverse('admin:conseil_vente_parametreapplication_change', args=[parametres.pk]))

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        if obj.nb_max_alternatives:
            nb_depassements = (
                Recommandation.objects
                .annotate(nb=Count('alternatives'))
                .filter(nb__gt=obj.nb_max_alternatives)
                .count()
            )
            if nb_depassements:
                self.message_user(
                    request,
                    f'{nb_depassements} produit(s) ont plus de {obj.nb_max_alternatives} alternative(s) : '
                    f'seules les {obj.nb_max_alternatives} premières seront proposées en boutique.',
                    level=messages.WARNING,
                )


# ─── POINTS DE VENTE ─────────────────────────────────────────────────────────

class AffectationPDVHistoriqueInline(admin.TabularInline):
    model = AffectationPDV
    extra = 0
    fields = ('point_de_vente', 'date_debut', 'date_fin', 'actif')
    readonly_fields = ('point_de_vente', 'date_debut', 'date_fin', 'actif')
    can_delete = False
    show_change_link = True
    ordering = ('-date_debut',)
    verbose_name = 'Historique d\'affectation'
    verbose_name_plural = 'Historique des affectations'

    def has_add_permission(self, request, obj=None):
        return False


class UtilisateursActuelsPDVInline(admin.TabularInline):
    model = AffectationPDV
    fk_name = 'point_de_vente'
    extra = 0
    fields = ('user', 'date_debut')
    readonly_fields = ('user', 'date_debut')
    can_delete = False
    verbose_name = 'Utilisateur actuellement affecte'
    verbose_name_plural = 'Utilisateurs actuellement affectes'

    def get_queryset(self, request):
        return (
            super()
            .get_queryset(request)
            .filter(actif=True, date_fin__isnull=True)
            .select_related('user')
        )

    def has_add_permission(self, request, obj=None):
        return False


class AffectationPDVActionForm(ActionForm):
    point_de_vente = forms.ModelChoiceField(
        queryset=PointDeVente.objects.none(),
        required=False,
        label='Nouveau point de vente',
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['point_de_vente'].queryset = PointDeVente.objects.filter(actif=True).order_by('nom')


@admin.register(AffectationPDV)
class AffectationPDVAdmin(admin.ModelAdmin):
    list_display = ('user', 'point_de_vente', 'date_debut', 'date_fin', 'statut_affectation')
    list_filter = ('actif', 'point_de_vente', 'date_debut')
    search_fields = ('user__username', 'user__first_name', 'user__last_name', 'point_de_vente__nom')
    autocomplete_fields = ('user', 'point_de_vente')
    ordering = ('-date_debut', '-id')

    def get_queryset(self, request):
        return super().get_queryset(request).select_related('user', 'point_de_vente')

    def statut_affectation(self, obj):
        if obj.actif and obj.date_fin is None:
            return badge('Active', 'vert')
        return badge('Cloturee', 'gris')
    statut_affectation.short_description = 'Statut'

@admin.register(PointDeVente)
class PointDeVenteAdmin(admin.ModelAdmin):
    list_display = ('nom', 'ville', 'nb_conseils', 'statut_actif')
    search_fields = ('nom', 'ville')
    list_editable = ('actif',) if False else ()  # activé manuellement si besoin
    inlines = [UtilisateursActuelsPDVInline]

    def nb_conseils(self, obj):
        return obj.conseils.count()
    nb_conseils.short_description = 'Conseils tracés'

    def statut_actif(self, obj):
        return badge('Actif', 'vert') if obj.actif else badge('Inactif', 'gris')
    statut_actif.short_description = 'Statut'


admin.site.unregister(User)


@admin.register(User)
class UserAdmin(DjangoUserAdmin):
    inlines = [AffectationPDVHistoriqueInline]
    actions = ['affecter_a_un_nouveau_pdv']
    action_form = AffectationPDVActionForm

    def affecter_a_un_nouveau_pdv(self, request, queryset):
        pdv_id = request.POST.get('point_de_vente')
        if not pdv_id:
            self.message_user(
                request,
                "Selectionnez d'abord un point de vente dans la liste d'actions.",
                level=messages.WARNING,
            )
            return

        pdv = PointDeVente.objects.filter(pk=pdv_id, actif=True).first()
        if pdv is None:
            self.message_user(
                request,
                "Le point de vente selectionne est introuvable ou inactif.",
                level=messages.ERROR,
            )
            return

        compteur = 0
        for user in queryset:
            AffectationPDV.affecter(user, pdv)
            compteur += 1

        self.message_user(
            request,
            f"{compteur} utilisateur(s) affecte(s) a {pdv.nom}.",
            level=messages.SUCCESS,
        )
    affecter_a_un_nouveau_pdv.short_description = 'Affecter a un nouveau PDV'


COULEURS_STATUT_ARTICLE = {
    ConseilArticle.STATUT_CONSEILLE: 'vert',
    ConseilArticle.STATUT_REMPLACE:  'bleu',
    ConseilArticle.STATUT_RETIRE:    'rouge',
}


class ConseilArticleInline(admin.TabularInline):
    """Chaque produit prévu par la recommandation, avec ce qui lui est arrivé en boutique."""
    model     = ConseilArticle
    extra     = 0
    fields    = ('article', 'statut_produit', 'article_substitut')
    readonly_fields = ('article', 'statut_produit', 'article_substitut')
    can_delete = False
    verbose_name        = 'Produit prévu'
    verbose_name_plural = 'Produits prévus (statut en boutique et produit vendu à la place)'

    def get_queryset(self, request):
        return super().get_queryset(request).select_related('article', 'article_substitut').order_by('id')

    def has_add_permission(self, request, obj=None):
        return False

    def statut_produit(self, obj):
        return badge(obj.get_statut_display(), COULEURS_STATUT_ARTICLE.get(obj.statut, 'gris'))
    statut_produit.short_description = 'Statut'


@admin.register(ConseilEffectue)
class ConseilEffectueAdmin(admin.ModelAdmin):
    list_display    = (
        'date_conseil', 'point_de_vente', 'problematique',
        'classe_sociale', 'nb_articles_conseilles', 'total_vendu', 'nb_ruptures_affiche',
        'statut_bon', 'statut_synchro'
    )
    list_filter     = ('statut', 'point_de_vente', 'problematique', 'classe_sociale', 'synchronise')
    search_fields   = ('point_de_vente__nom', 'compte_generique', 'traite_par')
    readonly_fields = ('date_conseil', 'point_de_vente', 'problematique',
                       'classe_sociale', 'compte_generique', 'synchronise',
                       'statut', 'date_impression', 'date_encaissement', 'traite_par',
                       'resume_vente')
    inlines         = [ConseilArticleInline]

    def get_queryset(self, request):
        # Totaux calculés sur les produits réellement vendus (substituts compris, retirés exclus)
        return (
            super().get_queryset(request)
            .select_related('point_de_vente', 'problematique', 'classe_sociale')
            .avec_totaux()
            .annotate(nb_ruptures=Count(
                'articles', filter=~Q(articles__statut=ConseilArticle.STATUT_CONSEILLE),
            ))
        )

    def has_add_permission(self, request):
        return False  # Les conseils sont créés par l'interface vendeur uniquement

    def nb_articles_conseilles(self, obj):
        return obj.nb_articles
    nb_articles_conseilles.short_description = 'Produits vendus'
    nb_articles_conseilles.admin_order_field = 'nb_articles'

    def total_vendu(self, obj):
        return f'{format_fcfa(obj.total)} FCFA'
    total_vendu.short_description = 'Total'
    total_vendu.admin_order_field = 'total'

    def nb_ruptures_affiche(self, obj):
        return badge(str(obj.nb_ruptures), 'orange') if obj.nb_ruptures else '—'
    nb_ruptures_affiche.short_description = 'Ruptures'
    nb_ruptures_affiche.admin_order_field = 'nb_ruptures'

    def resume_vente(self, obj):
        return f'{obj.nb_articles} produit(s) vendu(s) — {format_fcfa(obj.total)} FCFA'
    resume_vente.short_description = 'Vendu (bon de caisse)'

    def statut_bon(self, obj):
        couleurs = {
            ConseilEffectue.STATUT_EN_ATTENTE: 'orange',
            ConseilEffectue.STATUT_IMPRIME: 'bleu',
            ConseilEffectue.STATUT_ENCAISSE: 'vert',
        }
        return badge(obj.get_statut_display(), couleurs.get(obj.statut, 'gris'))
    statut_bon.short_description = 'Bon de commande'

    def statut_synchro(self, obj):
        if obj.synchronise:
            return badge('Synchronisé', 'vert')
        return badge('Hors ligne', 'orange')
    statut_synchro.short_description = 'Synchro'


class StatutRuptureFilter(admin.SimpleListFilter):
    title          = 'statut'
    parameter_name = 'statut'

    def lookups(self, request, model_admin):
        return [
            (statut, libelle) for statut, libelle in ConseilArticle.STATUT_CHOICES
            if statut != ConseilArticle.STATUT_CONSEILLE
        ]

    def queryset(self, request, queryset):
        if self.value():
            return queryset.filter(statut=self.value())
        return queryset


@admin.register(RuptureDeclaree)
class RuptureDeclareeAdmin(admin.ModelAdmin):
    """Statistiques des ruptures : produits retirés ou remplacés en boutique (lecture seule)."""
    list_display   = (
        'date_rupture', 'point_de_vente', 'compte', 'produit_prevu',
        'statut_rupture', 'produit_substitut', 'problematique',
    )
    list_filter    = (
        StatutRuptureFilter, 'conseil__point_de_vente', ('conseil__date_conseil', admin.DateFieldListFilter),
        'conseil__problematique', 'conseil__classe_sociale',
    )
    date_hierarchy = 'conseil__date_conseil'
    search_fields  = (
        'article__designation', 'article__ref_nirgescom',
        'article_substitut__designation', 'article_substitut__ref_nirgescom',
    )
    ordering       = ('-conseil__date_conseil', '-id')
    fields         = (
        'date_rupture', 'point_de_vente', 'compte', 'lien_conseil',
        'article', 'statut', 'article_substitut',
    )
    readonly_fields = fields
    list_select_related = (
        'conseil__point_de_vente', 'conseil__problematique', 'article', 'article_substitut',
    )

    def get_queryset(self, request):
        return super().get_queryset(request).exclude(statut=ConseilArticle.STATUT_CONSEILLE)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def date_rupture(self, obj):
        return obj.conseil.date_conseil
    date_rupture.short_description = 'Date'
    date_rupture.admin_order_field = 'conseil__date_conseil'

    def point_de_vente(self, obj):
        return obj.conseil.point_de_vente
    point_de_vente.short_description = 'Point de vente'
    point_de_vente.admin_order_field = 'conseil__point_de_vente__nom'

    def compte(self, obj):
        return obj.conseil.compte_generique or '—'
    compte.short_description = 'Compte'
    compte.admin_order_field = 'conseil__compte_generique'

    def problematique(self, obj):
        return obj.conseil.problematique or '—'
    problematique.short_description = 'Problématique'

    def produit_prevu(self, obj):
        return obj.article
    produit_prevu.short_description = 'Produit prévu'
    produit_prevu.admin_order_field = 'article__designation'

    def statut_rupture(self, obj):
        return badge(obj.get_statut_display(), COULEURS_STATUT_ARTICLE.get(obj.statut, 'gris'))
    statut_rupture.short_description = 'Statut'
    statut_rupture.admin_order_field = 'statut'

    def produit_substitut(self, obj):
        return obj.article_substitut or '—'
    produit_substitut.short_description = 'Vendu à la place'

    def lien_conseil(self, obj):
        url = reverse('admin:conseil_vente_conseileffectue_change', args=[obj.conseil_id])
        return format_html('<a href="{}">{}</a>', url, obj.conseil.numero_bc)
    lien_conseil.short_description = 'Conseil'


# ─── IMPORT CATALOGUE ────────────────────────────────────────────────────────

@admin.register(ImportCatalogue)
class ImportCatalogueAdmin(admin.ModelAdmin):
    change_list_template = 'admin/conseil_vente/importcatalogue/change_list.html'
    list_display    = (
        'date_import', 'nom_fichier', 'source_badge',
        'statut_badge', 'progression', 'nb_articles_total',
        'nb_articles_crees', 'nb_articles_mis_a_jour',
        'nb_articles_ignores', 'importe_par'
    )
    list_filter     = ('statut', 'source')
    readonly_fields = (
        'nom_fichier', 'source', 'statut', 'nb_articles_total',
        'nb_articles_crees', 'nb_articles_mis_a_jour', 'nb_articles_ignores',
        'erreurs', 'date_import', 'importe_par', 'detail_erreurs'
    )
    ordering        = ('-date_import',)

    def has_add_permission(self, request):
        return False  # L'import se lance depuis la vue dédiée

    def has_change_permission(self, request, obj=None):
        return False  # Logs en lecture seule

    def source_badge(self, obj):
        couleurs = {'nirgescom': 'bleu', 'odoo': 'vert', 'manuel': 'gris'}
        return badge(obj.get_source_display(), couleurs.get(obj.source, 'gris'))
    source_badge.short_description = 'Source'

    def statut_badge(self, obj):
        couleurs = {
            'en_cours': 'orange',
            'succes':   'vert',
            'erreur':   'rouge',
            'partiel':  'orange',
        }
        return badge(obj.get_statut_display(), couleurs.get(obj.statut, 'gris'))
    statut_badge.short_description = 'Statut'

    def progression(self, obj):
        total = obj.nb_articles_total or 0
        traites = obj.nb_articles_crees + obj.nb_articles_mis_a_jour + obj.nb_articles_ignores
        pourcentage = min(100, int((traites / total) * 100)) if total else 0
        couleur = '#417690' if obj.statut == 'en_cours' else '#28a745'
        if obj.statut == 'erreur':
            couleur = '#dc3545'
        elif obj.statut == 'partiel':
            couleur = '#f0ad4e'

        return format_html(
            '<div style="min-width:160px">'
            '<div style="height:10px;background:#e9ecef;border-radius:999px;overflow:hidden;margin-bottom:4px">'
            '<div style="width:{}%;height:100%;background:{}"></div>'
            '</div>'
            '<span style="font-size:11px;color:#495057">{} / {} ({}%)</span>'
            '</div>',
            pourcentage,
            couleur,
            traites,
            total,
            pourcentage,
        )
    progression.short_description = 'Progression'

    def detail_erreurs(self, obj):
        if not obj.erreurs:
            return 'Aucune erreur'
        lignes = obj.erreurs.split('\n')
        html   = '<br>'.join(f'<code style="font-size:11px">{l}</code>' for l in lignes[:20])
        if len(lignes) > 20:
            html += f'<br><em>... et {len(lignes)-20} autres erreurs</em>'
        return mark_safe(html)
    detail_erreurs.short_description = 'Détail des erreurs'

    # ── Vue d'import personnalisée ────────────────────────────────────────────
    def get_urls(self):
        urls = super().get_urls()
        custom = [
            path(
                'lancer-import/',
                self.admin_site.admin_view(self.vue_import),
                name='conseil_vente_import_catalogue'
            ),
        ]
        return custom + urls

    def vue_import(self, request: HttpRequest):
        """
        Vue simple qui lance l'import depuis un formulaire dans l'admin.
        Accessible via le bouton 'Importer catalogue' sur la liste.
        """
        from django.shortcuts import render

        context = {
            **self.admin_site.each_context(request),
            'title':          'Importer le catalogue Nirgescom',
            'opts':           self.model._meta,
            'nirgescom_dir':  getattr(settings, 'NIRGESCOM_IMAGES_DIR', 'Non configuré'),
            'repertoire_images_override': '',
        }

        if request.method == 'POST' and request.FILES.get('fichier_xls'):
            fichier = request.FILES['fichier_xls']
            fichier_sf = request.FILES.get('fichier_sf')
            repertoire_images_override = request.POST.get('repertoire_images_override', '').strip()
            context['repertoire_images_override'] = repertoire_images_override

            suffixe_catalogue = Path(fichier.name).suffix.lower() or '.xls'
            if suffixe_catalogue not in {'.xls', '.xlsx', '.csv'}:
                self.message_user(
                    request,
                    'Format non supporté. Utilisez un fichier .xls, .xlsx ou .csv.',
                    messages.ERROR,
                )
                return render(request, 'admin/conseil_vente/import_catalogue.html', context)

            tmp_dir = Path(tempfile.gettempdir()) / 'sale_advisory_imports'
            tmp_dir.mkdir(parents=True, exist_ok=True)

            with tempfile.NamedTemporaryFile(delete=False, suffix=suffixe_catalogue, dir=tmp_dir) as tmp_xls:
                for chunk in fichier.chunks():
                    tmp_xls.write(chunk)
                chemin_xls = tmp_xls.name

            chemin_sf = None
            if fichier_sf:
                with tempfile.NamedTemporaryFile(delete=False, suffix='.csv', dir=tmp_dir) as tmp_sf:
                    for chunk in fichier_sf.chunks():
                        tmp_sf.write(chunk)
                    chemin_sf = tmp_sf.name

            log_import = None
            try:
                images_dir = repertoire_images_override or getattr(settings, 'NIRGESCOM_IMAGES_DIR', None)

                log_import = ImportCatalogue.objects.create(
                    nom_fichier=fichier.name,
                    source='nirgescom',
                    statut='en_cours',
                    importe_par=request.user.username,
                )

                commande = [
                    sys.executable,
                    'manage.py',
                    'import_catalogue',
                    '--fichier', chemin_xls,
                    '--importe-par', request.user.username,
                    '--import-log-id', str(log_import.pk),
                ]
                if chemin_sf:
                    commande.extend(['--fichier-sf', chemin_sf])
                if images_dir:
                    commande.extend(['--images-dir', images_dir])

                popen_kwargs = {
                    'cwd': settings.BASE_DIR,
                    'stdout': subprocess.DEVNULL,
                    'stderr': subprocess.DEVNULL,
                    'close_fds': True,
                }
                creationflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
                if creationflags:
                    popen_kwargs['creationflags'] = creationflags

                subprocess.Popen(commande, **popen_kwargs)

                self.message_user(
                    request,
                    f'Import lancé en arrière-plan. Suivez son statut dans la ligne #{log_import.pk}.',
                    messages.SUCCESS,
                )

            except Exception as e:
                if log_import is not None:
                    log_import.statut = 'erreur'
                    log_import.erreurs = f'Echec du lancement de l\'import: {e}'
                    log_import.save(update_fields=['statut', 'erreurs'])
                if os.path.exists(chemin_xls):
                    os.unlink(chemin_xls)
                if chemin_sf and os.path.exists(chemin_sf):
                    os.unlink(chemin_sf)
                self.message_user(request, f'Erreur lors de l\'import : {e}', messages.ERROR)

            return redirect(
                reverse('admin:conseil_vente_importcatalogue_changelist')
            )

        return render(request, 'admin/conseil_vente/import_catalogue.html', context)

    def changelist_view(self, request, extra_context=None):
        extra_context = extra_context or {}
        extra_context['import_url'] = reverse('admin:conseil_vente_import_catalogue')
        extra_context['has_running_import'] = ImportCatalogue.objects.filter(statut='en_cours').exists()
        return super().changelist_view(request, extra_context=extra_context)
