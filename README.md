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

- `/election create` starts a poll. Enter 2–25 comma-separated options and select a voting method. Depending on the method, you can also set `k`, positional points, a maximum grade, a closing time, and whether identified ballot publication is permitted. Enable `open_submissions` and leave `candidates` blank to let members suggest additional options before voting.
- During that phase, members use `/election suggest` to submit an option and an optional short description or link. The poll creator or a member with **Manage Server** reviews proposals with `/election review_options` and approves or rejects them; only approved options appear in the public poll. `/election candidates` privately shows who submitted approved options, and `/election start` begins voting once at least two options are approved.
- `/election option_info` shows a public option description. The poll creator or a member with **Manage Server** can add or edit descriptions using `/election describe_option`; descriptions can also be included when suggesting an option.
- `/election close` closes a poll and displays its result. The poll creator or a member with **Manage Server** can close it; the poll’s **Close & tally** button is also available.
- `/election results` displays the complete rule ranking and a compact bar chart after closure. The chart uses the relevant ballot metric: votes, first-choice support, approvals, vetoes, or average grades. First-choice support and average grades are descriptive (not the tally for every ranking or grade rule); tied first preferences are split, approval percentages may overlap, and fewer vetoes is better. Set `compare` to compare applicable ranking methods.
- `/election ballots` publishes ballots after closure. Publication is anonymous by default; identified publication is available only if enabled when the poll was created.
- `/election list`, `/election cancel`, `/election rules`, and `/election learn` list, cancel, or explain polls and voting methods.
- `/settings language` changes the language of DOVE messages for the server. It requires **Manage Server**.

For rankings, use `>` to order options and `=` or `~` to mark ties. Unlisted options rank below those listed. Some methods require a complete, strict ranking. Grade-based methods require a grade for every option.

When a method needs an internal tie-break, it uses ascending lexicographic order of option names. In methods that count first or last ranks, a ballot tied at the counted rank abstains from that count.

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

The `compose.yaml` file runs the published image at `ghcr.io/b0gz1b/dove:latest` and stores election data in the persistent `dove-data` volume.

1. Install Docker Engine and Docker Compose on an always-on host. Copy `compose.yaml` into a deployment directory.
2. Create `.env` in that directory and set `DISCORD_TOKEN`. Keep the file private.
3. Start DOVE:

   ```bash
   docker compose pull
   docker compose up -d
   docker compose logs -f dove
   ```

To update the image, run `docker compose pull` followed by `docker compose up -d`. To pin a release, replace `latest` in `compose.yaml` with a version tag, such as `1.2.3`. Back up the `dove-data` volume regularly; do not use `docker compose down -v` unless you intend to delete election data.

Push a `vMAJOR.MINOR.PATCH` tag to publish a versioned image and create a GitHub Release after CI passes. The GHCR package must be public for unauthenticated image pulls.

## Data and privacy

Election data, including voter IDs and ballots, is stored in the JSON file configured by `BALLOTBOT_DB` (default: `elections.json`). The Docker deployment stores it in the `dove-data` volume. The bot does not delete closed or cancelled polls automatically; operators are responsible for access controls, backups, and retention.

Ballot publication requires the poll creator or a member with **Manage Server**. Anonymous publication omits voter IDs, but a person's choices may still be identifiable from context. Identified publication requires `public_ballots` to be enabled when creating the poll. See [PRIVACY.md](PRIVACY.md) and [TERMS.md](TERMS.md) for the deployment-specific information that must be completed before use.

## Development checks and build

Install the development dependencies and run linting and tests with:

```bash
python -m pip install -r requirements-dev.txt
make check
```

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

- `/election create` crée un sondage avec 2 à 25 options séparées par des virgules et une méthode de vote. Selon la méthode, vous pouvez définir `k`, les points par rang, la note maximale, le délai avant clôture et l'autorisation de publier les bulletins avec l'identité des votants. Pour ouvrir une phase de propositions, activez `open_submissions` et laissez `candidates` vide. Les membres utilisent `/election suggest` pour proposer des options et joindre éventuellement une description ou un lien. Le créateur ou une personne ayant la permission **Gérer le serveur** les examine avec `/election review_options` et les approuve ou les refuse ; seules les options approuvées apparaissent dans le sondage public.
- `/election candidates` affiche en privé au créateur et aux administrateurs les identifiants des personnes ayant proposé des options approuvées. `/election start` lance le vote lorsqu'au moins deux options sont approuvées. `/election option_info` affiche la description publique d'une option ; le créateur ou une personne ayant la permission **Gérer le serveur** peut la définir avec `/election describe_option`.
- `/election close` clôture le sondage et affiche le résultat. Cette commande est réservée à son créateur ou aux membres ayant la permission **Gérer le serveur** ; le bouton **Clôturer et dépouiller** est également disponible.
- `/election results` affiche le classement complet selon la règle et un graphique à barres après la clôture. Le graphique utilise la mesure adaptée au bulletin : votes, soutien de premier choix, approbations, vetos ou notes moyennes. Le soutien de premier choix et les notes moyennes sont indicatifs (ils ne correspondent pas au décompte de toutes les méthodes de classement ou de notation) ; les ex æquo de premier choix sont répartis, les pourcentages d'approbation peuvent se chevaucher et moins de vetos est préférable. Activez `compare` pour comparer les méthodes applicables aux classements.
- `/election ballots` publie les bulletins après la clôture. La publication est anonyme par défaut ; la publication nominative n'est possible que si elle a été autorisée à la création du sondage.
- `/election list`, `/election cancel`, `/election rules` et `/election learn` permettent de consulter, annuler ou expliquer les sondages et méthodes de vote.
- `/settings language` change la langue des messages de DOVE sur le serveur. La permission **Gérer le serveur** est requise.

Pour classer les options, utilisez `>` ; `=` ou `~` indique une égalité. Les options omises sont classées après celles indiquées. Certaines méthodes exigent un classement complet et strict. Les méthodes par notes exigent une note pour chaque option.

Lorsqu'une méthode doit départager, elle utilise l'ordre lexicographique croissant des noms d'options. Dans les méthodes qui comptent les premiers ou derniers rangs, un bulletin ex æquo au rang compté est une abstention pour ce décompte.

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

Le fichier `compose.yaml` lance l'image publiée `ghcr.io/b0gz1b/dove:latest` et conserve les données dans le volume persistant `dove-data`.

1. Installez Docker Engine et Docker Compose sur un hôte toujours en ligne. Copiez `compose.yaml` dans un répertoire de déploiement.
2. Créez un fichier `.env` dans ce répertoire et renseignez `DISCORD_TOKEN`. Protégez ce fichier.
3. Lancez DOVE :

   ```bash
   docker compose pull
   docker compose up -d
   docker compose logs -f dove
   ```

Pour mettre l'image à jour, exécutez `docker compose pull`, puis `docker compose up -d`. Pour fixer une version, remplacez `latest` dans `compose.yaml` par un tag, par exemple `1.2.3`. Sauvegardez régulièrement le volume `dove-data` ; n'utilisez pas `docker compose down -v` sauf si vous souhaitez supprimer les données des scrutins.

La publication d'un tag `vMAJOR.MINOR.PATCH` crée une image versionnée et une GitHub Release après réussite de l'intégration continue. Le paquet GHCR doit être public pour permettre le téléchargement sans authentification.

### Données et confidentialité

Les données, dont les identifiants Discord et les bulletins, sont enregistrées dans le fichier JSON défini par `BALLOTBOT_DB` (`elections.json` par défaut). Le déploiement Docker utilise le volume `dove-data`. Le bot ne supprime pas automatiquement les scrutins clos ou annulés ; l'exploitant est responsable des contrôles d'accès, des sauvegardes et de la durée de conservation.

La publication des bulletins est réservée au créateur du sondage ou aux membres ayant la permission **Gérer le serveur**. Le mode anonyme omet les identifiants, mais le contexte peut permettre de déduire les choix. La publication nominative nécessite l'activation de `public_ballots` lors de la création. Consultez [PRIVACY.md](PRIVACY.md) et [TERMS.md](TERMS.md) et complétez les informations propres à votre déploiement avant toute utilisation.

### Vérifications et compilation

Installez les dépendances de développement puis lancez le lint et les tests :

```bash
python -m pip install -r requirements-dev.txt
make check
```

Construisez localement l'image de production avec `make build` (ou choisissez un autre tag avec `make build IMAGE=registry/name:tag`).

### Licence

DOVE est distribué sous [licence GNU GPL v3](LICENSE). La bibliothèque whalrus est distribuée séparément ; ses droits d'auteur et conditions de licence s'appliquent également.
