import json
from datetime import datetime, timezone as dt_timezone

from django.contrib.auth.models import Group, Permission, User
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.test import TestCase
from django.urls import reverse

from .models import (
    AffectationPDV, AlternativeRecommandation, Article, ClasseSociale, ConseilArticle,
    ConseilEffectue, GROUPE_CAISSIERE, ParametreApplication, PERM_RETIRER_PRODUIT,
    PERM_SUBSTITUER_PRODUIT, PointDeVente, Problematique, Recommandation,
)


class ArticleAdminTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser('admin', 'a@a.fr', 'pass')
        self.client.force_login(self.admin)

    def _creer(self, ref):
        return self.client.post(reverse('admin:conseil_vente_article_add'), {
            'ref_nirgescom': ref,
            'designation': f'Article {ref}',
            'prix_detail': '1500',
            'actif': 'on',
            'image_nom': '',
        })

    def test_creation_manuelle_avec_code_article(self):
        self.assertEqual(self._creer('MANUEL-001').status_code, 302)
        self.assertEqual(self._creer('MANUEL-002').status_code, 302)
        self.assertEqual(
            sorted(Article.objects.values_list('ref_nirgescom', flat=True)),
            ['MANUEL-001', 'MANUEL-002'],
        )

    def test_code_article_verrouille_apres_creation(self):
        self._creer('MANUEL-001')
        article = Article.objects.get()
        reponse = self.client.get(reverse('admin:conseil_vente_article_change', args=[article.pk]))
        self.assertNotContains(reponse, 'name="ref_nirgescom"')


class ClasseSocialeCodeTests(TestCase):
    def test_code_unique(self):
        ClasseSociale.objects.create(code='A', libelle='Économique')
        with self.assertRaises(IntegrityError):
            ClasseSociale.objects.create(code='A', libelle='Autre')


class ConseilEffectueStrTests(TestCase):
    def test_libelle_a_l_heure_locale(self):
        conseil = ConseilEffectue.objects.create(point_de_vente=PointDeVente.objects.create(nom='Mokolo'))
        # 15:15 UTC = 16:15 à Yaoundé (Africa/Douala, UTC+1)
        conseil.date_conseil = datetime(2026, 11, 18, 15, 15, tzinfo=dt_timezone.utc)
        self.assertEqual(str(conseil), 'Mokolo (Yaoundé) — 18/11/2026 16:15')


class CaisseTests(TestCase):
    def setUp(self):
        self.pdv = PointDeVente.objects.create(nom='Mokolo')
        self.autre_pdv = PointDeVente.objects.create(nom='Bastos')
        self.pb = Problematique.objects.create(libelle='Peau grasse')
        self.cs = ClasseSociale.objects.create(code='CS-B', libelle='Milieu de gamme')
        self.article = Article.objects.create(ref_nirgescom='A1', designation='Crème', prix_detail=2500)

        self.vendeur = User.objects.create_user('vendeur', password='pass')
        self.vendeur.groups.add(Group.objects.get_or_create(name='Vendeur')[0])
        AffectationPDV.affecter(self.vendeur, self.pdv)

        self.caissiere = User.objects.create_user('caisse', password='pass')
        self.caissiere.groups.add(Group.objects.get_or_create(name=GROUPE_CAISSIERE)[0])
        AffectationPDV.affecter(self.caissiere, self.pdv)

    def _valider_conseil(self):
        self.client.force_login(self.vendeur)
        self.client.get(reverse('conseil_vente:interface'))  # le middleware fixe le PDV en session
        reponse = self.client.post(
            reverse('conseil_vente:api_conseil'),
            data=json.dumps({
                'problematique_id': self.pb.id,
                'classe_sociale_id': self.cs.id,
                'article_ids': [self.article.id],
            }),
            content_type='application/json',
        )
        self.assertEqual(reponse.status_code, 200)
        self.assertNotIn('print_url', reponse.json())
        return ConseilEffectue.objects.get(pk=reponse.json()['conseil_id'])

    def _connecter_caissiere(self):
        self.client.force_login(self.caissiere)
        self.client.get(reverse('conseil_vente:caisse'))

    def _changer_statut(self, conseil, statut):
        return self.client.post(
            reverse('conseil_vente:api_caisse_statut', args=[conseil.id]),
            data=json.dumps({'statut': statut}),
            content_type='application/json',
        )

    def test_conseil_valide_part_en_attente(self):
        conseil = self._valider_conseil()
        self.assertEqual(conseil.statut, ConseilEffectue.STATUT_EN_ATTENTE)

    def test_vendeur_ne_peut_pas_imprimer(self):
        conseil = self._valider_conseil()
        reponse = self.client.get(reverse('conseil_vente:imprimer_conseil', args=[conseil.id]))
        self.assertEqual(reponse.status_code, 403)
        self.assertRedirects(
            self.client.get(reverse('conseil_vente:caisse')),
            reverse('conseil_vente:interface'),
        )

    def test_caissiere_redirigee_vers_caisse(self):
        self.client.force_login(self.caissiere)
        self.assertRedirects(
            self.client.get(reverse('conseil_vente:interface')),
            reverse('conseil_vente:caisse'),
        )

    def test_cycle_impression_puis_encaissement(self):
        conseil = self._valider_conseil()
        self._connecter_caissiere()

        bons = self.client.get(reverse('conseil_vente:api_caisse_bons')).json()
        self.assertEqual([b['id'] for b in bons['en_attente']], [conseil.id])
        self.assertEqual(bons['en_attente'][0]['total'], 2500)
        self.assertEqual(bons['en_attente'][0]['classe_code'], 'CS-B')

        self.assertEqual(self._changer_statut(conseil, 'encaisse').status_code, 409)
        self.assertEqual(self._changer_statut(conseil, 'imprime').status_code, 200)
        conseil.refresh_from_db()
        self.assertEqual(conseil.statut, ConseilEffectue.STATUT_IMPRIME)
        self.assertEqual(conseil.traite_par, 'caisse')
        premiere_impression = conseil.date_impression

        # Réimpression autorisée, sans changer la date de première impression
        self.assertEqual(self._changer_statut(conseil, 'imprime').status_code, 200)
        conseil.refresh_from_db()
        self.assertEqual(conseil.date_impression, premiere_impression)

        bons = self.client.get(reverse('conseil_vente:api_caisse_bons')).json()
        self.assertEqual(bons['en_attente'], [])
        self.assertEqual([b['id'] for b in bons['imprimes']], [conseil.id])

        self.assertEqual(self._changer_statut(conseil, 'encaisse').status_code, 200)
        conseil.refresh_from_db()
        self.assertEqual(conseil.statut, ConseilEffectue.STATUT_ENCAISSE)
        self.assertIsNotNone(conseil.date_encaissement)

    def test_bon_imprime_affiche_code_classe_seul(self):
        conseil = self._valider_conseil()
        self._connecter_caissiere()
        reponse = self.client.get(reverse('conseil_vente:imprimer_conseil', args=[conseil.id]))
        self.assertEqual(reponse.status_code, 200)
        self.assertContains(reponse, 'CS-B')
        self.assertNotContains(reponse, 'Milieu de gamme')

    def test_caissiere_limitee_a_son_pdv(self):
        conseil_ailleurs = ConseilEffectue.objects.create(
            point_de_vente=self.autre_pdv, problematique=self.pb, classe_sociale=self.cs,
        )
        ConseilArticle.objects.create(conseil=conseil_ailleurs, article=self.article)
        self._connecter_caissiere()

        self.assertEqual(self.client.get(reverse('conseil_vente:api_caisse_bons')).json()['en_attente'], [])
        self.assertEqual(self._changer_statut(conseil_ailleurs, 'imprime').status_code, 404)
        reponse = self.client.get(reverse('conseil_vente:imprimer_conseil', args=[conseil_ailleurs.id]))
        self.assertEqual(reponse.status_code, 404)


class ProduitsIndisponiblesTests(TestCase):
    """Retrait et substitution d'un produit indisponible au moment de valider le conseil."""

    def setUp(self):
        self.pdv = PointDeVente.objects.create(nom='Mokolo')
        self.pb  = Problematique.objects.create(libelle='Peau grasse')
        self.cs  = ClasseSociale.objects.create(code='CS-B', libelle='Milieu de gamme')

        self.creme  = Article.objects.create(ref_nirgescom='A1', designation='Crème', prix_detail=5000)
        self.savon  = Article.objects.create(ref_nirgescom='A2', designation='Savon', prix_detail=3000)
        self.lotion = Article.objects.create(ref_nirgescom='A3', designation='Lotion', prix_detail=2000)
        self.reco_creme = Recommandation.objects.create(
            problematique=self.pb, classe_sociale=self.cs, article=self.creme, ordre=0)
        Recommandation.objects.create(problematique=self.pb, classe_sociale=self.cs, article=self.savon, ordre=1)
        Recommandation.objects.create(problematique=self.pb, classe_sociale=self.cs, article=self.lotion, ordre=2)

        self.alt1 = Article.objects.create(ref_nirgescom='B1', designation='Crème bis', prix_detail=4500)
        self.alt2 = Article.objects.create(ref_nirgescom='B2', designation='Crème ter', prix_detail=6000)
        self.alt_inactive = Article.objects.create(
            ref_nirgescom='B3', designation='Crème retirée', prix_detail=4000, actif=False)
        self.hors_reco = Article.objects.create(ref_nirgescom='X1', designation='Parfum', prix_detail=9000)
        AlternativeRecommandation.objects.create(recommandation=self.reco_creme, article=self.alt1, ordre=0)
        AlternativeRecommandation.objects.create(recommandation=self.reco_creme, article=self.alt2, ordre=1)
        AlternativeRecommandation.objects.create(recommandation=self.reco_creme, article=self.alt_inactive, ordre=2)

        # Les deux droits s'attribuent utilisatrice par utilisatrice : aucun groupe ne les a d'office
        groupe_vendeur = Group.objects.get(name='Vendeur')  # créé par la migration 0005
        droit_retrait = Permission.objects.get(codename='retirer_produit_indisponible')
        droit_substitution = Permission.objects.get(codename='substituer_produit_indisponible')

        self.vendeuse = User.objects.create_user('vendeuse', password='pass')
        self.vendeuse.groups.add(groupe_vendeur)
        self.vendeuse.user_permissions.add(droit_retrait)
        AffectationPDV.affecter(self.vendeuse, self.pdv)

        self.conseillere = User.objects.create_user('conseillere', password='pass')
        self.conseillere.groups.add(groupe_vendeur)
        self.conseillere.user_permissions.add(droit_retrait, droit_substitution)
        AffectationPDV.affecter(self.conseillere, self.pdv)

        self.vendeuse_simple = User.objects.create_user('vendeuse_simple', password='pass')
        self.vendeuse_simple.groups.add(groupe_vendeur)
        AffectationPDV.affecter(self.vendeuse_simple, self.pdv)

        self.sans_droit = User.objects.create_user('sans_droit', password='pass')
        AffectationPDV.affecter(self.sans_droit, self.pdv)

        self.caissiere = User.objects.create_user('caisse', password='pass')
        self.caissiere.groups.add(Group.objects.get_or_create(name=GROUPE_CAISSIERE)[0])
        AffectationPDV.affecter(self.caissiere, self.pdv)

    # ── Outils ──

    def _connecter(self, user):
        self.client.force_login(user)
        self.client.get(reverse('conseil_vente:interface'))  # le middleware fixe le PDV en session

    def _corps(self, produits=None, **extra):
        corps = {'problematique_id': self.pb.id, 'classe_sociale_id': self.cs.id}
        if produits is not None:
            corps['produits'] = produits
        corps.update(extra)
        return corps

    def _poster(self, corps, url='conseil_vente:api_conseil'):
        return self.client.post(reverse(url), data=json.dumps(corps), content_type='application/json')

    def _conseille(self, article):
        return {'article_id': article.id, 'statut': 'conseille'}

    def _retire(self, article):
        return {'article_id': article.id, 'statut': 'retire'}

    def _remplace(self, article, substitut):
        return {'article_id': article.id, 'statut': 'remplace', 'substitut_id': substitut.id}

    def _assert_refus(self, reponse, status):
        self.assertEqual(reponse.status_code, status, reponse.content)
        self.assertIn('erreur', reponse.json())
        self.assertFalse(ConseilEffectue.objects.exists())

    # ── Droits ──

    def test_droits_attribues_par_utilisatrice_et_non_au_groupe(self):
        groupe = Group.objects.get(name='Vendeur')
        self.assertFalse(groupe.permissions.filter(codename__in=[
            'retirer_produit_indisponible', 'substituer_produit_indisponible',
        ]).exists())
        # Être dans le groupe Vendeur ne suffit pas
        self.assertFalse(self.vendeuse_simple.has_perm(PERM_RETIRER_PRODUIT))
        self.assertFalse(self.vendeuse_simple.has_perm(PERM_SUBSTITUER_PRODUIT))
        # Les droits suivent l'attribution nominative
        self.assertTrue(self.vendeuse.has_perm(PERM_RETIRER_PRODUIT))
        self.assertFalse(self.vendeuse.has_perm(PERM_SUBSTITUER_PRODUIT))

    def test_retrait_refuse_sans_droit_nominatif(self):
        self._connecter(self.vendeuse_simple)
        reponse = self.client.get(reverse('conseil_vente:interface'))
        self.assertFalse(reponse.context['peut_retirer'])
        self._assert_refus(
            self._poster(self._corps([self._retire(self.creme), self._conseille(self.savon)])), 403)

    def test_interface_expose_les_droits(self):
        self._connecter(self.conseillere)
        reponse = self.client.get(reverse('conseil_vente:interface'))
        self.assertTrue(reponse.context['peut_retirer'])
        self.assertTrue(reponse.context['peut_substituer'])

        self._connecter(self.sans_droit)
        reponse = self.client.get(reverse('conseil_vente:interface'))
        self.assertFalse(reponse.context['peut_retirer'])
        self.assertFalse(reponse.context['peut_substituer'])

    # ── Retrait ──

    def test_retrait_autorise(self):
        self._connecter(self.vendeuse)
        reponse = self._poster(self._corps([self._conseille(self.creme), self._retire(self.savon)]))
        self.assertEqual(reponse.status_code, 200, reponse.content)
        self.assertEqual(reponse.json()['nb_articles'], 1)

        conseil = ConseilEffectue.objects.get(pk=reponse.json()['conseil_id'])
        self.assertEqual(
            dict(conseil.articles.values_list('article_id', 'statut')),
            {self.creme.id: 'conseille', self.savon.id: 'retire'},
        )

    def test_retrait_refuse_sans_droit(self):
        self._connecter(self.sans_droit)
        reponse = self._poster(self._corps([self._conseille(self.creme), self._retire(self.savon)]))
        self._assert_refus(reponse, 403)

    def test_tous_retires_refuse(self):
        self._connecter(self.vendeuse)
        reponse = self._poster(self._corps([self._retire(self.creme), self._retire(self.savon)]))
        self._assert_refus(reponse, 400)
        self.assertIn('Aucun produit à vendre', reponse.json()['erreur'])

    def test_retrait_hors_recommandation_refuse(self):
        self._connecter(self.vendeuse)
        reponse = self._poster(self._corps([self._conseille(self.creme), self._retire(self.hors_reco)]))
        self._assert_refus(reponse, 400)

    # ── Substitution ──

    def test_substitution_autorisee(self):
        self._connecter(self.conseillere)
        reponse = self._poster(self._corps([self._remplace(self.creme, self.alt1), self._conseille(self.savon)]))
        self.assertEqual(reponse.status_code, 200, reponse.content)
        self.assertEqual(reponse.json()['nb_articles'], 2)

        ligne = ConseilArticle.objects.get(conseil_id=reponse.json()['conseil_id'], article=self.creme)
        self.assertEqual(ligne.statut, ConseilArticle.STATUT_REMPLACE)
        self.assertEqual(ligne.article_substitut, self.alt1)

    def test_substitution_refusee_sans_droit(self):
        self._connecter(self.vendeuse)
        reponse = self._poster(self._corps([self._remplace(self.creme, self.alt1)]))
        self._assert_refus(reponse, 403)

    def test_substitution_par_un_produit_hors_suggestions_acceptee(self):
        # Les alternatives saisies ne sont que des suggestions : tout article actif du catalogue convient
        self._connecter(self.conseillere)
        reponse = self._poster(self._corps([self._remplace(self.creme, self.hors_reco)]))
        self.assertEqual(reponse.status_code, 200, reponse.content)
        ligne = ConseilArticle.objects.get(conseil_id=reponse.json()['conseil_id'], article=self.creme)
        self.assertEqual(ligne.article_substitut, self.hors_reco)

    def test_substitution_par_article_inactif_refusee(self):
        self._connecter(self.conseillere)
        reponse = self._poster(self._corps([self._remplace(self.creme, self.alt_inactive)]))
        self._assert_refus(reponse, 400)

    def test_substitution_par_article_inconnu_refusee(self):
        self._connecter(self.conseillere)
        reponse = self._poster(self._corps([
            {'article_id': self.creme.id, 'statut': 'remplace', 'substitut_id': 999999},
        ]))
        self._assert_refus(reponse, 400)

    def test_substitution_par_lui_meme_refusee(self):
        self._connecter(self.conseillere)
        reponse = self._poster(self._corps([self._remplace(self.creme, self.creme)]))
        self._assert_refus(reponse, 400)

    def test_substitution_par_un_produit_deja_prevu_refusee(self):
        self._connecter(self.conseillere)
        reponse = self._poster(self._corps([self._remplace(self.creme, self.savon), self._conseille(self.savon)]))
        self._assert_refus(reponse, 400)
        self.assertIn('figure déjà dans le conseil', reponse.json()['erreur'])

    def test_meme_substitut_pour_deux_produits_refuse(self):
        self._connecter(self.conseillere)
        reponse = self._poster(self._corps([
            self._remplace(self.creme, self.hors_reco), self._remplace(self.savon, self.hors_reco),
        ]))
        self._assert_refus(reponse, 400)

    def test_maximum_ne_limite_que_les_suggestions(self):
        parametres = ParametreApplication.get()
        parametres.nb_max_alternatives = 1
        parametres.save()
        self._connecter(self.conseillere)
        reponse = self._poster(self._corps([self._remplace(self.creme, self.alt2)]))
        self.assertEqual(reponse.status_code, 200, reponse.content)

    def test_substitution_hors_recommandation_refusee(self):
        self._connecter(self.conseillere)
        reponse = self._poster(self._corps([self._remplace(self.hors_reco, self.alt1)]))
        self._assert_refus(reponse, 400)

    def test_substitution_sans_substitut_refusee(self):
        self._connecter(self.conseillere)
        reponse = self._poster(self._corps([{'article_id': self.creme.id, 'statut': 'remplace'}]))
        self._assert_refus(reponse, 400)

    # ── Format du corps ──

    def test_statut_inconnu_refuse(self):
        self._connecter(self.conseillere)
        reponse = self._poster(self._corps([{'article_id': self.creme.id, 'statut': 'perdu'}]))
        self._assert_refus(reponse, 400)

    def test_doublon_refuse(self):
        self._connecter(self.vendeuse)
        reponse = self._poster(self._corps([self._conseille(self.creme), self._retire(self.creme)]))
        self._assert_refus(reponse, 400)

    def test_retrocompatibilite_article_ids(self):
        self._connecter(self.sans_droit)
        reponse = self._poster(self._corps(article_ids=[self.creme.id, self.savon.id, self.creme.id]))
        self.assertEqual(reponse.status_code, 200, reponse.content)
        self.assertEqual(reponse.json()['nb_articles'], 2)
        conseil = ConseilEffectue.objects.get(pk=reponse.json()['conseil_id'])
        self.assertEqual(
            sorted(conseil.articles.values_list('article_id', 'statut')),
            sorted([(self.creme.id, 'conseille'), (self.savon.id, 'conseille')]),
        )

    def test_produits_prioritaire_sur_article_ids(self):
        self._connecter(self.vendeuse)
        reponse = self._poster(self._corps(
            [self._conseille(self.creme)], article_ids=[self.creme.id, self.savon.id]))
        self.assertEqual(reponse.json()['nb_articles'], 1)

    # ── Synchronisation hors ligne ──

    def test_sync_avec_un_conseil_refuse(self):
        self._connecter(self.vendeuse)
        reponse = self._poster({'conseils': [
            self._corps([self._conseille(self.creme), self._retire(self.savon)], point_de_vente_id=self.pdv.id),
            self._corps([self._remplace(self.creme, self.alt1)], point_de_vente_id=self.pdv.id),
            self._corps(article_ids=[self.lotion.id], point_de_vente_id=self.pdv.id),
        ]}, url='conseil_vente:api_sync')
        self.assertEqual(reponse.status_code, 200)
        resultat = reponse.json()
        self.assertEqual((resultat['syncs_ok'], resultat['syncs_ko']), (2, 1))
        self.assertEqual(len(resultat['erreurs']), 1)
        self.assertIn('Conseil n°2', resultat['erreurs'][0])
        self.assertEqual(ConseilEffectue.objects.count(), 2)
        self.assertFalse(ConseilArticle.objects.filter(statut=ConseilArticle.STATUT_REMPLACE).exists())

    def test_sync_accepte_un_remplacant_desactive_entre_temps(self):
        # Vente faite hors ligne avec un produit désactivé depuis : la rejouer plutôt que la perdre
        self._connecter(self.conseillere)
        reponse = self._poster({'conseils': [
            self._corps([self._remplace(self.creme, self.alt_inactive)], point_de_vente_id=self.pdv.id),
        ]}, url='conseil_vente:api_sync')
        self.assertEqual(reponse.json()['syncs_ok'], 1, reponse.content)
        self.assertTrue(ConseilArticle.objects.filter(article_substitut=self.alt_inactive).exists())

    # ── API catalogue (recherche libre du produit de remplacement) ──

    def test_api_catalogue_reservee_au_droit_de_substitution(self):
        self._connecter(self.vendeuse)
        self.assertEqual(self.client.get(reverse('conseil_vente:api_catalogue')).status_code, 403)

    def test_api_catalogue_articles_actifs_sans_prix_confidentiels(self):
        Article.objects.filter(pk=self.hors_reco.pk).update(prix_achat=1234, prix_revient=1500)
        self._connecter(self.conseillere)
        reponse = self.client.get(reverse('conseil_vente:api_catalogue'))
        self.assertEqual(reponse.status_code, 200)
        articles = {article['id']: article for article in reponse.json()['articles']}
        self.assertIn(self.hors_reco.id, articles)
        self.assertNotIn(self.alt_inactive.id, articles)
        self.assertEqual(set(articles[self.hors_reco.id]), {'id', 'ref', 'nom', 'prix', 'sous_famille', 'image_url'})
        self.assertNotContains(reponse, 'prix_achat')
        self.assertNotContains(reponse, '1234')

    def test_api_catalogue_ne_renvoie_rien_si_la_copie_locale_est_a_jour(self):
        self._connecter(self.conseillere)
        url = reverse('conseil_vente:api_catalogue')
        version = self.client.get(url).json()['version']
        self.assertEqual(self.client.get(url, {'version': version}).json(), {'a_jour': True, 'version': version})

        # Un article désactivé change la version : la tablette retélécharge le catalogue
        self.hors_reco.actif = False
        self.hors_reco.save()
        reponse = self.client.get(url, {'version': version}).json()
        self.assertNotEqual(reponse['version'], version)
        self.assertNotIn(self.hors_reco.id, [article['id'] for article in reponse['articles']])

    # ── API recommandations ──

    def _articles_api(self):
        reponse = self.client.get(reverse('conseil_vente:api_recommandations'), {
            'problematique_id': self.pb.id, 'classe_sociale_id': self.cs.id,
        })
        self.assertEqual(reponse.status_code, 200)
        return {article['id']: article for article in reponse.json()['articles']}

    def test_api_recommandations_renvoie_les_alternatives_actives(self):
        self._connecter(self.sans_droit)
        articles = self._articles_api()
        alternatives = articles[self.creme.id]['alternatives']
        self.assertEqual([a['id'] for a in alternatives], [self.alt1.id, self.alt2.id])
        self.assertEqual(alternatives[0]['prix'], 4500)
        self.assertEqual(set(alternatives[0]), {'id', 'ref', 'nom', 'prix', 'sous_famille', 'image_url'})
        self.assertEqual(articles[self.savon.id]['alternatives'], [])
        self.assertEqual(
            [a['id'] for a in alternatives],
            [a.id for a in self.reco_creme.get_alternatives()],
        )

    def test_api_recommandations_tronque_au_maximum(self):
        parametres = ParametreApplication.get()
        parametres.nb_max_alternatives = 1
        parametres.save()
        self._connecter(self.sans_droit)
        alternatives = self._articles_api()[self.creme.id]['alternatives']
        self.assertEqual([a['id'] for a in alternatives], [self.alt1.id])

    def test_api_recommandations_sans_prix_confidentiels(self):
        Article.objects.filter(pk=self.alt1.pk).update(prix_achat=1234, prix_revient=1500)
        self._connecter(self.sans_droit)
        reponse = self.client.get(reverse('conseil_vente:api_recommandations'), {
            'problematique_id': self.pb.id, 'classe_sociale_id': self.cs.id,
        })
        self.assertNotContains(reponse, 'prix_achat')
        self.assertNotContains(reponse, 'prix_revient')
        self.assertNotContains(reponse, '1234')

    # ── Caisse et bon imprimé ──

    def _conseil_avec_rupture(self):
        """Crème remplacée par Crème bis, Savon retiré, Lotion conseillée."""
        self._connecter(self.conseillere)
        reponse = self._poster(self._corps([
            self._remplace(self.creme, self.alt1), self._retire(self.savon), self._conseille(self.lotion),
        ]))
        self.assertEqual(reponse.status_code, 200, reponse.content)
        return ConseilEffectue.objects.get(pk=reponse.json()['conseil_id'])

    def test_totaux_caisse_sur_les_produits_vendus(self):
        conseil = self._conseil_avec_rupture()
        self._connecter(self.caissiere)
        bon = self.client.get(reverse('conseil_vente:api_caisse_bons')).json()['en_attente'][0]
        self.assertEqual(bon['id'], conseil.id)
        self.assertEqual(bon['nb_articles'], 2)
        self.assertEqual(bon['total'], 4500 + 2000)

    def test_bon_imprime_sur_les_produits_vendus(self):
        conseil = self._conseil_avec_rupture()
        self._connecter(self.caissiere)
        reponse = self.client.get(reverse('conseil_vente:imprimer_conseil', args=[conseil.id]))
        self.assertEqual(reponse.status_code, 200)
        self.assertEqual(reponse.context['articles'], [self.alt1, self.lotion])
        self.assertEqual(reponse.context['total'], 6500)
        self.assertContains(reponse, 'Crème bis')
        self.assertContains(reponse, 'Lotion')
        self.assertNotContains(reponse, 'Savon')
        self.assertNotContains(reponse, '>A1<')  # référence du produit remplacé
        self.assertNotContains(reponse, 'emplac')  # aucune mention du remplacement


class AlternativeRecommandationCleanTests(TestCase):
    def setUp(self):
        pb = Problematique.objects.create(libelle='Taches')
        cs = ClasseSociale.objects.create(code='CS-A', libelle='Économique')
        self.article = Article.objects.create(ref_nirgescom='A1', designation='Sérum', prix_detail=8000)
        self.autre_reco = Article.objects.create(ref_nirgescom='A2', designation='Gommage', prix_detail=3000)
        self.reco = Recommandation.objects.create(problematique=pb, classe_sociale=cs, article=self.article)
        Recommandation.objects.create(problematique=pb, classe_sociale=cs, article=self.autre_reco)
        self.alt1 = Article.objects.create(ref_nirgescom='B1', designation='Sérum bis', prix_detail=7000)
        self.alt2 = Article.objects.create(ref_nirgescom='B2', designation='Sérum ter', prix_detail=9000)

    def _alternative(self, article):
        return AlternativeRecommandation(recommandation=self.reco, article=article)

    def test_alternative_valide(self):
        self._alternative(self.alt1).full_clean()

    def test_produit_ne_peut_pas_etre_sa_propre_alternative(self):
        with self.assertRaises(ValidationError):
            self._alternative(self.article).full_clean()

    def test_article_inactif_refuse(self):
        self.alt1.actif = False
        self.alt1.save()
        with self.assertRaises(ValidationError):
            self._alternative(self.alt1).full_clean()

    def test_article_deja_recommande_dans_la_combinaison_refuse(self):
        with self.assertRaises(ValidationError):
            self._alternative(self.autre_reco).full_clean()

    def test_maximum_parametre(self):
        parametres = ParametreApplication.get()
        parametres.nb_max_alternatives = 1
        parametres.save()
        self._alternative(self.alt1).save()
        with self.assertRaises(ValidationError):
            self._alternative(self.alt2).full_clean()
        # Modifier l'alternative existante reste possible
        AlternativeRecommandation.objects.get().full_clean()

    def test_alternative_devenue_produit_recommande_plus_proposee(self):
        self._alternative(self.alt1).save()
        self._alternative(self.alt2).save()
        Recommandation.objects.create(
            problematique=self.reco.problematique, classe_sociale=self.reco.classe_sociale, article=self.alt1,
        )
        self.assertEqual(self.reco.get_alternatives(), [self.alt2])
