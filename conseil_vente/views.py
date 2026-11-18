from django.shortcuts import render, get_object_or_404, redirect
from django.http import JsonResponse, HttpResponseForbidden
from django.views.decorators.http import require_GET, require_POST
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.contrib.auth.decorators import login_required
from django.conf import settings
from django.db.models import Count, Sum
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
import json
import os

from .models import (
    Problematique, ClasseSociale, Recommandation,
    PointDeVente, ConseilEffectue, ConseilArticle, Article, AffectationPDV,
    GROUPE_CAISSIERE,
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

    articles = []
    for reco in recos:
        a = reco.article
        articles.append({
            'id':           a.id,
            'ref':          a.ref_nirgescom,
            'nom':          a.designation,
            'prix':         int(a.prix_detail),
            'sous_famille': str(a.sous_famille) if a.sous_famille else '',
            'image_url':    _get_article_image_url(a),
        })

    return JsonResponse({'articles': articles})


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


@login_required
@require_POST
def api_enregistrer_conseil(request):
    """
    API JSON — enregistre un conseil effectué en base.
    Corps attendu :
    {
      "problematique_id": 1,
      "classe_sociale_id": 2,
      "article_ids": [10, 15, 22],
      "point_de_vente_id": 3,   // optionnel si en session
      "hors_ligne": false
    }
    """
    try:
        data = json.loads(request.body)
    except json.JSONDecodeError:
        return JsonResponse({'erreur': 'JSON invalide'}, status=400)

    pb_id  = data.get('problematique_id')
    cs_id  = data.get('classe_sociale_id')
    art_ids = data.get('article_ids', [])
    pdv_id = data.get('point_de_vente_id') or request.session.get('point_de_vente_id')
    hors_ligne = data.get('hors_ligne', False)

    if not pb_id or not cs_id or not pdv_id:
        return JsonResponse({'erreur': 'Champs obligatoires manquants'}, status=400)

    try:
        pdv  = PointDeVente.objects.get(id=pdv_id, actif=True)
        pb   = Problematique.objects.get(id=pb_id)
        cs   = ClasseSociale.objects.get(id=cs_id)
    except (PointDeVente.DoesNotExist, Problematique.DoesNotExist, ClasseSociale.DoesNotExist) as e:
        return JsonResponse({'erreur': str(e)}, status=404)

    conseil = ConseilEffectue.objects.create(
        point_de_vente=pdv,
        problematique=pb,
        classe_sociale=cs,
        compte_generique=request.user.username,
        synchronise=not hors_ligne,
    )

    # Lier les articles présentés
    articles = Article.objects.filter(id__in=art_ids, actif=True)
    ConseilArticle.objects.bulk_create([
        ConseilArticle(conseil=conseil, article=a)
        for a in articles
    ])

    # Le bon n'est pas imprimé ici : il part en caisse avec le statut « en attente ».
    return JsonResponse({
        'succes':     True,
        'conseil_id': conseil.id,
        'numero_bc':  conseil.numero_bc,
        'nb_articles': articles.count(),
    })


@login_required
@require_POST
def api_sync_hors_ligne(request):
    """
    Synchronise les conseils créés hors ligne et stockés localement.
    Corps attendu : {"conseils": [ {...}, {...} ]}
    Même structure que api_enregistrer_conseil pour chaque item.
    """
    try:
        data = json.loads(request.body)
    except json.JSONDecodeError:
        return JsonResponse({'erreur': 'JSON invalide'}, status=400)

    conseils_data = data.get('conseils', [])
    syncs_ok  = 0
    syncs_ko  = 0

    for item in conseils_data:
        try:
            pdv = PointDeVente.objects.get(
                id=item['point_de_vente_id'], actif=True
            )
            pb  = Problematique.objects.get(id=item['problematique_id'])
            cs  = ClasseSociale.objects.get(id=item['classe_sociale_id'])

            conseil = ConseilEffectue.objects.create(
                point_de_vente=pdv,
                problematique=pb,
                classe_sociale=cs,
                compte_generique=request.user.username,
                synchronise=True,
            )
            articles = Article.objects.filter(
                id__in=item.get('article_ids', []), actif=True
            )
            ConseilArticle.objects.bulk_create([
                ConseilArticle(conseil=conseil, article=a)
                for a in articles
            ])
            syncs_ok += 1
        except Exception:
            syncs_ko += 1

    return JsonResponse({'syncs_ok': syncs_ok, 'syncs_ko': syncs_ko})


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
        .annotate(nb_articles=Count('articles'), total=Sum('articles__article__prix_detail'))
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
    ).prefetch_related('articles__article__sous_famille__famille')
    if not _utilisateur_peut_choisir_pdv(request.user):
        conseils = conseils.filter(point_de_vente=_pdv_session(request))
    conseil = get_object_or_404(conseils, pk=conseil_id)

    articles = [
        item.article
        for item in conseil.articles.all()
    ]
    total = sum(int(article.prix_detail) for article in articles)

    context = {
        'conseil': conseil,
        'articles': articles,
        'total': total,
    }
    return render(request, 'conseil_vente/imprimer_conseil.html', context)
