import json

from django.contrib.auth.models import Group, User
from django.db import IntegrityError
from django.test import TestCase
from django.urls import reverse

from .models import (
    AffectationPDV, Article, ClasseSociale, ConseilArticle, ConseilEffectue,
    GROUPE_CAISSIERE, PointDeVente, Problematique,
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
