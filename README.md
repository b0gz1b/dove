# DOVE

**Discord Options & Voting Engine** is an open-source bot for creating polls and tallying ballots with 23 voting methods. DOVE supports English and French; each server can set its language with `/settings language`. Vote calculations are performed by [whalrus](https://github.com/francois-durand/whalrus).

## Voting methods

| Ballot format | Methods |
|---|---|
| Single choice | Plurality |
| Veto | Veto |
| Approval | Approval voting |
| Grades | Range voting, Majority Judgment |
| Rankings | Borda, k-Approval, positional scoring, Bucklin (instant and by rounds), Instant-Runoff (IRV), two-round, Coombs, Baldwin, Nanson, Kim-Roush, Condorcet, Copeland, Maximin, Schulze, Ranked Pairs, Black, Simplified Dodgson |

## Use DOVE

- `/election create` starts a poll immediately by default. Enter 2–25 comma-separated options and select a voting method. Depending on the method, you can also set `k`, positional points, a maximum grade, a closing time, and whether identified ballot publication is permitted. Set `start_at` to a future ISO 8601 date-time with a timezone (for example `2026-12-25T18:00+00:00`) to schedule voting, or set `manual_start` to create a draft that the poll creator or a server admin starts later with `/election start`. `start_at` and `manual_start` cannot be combined, and start scheduling is unavailable while `open_submissions` is enabled.
- Enable `open_submissions` to let members propose options. `candidates` may contain seed options or be left blank; both forms can collect additional proposals. During that phase, members use `/election suggest` to submit an option and an optional short description or link. The poll creator or a member with **Manage Server** reviews proposals with `/election review_options`, approves them with `/election approve_option`, or rejects them with `/election reject_option`; only approved options appear in the public poll. `/election candidates` privately shows who submitted approved options, and `/election start` begins voting once at least two options are approved.
- `/election option_info` shows a public option description. The poll creator or a member with **Manage Server** can add or edit descriptions using `/election describe_option`; descriptions can also be included when suggesting an option.
- `/election option_recap` shows all proposal submissions, their review status, and the reviewer. Regular members see an anonymized submitter label; the poll creator and members with **Manage Server** can also see submitter IDs.
- `/election close` closes an open poll and displays its result. The poll creator or a member with **Manage Server** can close it; the poll’s **Close & tally** button is also available. Drafts, scheduled polls, and open-submission polls cannot be closed until voting starts. If `duration_minutes` was set, the bot closes the poll automatically when the voting period ends; for drafts, scheduled polls, and open-submission polls, the countdown begins when `/election start` starts voting.
- `/election results` displays the complete rule ranking and a compact bar chart after closure. The chart uses the relevant ballot metric: votes, first-choice support, approvals, vetoes, or average grades. First-choice support and average grades are descriptive (not the tally for every ranking or grade rule); tied first preferences are split, approval percentages may overlap, and fewer vetoes is better. Set `compare` to compare applicable ranking methods; its Veto entry splits the vote of a ballot with several options tied for last, as Coombs does.
- `/election ballots` publishes ballots after closure. Publication is anonymous by default; identified publication is available only if enabled when the poll was created.
- `/election proxy` lets a voter choose a server member to vote for them, and `/election revoke_proxy` takes the proxy back. The **Give my proxy** button on the poll does both. A proxy can be given before voting starts; it stays in place when voting opens, and the holder is told again at that point. Bots cannot receive proxies. DOVE tells the holder by direct message when they receive or lose a proxy; if a message cannot be delivered, the voter is told so that they can let the holder know. By default, a person can hold one proxy per poll, and a voter who revokes their proxy cannot give another in that poll; changing holder counts as a revocation. After pressing **Vote**, the holder sees which delegated ballots they have not cast yet. The proxy holder can cast a separate ballot for themselves and for each delegated voter; these ballots may differ. Proxy assignments can be reviewed with `/election proxies` by the poll creator or a member with **Manage Server**. The poll button **My ballot** shows the effective ballot, including a delegated ballot. A delegated voter must revoke their proxy before casting their own ballot.
- The `dummy` option is intended for testing and lets repeated submissions from the same Discord user remain as separate ballots. It should not be enabled for normal public elections.
- `/election list`, `/election rules`, and `/election learn` list polls or explain voting methods.
- `/settings language` changes the language of DOVE messages for the server. It requires **Manage Server**.
- `/settings proxies` shows or changes the server's two proxy limits: `max_received`, how many proxies one person can hold in a poll, and `max_revocations`, how many times a voter can revoke in a poll before they can no longer give a proxy. Both default to 1. A lower limit does not remove proxies already given, and a proxy can always be revoked. It requires **Manage Server**.

For rankings, use `>` to order options and `=` or `~` to mark ties. Unlisted options rank below those listed. Some methods require a complete, strict ranking. Grade-based methods require a grade for every option.

For the two-round system, only each voter's first-ranked option counts in round one. The two highest-scoring options advance to a plurality runoff; each ballot then supports whichever finalist it ranks higher. Results show the first-round counts and the runoff counts separately.

When a method needs an internal tie-break, it uses a random draw. DOVE draws a seed when the poll closes and saves it with the poll, so the result never changes afterwards. Options are ordered by `sha256(seed + "\0" + name)` (UTF-8), and the first one is favoured. `/election ballots` publishes the seed so that anyone can check the draw. `/election results` says so when such a tie-break decided the winner, and `compare` marks the methods concerned with ⚖️. Polls closed before this was introduced have no seed and keep using ascending lexicographic order of option names. When a method itself reports several winners, they are announced as tied. In methods that count first ranks, a ballot tied at the counted rank abstains from that count. In Coombs and Kim-Roush, a ballot with several options tied for last, including unlisted ones, splits its elimination vote equally between them.

## Run from source

1. Create a bot application in the [Discord Developer Portal](https://discord.com/developers/applications) and copy its token.
2. Invite the bot with the `bot` and `applications.commands` scopes. Grant **Send Messages** and **Embed Links** permissions. Privileged intents are not required.
3. Install Python 3.13, then install dependencies and configure the token:

   ```bash
   python -m pip install -r requirements.txt
   cp .env.example .env
   ```

   Set `DISCORD_TOKEN` in `.env`, then start DOVE:

   ```bash
   python bot.py
   ```

Set `DEV_GUILD_ID` in `.env` to sync slash commands to one server during development. Without it, DOVE syncs global commands, which may take time to appear. The startup log reports where commands were synced.

## Docker deployment

The `compose.yaml` file runs the published image at `ghcr.io/b0gz1b/dove:latest`. It expects the Compose file and `.env` in `/opt/appdata/compose` and stores election data in the adjacent `/opt/appdata/dove` directory.

1. Install Docker Engine and Docker Compose on an always-on host. Create `/opt/appdata/compose` for deployment configuration and `/opt/appdata/dove` for persistent election data.
2. Copy `compose.yaml` into `/opt/appdata/compose`, create `/opt/appdata/compose/.env`, and set `DISCORD_TOKEN`. Keep the file private.
3. Start DOVE:

   ```bash
   cd /opt/appdata/compose
   docker compose pull
   docker compose up -d
   docker compose logs -f dove
   ```

To update the image, run `docker compose pull` followed by `docker compose up -d`. To pin a release, replace `latest` in `compose.yaml` with a version tag, such as `1.2.3`. Back up `/opt/appdata/dove` regularly; keep the SQLite database and its `-wal`/`-shm` files together.

For an existing deployment using the old `dove-data` Docker volume, stop DOVE with `docker compose down` (do not add `-v`), find its volume name with `docker volume ls --filter label=com.docker.compose.volume=dove-data`, and copy its contents into `/opt/appdata/dove` before starting the new Compose file:

```bash
docker run --rm --user 0:0 \
  -v <existing-volume-name>:/from:ro \
  -v /opt/appdata/dove:/to \
  alpine sh -c 'cp -a /from/. /to/ && chown -R 10001:10001 /to'
```

Keep the old volume until the new deployment has been verified.

Push a `vMAJOR.MINOR.PATCH` tag to publish a versioned image and create a GitHub Release after CI passes. For unauthenticated pulls, make the GHCR package public; the CD job can pull a private package when this repository has Actions read access.

### Deploy to a Proxmox home server with CD

The CD job publishes `ghcr.io/b0gz1b/dove:latest` after CI succeeds on `main`, then updates the bot on a self-hosted GitHub Actions runner. A manual run from the Actions tab can also publish and deploy `main`.

1. In Proxmox, create a small Debian VM for DOVE (for example, 1 vCPU, 1 GiB RAM, and an 8 GiB disk) and give it a stable LAN address. Install Docker Engine and the Compose plugin. The bot needs outbound DNS and HTTPS to Discord, GitHub, and GHCR; do not expose Docker or SSH to the public internet.
2. Create a dedicated Linux user named `runner` for the GitHub Actions runner and add it to the `docker` group. The Docker group grants root-equivalent access, so keep this runner isolated in its VM and do not use it for untrusted pull-request jobs. Create the two deployment directories with the required ownership:

   ```bash
   sudo install -d -o runner -g runner -m 0750 /opt/appdata/compose
   sudo install -d -o 10001 -g 10001 -m 0750 /opt/appdata/dove
   ```

   The container runs as UID/GID `10001`; if `/opt/appdata/dove` already contains election data, ensure its database and any SQLite `-wal`/`-shm` files are writable by that UID before deploying.
3. As `runner`, create `/opt/appdata/compose/.env` with `DISCORD_TOKEN=...` and restrict it to owner read/write (`chmod 600 /opt/appdata/compose/.env`). Keep the token and `.env` on the VM; do not add them to GitHub secrets or the repository. The CD job copies `compose.yaml` into `/opt/appdata/compose`; its `../dove` mount stores data in `/opt/appdata/dove`.
4. In the repository, open **Settings → Actions → Runners → New self-hosted runner**. Follow GitHub's Linux x64 setup instructions on the VM and register the runner with the additional label `dove-deploy`. Install and start it as a service under `runner`, after that user has Docker access. The runner initiates outbound connections to GitHub, so no inbound port forwarding is required.
5. If the GHCR package is private, open its package settings and grant this repository Actions access with **Read** permission. The deploy job logs in using its short-lived `GITHUB_TOKEN`; no registry token needs to be stored on the VM.
6. After this workflow is on `main`, push a change to `main` or run **Actions → CI and release → Run workflow** on `main`. CI must pass before the image is published and deployed. The runner copies the Compose file, pulls the new image, and recreates the container; `/opt/appdata/dove` remains in place.
7. Check the Actions run, then on the VM run `cd /opt/appdata/compose && docker compose ps` and `docker compose logs --tail=100 dove`. Back up `/opt/appdata/dove` regularly.

## Data and privacy

Election data, including voter IDs, ballots, option submissions, and proxy assignments, is stored in the SQLite database configured by `BALLOTBOT_DB` (default path: `elections.json`). Existing JSON data at that path is migrated to SQLite automatically on startup. SQLite uses WAL mode; keep the database and its `-wal`/`-shm` files together on persistent local storage, and back up the database using a SQLite-aware method or while the bot is stopped. The Docker deployment stores them in `/opt/appdata/dove`. The bot does not delete closed or cancelled polls automatically; operators are responsible for access controls, backups, and retention.

Ballot publication requires the poll creator or a member with **Manage Server**. Anonymous publication omits voter IDs, but a person's choices may still be identifiable from context. Identified publication requires `public_ballots` to be enabled when creating the poll. See [PRIVACY.md](PRIVACY.md) and [TERMS.md](TERMS.md) for the deployment-specific information that must be completed before use.

## Development checks and build

Install the development dependencies and run linting and tests with:

```bash
python -m pip install -r requirements-dev.txt
make check
```

Dependencies are pinned with hashes in `requirements.txt` and `requirements-dev.txt`. To change one, edit the matching `.in` file and run `make lock` (requires [uv](https://docs.astral.sh/uv/)). Dependabot proposes updates.

Build the production container image locally with `make build` (or set another tag with `make build IMAGE=registry/name:tag`).

## License

DOVE is distributed under the [GNU General Public License v3.0](LICENSE). The whalrus library is distributed separately; its copyright and license terms also apply.

---

## Français

**Discord Options & Voting Engine** est un bot Discord open source permettant de créer des sondages et de dépouiller les bulletins selon 23 méthodes de vote. DOVE est disponible en français et en anglais ; chaque serveur peut choisir sa langue avec `/settings language`. Les calculs sont effectués par [whalrus](https://github.com/francois-durand/whalrus).

### Méthodes de vote

| Format du bulletin | Méthodes |
|---|---|
| Choix unique | Pluralité |
| Veto | Veto |
| Approbation | Vote par approbation |
| Notes | Vote par notes, jugement majoritaire |
| Classement | Décompte de Borda, vote par approbation à k options, décompte positionnel, Bucklin (instantanée et par tours), vote alternatif (IRV), scrutin à deux tours, Coombs, Baldwin, Nanson, Kim-Roush, Condorcet, Copeland, Maximin, Schulze, paires classées, Black, Dodgson simplifiée |

### Utiliser DOVE

- `/election create` lance immédiatement un sondage avec 2 à 25 options séparées par des virgules et une méthode de vote. Selon la méthode, vous pouvez définir `k`, les points par rang, la note maximale, le délai avant clôture et l'autorisation de publier les bulletins avec l'identité des votants. Définissez `start_at` avec une date ISO 8601 future accompagnée d'un fuseau horaire (par exemple `2026-12-25T18:00+00:00`) pour programmer le vote, ou activez `manual_start` pour créer une ébauche que le créateur ou une personne ayant la permission **Gérer le serveur** lance plus tard avec `/election start`. `start_at` et `manual_start` sont incompatibles, et la programmation du lancement est indisponible lorsque `open_submissions` est activé.
- Activez `open_submissions` pour permettre aux membres de proposer des options. `candidates` peut contenir des options initiales ou être laissé vide ; les deux formes permettent de recevoir des propositions supplémentaires. Les membres utilisent `/election suggest` pour proposer une option et éventuellement une description ou un lien. Le créateur ou une personne ayant la permission **Gérer le serveur** examine les propositions avec `/election review_options`, les approuve avec `/election approve_option` ou les refuse avec `/election reject_option` ; seules les options approuvées apparaissent dans le sondage public.
- `/election candidates` affiche en privé au créateur et aux administrateurs les identifiants des personnes ayant proposé des options approuvées. `/election start` lance le vote lorsqu'au moins deux options sont approuvées. `/election option_info` affiche la description publique d'une option ; le créateur ou une personne ayant la permission **Gérer le serveur** peut la définir avec `/election describe_option`.
- `/election option_recap` affiche toutes les propositions, leur statut d'examen et l'auteur de cet examen. Les membres ordinaires voient un auteur anonyme ; le créateur du sondage et les personnes ayant la permission **Gérer le serveur** voient aussi les identifiants des auteurs.
- `/election close` clôture un sondage ouvert et affiche le résultat. Cette commande est réservée à son créateur ou aux membres ayant la permission **Gérer le serveur** ; le bouton **Clôturer et dépouiller** est également disponible. Une ébauche, un sondage programmé ou un sondage avec propositions ouvertes ne peut pas être clôturé avant le début du vote. Si `duration_minutes` a été défini, le bot clôture automatiquement le sondage à la fin de la période de vote ; pour une ébauche, un sondage programmé ou un sondage avec propositions ouvertes, le décompte commence lorsque `/election start` lance le vote.
- `/election results` affiche le classement complet selon la règle et un graphique à barres après la clôture. Le graphique utilise la mesure adaptée au bulletin : votes, soutien de premier choix, approbations, vetos ou notes moyennes. Le soutien de premier choix et les notes moyennes sont indicatifs (ils ne correspondent pas au décompte de toutes les méthodes de classement ou de notation) ; les ex æquo de premier choix sont répartis, les pourcentages d'approbation peuvent se chevaucher et moins de vetos est préférable. Activez `compare` pour comparer les méthodes applicables aux classements ; son entrée Veto répartit le vote d'un bulletin plaçant plusieurs options ex æquo au dernier rang, comme Coombs.
- `/election ballots` publie les bulletins après la clôture. La publication est anonyme par défaut ; la publication nominative n'est possible que si elle a été autorisée à la création du sondage.
- `/election proxy` permet à un votant de choisir un membre du serveur qui votera à sa place, et `/election revoke_proxy` de reprendre cette procuration. Le bouton **Donner ma procuration** du sondage permet de faire les deux. Une procuration peut être donnée avant le début du vote ; elle reste valable à l'ouverture, et le mandataire est alors prévenu de nouveau. Un bot ne peut pas recevoir de procuration. DOVE prévient le mandataire par message privé lorsqu'il reçoit ou perd une procuration ; si un message ne peut pas être remis, le votant en est informé pour pouvoir le prévenir lui-même. Après avoir cliqué sur **Voter**, le mandataire voit quels bulletins délégués il n'a pas encore déposés. Par défaut, une personne peut détenir une seule procuration par sondage, et un votant qui révoque la sienne ne peut plus en donner dans ce sondage ; changer de mandataire compte comme une révocation. Le mandataire peut déposer un bulletin distinct pour lui-même et pour chaque électeur qui lui a donné procuration ; ces bulletins peuvent différer. `/election proxies` permet au créateur ou à une personne ayant la permission **Gérer le serveur** de consulter les procurations. Le bouton **Mon bulletin** affiche le bulletin effectivement pris en compte, y compris lorsqu'il est délégué. Un électeur qui a donné procuration doit la révoquer avant de voter lui-même.
- L'option `dummy` est destinée aux tests : elle conserve plusieurs bulletins successifs du même utilisateur Discord. Elle ne doit pas être activée pour un scrutin public normal.
- `/election list`, `/election rules` et `/election learn` permettent de consulter les sondages ou d'expliquer les méthodes de vote.
- `/settings language` change la langue des messages de DOVE sur le serveur. La permission **Gérer le serveur** est requise.
- `/settings proxies` affiche ou modifie les deux limites du serveur : `max_received`, le nombre de procurations qu'une personne peut détenir par sondage, et `max_revocations`, le nombre de révocations par sondage après lequel un votant ne peut plus donner de procuration. Les deux valent 1 par défaut. Baisser une limite ne retire pas les procurations déjà données, et une procuration peut toujours être révoquée. La permission **Gérer le serveur** est requise.

Pour classer les options, utilisez `>` ; `=` ou `~` indique une égalité. Les options omises sont classées après celles indiquées. Certaines méthodes exigent un classement complet et strict. Les méthodes par notes exigent une note pour chaque option.

Pour le scrutin à deux tours, seul le premier choix de chaque votant compte au premier tour. Les deux options ayant obtenu le plus de voix participent ensuite à un second tour à la pluralité ; chaque bulletin soutient alors celle des deux options que son classement préfère. Les résultats présentent séparément les décomptes des deux tours.

Lorsqu'une méthode doit départager des options en interne, elle utilise un tirage au sort. DOVE tire une graine à la clôture du sondage et l'enregistre avec lui : le résultat ne change donc plus ensuite. Les options sont classées selon `sha256(graine + "\0" + nom)` (UTF-8), et la première est favorisée. `/election ballots` publie la graine pour que chacun puisse vérifier le tirage. `/election results` signale lorsqu'un tel départage a décidé du gagnant, et `compare` marque d'un ⚖️ les méthodes concernées. Les sondages clos avant l'introduction de ce tirage n'ont pas de graine et conservent l'ordre lexicographique croissant des noms d'options. Lorsqu'une méthode désigne elle-même plusieurs gagnants, ils sont annoncés ex æquo. Dans les méthodes qui comptent les premiers rangs, un bulletin ex æquo au rang compté est une abstention pour ce décompte. Avec Coombs et Kim-Roush, un bulletin plaçant plusieurs options ex æquo au dernier rang, y compris les options omises, répartit son vote d'élimination à parts égales entre elles.

### Lancer depuis les sources

1. Créez une application bot dans le [portail développeur Discord](https://discord.com/developers/applications) et copiez son jeton.
2. Invitez le bot avec les portées `bot` et `applications.commands`. Accordez-lui les permissions **Envoyer des messages** et **Intégrer des liens**. Aucun intent privilégié n'est requis.
3. Installez Python 3.13, puis les dépendances et configurez le jeton :

   ```bash
   python -m pip install -r requirements.txt
   cp .env.example .env
   ```

   Renseignez `DISCORD_TOKEN` dans `.env`, puis lancez DOVE :

   ```bash
   python bot.py
   ```

Définissez `DEV_GUILD_ID` dans `.env` pour synchroniser les commandes slash avec un serveur pendant le développement. Sans cette variable, DOVE synchronise les commandes globales, dont la propagation peut prendre du temps. Le journal de démarrage indique la cible de synchronisation.

### Déploiement Docker

Le fichier `compose.yaml` lance l'image publiée `ghcr.io/b0gz1b/dove:latest`. Il suppose que le fichier Compose et `.env` se trouvent dans `/opt/appdata/compose` et conserve les données dans le répertoire adjacent `/opt/appdata/dove`.

1. Installez Docker Engine et Docker Compose sur un hôte toujours en ligne. Créez `/opt/appdata/compose` pour la configuration et `/opt/appdata/dove` pour les données persistantes.
2. Copiez `compose.yaml` dans `/opt/appdata/compose`, créez `/opt/appdata/compose/.env` et renseignez `DISCORD_TOKEN`. Protégez ce fichier.
3. Lancez DOVE :

   ```bash
   cd /opt/appdata/compose
   docker compose pull
   docker compose up -d
   docker compose logs -f dove
   ```

Pour mettre l'image à jour, exécutez `docker compose pull`, puis `docker compose up -d`. Pour fixer une version, remplacez `latest` dans `compose.yaml` par un tag, par exemple `1.2.3`. Sauvegardez régulièrement `/opt/appdata/dove` et conservez ensemble la base SQLite et ses fichiers `-wal`/`-shm`.

Pour une installation existante qui utilise l'ancien volume Docker `dove-data`, arrêtez DOVE avec `docker compose down` (sans `-v`), trouvez le nom du volume avec `docker volume ls --filter label=com.docker.compose.volume=dove-data`, puis copiez son contenu dans `/opt/appdata/dove` avant de lancer le nouveau fichier Compose :

```bash
docker run --rm --user 0:0 \
  -v <nom-du-volume-existant>:/from:ro \
  -v /opt/appdata/dove:/to \
  alpine sh -c 'cp -a /from/. /to/ && chown -R 10001:10001 /to'
```

Conservez l'ancien volume jusqu'à ce que le nouveau déploiement ait été vérifié.

La publication d'un tag `vMAJOR.MINOR.PATCH` crée une image versionnée et une GitHub Release après réussite de l'intégration continue. Pour télécharger l'image sans authentification, rendez le paquet GHCR public ; le workflow CD peut télécharger un paquet privé si ce dépôt dispose d'un accès Actions en lecture.

### Déployer sur un serveur domestique Proxmox avec CD

Après réussite de l'intégration continue sur `main`, le workflow publie `ghcr.io/b0gz1b/dove:latest`, puis met à jour le bot via un runner GitHub Actions auto-hébergé. Un lancement manuel depuis l'onglet Actions peut également publier et déployer `main`.

1. Dans Proxmox, créez une petite VM Debian pour DOVE (par exemple, 1 vCPU, 1 Gio de mémoire et un disque de 8 Gio) avec une adresse LAN stable. Installez Docker Engine et le plugin Compose. Le bot a besoin d'un accès DNS et HTTPS sortant vers Discord, GitHub et GHCR ; n'exposez ni Docker ni SSH sur Internet.
2. Créez un utilisateur Linux dédié nommé `runner` pour le runner GitHub Actions et ajoutez-le au groupe `docker`. Ce groupe donne des privilèges équivalents à root : isolez le runner dans sa VM et ne l'utilisez pas pour les workflows de demandes de tirage non fiables. Créez les deux répertoires avec les propriétaires requis :

   ```bash
   sudo install -d -o runner -g runner -m 0750 /opt/appdata/compose
   sudo install -d -o 10001 -g 10001 -m 0750 /opt/appdata/dove
   ```

   Le conteneur s'exécute avec l'UID/GID `10001` ; si `/opt/appdata/dove` contient déjà des données, vérifiez que la base et ses fichiers SQLite `-wal`/`-shm` sont accessibles en écriture pour cet UID avant le déploiement.
3. Avec l'utilisateur `runner`, créez `/opt/appdata/compose/.env` avec `DISCORD_TOKEN=...` et limitez les permissions au propriétaire (`chmod 600 /opt/appdata/compose/.env`). Gardez le jeton et le fichier `.env` sur la VM ; ne les ajoutez ni aux secrets GitHub ni au dépôt. Le job CD copie `compose.yaml` dans `/opt/appdata/compose` ; son montage `../dove` conserve les données dans `/opt/appdata/dove`.
4. Dans le dépôt, ouvrez **Settings → Actions → Runners → New self-hosted runner**. Suivez les instructions Linux x64 de GitHub sur la VM et ajoutez le label `dove-deploy`. Installez et démarrez le runner comme service avec `runner`, après lui avoir accordé l'accès à Docker. Le runner initie des connexions sortantes vers GitHub : aucune redirection de port entrant n'est nécessaire.
5. Si le paquet GHCR est privé, ouvrez ses paramètres et accordez à ce dépôt l'accès Actions avec le rôle **Read**. Le job CD s'authentifie avec son `GITHUB_TOKEN` de courte durée ; aucun jeton de registre n'est à conserver sur la VM.
6. Après l'ajout de ce workflow à `main`, poussez une modification sur `main` ou lancez **Actions → CI and release → Run workflow** sur `main`. L'image n'est publiée et déployée qu'après la réussite de l'intégration continue. Le runner copie le fichier Compose, télécharge la nouvelle image et recrée le conteneur ; `/opt/appdata/dove` reste en place.
7. Vérifiez l'exécution Actions, puis sur la VM lancez `cd /opt/appdata/compose && docker compose ps` et `docker compose logs --tail=100 dove`. Sauvegardez régulièrement `/opt/appdata/dove`.

### Données et confidentialité

Les données, dont les identifiants Discord, les bulletins, les propositions d'options et les procurations, sont enregistrées dans la base SQLite définie par `BALLOTBOT_DB` (chemin par défaut : `elections.json`). Les anciennes données JSON à cet emplacement sont automatiquement migrées vers SQLite au démarrage. SQLite utilise le mode WAL ; conservez la base et ses fichiers `-wal`/`-shm` ensemble sur un stockage local persistant, et effectuez les sauvegardes avec un outil compatible SQLite ou lorsque le bot est arrêté. Le déploiement Docker les stocke dans `/opt/appdata/dove`. Le bot ne supprime pas automatiquement les scrutins clos ou annulés ; l'exploitant est responsable des contrôles d'accès, des sauvegardes et de la durée de conservation.

La publication des bulletins est réservée au créateur du sondage ou aux membres ayant la permission **Gérer le serveur**. Le mode anonyme omet les identifiants, mais le contexte peut permettre de déduire les choix. La publication nominative nécessite l'activation de `public_ballots` lors de la création. Consultez [PRIVACY.md](PRIVACY.md) et [TERMS.md](TERMS.md) et complétez les informations propres à votre déploiement avant toute utilisation.

### Vérifications et compilation

Installez les dépendances de développement puis lancez le lint et les tests :

```bash
python -m pip install -r requirements-dev.txt
make check
```

Les dépendances sont figées avec leurs empreintes dans `requirements.txt` et `requirements-dev.txt`. Pour en modifier une, éditez le fichier `.in` correspondant puis lancez `make lock` (nécessite [uv](https://docs.astral.sh/uv/)). Dependabot propose les mises à jour.

Construisez localement l'image de production avec `make build` (ou choisissez un autre tag avec `make build IMAGE=registry/name:tag`).

### Licence

DOVE est distribué sous [licence GNU GPL v3](LICENSE). La bibliothèque whalrus est distribuée séparément ; ses droits d'auteur et conditions de licence s'appliquent également.
