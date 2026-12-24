# DOVE — Politique de confidentialité / Privacy Policy

## Français

**Version :** 1.7 — **Date d'entrée en vigueur :** 25 décembre 2026

**Responsable(s) du traitement :** [identité et adresse du ou des responsables du traitement, y compris l'administrateur du serveur si applicable]

**Contact pour les données personnelles :** [adresse e-mail de contact]

Cette politique est un modèle à compléter pour chaque déploiement de DOVE. Le rôle de responsable du traitement de l'exploitant et celui de l'administrateur du serveur dépendent de qui détermine effectivement les finalités et moyens du traitement. L'exploitant doit les établir avant la mise en service et publier les coordonnées réelles du ou des responsables.

### Données traitées

Pour faire fonctionner les élections, DOVE enregistre les données dans une base de données SQLite à l'emplacement configuré par `BALLOTBOT_DB` (par défaut `elections.json`). Un ancien fichier JSON présent à cet emplacement est migré automatiquement au démarrage. La base contient :

- les identifiants Discord du serveur, du salon, de l'élection, de son créateur, des votants et des auteurs ou réviseurs de propositions ;
- le titre de l'élection, les options, les descriptions facultatives, la règle et ses paramètres, les dates, l'état et l'identifiant du message de sondage ;
- les bulletins (choix, classement, approbations ou notes), les procurations, le nombre de fois où chaque votant a révoqué la sienne, les procurations refusées et les bulletins déposés par un mandataire pour chaque votant, ainsi que les paramètres de langue et de procuration du serveur.

Les bulletins sont associés aux identifiants des votants afin d'empêcher les votes multiples et de permettre à chacun de consulter son bulletin. SQLite utilise le mode WAL : les fichiers `-wal` et `-shm` associés peuvent contenir des données et doivent être protégés avec la base. Pour une sauvegarde cohérente, utiliser une méthode compatible avec SQLite ou arrêter le bot, et conserver ensemble la base et ses fichiers WAL/SHM. Le bot ne chiffre pas ces fichiers ; l'exploitant doit protéger l'accès au serveur, à la base et aux sauvegardes. Le bot n'a besoin d'aucun intent privilégié et le code ne met en place ni publicité, ni profilage, ni suivi analytique. Discord et l'hébergeur peuvent toutefois traiter des données selon leurs propres politiques.

Pour les élections avec une phase de propositions, DOVE conserve l'identifiant Discord de l'auteur avec chaque option soumise. Les identifiants des propositions en attente sont visibles uniquement dans la liste privée accessible au créateur du sondage et aux membres ayant la permission **Gérer le serveur** ; après approbation, l'identité reste consultable par ces personnes via `/election candidates`. Le sondage public n'affiche jamais ces identifiants. Les descriptions d'options sont publiques via `/election option_info`.

Lorsqu'une procuration est donnée ou révoquée, et à l'ouverture du vote, DOVE envoie au mandataire un message privé Discord contenant le nom affiché du votant, le titre du sondage et un lien vers celui-ci. Si le mandataire ne peut pas être prévenu à l'ouverture, le votant reçoit un message privé contenant le nom affiché du mandataire, le titre du sondage et un lien vers celui-ci. DOVE n'envoie pas ces messages à une personne qui ne peut pas voir le sondage, ou si cela n'a pas pu être vérifié. Ces messages ne contiennent aucun bulletin et restent dans Discord ; DOVE n'en conserve pas de copie.

### Finalités et base juridique

Les données servent à créer les sondages, enregistrer et remplacer les bulletins avant clôture, empêcher les doublons, calculer et afficher les résultats, répondre aux demandes « Mon bulletin », appliquer les réglages du serveur et assurer la sécurité et le fonctionnement du bot.

Le responsable du traitement doit documenter, pour son déploiement, la base juridique applicable au titre du RGPD et de la loi française « Informatique et Libertés » (par exemple l'intérêt légitime à organiser un sondage privé et à prévenir les doublons, après mise en balance des droits des participants). La base retenue, les intérêts poursuivis et les modalités d'information doivent être vérifiés par le responsable ; ce modèle ne présume pas qu'une même base convient à tous les serveurs.

### Publication facultative des bulletins

Après clôture, le créateur du sondage ou une personne ayant la permission **Gérer le serveur** peut demander la publication de bulletins anonymisés, même si `public_ballots` n'a pas été activé. Si l'organisateur active `public_ballots` à la création de l'élection, cette personne peut aussi choisir de publier les bulletins accompagnés de l'identité Discord du votant. Les identifiants ne sont pas inclus dans le mode anonymisé, mais les préférences individuelles peuvent rester déductibles du contexte ou d'informations externes. La publication nominative est facultative et n'est pas nécessaire au fonctionnement du bot ; l'organisateur doit en informer les participants avant le vote et évaluer les risques. Une publication sur Discord peut être copiée ou conservée par d'autres personnes et le responsable ne peut garantir l'effacement de ces copies.

### Destinataires et transferts

Les données sont accessibles à l'exploitant et aux personnes autorisées à administrer l'hébergement, la base SQLite, ses fichiers WAL/SHM et les sauvegardes. Discord traite les interactions et messages selon ses propres conditions et politiques. Le code du bot utilise whalrus pour effectuer localement les calculs de dépouillement ; il ne transmet pas les bulletins à whalrus.

**Hébergeur, pays d'hébergement, sous-traitants et éventuels transferts hors EEE :** [à compléter pour l'instance]. Le responsable doit vérifier les garanties requises par le RGPD pour tout transfert international.

### Conservation et sécurité — état actuel à vérifier

Par défaut, les sondages clos ou annulés restent dans la base SQLite. `/settings retention` les supprime automatiquement, avec leurs bulletins, un nombre de jours donné après leur fin ; `/election delete` supprime un sondage terminé. Lorsque le bot est retiré d'un serveur, tous les sondages de ce serveur sont supprimés après 30 jours, sauf s'il y est réinvité entre-temps. Un sondage endommagé que le bot ne peut pas lire au démarrage reste dans la base : ces suppressions et les commandes `/privacy` ne l'atteignent pas tant que l'exploitant ne l'a pas réparé, et celui-ci doit traiter lui-même les demandes qui le concernent. Avant chaque mise à jour automatique, DOVE copie toute la base sur le même serveur : les 3 dernières copies sont gardées, et aucune plus de 7 jours. Ce qui est supprimé ou effacé de la base reste donc dans ces copies jusqu'à 7 jours. Les fichiers WAL/SHM et les autres sauvegardes de l'hébergeur peuvent également contenir des données et subsister selon la configuration de l'hébergeur. **Avant le déploiement, le responsable doit fixer une durée de conservation justifiée, l'appliquer aux données actives et aux sauvegardes, et documenter la procédure d'effacement.**

### Droits des personnes

Selon les conditions prévues par le RGPD, vous pouvez demander l'accès, la rectification, l'effacement, la limitation du traitement, vous opposer au traitement et, lorsque le droit s'applique, demander la portabilité. Vous pouvez également retirer un consentement lorsqu'un traitement est effectivement fondé sur celui-ci. Envoyez votre demande à **[adresse e-mail de contact]**, en précisant le serveur et l'élection concernés ; seules les informations nécessaires à la vérification de la demande vous seront demandées.

`/privacy export` vous envoie en privé vos données dans tous les sondages. `/privacy erase` remplace votre identifiant par un alias aléatoire dans les sondages terminés : vos bulletins restent comptés, sans lien avec vous, pour que les résultats ne changent pas. Cette commande ne modifie ni les sondages en cours, ni les sondages illisibles, ni les messages déjà publiés sur Discord, ni les sauvegardes, que le responsable doit traiter. Une demande d'effacement peut affecter le dépouillement ou les obligations de conservation ; toute limitation ou tout refus doit être justifié et expliqué. Vous pouvez introduire une réclamation auprès de la [CNIL](https://www.cnil.fr/fr/plaintes) si vous résidez en France, ou de l'autorité de contrôle compétente.

### Enfants, changements et contact

Le bot ne cible pas les enfants. L'exploitant et l'administrateur doivent respecter les règles d'âge applicables à Discord et au traitement de données des mineurs, et ne pas créer de sondage portant sur des données de mineurs sans base juridique et information appropriées.

Toute modification de cette politique doit être publiée et datée. Contact : **[identité du responsable]**, [adresse postale], [adresse e-mail de contact].

---

## English

**Version:** 1.7 — **Effective date:** 25 December 2026

**Controller(s):** [identity and address of the controller(s), including the server administrator if applicable]

**Privacy contact:** [contact email]

This is a template to be completed for each DOVE deployment. Whether the operator and server administrator act as controllers depends on who actually determines the purposes and means of processing. The operator must establish the roles before deployment and publish the real controller contact details.

### Data processed

To operate elections, DOVE stores data in a SQLite database at the path configured by `BALLOTBOT_DB` (`elections.json` by default). An existing JSON file at that path is migrated automatically on startup. The database contains:

- Discord server, channel, election, creator, voter, and option submitter or reviewer identifiers;
- election title, choices, optional descriptions, rule and parameters, timestamps, status, and poll-message identifier;
- ballots (choices, rankings, approvals, or grades), proxy assignments, how many times each voter revoked theirs, which proxies were declined, ballots cast by a proxy holder for each voter, and the server's language and proxy settings.

Ballots are associated with voter identifiers to prevent duplicate voting and let users view their own ballot. SQLite uses write-ahead logging (WAL); the related `-wal` and `-shm` files may contain data and must be protected along with the database. For a consistent backup, use a SQLite-aware method or stop the bot, and keep the database and its WAL/SHM files together. The bot does not encrypt these files; the operator must protect access to the server, database, and backups. The bot does not require privileged Discord intents and the code does not implement advertising, profiling, or analytics tracking. Discord and the hosting provider may process data under their own policies.

For elections with an option-submission phase, DOVE stores each submitter's Discord ID with their proposed option. IDs for pending submissions are visible only in the private review list available to the poll creator and members with **Manage Server**; after approval, those administrators can still look up submitter IDs with `/election candidates`. The public poll never displays submitter IDs. Option descriptions are publicly available through `/election option_info`.

When a proxy is given or revoked, and when voting opens, DOVE sends the holder a Discord direct message with the voter's display name, the poll title, and a link to the poll. If the holder cannot be told when voting opens, the voter receives a direct message with the holder's display name, the poll title, and a link to the poll. DOVE does not send these messages to someone who cannot see the poll, or if this could not be checked. These messages never contain ballots and remain in Discord; DOVE does not keep a copy.

### Purposes and legal basis

Data is used to create polls, record and replace ballots before closure, prevent duplicate votes, calculate and display results, answer “My ballot” requests, apply server settings, and operate and secure the bot.

For each deployment, the controller must document the applicable GDPR and French Data Protection Act (*Loi Informatique et Libertés*) legal basis (for example, legitimate interests in running a private poll and preventing duplicate votes, after balancing participants' rights). The controller must verify the chosen basis, interests, and notices; this template does not assume one basis is appropriate for every server.

### Optional ballot publication

After closure, the poll creator or someone with **Manage Server** permission may request publication of anonymized ballots, whether or not `public_ballots` was enabled. If the organizer enables `public_ballots` at creation, that person may also choose to publish ballots with the voter's Discord identity. Identifiers are omitted in anonymized mode, but individual preferences may still be inferred from context or other information. Identified publication is optional and not required for the bot to work; organizers must notify participants before voting and assess the risks. Discord content may be copied or retained by others, and the controller cannot ensure deletion of those copies.

### Recipients and transfers

Data is accessible to the operator and people authorized to administer the host, SQLite database, its WAL/SHM files, and backups. Discord processes interactions and messages under its own terms and policies. DOVE uses whalrus for local tally calculations; the bot does not send ballots to whalrus.

**Hosting provider, hosting country, processors, and any transfers outside the EEA:** [complete for this deployment]. The controller must verify GDPR safeguards for international transfers.

### Retention and security — current behavior to review

By default, closed or cancelled polls remain in the SQLite database. `/settings retention` deletes them automatically, with their ballots, a given number of days after they end; `/election delete` deletes one finished poll. When the bot is removed from a server, all of that server's polls are deleted after 30 days, unless it is invited back first. A damaged poll that the bot can't read when it starts stays in the database: these deletions and the `/privacy` commands don't reach it until the operator repairs it, and the operator must handle requests about it. Before each automatic update, DOVE copies the whole database on the same host: the last 3 copies are kept, and none for more than 7 days. What is deleted or erased from the database therefore stays in these copies for up to 7 days. WAL/SHM files and the host's other backups may also contain data and retain it according to the host configuration. **Before deployment, the controller must set a justified retention period, apply it to active data and backups, and document an erasure process.**

### Individual rights

Subject to GDPR conditions, you may request access, rectification, erasure, restriction, object to processing, and, where applicable, data portability. You may withdraw consent where processing is actually based on consent. Contact **[contact email]**, identifying the server and election; only information needed to verify the request will be requested.

`/privacy export` privately sends you your data from every poll. `/privacy erase` replaces your ID with a random alias in finished polls: your ballots still count, without any link to you, so that results do not change. It does not change polls in progress, polls the bot can't read, messages already posted on Discord, or backups, which the controller must handle. Erasure may affect a tally or legal retention requirements; any restriction or refusal must be justified and explained. You may complain to your local supervisory authority; people in France may contact the [CNIL](https://www.cnil.fr/fr/plaintes).

### Children, changes, and contact

The bot is not directed at children. The operator and server administrator must follow Discord's applicable age rules and laws governing minors' personal data, and must not create polls involving minors' data without an appropriate legal basis and notice.

Changes to this policy must be published and dated. Contact: **[controller identity]**, [postal address], [contact email].
