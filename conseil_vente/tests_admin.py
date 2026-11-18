from django.contrib.auth.models import Group, Permission, User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .models import (
    AlternativeRecommandation, Article, ClasseSociale, ConseilArticle, ConseilEffectue,
    ParametreApplication, PointDeVente, Problematique, Recommandation,
)


class DonneesAdminMixin:
    """Catalogue minimal : une combinaison avec deux produits recommandés et des articles candidats."""

    def creer_donnees(self):
        self.pdv = PointDeVente.objects.create(nom='Mokolo')
        self.pb = Problematique.objects.create(libelle='Peau grasse')
        self.cs = ClasseSociale.objects.create(code='CS-B', libelle='Milieu de gamme')

        self.a1 = Article.objects.create(ref_nirgescom='A1', designation='Crème matifiante', prix_detail=2500)
        self.a2 = Article.objects.create(ref_nirgescom='A2', designation='Gel nettoyant', prix_detail=3000)
        self.alt1 = Article.objects.create(ref_nirgescom='B1', designation='Crème équivalente', prix_detail=2700)
        self.alt2 = Article.objects.create(ref_nirgescom='B2', designation='Lotion purifiante', prix_detail=3500)
        self.alt3 = Article.objects.create(ref_nirgescom='B3', designation='Sérum apaisant', prix_detail=4000)
        self.inactif = Article.objects.create(
            ref_nirgescom='Z9', designation='Ancien soin', prix_detail=1000, actif=False,
        )

        self.reco1 = Recommandation.objects.create(
            problematique=self.pb, classe_sociale=self.cs, article=self.a1, ordre=1,
        )
        self.reco2 = Recommandation.objects.create(
            problematique=self.pb, classe_sociale=self.cs, article=self.a2, ordre=2,
        )

    def fixer_maximum(self, nb_max):
        ParametreApplication.objects.update_or_create(pk=1, defaults={'nb_max_alternatives': nb_max})

    def url_masse(self, avec_combinaison=False):
        url = reverse('admin:conseil_vente_alternativerecommandation_saisie_masse')
        if avec_combinaison:
            url += f'?problematique_id={self.pb.id}&classe_sociale_id={self.cs.id}'
        return url

    def poster_masse(self, saisie):
        """saisie : {recommandation: [articles dans l'ordre voulu]}"""
        data = {
            'problematique_id': self.pb.id,
            'classe_sociale_id': self.cs.id,
            'recommandation_ids': [reco.id for reco in saisie],
        }
        for reco, articles in saisie.items():
            data[f'alternatives_{reco.id}'] = [article.id for article in articles]
        return self.client.post(self.url_masse(), data)

    def alternatives_de(self, reco):
        return list(
            AlternativeRecommandation.objects
            .filter(recommandation=reco)
            .order_by('ordre')
            .values_list('article_id', flat=True)
        )


class PagesAdminTests(DonneesAdminMixin, TestCase):
    def setUp(self):
        self.creer_donnees()
        self.admin = User.objects.create_superuser('admin', 'a@a.fr', 'pass')
        self.client.force_login(self.admin)

        AlternativeRecommandation.objects.create(recommandation=self.reco1, article=self.alt1, ordre=0)

        # Conseil : un produit conseillé, un remplacé, un retiré
        self.conseil = ConseilEffectue.objects.create(point_de_vente=self.pdv, problematique=self.pb,
                                                      classe_sociale=self.cs, compte_generique='vendeur_mokolo')
        ConseilArticle.objects.create(conseil=self.conseil, article=self.a1)
        ConseilArticle.objects.create(conseil=self.conseil, article=self.a2,
                                      statut=ConseilArticle.STATUT_REMPLACE, article_substitut=self.alt1)
        ConseilArticle.objects.create(conseil=self.conseil, article=self.alt2,
                                      statut=ConseilArticle.STATUT_RETIRE)

    def test_changelists_se_chargent(self):
        for modele in ('alternativerecommandation', 'recommandation', 'conseileffectue', 'rupturedeclaree'):
            with self.subTest(modele=modele):
                reponse = self.client.get(reverse(f'admin:conseil_vente_{modele}_changelist'))
                self.assertEqual(reponse.status_code, 200)

    def test_liste_alternatives_lien_saisie_masse(self):
        reponse = self.client.get(reverse('admin:conseil_vente_alternativerecommandation_changelist'))
        self.assertContains(reponse, self.url_masse())
        self.assertContains(reponse, 'Crème équivalente')
        self.assertContains(reponse, '2 700 FCFA')

    def test_filtre_produits_sans_alternative(self):
        url = reverse('admin:conseil_vente_recommandation_changelist')
        sans = self.client.get(url + '?a_alternatives=non').context['cl'].result_list
        avec = self.client.get(url + '?a_alternatives=oui').context['cl'].result_list
        self.assertEqual([r.pk for r in sans], [self.reco2.pk])
        self.assertEqual([r.pk for r in avec], [self.reco1.pk])

    def test_fiche_recommandation_avec_inline_alternatives(self):
        reponse = self.client.get(reverse('admin:conseil_vente_recommandation_change', args=[self.reco1.pk]))
        self.assertEqual(reponse.status_code, 200)
        self.assertContains(reponse, 'alternatives-TOTAL_FORMS')

    def test_fiche_conseil_montre_statut_et_substitut(self):
        reponse = self.client.get(reverse('admin:conseil_vente_conseileffectue_change', args=[self.conseil.pk]))
        self.assertEqual(reponse.status_code, 200)
        self.assertContains(reponse, 'Remplacé')
        self.assertContains(reponse, 'Retiré')
        self.assertContains(reponse, 'Crème équivalente')
        self.assertContains(reponse, '2 produit(s) vendu(s) — 5 200 FCFA')

    def test_liste_conseils_totaux_sur_les_vendus(self):
        reponse = self.client.get(reverse('admin:conseil_vente_conseileffectue_changelist'))
        conseil = reponse.context['cl'].result_list[0]
        self.assertEqual(conseil.nb_articles, 2)  # le produit retiré n'est pas vendu
        self.assertEqual(conseil.total, 2500 + 2700)  # le substitut compte à son propre prix
        self.assertEqual(conseil.nb_ruptures, 2)
        self.assertContains(reponse, '5 200 FCFA')

    def test_ruptures_filtrees_et_filtres(self):
        url = reverse('admin:conseil_vente_rupturedeclaree_changelist')
        lignes = self.client.get(url).context['cl'].result_list
        self.assertEqual(
            sorted(ligne.statut for ligne in lignes),
            [ConseilArticle.STATUT_REMPLACE, ConseilArticle.STATUT_RETIRE],
        )
        retires = self.client.get(url + '?statut=retire').context['cl'].result_list
        self.assertEqual([ligne.article_id for ligne in retires], [self.alt2.id])

        annee = timezone.localdate().year
        reponse = self.client.get(url + f'?conseil__date_conseil__year={annee}&conseil__point_de_vente__id__exact={self.pdv.id}')
        self.assertEqual(reponse.status_code, 200)
        self.assertEqual(len(reponse.context['cl'].result_list), 2)

        recherche = self.client.get(url + '?q=Lotion').context['cl'].result_list
        self.assertEqual([ligne.article_id for ligne in recherche], [self.alt2.id])

    def test_ruptures_en_lecture_seule(self):
        rupture = ConseilArticle.objects.get(conseil=self.conseil, statut=ConseilArticle.STATUT_RETIRE)
        url_fiche = reverse('admin:conseil_vente_rupturedeclaree_change', args=[rupture.pk])

        self.assertEqual(self.client.get(reverse('admin:conseil_vente_rupturedeclaree_add')).status_code, 403)
        fiche = self.client.get(url_fiche)
        self.assertEqual(fiche.status_code, 200)
        self.assertNotContains(fiche, 'name="_save"')
        self.assertEqual(self.client.post(url_fiche, {'statut': 'conseille'}).status_code, 403)
        url_suppression = reverse('admin:conseil_vente_rupturedeclaree_delete', args=[rupture.pk])
        self.assertEqual(self.client.post(url_suppression, {'post': 'yes'}).status_code, 403)
        rupture.refresh_from_db()
        self.assertEqual(rupture.statut, ConseilArticle.STATUT_RETIRE)

    def test_ligne_conseillee_absente_des_ruptures(self):
        # Une ligne « conseillée » n'est pas une rupture
        ligne = ConseilArticle.objects.get(conseil=self.conseil, statut=ConseilArticle.STATUT_CONSEILLE)
        reponse = self.client.get(reverse('admin:conseil_vente_rupturedeclaree_change', args=[ligne.pk]))
        self.assertNotEqual(reponse.status_code, 200)

    def test_parametres_singleton(self):
        reponse = self.client.get(reverse('admin:conseil_vente_parametreapplication_changelist'))
        url_fiche = reverse('admin:conseil_vente_parametreapplication_change', args=[1])
        self.assertRedirects(reponse, url_fiche)
        self.assertEqual(self.client.get(url_fiche).status_code, 200)
        self.assertEqual(self.client.get(reverse('admin:conseil_vente_parametreapplication_add')).status_code, 403)
        self.assertEqual(
            self.client.post(reverse('admin:conseil_vente_parametreapplication_delete', args=[1]),
                             {'post': 'yes'}).status_code,
            403,
        )

        reponse = self.client.post(url_fiche, {'nb_max_alternatives': '2'})
        self.assertEqual(reponse.status_code, 302)
        self.assertEqual(ParametreApplication.get().nb_max_alternatives, 2)
        self.assertEqual(ParametreApplication.objects.count(), 1)

    def test_saisie_masse_se_charge(self):
        self.assertEqual(self.client.get(self.url_masse()).status_code, 200)
        reponse = self.client.get(self.url_masse(avec_combinaison=True))
        self.assertEqual(reponse.status_code, 200)
        self.assertContains(reponse, 'Crème matifiante')
        self.assertContains(reponse, 'Gel nettoyant')
        self.assertContains(reponse, 'a_alternatives=non')
        # Le catalogue de recherche exclut les produits déjà recommandés et les articles inactifs
        ids_catalogue = {article['id'] for article in reponse.context['catalogue']}
        self.assertEqual(ids_catalogue, {self.alt1.id, self.alt2.id, self.alt3.id})

    def test_affectation_multiple_conserve_les_alternatives(self):
        reponse = self.client.post(reverse('admin:conseil_vente_recommandation_affectation_multiple'), {
            'problematique_id': self.pb.id,
            'classe_sociale_id': self.cs.id,
            'article_ids': [self.a2.id, self.a1.id],
        })
        self.assertEqual(reponse.status_code, 302)
        self.reco1.refresh_from_db()
        self.assertEqual(self.reco1.ordre, 2)
        self.assertEqual(self.alternatives_de(self.reco1), [self.alt1.id])


class InlineAlternativesTests(DonneesAdminMixin, TestCase):
    def setUp(self):
        self.creer_donnees()
        self.admin = User.objects.create_superuser('admin', 'a@a.fr', 'pass')
        self.client.force_login(self.admin)

    def _poster(self, articles):
        data = {
            'problematique': self.pb.id,
            'classe_sociale': self.cs.id,
            'article': self.a1.id,
            'ordre': 1,
            'alternatives-TOTAL_FORMS': len(articles),
            'alternatives-INITIAL_FORMS': 0,
            'alternatives-MIN_NUM_FORMS': 0,
            'alternatives-MAX_NUM_FORMS': 1000,
            '_save': 'Enregistrer',
        }
        for index, article in enumerate(articles):
            data[f'alternatives-{index}-article'] = article.id
            data[f'alternatives-{index}-ordre'] = index
        return self.client.post(reverse('admin:conseil_vente_recommandation_change', args=[self.reco1.pk]), data)

    def test_ajout_dans_la_limite(self):
        self.fixer_maximum(1)
        self.assertEqual(self._poster([self.alt1]).status_code, 302)
        self.assertEqual(self.alternatives_de(self.reco1), [self.alt1.id])

    def test_refus_au_dela_du_maximum(self):
        self.fixer_maximum(1)
        reponse = self._poster([self.alt1, self.alt2])
        self.assertEqual(reponse.status_code, 200)
        self.assertContains(reponse, 'le maximum fixé dans les paramètres est 1')
        self.assertEqual(self.alternatives_de(self.reco1), [])

    def test_max_num_suit_le_parametre(self):
        self.fixer_maximum(3)
        reponse = self.client.get(reverse('admin:conseil_vente_recommandation_change', args=[self.reco1.pk]))
        self.assertContains(reponse, 'name="alternatives-MAX_NUM_FORMS" value="3"')


class SaisieMasseAlternativesTests(DonneesAdminMixin, TestCase):
    def setUp(self):
        self.creer_donnees()
        # Droits donnés au groupe par la migration 0005 (sans passer par setup_initial)
        self.catalogue = User.objects.create_user('catalogue', password='pass', is_staff=True)
        self.catalogue.groups.add(Group.objects.get(name='Responsable catalogue'))
        self.client.force_login(self.catalogue)

    def test_page_accessible_au_responsable_catalogue(self):
        reponse = self.client.get(self.url_masse(avec_combinaison=True))
        self.assertEqual(reponse.status_code, 200)
        self.assertContains(reponse, 'Crème matifiante')

    def test_liens_depuis_les_listes(self):
        reponse = self.client.get(reverse('admin:conseil_vente_recommandation_changelist'))
        self.assertEqual(reponse.status_code, 200)
        self.assertContains(reponse, self.url_masse())
        reponse = self.client.get(reverse('admin:conseil_vente_alternativerecommandation_changelist'))
        self.assertContains(reponse, self.url_masse())

    def test_ajout_d_une_alternative(self):
        reponse = self.poster_masse({self.reco1: [self.alt1]})
        self.assertRedirects(reponse, self.url_masse(avec_combinaison=True))
        alternative = AlternativeRecommandation.objects.get()
        self.assertEqual(
            (alternative.recommandation_id, alternative.article_id, alternative.ordre),
            (self.reco1.id, self.alt1.id, 0),
        )

    def test_reordonner_puis_retirer(self):
        self.poster_masse({self.reco1: [self.alt1, self.alt2]})
        self.assertEqual(self.alternatives_de(self.reco1), [self.alt1.id, self.alt2.id])

        self.poster_masse({self.reco1: [self.alt2, self.alt1]})
        self.assertEqual(self.alternatives_de(self.reco1), [self.alt2.id, self.alt1.id])

        self.poster_masse({self.reco1: [self.alt2]})
        self.assertEqual(self.alternatives_de(self.reco1), [self.alt2.id])

    def test_produit_non_poste_inchange(self):
        AlternativeRecommandation.objects.create(recommandation=self.reco2, article=self.alt3)
        self.poster_masse({self.reco1: [self.alt1]})
        self.assertEqual(self.alternatives_de(self.reco2), [self.alt3.id])

    def test_refus_au_dela_du_maximum(self):
        self.fixer_maximum(1)
        reponse = self.poster_masse({self.reco1: [self.alt1, self.alt2]})
        self.assertEqual(reponse.status_code, 200)
        self.assertContains(reponse, 'le maximum fixé dans les paramètres est 1')
        self.assertEqual(AlternativeRecommandation.objects.count(), 0)

    def test_regles_du_modele_appliquees(self):
        cas = {
            'produit recommandé dans la combinaison': self.a2,
            'article inactif': self.inactif,
            'propre alternative': self.a1,
        }
        for libelle, article in cas.items():
            with self.subTest(libelle):
                reponse = self.poster_masse({self.reco1: [article]})
                self.assertEqual(reponse.status_code, 200)
                self.assertEqual(AlternativeRecommandation.objects.count(), 0)

    def test_tout_ou_rien(self):
        reponse = self.poster_masse({self.reco1: [self.alt1], self.reco2: [self.a1]})
        self.assertEqual(reponse.status_code, 200)
        self.assertEqual(AlternativeRecommandation.objects.count(), 0)
        # La saisie est réaffichée pour correction
        self.assertContains(reponse, 'Non enregistrée')

    def test_refus_sans_droit(self):
        lecteur = User.objects.create_user('lecteur', password='pass', is_staff=True)
        lecteur.user_permissions.add(*Permission.objects.filter(
            content_type__app_label='conseil_vente',
            codename__in=['view_alternativerecommandation', 'view_recommandation'],
        ))
        self.client.force_login(lecteur)

        self.assertEqual(self.client.get(self.url_masse(avec_combinaison=True)).status_code, 403)
        self.assertEqual(self.poster_masse({self.reco1: [self.alt1]}).status_code, 403)
        self.assertEqual(AlternativeRecommandation.objects.count(), 0)
        reponse = self.client.get(reverse('admin:conseil_vente_alternativerecommandation_changelist'))
        self.assertNotContains(reponse, self.url_masse())

    def test_retrait_refuse_sans_droit_de_suppression(self):
        AlternativeRecommandation.objects.create(recommandation=self.reco1, article=self.alt1)
        editeur = User.objects.create_user('editeur', password='pass', is_staff=True)
        editeur.user_permissions.add(*Permission.objects.filter(
            content_type__app_label='conseil_vente',
            codename__in=['add_alternativerecommandation', 'change_alternativerecommandation'],
        ))
        self.client.force_login(editeur)

        reponse = self.poster_masse({self.reco1: [self.alt2]})
        self.assertEqual(reponse.status_code, 200)
        self.assertEqual(self.alternatives_de(self.reco1), [self.alt1.id])

    def test_affectation_multiple_reste_en_lecture(self):
        # Le Responsable catalogue ne voit les recommandations qu'en lecture : il ne peut pas les modifier
        url = reverse('admin:conseil_vente_recommandation_affectation_multiple')
        self.assertEqual(self.client.get(url).status_code, 200)
        reponse = self.client.post(url, {
            'problematique_id': self.pb.id, 'classe_sociale_id': self.cs.id, 'article_ids': [self.alt1.id],
        })
        self.assertEqual(reponse.status_code, 403)
        self.assertEqual(Recommandation.objects.count(), 2)
