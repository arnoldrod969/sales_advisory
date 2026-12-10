# JD Original — Outil d'aide à la vente

Application web interne de conseil beauté pour les points de vente **JD Original** (JD Cosmetics SARL, Yaoundé).

---

## Présentation

L'outil guide le vendeur en 3 étapes :

1. **Problématique beauté** du client (peau grasse, anti-âge, cheveux secs…)
2. **Profil client** (classe sociale / gamme de prix souhaitée)
3. **Recommandations produits** issues du catalogue, avec photos et prix en FCFA

Le vendeur valide ensuite le conseil : il est tracé en base par point de vente et le **bon de commande part à la caisse**, où la caissière l'imprime puis l'encaisse. Le vendeur n'imprime rien.

Si un produit recommandé est en rupture, le vendeur habilité peut le **retirer** du conseil ou le **remplacer** par n'importe quel article actif du catalogue (des suggestions préparées dans l'administration s'affichent en premier).

L'outil fonctionne également en **mode hors ligne** si la connexion au serveur est perdue.

---

## Stack technique

| Composant | Technologie |
|---|---|
| Backend | Django 6.0 (Python 3.13 dans l'image Docker) |
| Base de données | MySQL 8.0 |
| Interface vendeur et caisse | HTML / CSS / JS sans framework (mode hors ligne via `localStorage`) |
| Back-office | Django Admin (customisé) |
| Serveur de production | Docker Compose : Gunicorn + Nginx |
| Import catalogue | Export XLS Nirgescom + CSV sous-familles |
| Impression des bons | Imprimante de caisse Epson TM-U220 (rouleau 76 mm) |

---

## Structure du projet

```
sales_advisory/
├── config/
│   ├── settings.py          # Configuration Django (lue depuis les variables d'environnement)
│   └── urls.py              # Routes principales
├── conseil_vente/
│   ├── models.py            # Modèles de données
│   ├── admin.py             # Back-office Django Admin (vues personnalisées)
│   ├── views.py             # Interface vendeur, caisse, bon de commande + API JSON
│   ├── urls.py              # Routes de l'application
│   ├── middleware.py        # Point de vente actif de la session
│   ├── management/commands/
│   │   └── import_catalogue.py  # Import catalogue (appelé aussi par l'admin)
│   ├── migrations/
│   ├── tests.py / tests_admin.py
│   └── fixtures/
│       └── initial_data.json  # Données initiales (classes, problématiques, PDV)
├── scripts/
│   ├── import_nirgescom.py  # Logique d'import du catalogue Nirgescom
│   ├── setup_initial.py     # Groupes, permissions, comptes vendeurs génériques
│   ├── contenu_guide.py     # Texte du guide d'exploitation
│   └── generer_guide_docx.py  # Génère le guide Word
├── templates/
│   ├── admin/conseil_vente/ # Écrans d'administration personnalisés
│   └── conseil_vente/
│       ├── interface_vendeur.html
│       ├── caisse.html
│       ├── imprimer_conseil.html  # Bon de commande (ticket de caisse)
│       ├── choisir_pdv.html / non_affecte.html
│       └── login.html
├── static/conseil_vente/
│   ├── sw.js                # Service Worker
│   └── manifest.json        # Manifeste PWA
├── deploy/                  # entrypoint.sh, configuration Nginx
├── docs/                    # Guide d'exploitation et captures d'écran
├── media/
│   └── nirgescom/           # Images produits (DSC_XXXX.jpg / .png)
├── Dockerfile
├── docker-compose.yml
└── manage.py
```

---

## Déploiement recommandé

Le mode recommandé pour Ubuntu 22.04 est désormais **Docker Compose**.

### 1. Préparer l'environnement

```bash
cp .env.example .env
```

Puis adapter au minimum :

- `DJANGO_SECRET_KEY`
- `DJANGO_ALLOWED_HOSTS`
- `DJANGO_CSRF_TRUSTED_ORIGINS`
- `DB_PASSWORD`
- `DB_ROOT_PASSWORD`
- `APP_PORT`

### 2. Lancer la stack

```bash
docker compose up -d --build
```

La stack démarre :

- `db` : MySQL 8
- `web` : Django + Gunicorn
- `proxy` : Nginx

### 3. Initialiser l'application

```bash
docker compose exec web python manage.py createsuperuser
docker compose exec web python manage.py shell < scripts/setup_initial.py
```

### 4. Accès

```text
http://IP_DU_SERVEUR:APP_PORT/          # interface vendeur
http://IP_DU_SERVEUR:APP_PORT/caisse/   # écran caisse
http://IP_DU_SERVEUR:APP_PORT/admin/    # back-office
```

Chaque conteneur `web` applique les migrations et `collectstatic` à son démarrage (`deploy/entrypoint.sh`). Le code et les gabarits sont copiés dans l'image : après une mise à jour, relancer `docker compose up -d --build`.

Les volumes Docker persistants conservent :

- la base MySQL
- les fichiers `media/`
- les fichiers `staticfiles/`

---

## Installation rapide

### 1. Prérequis

- Python 3.12+ (exigé par Django 6.0)
- MySQL 8.0+
- pip

### 2. Environnement virtuel

```bash
python -m venv venv

# Windows
venv\Scripts\activate

# Ubuntu
source venv/bin/activate
```

### 3. Dépendances

```bash
pip install -r requirements.txt
```

> `requirements.txt` est encodé en UTF-16 (généré par `pip freeze` sous Windows). pip le lit sans problème, mais certains éditeurs ou outils l'affichent mal.

### 4. Base de données MySQL

```sql
CREATE DATABASE jd_conseil_vente CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER 'jd_user'@'localhost' IDENTIFIED BY 'MotDePasseFort!';
GRANT ALL PRIVILEGES ON jd_conseil_vente.* TO 'jd_user'@'localhost';
FLUSH PRIVILEGES;
```

### 5. Configuration manuelle

Le projet lit maintenant la configuration depuis des variables d'environnement.
Exemple minimal hors Docker :

```bash
export DJANGO_SECRET_KEY="change-me"
export DJANGO_DEBUG="False"
export DJANGO_ALLOWED_HOSTS="localhost,127.0.0.1,IP_DU_SERVEUR"
export DB_NAME="jd_conseil_vente"
export DB_USER="jd_user"
export DB_PASSWORD="MotDePasseFort!"
export DB_HOST="localhost"
export DB_PORT="3306"
export MEDIA_ROOT="$(pwd)/media"
export NIRGESCOM_IMAGES_DIR="$(pwd)/media/nirgescom"
```

### 6. Migrations et données initiales

```bash
python manage.py migrate
python manage.py createsuperuser
python manage.py shell < scripts/setup_initial.py
```

### 7. Lancement

```bash
# Développement
python manage.py runserver 0.0.0.0:8000

# Tests (base MySQL : l'utilisateur doit pouvoir créer une base de test)
python manage.py test conseil_vente
```

En production, utiliser Docker Compose (section précédente).

---

## Import du catalogue Nirgescom

L'import se fait depuis l'interface admin, sans ligne de commande :

1. Se connecter sur `http://IP_SERVEUR:8000/admin/`
2. Aller dans **Imports catalogue** → **Importer catalogue**
3. Uploader le fichier `cataloguemokolo_bon.xls`
4. Uploader optionnellement le fichier `sous_fam_JD_parfumerie.csv`
5. Vérifier le bilan

L'import tourne en arrière-plan : la page **Imports catalogue** affiche sa progression puis son bilan (erreurs comprises).

L'import est **idempotent** : relancer plusieurs fois ne crée pas de doublons. La clé de correspondance est la référence Nirgescom de chaque article (`ref_nirgescom`, sans le `-` final).

En ligne de commande :

```bash
python manage.py import_catalogue --fichier=catalogue.xls [--fichier-sf=sous_familles.csv]
```

> **Attention** : la commande supprime les fichiers d'entrée à la fin (elle est prévue pour des fichiers temporaires). Lui passer une copie.

Les familles sont pour l'instant déduites de la table provisoire `FAMILLES_PROVISOIRES` de `scripts/import_nirgescom.py`.

### Gestion des images produits

Deux modes coexistent :

1. **Import catalogue** : le fichier XLS renseigne `image_nom`
2. **Administration article** : l'image peut être téléversée directement dans la fiche `Article`

Priorité d'affichage :

1. image téléversée via l'administration
2. image résolue via `image_nom`
3. placeholder visuel

En production Docker, les images téléversées sont conservées dans le volume `media_data`.

### Upload groupé des images

Dans l'administration :

1. Aller dans **Articles**
2. Cliquer sur **Upload groupé images**
3. Choisir soit :
   - plusieurs images directement
   - une archive `ZIP` pour les gros volumes

Pour de très gros lots, le format `ZIP` est recommandé.

### Suppression massive du catalogue

Dans l'administration :

1. Aller dans **Articles**
2. Cliquer sur **Supprimer le catalogue**
3. Taper `SUPPRIMER` pour confirmer

Cette action est préférable à la sélection manuelle de milliers de lignes.

### Format du fichier XLS attendu

| Colonne | Contenu |
|---|---|
| `Code` | Référence Nirgescom (ex: `1003150013-`) |
| `Designation` | Nom de l'article |
| `Detail` | Prix de vente FCFA |
| `Achat` | Prix d'achat (confidentiel) |
| `Revient` | Prix de revient (confidentiel) |
| `image` | Nom du fichier image sans extension (ex: `DSC_8469`) |

---

## Rôles et permissions

| Groupe | Accès |
|---|---|
| **Administrateur SI** | Tout (superuser Django) |
| **Responsable catalogue** | Familles, sous-familles, articles, imports |
| **Responsable commercial** | Problématiques, recommandations, statistiques |
| **Vendeur** | Interface vendeur uniquement — pas d'accès admin |
| **Caissière** | Écran caisse uniquement : impression et encaissement des bons |

Les comptes vendeurs génériques sont créés automatiquement par `setup_initial.py` avec le mot de passe temporaire `JD2026!` — **à changer immédiatement**.

### Droits sur les produits indisponibles

Les droits **Peut retirer un produit indisponible** et **Peut remplacer un produit indisponible par un produit du catalogue** s'accordent utilisatrice par utilisatrice (ou via un groupe dédié), dans la fiche utilisateur de l'administration. Ils ne sont jamais donnés au groupe Vendeur. Les conseils concernés alimentent le rapport **Ruptures déclarées**.

Le nombre de suggestions affichées par produit se règle dans **Paramètres** (vide = pas de limite).

---

## Points de vente

Le point de vente actif est conservé dans la session :

- **Vendeurs et caissières** : il vient de leur affectation active (**Affectations points de vente** dans l'administration). Sans affectation, ils arrivent sur une page « non affecté ».
- **Staff et superusers** : ils choisissent le point de vente à la connexion.

Une seule affectation active par utilisateur : une réaffectation clôt l'ancienne et garde l'historique.

---

## Caisse et bon de commande

1. Le vendeur valide le conseil : un bon **en attente** apparaît sur l'écran caisse du même point de vente.
2. La caissière l'imprime (statut **imprimé**), puis l'encaisse (statut **encaissé**).

Le bon est un ticket pour l'imprimante à aiguilles Epson TM-U220. Il affiche le code de la classe (jamais son libellé) et les articles réellement vendus, remplacements compris. Un blanc d'environ 27 mm en tête de ticket est normal : c'est la distance entre le massicot et la tête d'impression, qu'une imprimante à aiguilles ne peut pas rattraper.

---

## Mode hors ligne (PWA)

Si la connexion au serveur est perdue en cours d'utilisation :

- Un bandeau orange s'affiche indiquant la date des dernières données
- Les recommandations déjà consultées (suggestions comprises) restent accessibles depuis le `localStorage` du navigateur
- Le catalogue de remplacement est lui aussi gardé en local pour les utilisatrices qui ont le droit de substitution
- Les conseils validés hors ligne sont mis en file d'attente locale (`localStorage`)
- La synchronisation s'effectue automatiquement à la reconnexion

> Le mode hors ligne ne nécessite aucune configuration supplémentaire. C'est la page vendeur elle-même qui le gère : le Service Worker (`sw.js`) ne contrôle que les fichiers statiques.

---

## Variables de configuration notables

| Variable | Fichier | Description |
|---|---|---|
| `NIRGESCOM_IMAGES_DIR` | `.env` | Chemin local vers les images produits |
| `NIRGESCOM_IMAGES_URL` | `.env` | URL publique correspondante |
| `NIRGESCOM_IMAGE_EXTENSIONS` | `settings.py` | Extensions testées (`.jpg`, `.png`, `.jpeg`, en minuscules et majuscules) |
| `DJANGO_DEBUG` | `.env` | `False` obligatoire en production |
| `DJANGO_ALLOWED_HOSTS` | `.env` | Ajouter l'IP ou le domaine du serveur en production |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | `.env` | URL d'accès complète (avec le port) |
| `GUNICORN_WORKERS` / `GUNICORN_TIMEOUT` | `.env` | Réglages de Gunicorn |
| `DJANGO_DATA_UPLOAD_MAX_NUMBER_FIELDS` | `.env` | Limite du nombre de champs POST autorisés |
| `DJANGO_DATA_UPLOAD_MAX_NUMBER_FILES` | `.env` | Limite du nombre de fichiers uploadés dans une requête |

---

## Sauvegarde

```bash
# Exporter la base (à planifier hebdomadairement)
mysqldump -u jd_user -p jd_conseil_vente > sauvegarde_$(date +%Y%m%d).sql

# Restaurer
mysql -u jd_user -p jd_conseil_vente < sauvegarde_20260501.sql
```

---

## Documentation

- `docs/Guide_Exploitation_JD_Conseil_Vente.docx` — Guide d'exploitation (administration, vendeurs, caisse)

Le texte du guide se modifie dans `scripts/contenu_guide.py` et les captures dans `docs/images/`. Pour régénérer le fichier Word (nécessite `python-docx` et `Pillow`) :

```bash
python scripts/generer_guide_docx.py
```

---

## Développement

**Auteur :** KENGNE Arnold Rodrigue — Assistant SI, JD Cosmetics SARL  
**Période :** Mai – Décembre 2026  
**Contexte :** Objectif 9 (Obj9) — CDC DCR2, échéance 30/06/2026

---

## Roadmap

- [x] Modèles de données et migrations
- [x] Import catalogue Nirgescom (XLS + CSV)
- [x] Back-office Django Admin avec gestion des rôles
- [x] Interface vendeur (PWA, mode hors ligne)
- [x] Traçabilité des conseils par point de vente
- [x] Guide d'exploitation
- [x] Envoi des bons en caisse et écran caissière
- [x] Retrait et remplacement des produits indisponibles
- [x] Bon de commande au format ticket (Epson TM-U220)
- [ ] Configuration des recommandations (données métier à saisir)
- [ ] Tests en boutique (recette fonctionnelle) — en cours
- [ ] Familles définitives Nirgescom (remplacer `FAMILLES_PROVISOIRES`)
- [ ] Déploiement serveur central multi-boutiques (Phase 2)
- [ ] Comptes nominatifs vendeurs (Phase 2)
