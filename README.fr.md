# DOVE

[English](README.md) | Français

[![CI](https://github.com/b0gz1b/dove/actions/workflows/release.yml/badge.svg?branch=main)](https://github.com/b0gz1b/dove/actions/workflows/release.yml) [![Licence](https://img.shields.io/github/license/b0gz1b/dove?label=Licence)](LICENSE)

**Discord Options & Voting Engine** est un bot Discord qui organise des sondages selon 24 méthodes de vote, de la pluralité à Schulze. Les membres votent avec des boutons et des formulaires, et les bulletins restent privés sauf s'ils sont publiés après la clôture. Le dépouillement est effectué localement par [whalrus](https://github.com/francois-durand/whalrus). Les sondages sont en français ou en anglais, au choix de chaque serveur, et les réponses privées suivent la langue Discord de chaque membre.

**[Ajouter DOVE à votre serveur](https://discord.com/oauth2/authorize?client_id=1582733083214483588)**, ou [l'héberger vous-même](#héberger-le-bot).

![Un sondage ouvert intitulé « Sortie de samedi », avec quatre options à classer et des boutons pour voter, à côté de ses résultats : Cinéma gagne au vote alternatif, alors que Jeux de société avait le plus de premiers choix.](docs/poll-fr.png)

*Image créée à partir des vrais messages du bot, avec des bulletins fictifs. L'affichage dans Discord peut légèrement différer.*

DOVE est prêt pour un usage courant. Les mises à jour ne changent pas la façon dont les sondages existants sont comptés, et les [numéros de version](#mettre-à-jour) indiquent aux personnes qui l'hébergent quand une mise à jour peut leur demander une action.

- [Méthodes de vote](#méthodes-de-vote)
- [Utilisation](#utilisation)
- [Héberger le bot](#héberger-le-bot)
- [Données et confidentialité](#données-et-confidentialité)
- [Développement](#développement)
- [Aide et contribution](#aide-et-contribution)

## Méthodes de vote

| Bulletin | Méthodes |
|---|---|
| Choisir une option | Pluralité |
| Voter contre une option | Veto (anti-pluralité) |
| Approuver autant d'options que voulu | Approbation<br>**Plusieurs élus :** Phragmén |
| Noter chaque option | Vote par notes, jugement majoritaire |
| Classer les options | **Positionnelles :** Borda, k-approbation, barème personnalisé, Bucklin (instantanée), Bucklin (par tours)<br>**Élimination :** vote alternatif, deux tours, Coombs, Baldwin, Nanson, Kim-Roush<br>**Condorcet :** Condorcet, Copeland, Maximin, Schulze, Tideman (paires classées), Black, Dodgson simplifiée |

`/method choose` pose trois questions et propose, à vous seul, une méthode et une autre possibilité, chacune avec un inconvénient et une commande à copier. `/election learn` explique chaque méthode dans Discord.

**Classer.** **Voter** ouvre un menu privé dans lequel vous choisissez les options une par une, de la meilleure à la moins bonne. **Ex æquo avec la précédente** place votre dernier choix à égalité avec celui d'avant, **Annuler** et **Recommencer** reviennent sur vos choix, et rien n'est enregistré tant que vous n'avez pas cliqué sur **Enregistrer**. Les options non classées comptent comme expliqué ci-dessous. Vous pouvez aussi cliquer sur **Saisir au clavier** et écrire le classement.

**Syntaxe des classements.** Dans ce formulaire, `2 > 1 = 3` place l'option 2 en tête et les options 1 et 3 ex æquo. Les options s'écrivent par numéro ou par nom, et `~` indique aussi une égalité. Les options omises sont ex æquo à la dernière place, sauf avec Bucklin (par tours), où elles ne reçoivent aucun soutien de ce bulletin. La k-approbation et le barème personnalisé exigent un classement complet, sans égalité.

**Égalités.** Si une méthode aboutit à plusieurs gagnants, ils sont annoncés ex æquo. Le vote alternatif, les deux tours, Coombs, Baldwin et la méthode de Tideman doivent parfois aussi départager des options pendant le dépouillement. Dans ce cas, DOVE tire une graine aléatoire à l'ouverture du vote et favorise les options dans l'ordre croissant de `sha256(graine + "\0" + nom)`, encodé en UTF-8. La graine est enregistrée, donc le résultat ne change pas. Le sondage affiche son SHA-256 dès le début et la graine elle-même après la clôture : chacun peut vérifier le départage, et que la graine n'a pas été tirée de nouveau après les votes (`printf %s GRAINE | sha256sum`). La personne qui héberge le bot peut lire la graine pendant le vote. Les sondages ouverts par une version plus ancienne tirent la leur à la clôture. Les résultats signalent lorsqu'un tel départage a décidé du gagnant. Avec la méthode de Tideman, ce sont les duels qu'il faut ordonner : les duels de même force sont pris dans l'ordre de leur vainqueur, l'option favorisée par le départage en premier. Les duels qui ont le même vainqueur sont pris dans l'ordre inverse de leur perdant. Un duel à égalité parfaite est compté aussi, une fois dans chaque sens.

**Plusieurs élus.** La méthode de Phragmén attribue le nombre de sièges donné par `k`, à partir de bulletins d'approbation. Chaque siège coûte 1, partagé entre tous ceux qui ont approuvé l'option qui l'obtient, et va à l'option dont les partisans auraient alors payé le moins chacun. Si 60 personnes approuvent un groupe d'options et 40 un autre, 5 sièges se répartissent en 3 et 2. Si une égalité change les options élues, DOVE annonce quelles options sont à égalité et pour combien de sièges, avec ce que donne le tirage au sort décrit ci-dessus, au cas où il faudrait trancher. Si elle n'y change rien, rien n'est dit. S'il y a trop d'égalités à vérifier, le tirage au sort les départage et les résultats le signalent.

**Ex æquo dans un bulletin.** Avec le vote alternatif et les deux tours, un bulletin qui place en tête plusieurs options encore en lice répartit sa voix à parts égales entre elles. Un bulletin qui place à égalité toutes les options encore en lice ne compte pas dans ce tour. Avec Coombs et Kim-Roush, un bulletin qui place plusieurs options à la dernière place répartit son vote contre à parts égales entre elles.

Une page web dans [`site/`](site/) pose les mêmes trois questions et écrit pour vous la commande `/election create`, avec seulement les réglages utiles à la méthode. Elle existe en français et en anglais, et rien de ce que vous y écrivez ne quitte votre navigateur. Pour l'utiliser depuis une copie de ce dépôt, lancez `python3 -m http.server -b 127.0.0.1 -d site` puis ouvrez <http://127.0.0.1:8000>.

## Utilisation

Créez un sondage avec `/election create` : indiquez un titre et une méthode, puis saisissez 2 à 25 options, une par ligne, dans le formulaire qui s'ouvre. Vous pouvez aussi les donner dans `candidates`, séparées par des virgules. Dans le formulaire et dans les propositions, les noms peuvent contenir des virgules, des points-virgules et des deux-points, par exemple `Dune : deuxième partie`, mais ni `>`, ni `=`, ni `~` ; `candidates` refuse tous ces caractères. Quand un nom contient une virgule ou un point-virgule, les votants saisissent une note par ligne. Avec `open_submissions`, vous pouvez commencer avec une seule option ou aucune. Le vote s'ouvre immédiatement, sauf réglage contraire. Les boutons du sondage permettent de voter, de consulter son bulletin ou de donner procuration. Chacun peut modifier son bulletin jusqu'à la clôture.

Avant l'ouverture du vote, le créateur et les personnes ayant la permission **Gérer le serveur** peuvent corriger les options avec le bouton **Corriger les options** du sondage : choisissez une option, puis renommez-la, retirez-la ou retirez sa description. Une option renommée garde sa description et la personne qui l'a proposée ; une proposition retirée reste dans `option_recap` comme refusée. Plus rien ne peut être corrigé dès que le vote ouvre ou qu'un bulletin existe.

Pour relancer un sondage semblable, ouvrez le menu du message d'un sondage et choisissez **Applications > Copy this poll**. Un formulaire propose son titre et ses options ; son envoi crée dans le même salon un sondage avec la même méthode et les mêmes réglages : `k`, `points`, `max_grade`, durée, rappel, rôle autorisé à voter, mention du rôle (si vous pouvez le mentionner vous-même), publication possible des bulletins avec les noms, sondage de test, quorum, vote blanc, collecte des options et sa limite de propositions, et brouillon. Les descriptions des options conservées sous le même nom sont copiées. Les bulletins, les procurations, les propositions, les options proposées par les membres, les noms et l'heure de début ne le sont pas, et le nouveau sondage suit les règles actuelles. Les sondages créés par d'anciennes versions n'ont pas toujours conservé leur durée : vous êtes prévenu quand un réglage n'a pas pu être copié. La commande fonctionne sur les sondages terminés, pour toute personne qui voit le sondage et peut écrire dans le salon. **Si votre serveur limite l'accès à `/election`** (Paramètres du serveur > Intégrations), appliquez la même limite à **Copy this poll** : Discord la traite comme une commande distincte.

Pour transformer un sondage de Discord en sondage DOVE, ouvrez le menu de son message et choisissez **Applications > Turn into a DOVE poll**. Un formulaire propose sa question et ses réponses, et vous choisissez la méthode de vote. Le nouveau sondage est ouvert immédiatement, sans heure de clôture : fixez-en une avec `/election edit`. Les votes déjà déposés ne sont pas copiés, et le sondage Discord ne change pas. La k-approbation et le barème personnalisé demandent un réglage : utilisez `/election create`. Ce menu demande la même limite que **Copy this poll**.

Réglages facultatifs de `/election create` :

| Réglage | Effet |
|---|---|
| `k`, `points`, `max_grade` | Paramètres de la k-approbation, du barème personnalisé et des méthodes par notes. Avec Phragmén, `k` est le nombre d'élus et il est obligatoire. Sans `max_grade`, le vote par notes va jusqu'à 10 et le jugement majoritaire utilise des mentions |
| `duration_minutes` | Clôture automatiquement le sondage, au plus 30 jours après l'ouverture du vote. Sur un sondage ouvert, `/election edit` compte à partir du moment où la commande est utilisée : le sondage peut alors durer plus longtemps |
| `reminder_minutes` | Publie un rappel ce nombre de minutes avant la clôture |
| `start_at` | Ouvre le vote à une date ISO 8601 avec fuseau horaire, comme `2030-01-31T18:00+00:00` |
| `manual_start` | Garde le sondage à l'état d'ébauche jusqu'à `/election start` |
| `open_submissions`, `max_suggestions` | Laisse les membres proposer des options à valider avant l'ouverture du vote, avec une limite de propositions en attente par membre (5 par défaut) |
| `eligible_role` | Seuls les membres ayant ce rôle peuvent voter ou donner procuration. Un mandataire n'a pas besoin du rôle pour voter à la place d'une personne qui l'a. Le rôle est vérifié au dépôt de chaque bulletin, y compris par procuration ; les bulletins déjà déposés restent valables |
| `public_ballots` | Autorise la publication des bulletins avec les noms |
| `dummy` | Sondage de test : une personne peut déposer plusieurs bulletins, au plus 100 en comptant ceux déposés par procuration |
| `time_zone` | Crée un sondage sur des dates, avec le vote par approbation : saisissez une date et une heure par ligne, par exemple `2027-01-09 20:00`, `samedi 9 janvier 2027 à 20h` ou `9 January 2027 8pm`, dans le fuseau horaire indiqué, comme `Europe/Paris`. Chaque option porte la date écrite et le fuseau, et le sondage comme ses résultats l'affichent aussi à l'heure de chaque lecteur. Les dates passées et les heures que les horloges sautent ou répètent sont refusées |
| `more_settings` | Affiche le formulaire des options avec d'autres réglages, même si vous avez rempli `candidates`. Il permet de fixer un quorum et d'autoriser le vote blanc. Avec `eligible_role`, il propose aussi de mentionner ce rôle à l'ouverture du vote et avec le rappel, si vous pouvez le mentionner vous-même. DOVE a alors besoin de la permission **Mentionner @everyone, @here et tous les rôles**, sauf si tout le monde peut mentionner le rôle |

### Commandes

Les commandes marquées * sont réservées au créateur du sondage et aux membres ayant la permission **Gérer le serveur**. Toutes les commandes `/settings` exigent **Gérer le serveur**. Les commandes ne trouvent que les sondages des salons que vous pouvez voir. Pour les sondages terminés, il faut aussi la permission **Voir les anciens messages** dans leur salon, sauf pour les personnes qui les gèrent.

| Usage | Commandes |
|---|---|
| Gérer un sondage | `/election create`, `start`\*, `edit`\*, `close`\*, `cancel`\*, `delete`\* |
| Recueillir des options | `/election suggest`, `review_options`, `approve_option`\*, `reject_option`\*, `option_recap`, `candidates`\* |
| Décrire les options | `/election option_info`, `describe_option`\* |
| Déléguer son vote | `/election proxy`, `revoke_proxy`, `decline_proxy`, `proxies`\* |
| Lire les résultats | `/election results`, `ballots`\*, `export`\* |
| Parcourir | `/election list`, `rules`, `learn` |
| Choisir une méthode | `/method choose` |
| Configurer le serveur | `/settings language`, `proxies`, `retention` |
| Gérer ses données | `/privacy export`, `erase` |

- **Modification :** une fois le vote ouvert, seuls l'heure de clôture et le rappel peuvent changer.
- **Langues :** `/settings language` règle la langue des sondages, des résultats et des messages directs. Les réponses privées et les formulaires sont dans la langue Discord du membre si c'est le français ou l'anglais, et dans celle du serveur sinon.
- **Retrouver son bulletin :** un sondage clos garde le bouton **Mon bulletin**, qui donne en privé le numéro de votre bulletin dans la liste publiée et dans l'export. Cela permet de repérer une erreur, mais ne prouve pas que le bot est honnête.
- **Vote blanc :** si le sondage l'autorise, l'écran de vote propose aussi de voter blanc, pour participer sans choisir. Les bulletins blancs sont compris dans le nombre de bulletins, et les résultats indiquent combien il y en a. Ils sont publiés et exportés comme les autres, mais la méthode ne les compte jamais.
- **Mentions :** au jugement majoritaire, on choisit une mention pour chaque option : Excellent, Très bien, Bien, Assez bien, Passable ou À rejeter. Les résultats montrent la mention médiane de chaque option et combien de personnes ont donné chaque mention, même s'il y a peu de bulletins. Les mentions sont enregistrées et exportées sous forme de nombres, de 5 (Excellent) à 0 (À rejeter). Définissez `max_grade` pour noter plutôt avec des nombres.
- **Quorum :** un sondage peut exiger un nombre minimal de bulletins, affiché sur le sondage. Les bulletins blancs et ceux déposés par procuration sont compris. S'il y en a moins, les résultats commencent par le signaler et sont présentés comme indicatifs. Le sondage ne rouvre pas de lui-même.
- **Participation :** dans un sondage réservé à un rôle, les résultats comparent les bulletins au nombre de membres qui avaient ce rôle à la clôture. C'est une estimation : les bots ayant ce rôle sont compris, et des personnes peuvent recevoir ou perdre le rôle pendant le sondage. Elle est absente des sondages de test, et quand Discord ne donne pas ce nombre.
- **Résultats :** ils n'apparaissent qu'après la clôture. Pour les classements, `compare` montre ce qu'auraient donné les autres méthodes applicables. Quand une méthode change, les sondages existants gardent les règles en vigueur à leur création ; `recompute` recompte un sondage avec les règles actuelles, sans changer son résultat officiel.
- **Tours :** pour le vote alternatif et les méthodes de Coombs, Baldwin, Nanson et Kim-Roush, le bouton **Voir le dépouillement** sous les résultats montre chaque tour en privé : ce qui a été compté, les options éliminées et le recours éventuel au départage. Toute personne pouvant voir le sondage peut l'utiliser, même s'il compte très peu de bulletins.
- **Sièges :** avec Phragmén, le même bouton montre comment chaque siège a été attribué.
- **Options retirées :** si une option n'est plus possible après le vote, le créateur du sondage et les personnes ayant **Gérer le serveur** peuvent utiliser le bouton **Une option n'est plus possible** sous les résultats. Ils choisissent une ou plusieurs options, voient en privé le dépouillement sans elles (mêmes bulletins, méthode, règles et tirage au sort), puis peuvent le publier dans le salon du sondage. Le résultat officiel ne change pas. Indisponible pour la pluralité, le veto, la k-approbation et le barème personnalisé.
- **Deux activités :** le bouton **Deux activités ?** sous la réponse à `/election results` suggère en privé les deux options qui, ensemble, conviennent au plus de monde, quand un groupe peut se séparer en deux. Une option convient à une personne qui l'a approuvée, l'a classée première ou deuxième, ou lui a donné sa meilleure note. Les paires qui se valent sont toutes mentionnées, et le résultat ne change pas. Si moins de 5 personnes ont déposé des bulletins exprimant un choix (une personne qui vote pour d'autres compte une fois), seuls le créateur du sondage et les personnes ayant **Gérer le serveur** peuvent l'utiliser. Il faut au moins 3 options, ou 4 pour les classements. Indisponible pour la pluralité et le veto.
- **Publication :** `ballots` publie les bulletins s'il est utilisé dans le salon du sondage ; ailleurs, vous seul les voyez. `results` suit la même règle, mais le créateur du sondage et les personnes ayant **Gérer le serveur** peuvent publier les résultats partout. Enfin, `export` envoie un fichier JSON contenant tout ce qu'il faut pour refaire le dépouillement, et un fichier CSV des bulletins pour un tableur : les options ex æquo ont le même rang, une option non classée a une cellule vide, et un bulletin blanc n'a que des cellules vides. Les bulletins publiés avec les noms indiquent lesquels ont été déposés par procuration, sans nommer le mandataire. Les deux omettent les noms sauf avec `identified`, que le sondage doit autoriser par `public_ballots`.
- **Procurations :** le mandataire dépose un bulletin distinct pour chaque personne qu'il représente, et doit pouvoir voir le sondage. Par défaut, une personne ne peut détenir qu'une seule procuration par sondage. Un votant ne peut pas changer de mandataire : il peut seulement révoquer sa procuration, et ne peut alors plus en donner. Si le mandataire la refuse, il peut choisir quelqu'un d'autre. `/settings proxies` modifie ces deux limites.

## Héberger le bot

### Bot déjà hébergé

Le [bot hébergé](https://discord.com/oauth2/authorize?client_id=1582733083214483588) est ouvert à tout le monde et géré par [@b0gz1b](https://github.com/b0gz1b), qui maintient le projet. Consultez sa [politique de confidentialité](https://gist.github.com/b0gz1b/5b21652370eaa32cce50a67a6d4ca835) et ses [conditions d'utilisation](https://gist.github.com/b0gz1b/d6002b162d1781a02014170b0cad4f7e). Il utilise toujours la dernière version du code de `main`.

Pour héberger le vôtre, suivez les étapes ci-dessous.

### Application Discord

1. Créez une application dans le [portail développeur Discord](https://discord.com/developers/applications) et copiez le jeton du bot.
2. Invitez-le avec les portées `bot` et `applications.commands` et ces permissions : **Voir le salon**, **Envoyer des messages**, **Intégrer des liens**, **Voir les anciens messages**, et **Envoyer des messages dans les fils** pour les sondages dans des fils. Pour mentionner des rôles que tout le monde ne peut pas mentionner, il lui faut aussi **Mentionner @everyone, @here et tous les rôles**. Aucun intent privilégié n'est requis.

### Configuration

À définir comme variables d'environnement ou dans un fichier `.env` :

| Variable | Description |
|---|---|
| `DISCORD_TOKEN` | Jeton du bot (obligatoire) |
| `BALLOTBOT_DB` | Chemin de la base SQLite. Par défaut : `elections.json` ; le conteneur utilise `/data/elections.json` |
| `DEV_GUILD_ID` | Synchronise les commandes avec ce seul serveur, pour le développement. Sinon, elles sont synchronisées globalement, ce qui peut prendre du temps |
| `WEB_BASE_URL` | Adresse du [site](#site-web) facultatif, par exemple `https://dove.example.org`. Vide : pas de site |
| `WEB_HOST`, `WEB_PORT` | Où le bot écoute pour le site. Par défaut : `127.0.0.1` et `8080` ; le conteneur utilise `0.0.0.0` |

### Depuis les sources

Nécessite Python 3.13.

```bash
git clone https://github.com/b0gz1b/dove.git
cd dove
python -m venv .venv && . .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env   # puis renseignez DISCORD_TOKEN
python bot.py
```

### Avec Docker

`compose.yaml` lance `ghcr.io/b0gz1b/dove:latest`, lit le fichier `.env` de son propre répertoire et enregistre les données dans `../dove`. Le conteneur s'exécute avec l'UID/GID 10001, qui doit pouvoir écrire dans le répertoire de données.

```bash
sudo install -d -o "$(id -u)" -g "$(id -g)" -m 0750 /opt/appdata/compose
sudo install -d -o 10001 -g 10001 -m 0750 /opt/appdata/dove
cp compose.yaml /opt/appdata/compose/
cp .env.example /opt/appdata/compose/.env   # puis renseignez DISCORD_TOKEN
chmod 600 /opt/appdata/compose/.env
cd /opt/appdata/compose
docker compose up -d
```

Pour mettre à jour, voir [Sauvegarder, restaurer et mettre à jour](#sauvegarder-restaurer-et-mettre-à-jour). Pour rester sur une version fixe, indiquez-la dans `.env`, par exemple `DOVE_IMAGE=ghcr.io/b0gz1b/dove:0.1.0`.

### Site web

DOVE peut aussi afficher les sondages et leurs résultats sur un site, où les membres se connectent avec Discord. Il est désactivé par défaut, et rien ne change si vous le laissez ainsi.

Chaque personne y trouve les mêmes sondages qu'avec les commandes. Le vote reste dans Discord. Le créateur du sondage et les personnes ayant la permission **Gérer le serveur** peuvent aussi lire les bulletins sans les noms et télécharger les fichiers de `/election export`. Tous les serveurs qui utilisent votre bot ont accès au site, et leurs admins peuvent le désactiver avec `/settings website`. Les résultats publiés contiennent alors un lien vers leur page.

Le bot ne parle que HTTP : un proxy inverse doit fournir le HTTPS. Pour activer le site :

1. Complétez votre politique de confidentialité à partir du [PRIVACY.md](PRIVACY.md) actuel, y compris ce que votre proxy enregistre, et publiez-la. Indiquez son adresse dans le portail développeur de Discord, sous **General Information** : les pages du site y renvoient.
2. Choisissez une adresse qui ne sert à rien d'autre, par exemple `dove.example.org`, et faites-la pointer vers votre proxy. Les cookies de connexion ne doivent pas être partagés avec un autre site, et les liens déjà publiés dans Discord ne fonctionnent plus si elle change.
3. Dans le portail développeur, sous **OAuth2**, ajoutez `https://dove.example.org/callback` aux redirections. Aucun secret client n'est nécessaire.
4. Configurez le proxy, comme décrit ci-dessous.
5. Ajoutez `WEB_BASE_URL=https://dove.example.org` à `.env` et redémarrez le bot (`docker compose up -d` avec Docker). Le journal affiche `The website is at`.

Si le site ne peut pas démarrer, le journal dit pourquoi et le bot fonctionne sans lui. Mettre à jour ou redémarrer le bot déconnecte tout le monde.

**Avec votre propre proxy.** Envoyez toute l'adresse vers le port 8080 du bot, et limitez les requêtes de chaque visiteur, par exemple à 20 par minute pour `/sign-in` et `/callback` ensemble. DOVE ne lit jamais l'adresse des visiteurs : seul le proxy peut les distinguer. Le proxy doit aussi recevoir une requête en entier avant de la transmettre, comme nginx le fait par défaut. Vérifiez ce que le proxy enregistre sur les visiteurs, et ne le gardez que le temps annoncé dans votre politique.

Avec Docker, `compose.yaml` ne publie pas le port. Un proxy dans un conteneur peut rejoindre le réseau du bot, `compose_default` avec les répertoires ci-dessus, et le trouver à `dove:8080`. Pour un proxy installé sur la même machine, créez `compose.override.yaml` à côté de `compose.yaml` :

```yaml
services:
  dove:
    ports:
      - "127.0.0.1:8080:8080"
```

Si le proxy est sur une autre machine, mettez l'adresse privée de la machine du bot à la place de `127.0.0.1`. Les échanges entre les deux ne sont pas chiffrés : utilisez un réseau de confiance, et ne publiez jamais ce port sur Internet.

**Sans proxy.** [`deploy/caddy`](deploy/caddy) est un exemple avec [Caddy](https://caddyserver.com), qui obtient le certificat HTTPS par lui-même. Il applique les limites ci-dessus et n'enregistre l'adresse d'aucun visiteur. Les ports 80 et 443 doivent être libres et accessibles depuis Internet. Démarrez d'abord le bot, puis lancez ceci depuis la copie du dépôt :

```bash
mkdir -p /opt/appdata/compose/caddy
cp deploy/caddy/* /opt/appdata/compose/caddy/
cd /opt/appdata/compose/caddy
echo "SITE=dove.example.org" > .env
docker compose up -d --build
```

Il est séparé du bot : un problème de ce côté ne peut arrêter ni les votes ni les mises à jour. Vous le mettez à jour vous-même, en copiant de nouveau les fichiers et en relançant la dernière commande.

Pour désactiver le site, retirez `WEB_BASE_URL` et redémarrez le bot. Les liens déjà publiés ne fonctionnent plus.

### Sauvegarder, restaurer et mettre à jour

Avec Docker, lancez ces commandes depuis `/opt/appdata/compose`. Depuis les sources, lancez-les depuis le répertoire `dove`, avec l'environnement virtuel activé. `backups/` est toujours à côté de la base. Si `BALLOTBOT_DB` indique un autre emplacement, restaurez depuis le répertoire de la base, avec le nom de son fichier à la place de `elections.json`, puis revenez dans `dove` pour lancer le bot.

#### Sauvegarder

Cela fonctionne que le bot soit lancé ou arrêté :

```bash
docker compose run --rm --no-deps dove python backup.py   # avec Docker
python backup.py                                          # depuis les sources
```

Une copie est enregistrée dans `backups/`, à côté de la base (`/opt/appdata/dove/backups` avec Docker), et les copies au-delà des 3 dernières ou de plus de 7 jours sont supprimées. L'image ne contient pas la commande `sqlite3`, et les versions jusqu'à la 0.1.1 n'ont pas `backup.py` : récupérez d'abord une version plus récente, comme indiqué dans [Mettre à jour](#mettre-à-jour).

**Les copies contiennent des bulletins et des identités**, y compris ceux effacés depuis. Protégez-les comme la base. Elles sont sur le même disque : si vous en gardez aussi ailleurs, supprimez-les à temps elles aussi. Sans le [timer](#déploiement-continu), les anciennes copies ne sont supprimées que quand vous en faites une nouvelle : supprimez-les vous-même après 7 jours.

#### Restaurer

Tout ce qui s'est passé depuis la copie est perdu, y compris les votes. Ne faites pas de nouvelle copie avant : elle pourrait supprimer celle dont vous avez besoin.

Avec Docker, arrêtez le bot, et d'abord le timer si vous l'avez [installé](#déploiement-continu). Sinon, il relancerait le bot :

```bash
sudo systemctl stop dove-update.timer dove-update.service   # seulement avec le timer
docker compose stop
sudo ls -l /opt/appdata/dove/backups
```

Choisissez une copie et mettez son nom dans la première ligne. Ces commandes déplacent la base actuelle dans `/opt/appdata/dove/replaced` et mettent la copie à sa place, avec l'utilisateur 10001 comme propriétaire. Les fichiers `-wal` et `-shm` doivent être déplacés aussi : laissés à côté d'une autre base, ils peuvent l'endommager ou y mêler d'anciennes données.

```bash
copy=elections-20260131T180000Z.sqlite3
sudo sh -euc '
  cd /opt/appdata/dove
  install -o 10001 -g 10001 -m 0600 "backups/$1" backups/restored.tmp
  mkdir -m 0700 replaced
  find . -maxdepth 1 -name "elections.json*" -exec mv {} replaced/ \;
  mv backups/restored.tmp elections.json
' sh "$copy"
```

Si une erreur s'affiche, corrigez-la et relancez ces commandes avant de continuer. Si `replaced` est encore là après une restauration précédente, vérifiez que le bot fonctionne avec la base actuelle, puis supprimez-le. Pour [revenir aussi à une version précédente](#revenir-à-une-version-précédente), modifiez `DOVE_IMAGE` maintenant. Relancez ensuite le bot, et le timer en dernier :

```bash
docker compose up -d --wait
docker compose logs --tail 20 dove
sudo systemctl start dove-update.timer   # seulement avec le timer
```

Depuis les sources, arrêtez le bot avec Ctrl+C et choisissez une copie avec `ls -l backups`. Les commandes font la même chose, et ne lancent le bot que s'il n'y a pas eu d'erreur :

```bash
copy=elections-20260131T180000Z.sqlite3
sh -euc '
  install -m 0600 "backups/$1" backups/restored.tmp
  mkdir -m 0700 replaced
  find . -maxdepth 1 -name "elections.json*" -exec mv {} replaced/ \;
  mv backups/restored.tmp elections.json
' sh "$copy" && python bot.py
```

Le journal affiche `Logged in as` avec le nombre de sondages en cours. Après une restauration :

- **Effacez à nouveau ce qui a été effacé depuis la copie.** Les sondages supprimés et les identités retirées avec `/privacy erase` sont revenus. Supprimez à nouveau ces sondages, et demandez aux personnes concernées de relancer `/privacy erase` : elles seules peuvent le faire. Les sondages qui ont dépassé la durée de `/settings retention` sont supprimés à nouveau tout seuls, mais une durée réglée depuis la copie doit être réglée à nouveau.
- **Les sondages clos depuis la copie sont rouverts.** Ceux dont l'heure de clôture est passée se terminent aussitôt et publient à nouveau leurs résultats, sans les votes perdus.
- **Supprimez les messages Discord des sondages créés depuis la copie.** Ces sondages n'existent plus, et les nouveaux reprennent les mêmes numéros : un bouton d'un ancien message agirait alors sur un nouveau sondage.
- **Supprimez le répertoire `replaced`** une fois que tout fonctionne, dans les 7 jours : il contient aussi des bulletins, et rien ne le supprime à votre place. Avec Docker, lancez `sudo rm -r /opt/appdata/dove/replaced`.

#### Mettre à jour

Les [releases](https://github.com/b0gz1b/dove/releases) décrivent les changements. À partir de la version 1.0, un nouveau premier numéro (**2**.0.0) peut demander une action de votre part, un nouveau numéro central (1.**1**.0) ajoute des fonctions sans rien vous demander, et un nouveau dernier numéro (1.0.**1**) n'apporte que des corrections.

Avec Docker, le [timer](#déploiement-continu) fait tout cela de lui-même. Sans lui, modifiez d'abord `DOVE_IMAGE` si vous l'avez défini, puis lancez ces commandes. La copie est faite avant que la nouvelle version n'ouvre la base :

```bash
docker compose pull &&
  docker compose run --rm --no-deps dove python backup.py &&
  docker compose up -d --wait
```

La commande échoue si le bot n'est pas prêt : `docker compose logs dove` montre pourquoi. Ne relancez pas tout le bloc : chaque lancement fait une copie, et seules les 3 dernières sont gardées. Une fois le problème corrigé, lancez seulement la dernière commande.

La version 0.1.1 n'a pas `backup.py`. Pour passer à celle-ci, faites la copie avec `DOVE_IMAGE=ghcr.io/b0gz1b/dove:latest docker compose run --rm --no-deps dove python backup.py`, puis lancez la première et la dernière commande.

Si `compose.yaml` a changé dans ce dépôt, reportez le changement dans `/opt/appdata/compose/` avant ces commandes, même avec le timer.

Depuis les sources, arrêtez le bot avec Ctrl+C, puis :

```bash
git pull &&
  python -m pip install -r requirements.txt &&
  python backup.py &&
  python bot.py
```

Ces commandes suivent `main`. Le bot est prêt quand il affiche `Logged in as`.

#### Revenir à une version précédente

C'est possible, mais seulement vers une version sortie après la 0.1.0. Si la nouvelle version a abîmé les données, ne faites pas de nouvelle copie : [restaurez](#restaurer) celle faite avant la mise à jour. Sinon, faites d'abord une sauvegarde. La version précédente garde les informations enregistrées qu'elle ne connaît pas, mais elle les ignore : les réglages plus récents d'un sondage n'ont pas d'effet, `/privacy` ne les prend pas en compte, et un sondage qui utilise une méthode de vote ou des règles de dépouillement plus récentes peut ne pas fonctionner ou être compté autrement. La version 0.1.0 peut ne pas démarrer avec une base utilisée par une version ultérieure : restaurez plutôt une sauvegarde faite avant de quitter la 0.1.0. Si une mise à jour a changé le format de la base, les versions précédentes refusent de l'ouvrir et l'indiquent dans les logs : restaurez la copie faite avant cette mise à jour.

Avec Docker, indiquez dans `.env`, avec `DOVE_IMAGE`, une release ou n'importe quelle image de `main`, par exemple `ghcr.io/b0gz1b/dove:sha-<commit complet>`, puis lancez `docker compose up -d --wait`. Le timer s'y tient jusqu'à ce que vous retiriez la ligne. Les images de `main` jusqu'à la 0.1.1 n'ont pas de tag `sha-`.

Depuis les sources, arrêtez le bot, puis lancez `git checkout v0.1.1` (ou un commit), `python -m pip install -r requirements.txt` et `python bot.py`. Lancez `git checkout main` avant la mise à jour suivante.

### Déploiement continu

Le [workflow de publication](.github/workflows/release.yml) lance les vérifications et les tests sur Discord, puis publie l'image :

- un push sur `main`, ou un lancement manuel sur `main`, publie `latest`, que le serveur de production **déploie ensuite de lui-même** ;
- un tag `vX.Y.Z` publie une image versionnée et crée une release GitHub, sans déplacer `latest`. Vérifiez que son exécution est allée au bout : une fusion au même moment peut annuler ses tests sur Discord, et rien n'est alors publié. Dans ce cas, relancez-la.

GitHub n'a aucun accès au serveur. Un timer systemd y cherche une nouvelle image toutes les 5 minutes et met à jour le bot quand il y en a une. Une fois les répertoires et le fichier `.env` préparés comme ci-dessus, installez-le depuis une copie de ce dépôt :

```bash
sudo install -m 0755 deploy/dove-update.sh /usr/local/sbin/dove-update
sudo cp deploy/dove-update.service deploy/dove-update.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now dove-update.timer
```

Avant chaque mise à jour, il copie la base dans `/opt/appdata/dove/backups`. Il garde les 3 dernières copies, et aucune de plus de 7 jours. Si la copie échoue, le bot n'est pas mis à jour. Les versions jusqu'à la 0.1.1 ne savent pas faire de copie : pour passer de l'une à l'autre, lancez `docker compose up -d` à la main.

Après une mise à jour, il attend jusqu'à 2 minutes que le bot se connecte à Discord. Si le bot n'y arrive pas, `systemctl status dove-update` montre un échec, et rien ne revient en arrière tout seul. `journalctl -u dove-update` montre ce qui a été fait, avec le commit de la version d'avant et de celle d'après.

Pour restaurer une copie ou revenir en arrière, voir [Sauvegarder, restaurer et mettre à jour](#sauvegarder-restaurer-et-mettre-à-jour).

Les changements de `compose.yaml` et des fichiers de `deploy/` doivent être copiés à la main sur le serveur. N'enregistrez pas de runner auto-hébergé sur ce dépôt : il est public, et une pull request pourrait exécuter du code sur cette machine.

Les tests sur Discord nécessitent les secrets `TEST_BOT_TOKEN` et `TEST_GUILD_ID`, décrits dans [README_TESTING.md](README_TESTING.md) (en anglais).

## Données et confidentialité

Les sondages, identifiants des votants, bulletins, propositions et procurations sont enregistrés sans chiffrement dans une base SQLite.

- **Données effacées :** ce qui est supprimé est écrasé dans le fichier. Si vous utilisiez une version plus ancienne depuis les sources, arrêtez le bot et lancez une fois `sqlite3 elections.json VACUUM` pour nettoyer ce qui restait.
- **Sauvegardes :** les copies contiennent des bulletins et des identités, y compris ceux effacés depuis. Voir [comment les faire et les restaurer](#sauvegarder-restaurer-et-mettre-à-jour).
- **Sondages endommagés :** un sondage illisible au démarrage du bot est ignoré, et son numéro est inscrit dans le journal. Ses données restent dans le fichier, hors de portée des commandes et de la suppression automatique : `/privacy` et `/settings retention` ne les prennent pas en compte. Réparez-le ou [restaurez une sauvegarde](#restaurer).
- **Conservation :** les sondages terminés sont conservés, sauf si `/settings retention` fixe un nombre de jours ou si quelqu'un les supprime. Lorsqu'un serveur retire le bot, ses sondages et ses réglages sont supprimés après 30 jours, sauf si le bot y est réinvité.
- **Données personnelles :** `/privacy export` vous envoie vos données. `/privacy erase` retire votre identité des sondages terminés sans changer leurs résultats. Il peut aussi, par un choix distinct, retirer vos bulletins, procurations et propositions en attente des sondages ouverts au vote ou pas encore commencés, ce qui les modifie.
- **Retrait :** tant qu'un sondage est ouvert, **Mon bulletin** propose **Retirer mon bulletin** pour le bulletin que vous avez déposé vous-même (celui d'un mandataire disparaît quand vous reprenez votre procuration). L'auteur d'une proposition en attente de validation peut la retirer avec le bouton de son message.
- **Anonymat :** la publication sans les noms omet les identifiants des votants, mais le contexte peut permettre de deviner les choix. L'exploitant peut lire la base.

[PRIVACY.md](PRIVACY.md) et [TERMS.md](TERMS.md) sont des modèles : complétez-les avant de proposer le bot à d'autres personnes.

## Développement

Les personnes qui contribuent ou participent au projet sont tenues de respecter le [code de conduite](CODE_OF_CONDUCT.md) (en anglais).

```bash
python -m pip install -r requirements-dev.txt
make check   # lint, vérifications aléatoires, tests unitaires, Discord simulé
make build   # construit l'image dove:local
```

| Fichier | Rôle |
|---|---|
| `voting.py` | Registre des méthodes, lecture des bulletins et dépouillement |
| `phragmen.py` | Dépouille la méthode de Phragmén, avec plusieurs élus |
| `tie_search.py` | Cherche les tirages au sort qui auraient changé un résultat |
| `counting.py` | Bulletins qui comptent, leur ordre de publication, dépouillement dans un thread et export |
| `result_facts.py` | Ce qu'il faut dire d'un résultat : avertissements, classement, graphique et participation |
| `services.py` | Déroulement des sondages, indépendant de Discord |
| `store.py` | Modèle de données et persistance SQLite |
| `access.py` | Qui peut voir un sondage, le gérer et y voter |
| `bot.py` | Commandes, vues et embeds Discord |
| `i18n.py` | Messages en anglais et en français |
| `site/` | Guide statique et générateur de commande. `site/data.js` est généré : lancez `python3 scripts/site_data.py` après avoir changé les méthodes, les suggestions ou leurs messages |

Les dépendances sont figées avec leurs empreintes. Pour en modifier une, éditez le fichier `.in` correspondant puis lancez `make lock`, qui nécessite [uv](https://docs.astral.sh/uv/). Voir [README_TESTING.md](README_TESTING.md) pour les tests sur Discord et [ROADMAP.md](ROADMAP.md) pour la suite prévue (tous deux en anglais).

## Aide et contribution

Ces pages sont en anglais.

- [Obtenir de l'aide](SUPPORT.md) : questions, idées et bogues.
- [Contribuer](CONTRIBUTING.md) : installation, règles de code et pull requests.
- [Politique de sécurité](SECURITY.md) : signaler une faille en privé.
- [Gouvernance](GOVERNANCE.md) : qui décide.

## Licence

[GNU General Public License v3.0](LICENSE). whalrus est distribué séparément sous sa propre licence.

La colombe figurant sur l'[image d'aperçu](.github/social-preview.png) du dépôt provient d'[OpenMoji](https://openmoji.org/) et est soumise à la licence [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/deed.fr).
