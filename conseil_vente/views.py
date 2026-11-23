from django.shortcuts import render, get_object_or_404, redirect
from django.http import JsonResponse, HttpResponseForbidden
from django.views.decorators.http import require_GET, require_POST
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.contrib.auth.decorators import login_required
from django.conf import settings
from django.db import transaction
from django.db.models import Count, Max, Q
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
import json
import os

from .models import (
    Problematique, ClasseSociale, Recommandation,
    PointDeVente, ConseilEffectue, ConseilArticle, Article,
    AffectationPDV, GROUPE_CAISSIERE, PERM_RETIRER_PRODUIT, PERM_SUBSTITUER_PRODUIT,
)


def _get_image_url(image_nom):
    """Résout l'URL d'une image article depuis son nom de base."""
    if not image_nom:
        return None
    images_url  = getattr(settings, 'NIRGESCOM_IMAGES_URL', '/media/nirgescom/')
    images_dir  = getattr(settings, 'NIRGESCOM_IMAGES_DIR', None)
    extensions  = getattr(settings, 'NIRGESCOM_IMAGE_EXTENSIONS',
                          ['.jpg', '.JPG', '.png', '.PNG'])

    for ext in extensions:
        if image_nom.lower().endswith(ext.lower()):
            return f'{images_url.rstrip("/")}/{image_nom}'

    if images_dir:
        for ext in extensions:
            if os.path.exists(os.path.join(images_dir, f'{image_nom}{ext}')):
                return f'{images_url.rstrip("/")}/{image_nom}{ext}'

    return None


def _get_article_image_url(article):
    """Priorise l'image téléversée, sinon retombe sur l'image Nirgescom."""
    if getattr(article, 'image_upload', None):
        try:
            return article.image_upload.url
        except ValueError:
            pass
    return _get_image_url(article.image_nom)


def _utilisateur_peut_choisir_pdv(user):
    """Retourne True si l'utilisateur peut choisir manuellement un PDV."""
    return user.is_staff or user.is_superuser


def _est_caissiere(user):
    return user.groups.filter(name=GROUPE_CAISSIERE).exists()


def _peut_utiliser_caisse(user):
    """La caisse est réservée aux caissières (et aux administrateurs)."""
    return _utilisateur_peut_choisir_pdv(user) or _est_caissiere(user)


def _pdv_session(request):
    try:
        pdv_id = request.session.get('point_de_vente_id')
    except Exception:
        pdv_id = None
    if not pdv_id:
        return None
    return PointDeVente.objects.filter(id=pdv_id, actif=True).first()


@login_required
def interface_vendeur(request):
    """Page principale de l'interface vendeur."""
    if _est_caissiere(request.user) and not _utilisateur_peut_choisir_pdv(request.user):
        return redirect('conseil_vente:caisse')

    try:
        pdv_id = request.session.get('point_de_vente_id')
    except Exception:
        pdv_id = None

    point_de_vente = None
    if pdv_id:
        point_de_vente = PointDeVente.objects.filter(id=pdv_id, actif=True).first()

    if _utilisateur_peut_choisir_pdv(request.user) and point_de_vente is None:
        return redirect('conseil_vente:choisir_pdv')

    if not _utilisateur_peut_choisir_pdv(request.user) and point_de_vente is None:
        return redirect('conseil_vente:non_affecte')

    problematiques = Problematique.objects.filter(
        recommandations__isnull=False
    ).distinct().order_by('ordre', 'libelle')

    classes_sociales = ClasseSociale.objects.all().order_by('ordre')

    context = {
        'problematiques':  problematiques,
        'classes_sociales': classes_sociales,
        'point_de_vente':  point_de_vente,
        # Droits face à un produit indisponible : pilotent le bouton « Indisponible »
        'peut_retirer':    request.user.has_perm(PERM_RETIRER_PRODUIT),
        'peut_substituer': request.user.has_perm(PERM_SUBSTITUER_PRODUIT),
    }
    return render(request, 'conseil_vente/interface_vendeur.html', context)


@login_required
def choisir_pdv(request):
    """Permet a un administrateur de choisir le point de vente actif de sa session."""
    if not _utilisateur_peut_choisir_pdv(request.user):
        pdv = AffectationPDV.get_pdv_actif(request.user)
        if pdv is not None:
            try:
                request.session['point_de_vente_id'] = pdv.id
            except Exception:
                pass
        return redirect('conseil_vente:interface')

    if request.method == 'POST':
        pdv = get_object_or_404(
            PointDeVente.objects.filter(actif=True),
            pk=request.POST.get('point_de_vente_id'),
        )
        try:
            request.session['point_de_vente_id'] = pdv.id
        except Exception:
            pass
        suivant = request.POST.get('next')
        if suivant and url_has_allowed_host_and_scheme(suivant, allowed_hosts={request.get_host()}):
            return redirect(suivant)
        return redirect('conseil_vente:interface')

    try:
        pdv_actuel_id = request.session.get('point_de_vente_id')
    except Exception:
        pdv_actuel_id = None

    context = {
        'points_de_vente': PointDeVente.objects.filter(actif=True).order_by('nom'),
        'pdv_actuel_id': pdv_actuel_id,
        'next': request.GET.get('next', ''),
    }
    return render(request, 'conseil_vente/choisir_pdv.html', context)


@login_required
def non_affecte(request):
    """Affiche un message clair si le vendeur n'a aucune affectation active."""
    return render(request, 'conseil_vente/non_affecte.html', status=403)


@login_required
@require_GET
def api_recommandations(request):
    """
    API JSON — retourne les articles recommandés pour une
    combinaison problématique × classe sociale.
    """
    pb_id = request.GET.get('problematique_id')
    cs_id = request.GET.get('classe_sociale_id')

    if not pb_id or not cs_id:
        return JsonResponse({'erreur': 'Paramètres manquants'}, status=400)

    recos = (
        Recommandation.objects
        .filter(
            problematique_id=pb_id,
            classe_sociale_id=cs_id,
            article__actif=True
        )
        .select_related('article__sous_famille__famille')
        .order_by('ordre')
    )
    alternatives = Recommandation.alternatives_groupees(recos)

    articles = []
    for reco in recos:
        article = _article_en_json(reco.article)
        article['alternatives'] = [_article_en_json(a) for a in alternatives.get(reco.id, [])]
        articles.append(article)

    return JsonResponse({'articles': articles})


def _article_en_json(a):
    """Champs d'un article visibles par la vendeuse (jamais prix_achat / prix_revient)."""
    return {
        'id':           a.id,
        'ref':          a.ref_nirgescom,
        'nom':          a.designation,
        'prix':         int(a.prix_detail),
        'sous_famille': str(a.sous_famille) if a.sous_famille else '',
        'image_url':    _get_article_image_url(a),
    }


def _version_catalogue():
    """Signature du catalogue actif : change dès qu'un article est ajouté, modifié ou désactivé."""
    infos = Article.objects.aggregate(
        nb_actifs=Count('id', filter=Q(actif=True)), dernier_id=Max('id'), derniere_maj=Max('date_import'),
    )
    derniere_maj = infos['derniere_maj'].timestamp() if infos['derniere_maj'] else 0
    return f"{infos['nb_actifs']}-{infos['dernier_id'] or 0}-{derniere_maj:.0f}"


@login_required
@require_GET
def api_catalogue(request):
    """
    API JSON — catalogue actif dans lequel la dermo-conseillère choisit un produit de remplacement.
    La page le garde sur l'appareil pour que la recherche fonctionne aussi hors ligne.
    Si `version` correspond au catalogue actuel, renvoie seulement {"a_jour": true}.
    """
    if not request.user.has_perm(PERM_SUBSTITUER_PRODUIT):
        return JsonResponse({'erreur': "Vous n'avez pas le droit de remplacer un produit."}, status=403)

    version = _version_catalogue()
    if request.GET.get('version') == version:
        return JsonResponse({'a_jour': True, 'version': version})

    articles = (
        Article.objects
        .filter(actif=True)
        .select_related('sous_famille__famille')
        .order_by('designation')
    )
    return JsonResponse({'version': version, 'articles': [_article_en_json(a) for a in articles]})


@login_required
@require_GET
def api_recommandation_counts(request):
    """Retourne le nombre de produits recommandes par classe sociale pour une problematique."""
    pb_id = request.GET.get('problematique_id')
    if not pb_id:
        return JsonResponse({'erreur': 'Paramètre problematique_id manquant'}, status=400)

    counts = {
        str(item['classe_sociale_id']): item['total']
        for item in (
            Recommandation.objects
            .filter(problematique_id=pb_id, article__actif=True)
            .values('classe_sociale_id')
            .annotate(total=Count('id'))
        )
    }
    return JsonResponse({'counts': counts})


class ErreurConseil(Exception):
    """Conseil refusé : message en français pour la vendeuse et code HTTP associé."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.message = message
        self.status  = status


STATUTS_PRODUIT = {
    ConseilArticle.STATUT_CONSEILLE,
    ConseilArticle.STATUT_REMPLACE,
    ConseilArticle.STATUT_RETIRE,
}


def _entier(valeur, message):
    """Convertit un identifiant reçu en JSON, sinon refuse le conseil."""
    if isinstance(valeur, bool):
        raise ErreurConseil(message)
    try:
        return int(valeur)
    except (TypeError, ValueError):
        raise ErreurConseil(message)


def _lire_produits(data):
    """
    Normalise la liste des produits du conseil en [(article_id, statut, substitut_id)].
    `produits` est prioritaire ; l'ancien `article_ids` (files hors ligne d'avant la mise
    à jour) reste accepté et vaut « tous conseillés ».
    """
    if data.get('produits') is None:
        article_ids = data.get('article_ids') or []
        if not isinstance(article_ids, list):
            raise ErreurConseil('Liste de produits invalide.')
        ids = [_entier(article_id, 'Produit invalide.') for article_id in article_ids]
        return [
            (article_id, ConseilArticle.STATUT_CONSEILLE, None)
            for article_id in dict.fromkeys(ids)
        ], False

    produits = data['produits']
    if not isinstance(produits, list):
        raise ErreurConseil('Liste de produits invalide.')

    lignes = []
    for produit in produits:
        if not isinstance(produit, dict):
            raise ErreurConseil('Produit invalide.')
        article_id = _entier(produit.get('article_id'), 'Produit invalide.')
        statut     = produit.get('statut')
        if statut not in STATUTS_PRODUIT:
            raise ErreurConseil(f'Statut de produit inconnu : « {statut} ».')
        substitut_id = None
        if statut == ConseilArticle.STATUT_REMPLACE:
            substitut_id = _entier(produit.get('substitut_id'), 'Alternative manquante pour le produit remplacé.')
        lignes.append((article_id, statut, substitut_id))

    ids = [article_id for article_id, _, _ in lignes]
    if len(ids) != len(set(ids)):
        raise ErreurConseil('Un même produit figure plusieurs fois dans le conseil.')
    return lignes, True


def _creer_conseil(request, data, synchronise, depuis_file_hors_ligne=False):
    """
    Valide puis enregistre un conseil (commun à api/conseil/ et api/sync/).
    Retourne (conseil, nb_articles_vendus) ; lève ErreurConseil si le conseil est refusé.
    `depuis_file_hors_ligne` : conseil validé hors ligne puis rejoué, accepté même si son
    produit de remplacement a été désactivé entre-temps (sinon la vente serait perdue).
    """
    if not isinstance(data, dict):
        raise ErreurConseil('Données de conseil invalides.')

    pb_id  = data.get('problematique_id')
    cs_id  = data.get('classe_sociale_id')
    pdv_id = data.get('point_de_vente_id') or request.session.get('point_de_vente_id')
    if not pb_id or not cs_id or not pdv_id:
        raise ErreurConseil('Champs obligatoires manquants.')

    pdv = PointDeVente.objects.filter(id=_entier(pdv_id, 'Point de vente invalide.'), actif=True).first()
    if pdv is None:
        raise ErreurConseil('Point de vente introuvable ou inactif.', status=404)
    pb = Problematique.objects.filter(id=_entier(pb_id, 'Problématique invalide.')).first()
    if pb is None:
        raise ErreurConseil('Problématique introuvable.', status=404)
    cs = ClasseSociale.objects.filter(id=_entier(cs_id, 'Classe sociale invalide.')).first()
    if cs is None:
        raise ErreurConseil('Classe sociale introuvable.', status=404)

    lignes, format_produits = _lire_produits(data)
    statuts = {statut for _, statut, _ in lignes}

    if ConseilArticle.STATUT_RETIRE in statuts and not request.user.has_perm(PERM_RETIRER_PRODUIT):
        raise ErreurConseil("Vous n'avez pas le droit de retirer un produit du conseil.", status=403)
    if ConseilArticle.STATUT_REMPLACE in statuts and not request.user.has_perm(PERM_SUBSTITUER_PRODUIT):
        raise ErreurConseil("Vous n'avez pas le droit de remplacer un produit indisponible.", status=403)

    # Un produit retiré ou remplacé doit faire partie de la recommandation affichée
    ids_modifies = [
        article_id for article_id, statut, _ in lignes
        if statut != ConseilArticle.STATUT_CONSEILLE
    ]
    recos = {
        reco.article_id: reco
        for reco in Recommandation.objects.filter(
            problematique=pb, classe_sociale=cs, article_id__in=ids_modifies,
        )
    }

    # Produits de remplacement : choisis librement dans le catalogue, mais chacun une seule fois
    # et jamais un produit déjà prévu dans ce conseil
    ids_prevus = {article_id for article_id, _, _ in lignes}
    ids_substituts = [substitut_id for _, _, substitut_id in lignes if substitut_id is not None]
    substituts = {
        article.id: article
        for article in Article.objects.filter(id__in=ids_substituts).only('id', 'designation', 'actif')
    }
    if len(ids_substituts) != len(set(ids_substituts)):
        raise ErreurConseil('Un même produit ne peut pas remplacer deux produits du conseil.')

    a_creer = []
    articles_actifs = set(
        Article.objects
        .filter(id__in=ids_prevus, actif=True)
        .values_list('id', flat=True)
    )
    for article_id, statut, substitut_id in lignes:
        if statut == ConseilArticle.STATUT_CONSEILLE:
            # Comme avant : un article inconnu ou désactivé entre-temps est ignoré sans bloquer le conseil
            if article_id in articles_actifs:
                a_creer.append(ConseilArticle(article_id=article_id, statut=statut))
            continue

        reco = recos.get(article_id)
        if reco is None:
            raise ErreurConseil(f'Le produit {article_id} ne fait pas partie de cette recommandation.')

        if statut == ConseilArticle.STATUT_REMPLACE:
            substitut = substituts.get(substitut_id)
            if substitut is None or not (substitut.actif or depuis_file_hors_ligne):
                raise ErreurConseil(
                    f"Le produit choisi pour remplacer « {reco.article.designation} » "
                    "n'existe pas ou n'est plus actif."
                )
            if substitut_id == article_id:
                raise ErreurConseil(f"« {reco.article.designation} » ne peut pas se remplacer lui-même.")
            if substitut_id in ids_prevus:
                raise ErreurConseil(
                    f"« {substitut.designation} » figure déjà dans le conseil : "
                    f"il ne peut pas remplacer « {reco.article.designation} »."
                )
        a_creer.append(ConseilArticle(article_id=article_id, statut=statut, article_substitut_id=substitut_id))

    nb_vendus = sum(1 for ligne in a_creer if ligne.statut != ConseilArticle.STATUT_RETIRE)
    if format_produits and nb_vendus == 0:
        raise ErreurConseil('Aucun produit à vendre : au moins un produit doit rester sur le bon.')

    with transaction.atomic():
        conseil = ConseilEffectue.objects.create(
            point_de_vente=pdv,
            problematique=pb,
            classe_sociale=cs,
            compte_generique=request.user.username,
            synchronise=synchronise,
        )
        for ligne in a_creer:
            ligne.conseil = conseil
        ConseilArticle.objects.bulk_create(a_creer)

    return conseil, nb_vendus


@login_required
@require_POST
def api_enregistrer_conseil(request):
    """
    API JSON — enregistre un conseil effectué en base.
    Corps attendu :
    {
      "problematique_id": 1,
      "classe_sociale_id": 2,
      "point_de_vente_id": 3,   // optionnel si en session
      "hors_ligne": false,
      "produits": [
        {"article_id": 10, "statut": "conseille"},
        {"article_id": 15, "statut": "retire"},
        {"article_id": 22, "statut": "remplace", "substitut_id": 31}
      ]
    }
    L'ancien champ "article_ids": [10, 15, 22] reste accepté (tous conseillés).
    """
    try:
        data = json.loads(request.body)
    except json.JSONDecodeError:
        return JsonResponse({'erreur': 'JSON invalide'}, status=400)

    try:
        conseil, nb_vendus = _creer_conseil(
            request, data, synchronise=not (isinstance(data, dict) and data.get('hors_ligne', False)),
        )
    except ErreurConseil as erreur:
        return JsonResponse({'erreur': erreur.message}, status=erreur.status)

    # Le bon n'est pas imprimé ici : il part en caisse avec le statut « en attente ».
    return JsonResponse({
        'succes':      True,
        'conseil_id':  conseil.id,
        'numero_bc':   conseil.numero_bc,
        'nb_articles': nb_vendus,
    })


@login_required
@require_POST
def api_sync_hors_ligne(request):
    """
    Synchronise les conseils créés hors ligne et stockés localement.
    Corps attendu : {"conseils": [ {...}, {...} ]}
    Même structure que api_enregistrer_conseil pour chaque item ; un conseil refusé
    est compté dans syncs_ko et son motif ajouté à erreurs.
    """
    try:
        data = json.loads(request.body)
    except json.JSONDecodeError:
        return JsonResponse({'erreur': 'JSON invalide'}, status=400)

    conseils_data = data.get('conseils', []) if isinstance(data, dict) else []
    syncs_ok  = 0
    syncs_ko  = 0
    erreurs   = []

    for numero, item in enumerate(conseils_data, start=1):
        try:
            _creer_conseil(request, item, synchronise=True, depuis_file_hors_ligne=True)
            syncs_ok += 1
        except ErreurConseil as erreur:
            syncs_ko += 1
            erreurs.append(f'Conseil n°{numero} : {erreur.message}')
        except Exception:
            syncs_ko += 1
            erreurs.append(f'Conseil n°{numero} : erreur inattendue lors de l\'enregistrement.')

    return JsonResponse({'syncs_ok': syncs_ok, 'syncs_ko': syncs_ko, 'erreurs': erreurs})


@login_required
def caisse(request):
    """Interface caissière : bons de commande à imprimer pour le PDV actif."""
    if not _peut_utiliser_caisse(request.user):
        return redirect('conseil_vente:interface')

    point_de_vente = _pdv_session(request)
    if point_de_vente is None:
        if _utilisateur_peut_choisir_pdv(request.user):
            return redirect(f"{reverse('conseil_vente:choisir_pdv')}?next={reverse('conseil_vente:caisse')}")
        return redirect('conseil_vente:non_affecte')

    return render(request, 'conseil_vente/caisse.html', {'point_de_vente': point_de_vente})


def _bon_en_json(conseil):
    """Bon de caisse ; nb_articles et total viennent de avec_totaux() (produits vendus seulement)."""
    return {
        'id':           conseil.id,
        'numero':       conseil.numero_bc,
        'date':         timezone.localtime(conseil.date_conseil).strftime('%d/%m/%Y %H:%M'),
        'heure':        timezone.localtime(conseil.date_conseil).strftime('%H:%M'),
        'vendeur':      conseil.compte_generique,
        'problematique': str(conseil.problematique) if conseil.problematique else '',
        'classe_code':  conseil.classe_sociale.code if conseil.classe_sociale else '',
        'nb_articles':  conseil.nb_articles,
        'total':        int(conseil.total or 0),
        'statut':       conseil.statut,
        'traite_par':   conseil.traite_par,
        'print_url':    reverse('conseil_vente:imprimer_conseil', args=[conseil.id]),
    }


@login_required
@require_GET
def api_caisse_bons(request):
    """Liste des bons du PDV actif : en attente, puis imprimés du jour non encaissés."""
    if not _peut_utiliser_caisse(request.user):
        return JsonResponse({'erreur': 'Accès réservé à la caisse'}, status=403)

    point_de_vente = _pdv_session(request)
    if point_de_vente is None:
        return JsonResponse({'erreur': 'Aucun point de vente actif'}, status=400)

    bons = (
        ConseilEffectue.objects
        .filter(point_de_vente=point_de_vente)
        .select_related('problematique', 'classe_sociale')
        .avec_totaux()
    )
    en_attente = bons.filter(statut=ConseilEffectue.STATUT_EN_ATTENTE).order_by('date_conseil')
    # Intervalle plutôt que __date : sous MySQL, __date dépend des tables de fuseaux horaires
    debut_journee = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
    imprimes = (
        bons.filter(
            statut=ConseilEffectue.STATUT_IMPRIME,
            date_impression__gte=debut_journee,
        )
        .order_by('-date_impression')[:50]
    )

    return JsonResponse({
        'en_attente': [_bon_en_json(c) for c in en_attente],
        'imprimes':   [_bon_en_json(c) for c in imprimes],
    })


@login_required
@require_POST
def api_caisse_statut(request, conseil_id):
    """
    Fait avancer un bon : en_attente → imprime → encaisse.
    Corps attendu : {"statut": "imprime"} ou {"statut": "encaisse"}.
    Réimprimer un bon déjà imprimé est autorisé (statut inchangé).
    """
    if not _peut_utiliser_caisse(request.user):
        return JsonResponse({'erreur': 'Accès réservé à la caisse'}, status=403)

    point_de_vente = _pdv_session(request)
    if point_de_vente is None:
        return JsonResponse({'erreur': 'Aucun point de vente actif'}, status=400)

    try:
        statut = json.loads(request.body).get('statut')
    except (json.JSONDecodeError, AttributeError):
        return JsonResponse({'erreur': 'JSON invalide'}, status=400)

    transitions = {
        ConseilEffectue.STATUT_IMPRIME: {
            'depuis': [ConseilEffectue.STATUT_EN_ATTENTE, ConseilEffectue.STATUT_IMPRIME],
            'champ_date': 'date_impression',
        },
        ConseilEffectue.STATUT_ENCAISSE: {
            'depuis': [ConseilEffectue.STATUT_IMPRIME],
            'champ_date': 'date_encaissement',
        },
    }
    if statut not in transitions:
        return JsonResponse({'erreur': 'Statut invalide'}, status=400)

    conseil = get_object_or_404(ConseilEffectue, pk=conseil_id, point_de_vente=point_de_vente)
    regle = transitions[statut]
    if conseil.statut not in regle['depuis']:
        return JsonResponse(
            {'erreur': f'Bon déjà {conseil.get_statut_display().lower()}', 'statut': conseil.statut},
            status=409,
        )

    # Une réimpression ne réécrit pas la date de première impression
    if not (statut == conseil.statut == ConseilEffectue.STATUT_IMPRIME):
        conseil.statut = statut
        setattr(conseil, regle['champ_date'], timezone.now())
        conseil.traite_par = request.user.username
        conseil.save(update_fields=['statut', regle['champ_date'], 'traite_par'])

    return JsonResponse({
        'succes':    True,
        'statut':    conseil.statut,
        'print_url': reverse('conseil_vente:imprimer_conseil', args=[conseil.id]),
    })


@login_required
@require_GET
@xframe_options_sameorigin
def imprimer_conseil(request, conseil_id):
    """Affiche un bon de commande imprimable — réservé à la caisse du PDV concerné."""
    if not _peut_utiliser_caisse(request.user):
        return HttpResponseForbidden("L'impression des bons de commande est réservée à la caisse.")

    conseils = ConseilEffectue.objects.select_related(
        'point_de_vente', 'problematique', 'classe_sociale'
    )
    if not _utilisateur_peut_choisir_pdv(request.user):
        conseils = conseils.filter(point_de_vente=_pdv_session(request))
    conseil = get_object_or_404(conseils, pk=conseil_id)

    # Uniquement les produits vendus : substituts compris, retirés exclus, sans mention du remplacement
    articles = conseil.articles_vendus()
    total = sum(int(article.prix_detail) for article in articles)

    context = {
        'conseil': conseil,
        'articles': articles,
        'total': total,
    }
    return render(request, 'conseil_vente/imprimer_conseil.html', context)
