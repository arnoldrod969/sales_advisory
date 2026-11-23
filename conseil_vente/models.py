from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.core.validators import MinValueValidator
from django.db.models import Count, Exists, OuterRef, Q, Sum
from django.db.models.functions import Coalesce
from django.utils import timezone


# ─── CATALOGUE ───────────────────────────────────────────────────────────────

class Famille(models.Model):
    code        = models.CharField(max_length=10, unique=True, help_text='Code Nirgescom (ex: 100)')
    nom         = models.CharField(max_length=100)
    description = models.TextField(blank=True)

    class Meta:
        verbose_name        = 'Famille'
        verbose_name_plural = 'Familles'
        ordering            = ['code']

    def __str__(self):
        return f'{self.code} — {self.nom}'


class SousFamille(models.Model):
    code        = models.CharField(max_length=10, unique=True, help_text='Code Nirgescom (ex: 100101)')
    famille     = models.ForeignKey(Famille, on_delete=models.CASCADE, related_name='sous_familles')
    nom         = models.CharField(max_length=150)
    actif       = models.BooleanField(default=True)

    class Meta:
        verbose_name        = 'Sous-famille'
        verbose_name_plural = 'Sous-familles'
        ordering            = ['code']

    def __str__(self):
        return f'{self.code} — {self.nom}'


class Article(models.Model):
    ref_nirgescom = models.CharField(
        max_length=30, unique=True, db_index=True,
        help_text='Code article Nirgescom (ex: 1003150013-)'
    )
    sous_famille  = models.ForeignKey(
        SousFamille, on_delete=models.SET_NULL,
        null=True, blank=True, related_name='articles'
    )
    designation   = models.CharField(max_length=255)
    prix_detail   = models.DecimalField(
        max_digits=12, decimal_places=0,
        validators=[MinValueValidator(0)],
        help_text='Prix de vente en FCFA'
    )
    # Données sensibles — masquées dans l'interface vendeur
    prix_achat    = models.DecimalField(
        max_digits=12, decimal_places=2,
        null=True, blank=True,
        help_text='Prix d\'achat — confidentiel'
    )
    prix_revient  = models.DecimalField(
        max_digits=12, decimal_places=2,
        null=True, blank=True,
        help_text='Prix de revient — confidentiel'
    )
    # Image
    image_nom     = models.CharField(
        max_length=100, blank=True,
        help_text='Nom du fichier image sans extension (ex: DSC_8469)'
    )
    image_upload = models.ImageField(
        upload_to='articles/',
        blank=True,
        null=True,
        help_text='Image téléversée depuis l\'administration'
    )
    actif         = models.BooleanField(default=True)
    date_import   = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name        = 'Article'
        verbose_name_plural = 'Articles'
        ordering            = ['designation']

    def __str__(self):
        return f'{self.designation} — {int(self.prix_detail):,} FCFA'.replace(',', ' ')

    def get_image_url(self, base_url=None):
        """
        Retourne l'URL de l'image si disponible.
        base_url : préfixe configurable depuis les settings
        """
        if self.image_upload:
            return self.image_upload.url
        if not self.image_nom:
            return None
        if base_url:
            return f'{base_url.rstrip("/")}/{self.image_nom}'
        return self.image_nom


# ─── CONSEIL ─────────────────────────────────────────────────────────────────

class Problematique(models.Model):
    libelle     = models.CharField(max_length=150)
    description = models.TextField(blank=True)
    icone       = models.CharField(
        max_length=10, blank=True,
        help_text='Emoji ou code icône affiché dans l\'interface vendeur'
    )
    ordre       = models.PositiveSmallIntegerField(default=0)

    class Meta:
        verbose_name        = 'Problématique beauté'
        verbose_name_plural = 'Problématiques beauté'
        ordering            = ['ordre', 'libelle']

    def __str__(self):
        return self.libelle


class ClasseSociale(models.Model):
    code        = models.CharField(
        max_length=20, unique=True,
        help_text='Code court imprimé sur le bon de commande à la place du libellé'
    )
    libelle     = models.CharField(max_length=100)
    description = models.TextField(blank=True)
    ordre       = models.PositiveSmallIntegerField(
        default=0,
        help_text='Ordre d\'affichage (du moins cher au plus cher)'
    )

    class Meta:
        verbose_name        = 'Classe sociale'
        verbose_name_plural = 'Classes sociales'
        ordering            = ['ordre']

    def __str__(self):
        return self.libelle


class Recommandation(models.Model):
    problematique  = models.ForeignKey(
        Problematique, on_delete=models.CASCADE, related_name='recommandations'
    )
    classe_sociale = models.ForeignKey(
        ClasseSociale, on_delete=models.CASCADE, related_name='recommandations'
    )
    article        = models.ForeignKey(
        Article, on_delete=models.CASCADE, related_name='recommandations'
    )
    ordre          = models.PositiveSmallIntegerField(
        default=0,
        help_text='Ordre d\'affichage du produit (0 = premier affiché)'
    )

    class Meta:
        verbose_name        = 'Recommandation'
        verbose_name_plural = 'Recommandations'
        ordering            = ['problematique', 'classe_sociale', 'ordre']
        unique_together     = [('problematique', 'classe_sociale', 'article')]

    def __str__(self):
        return f'{self.problematique} × {self.classe_sociale} → {self.article.designation}'

    def get_alternatives(self):
        """
        Articles de remplacement utilisables en boutique, dans l'ordre de préférence :
        uniquement les articles actifs, tronqués au maximum fixé dans les paramètres.
        """
        return type(self).alternatives_groupees([self]).get(self.id, [])

    @staticmethod
    def alternatives_groupees(recos):
        """
        get_alternatives() pour plusieurs recommandations en une seule requête :
        retourne {recommandation_id: [Article, ...]}.
        Une alternative devenue entre-temps produit recommandé de la même combinaison est écartée.
        """
        nb_max = ParametreApplication.get().nb_max_alternatives
        deja_recommande = Recommandation.objects.filter(
            article=OuterRef('article'),
            problematique=OuterRef('recommandation__problematique'),
            classe_sociale=OuterRef('recommandation__classe_sociale'),
        )
        lignes = (
            AlternativeRecommandation.objects
            .filter(recommandation__in=recos, article__actif=True)
            .filter(~Exists(deja_recommande))
            .select_related('article__sous_famille__famille')
            .order_by('ordre', 'id')
        )
        resultat = {}
        for ligne in lignes:
            articles = resultat.setdefault(ligne.recommandation_id, [])
            if not nb_max or len(articles) < nb_max:
                articles.append(ligne.article)
        return resultat


class AlternativeRecommandation(models.Model):
    """
    Article suggéré à la place d'un produit recommandé quand celui-ci est indisponible.
    Valable pour une combinaison problématique × classe sociale précise, pas pour
    l'article dans tout le catalogue. Saisie facultative au back-office : ces suggestions
    s'affichent en premier, mais la dermo-conseillère peut aussi choisir n'importe quel
    article actif du catalogue.
    """
    recommandation = models.ForeignKey(
        Recommandation, on_delete=models.CASCADE, related_name='alternatives'
    )
    article        = models.ForeignKey(
        Article, on_delete=models.CASCADE, related_name='alternative_dans'
    )
    ordre          = models.PositiveSmallIntegerField(
        default=0,
        help_text='Ordre de préférence (0 = proposée en premier)'
    )

    class Meta:
        verbose_name        = 'Alternative'
        verbose_name_plural = 'Alternatives'
        ordering            = ['recommandation', 'ordre', 'id']
        unique_together     = [('recommandation', 'article')]

    def __str__(self):
        return f'{self.recommandation.article.designation} ⇄ {self.article.designation}'

    def clean(self):
        super().clean()
        if not self.recommandation_id or not self.article_id:
            return

        reco = self.recommandation
        if self.article_id == reco.article_id:
            raise ValidationError({
                'article': "Un produit ne peut pas être sa propre alternative.",
            })
        if not self.article.actif:
            raise ValidationError({
                'article': "Seul un article actif peut servir d'alternative.",
            })
        deja_recommande = (
            Recommandation.objects
            .filter(problematique_id=reco.problematique_id, classe_sociale_id=reco.classe_sociale_id)
            .filter(article_id=self.article_id)
            .exists()
        )
        if deja_recommande:
            raise ValidationError({
                'article': "Cet article est déjà recommandé dans cette combinaison problématique × classe.",
            })

        nb_max = ParametreApplication.get().nb_max_alternatives
        if nb_max:
            nb_existantes = (
                type(self).objects
                .filter(recommandation_id=self.recommandation_id)
                .exclude(pk=self.pk)
                .count()
            )
            if nb_existantes >= nb_max:
                raise ValidationError(
                    f"Ce produit a déjà {nb_existantes} alternative(s) : "
                    f"le maximum fixé dans les paramètres est {nb_max}."
                )


class ParametreApplication(models.Model):
    """Réglages modifiables depuis l'administration, sans redéploiement (ligne unique)."""
    nb_max_alternatives = models.PositiveSmallIntegerField(
        null=True, blank=True,
        validators=[MinValueValidator(1)],
        verbose_name="Nombre maximum d'alternatives par produit",
        help_text='Laisser vide pour ne fixer aucune limite.'
    )

    class Meta:
        verbose_name        = 'Paramètres'
        verbose_name_plural = 'Paramètres'

    def __str__(self):
        return "Paramètres de l'application"

    def save(self, *args, **kwargs):
        self.pk = 1
        return super().save(*args, **kwargs)

    @classmethod
    def get(cls):
        parametres, _ = cls.objects.get_or_create(pk=1)
        return parametres


# ─── POINTS DE VENTE & TRAÇABILITÉ ───────────────────────────────────────────

class PointDeVente(models.Model):
    nom      = models.CharField(max_length=150)
    ville    = models.CharField(max_length=100, default='Yaoundé')
    adresse  = models.TextField(blank=True)
    actif    = models.BooleanField(default=True)

    class Meta:
        verbose_name        = 'Point de vente'
        verbose_name_plural = 'Points de vente'
        ordering            = ['nom']

    def __str__(self):
        return f'{self.nom} ({self.ville})'


class AffectationPDV(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='affectations_pdv'
    )
    point_de_vente = models.ForeignKey(
        PointDeVente,
        on_delete=models.CASCADE,
        related_name='affectations_utilisateurs'
    )
    date_debut = models.DateField(default=timezone.localdate)
    date_fin = models.DateField(null=True, blank=True)
    actif = models.BooleanField(default=True)

    class Meta:
        verbose_name = 'Affectation point de vente'
        verbose_name_plural = 'Affectations points de vente'
        ordering = ['-actif', '-date_debut', '-id']
        constraints = [
            models.UniqueConstraint(
                fields=['user'],
                condition=Q(actif=True),
                name='unique_affectation_active_par_utilisateur',
            ),
        ]

    def __str__(self):
        statut = 'active' if self.actif and self.date_fin is None else 'cloturee'
        return f'{self.user} -> {self.point_de_vente} ({statut})'

    def clean(self):
        """Empeche plusieurs affectations actives pour un meme utilisateur."""
        super().clean()
        if not self.actif:
            return

        conflit = (
            type(self).objects
            .filter(user=self.user, actif=True)
            .exclude(pk=self.pk)
            .exists()
        )
        if conflit:
            raise ValidationError({
                'actif': "Cet utilisateur a deja une affectation active.",
            })

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    @classmethod
    def get_pdv_actif(cls, user):
        """Retourne le point de vente actif de l'utilisateur, sinon None."""
        if not user or not getattr(user, 'is_authenticated', False):
            return None

        affectation = (
            cls.objects
            .select_related('point_de_vente')
            .filter(
                user=user,
                actif=True,
                date_fin__isnull=True,
                point_de_vente__actif=True,
            )
            .order_by('-date_debut', '-id')
            .first()
        )
        return affectation.point_de_vente if affectation else None

    def cloturer(self, date_fin=None):
        """Cloture l'affectation en cours en conservant l'historique."""
        if not self.actif and self.date_fin is not None:
            return self

        self.date_fin = date_fin or timezone.localdate()
        self.actif = False
        self.save(update_fields=['date_fin', 'actif'])
        return self

    @classmethod
    def affecter(cls, user, pdv):
        """Cloture l'ancienne affectation active puis cree la nouvelle."""
        if user is None or not getattr(user, 'pk', None):
            raise ValueError("L'utilisateur est obligatoire.")
        if pdv is None or not getattr(pdv, 'pk', None):
            raise ValueError("Le point de vente est obligatoire.")
        if not pdv.actif:
            raise ValueError("Impossible d'affecter un utilisateur a un point de vente inactif.")

        aujourd_hui = timezone.localdate()

        with transaction.atomic():
            affectations_actives = list(
                cls.objects
                .select_for_update()
                .filter(user=user, actif=True)
                .order_by('-date_debut', '-id')
            )

            affectation_existante = next(
                (
                    affectation
                    for affectation in affectations_actives
                    if affectation.point_de_vente_id == pdv.id and affectation.date_fin is None
                ),
                None,
            )
            if affectation_existante:
                return affectation_existante

            for affectation in affectations_actives:
                affectation.cloturer(date_fin=aujourd_hui)

            return cls.objects.create(
                user=user,
                point_de_vente=pdv,
                date_debut=aujourd_hui,
                actif=True,
            )


GROUPE_CAISSIERE = 'Caissière'

# Droits de la dermo-conseillère face à un produit indisponible (attribuables par utilisateur ou par groupe)
PERM_RETIRER_PRODUIT    = 'conseil_vente.retirer_produit_indisponible'
PERM_SUBSTITUER_PRODUIT = 'conseil_vente.substituer_produit_indisponible'


class ConseilEffectueQuerySet(models.QuerySet):

    def avec_totaux(self):
        """
        Annote nb_articles et total sur les seuls produits réellement vendus :
        un produit retiré ne compte pas, un produit remplacé compte au prix de son substitut.
        """
        vendus = ~Q(articles__statut=ConseilArticle.STATUT_RETIRE)
        return self.annotate(
            nb_articles=Count('articles', filter=vendus),
            total=Sum(
                Coalesce('articles__article_substitut__prix_detail', 'articles__article__prix_detail'),
                filter=vendus,
            ),
        )


class ConseilEffectue(models.Model):

    STATUT_EN_ATTENTE = 'en_attente'
    STATUT_IMPRIME    = 'imprime'
    STATUT_ENCAISSE   = 'encaisse'
    STATUT_CHOICES = [
        (STATUT_EN_ATTENTE, 'En attente'),
        (STATUT_IMPRIME,    'Imprimé'),
        (STATUT_ENCAISSE,   'Encaissé'),
    ]

    point_de_vente  = models.ForeignKey(
        PointDeVente, on_delete=models.CASCADE, related_name='conseils'
    )
    problematique   = models.ForeignKey(
        Problematique, on_delete=models.SET_NULL,
        null=True, related_name='conseils'
    )
    classe_sociale  = models.ForeignKey(
        ClasseSociale, on_delete=models.SET_NULL,
        null=True, related_name='conseils'
    )
    compte_generique = models.CharField(
        max_length=100, blank=True,
        help_text='Identifiant du compte utilisé (générique ou nominatif)'
    )
    date_conseil    = models.DateTimeField(auto_now_add=True)
    # En mode hors ligne, le conseil est créé localement puis synchronisé
    synchronise     = models.BooleanField(
        default=True,
        help_text='False = créé hors ligne, en attente de synchronisation'
    )
    # Suivi du bon de commande en caisse
    statut          = models.CharField(
        max_length=20, choices=STATUT_CHOICES,
        default=STATUT_EN_ATTENTE, db_index=True
    )
    date_impression = models.DateTimeField(null=True, blank=True)
    date_encaissement = models.DateTimeField(null=True, blank=True)
    traite_par      = models.CharField(
        max_length=100, blank=True,
        help_text='Compte caisse ayant imprimé / encaissé le bon'
    )

    objects = ConseilEffectueQuerySet.as_manager()

    class Meta:
        verbose_name        = 'Conseil effectué'
        verbose_name_plural = 'Conseils effectués'
        ordering            = ['-date_conseil']
        permissions         = [
            ('retirer_produit_indisponible', 'Peut retirer un produit indisponible'),
            ('substituer_produit_indisponible', 'Peut remplacer un produit indisponible par un produit du catalogue'),
        ]

    def __str__(self):
        # date_conseil est stockée en UTC : l'afficher à l'heure locale (Yaoundé)
        return f'{self.point_de_vente} — {timezone.localtime(self.date_conseil):%d/%m/%Y %H:%M}'

    @property
    def numero_bc(self):
        return f'BC-{self.id:05d}'

    def articles_vendus(self):
        """Articles imprimés sur le bon : substituts compris, produits retirés exclus."""
        lignes = (
            self.articles
            .exclude(statut=ConseilArticle.STATUT_RETIRE)
            .select_related('article__sous_famille__famille', 'article_substitut__sous_famille__famille')
            .order_by('id')
        )
        return [ligne.article_vendu for ligne in lignes]


class ConseilArticle(models.Model):
    """
    Un produit prévu par la recommandation, avec ce qui lui est arrivé en boutique.
    `article` reste toujours le produit prévu ; le produit vendu est `article_vendu`.
    """
    STATUT_CONSEILLE = 'conseille'
    STATUT_REMPLACE  = 'remplace'
    STATUT_RETIRE    = 'retire'
    STATUT_CHOICES = [
        (STATUT_CONSEILLE, 'Conseillé'),
        (STATUT_REMPLACE,  'Remplacé'),
        (STATUT_RETIRE,    'Retiré'),
    ]

    conseil = models.ForeignKey(
        ConseilEffectue, on_delete=models.CASCADE, related_name='articles'
    )
    article = models.ForeignKey(
        Article, on_delete=models.CASCADE, related_name='dans_conseils',
        verbose_name='Produit prévu'
    )
    statut  = models.CharField(
        max_length=20, choices=STATUT_CHOICES,
        default=STATUT_CONSEILLE, db_index=True
    )
    article_substitut = models.ForeignKey(
        Article, on_delete=models.CASCADE,
        null=True, blank=True, related_name='substitue_dans_conseils',
        verbose_name='Produit vendu à la place'
    )

    class Meta:
        verbose_name        = 'Article conseillé'
        verbose_name_plural = 'Articles conseillés'
        unique_together     = [('conseil', 'article')]
        constraints         = [
            models.CheckConstraint(
                condition=(
                    Q(statut='remplace', article_substitut__isnull=False)
                    | (~Q(statut='remplace') & Q(article_substitut__isnull=True))
                ),
                name='substitut_si_et_seulement_si_remplace',
            ),
        ]

    def __str__(self):
        return f'{self.conseil} → {self.article.designation}'

    @property
    def article_vendu(self):
        """Article réellement vendu : None si retiré, le substitut si remplacé."""
        if self.statut == self.STATUT_RETIRE:
            return None
        if self.statut == self.STATUT_REMPLACE:
            return self.article_substitut
        return self.article


class RuptureDeclaree(ConseilArticle):
    """Vue « ruptures » de l'administration : produits retirés ou remplacés en boutique."""

    class Meta:
        proxy               = True
        verbose_name        = 'Rupture déclarée'
        verbose_name_plural = 'Ruptures déclarées'


# ─── IMPORT CATALOGUE ────────────────────────────────────────────────────────

class ImportCatalogue(models.Model):

    STATUT_CHOICES = [
        ('en_cours',  'En cours'),
        ('succes',    'Succès'),
        ('erreur',    'Erreur'),
        ('partiel',   'Succès partiel'),
    ]

    SOURCE_CHOICES = [
        ('nirgescom', 'Export Nirgescom (XLS)'),
        ('odoo',      'Export Odoo (CSV)'),
        ('manuel',    'Saisie manuelle'),
    ]

    nom_fichier         = models.CharField(max_length=255)
    source              = models.CharField(max_length=20, choices=SOURCE_CHOICES, default='nirgescom')
    statut              = models.CharField(max_length=20, choices=STATUT_CHOICES, default='en_cours')
    nb_articles_total   = models.IntegerField(default=0)
    nb_articles_crees   = models.IntegerField(default=0)
    nb_articles_mis_a_jour = models.IntegerField(default=0)
    nb_articles_ignores = models.IntegerField(default=0)
    erreurs             = models.TextField(
        blank=True,
        help_text='Log des erreurs ligne par ligne'
    )
    date_import         = models.DateTimeField(auto_now_add=True)
    importe_par         = models.CharField(max_length=100, blank=True)

    class Meta:
        verbose_name        = 'Import catalogue'
        verbose_name_plural = 'Imports catalogue'
        ordering            = ['-date_import']

    def __str__(self):
        return f'{self.nom_fichier} — {self.get_statut_display()} ({self.date_import:%d/%m/%Y})'
