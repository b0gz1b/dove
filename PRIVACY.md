# DOVE — Politique de confidentialité / Privacy Policy

## Français

**Version :** 1.11 — **Date d'entrée en vigueur :** 26 décembre 2026

**Responsable(s) du traitement :** [identité et adresse du ou des responsables du traitement, y compris l'administrateur du serveur si applicable]

**Contact pour les données personnelles :** [adresse e-mail de contact]

Cette politique est un modèle à compléter pour chaque déploiement de DOVE. Le rôle de responsable du traitement de l'exploitant et celui de l'administrateur du serveur dépendent de qui détermine effectivement les finalités et moyens du traitement. L'exploitant doit les établir avant la mise en service et publier les coordonnées réelles du ou des responsables.

### Données traitées

Pour faire fonctionner les élections, DOVE enregistre les données dans une base de données SQLite à l'emplacement configuré par `BALLOTBOT_DB` (par défaut `elections.json`). Un ancien fichier JSON présent à cet emplacement est migré automatiquement au démarrage. La base contient :

- les identifiants Discord du serveur, du salon, de l'élection, de son créateur, des votants et des auteurs ou réviseurs de propositions ;
- le titre de l'élection, les options, les descriptions facultatives, la règle et ses paramètres, les dates, l'état et les identifiants des messages du sondage et des propositions ;
- les bulletins (choix, classement, approbations, notes ou vote blanc), les procurations, le nombre de fois où chaque votant a révoqué la sienne, les procurations refusées et les bulletins déposés par un mandataire pour chaque votant ;
- le rôle autorisé à voter et le nombre de membres qui l'avaient à la clôture, le réglage du rappel et l'heure de clôture pour laquelle il a été publié, la graine aléatoire de départage (tirée à l'ouverture du vote) et l'ordre dans lequel les bulletins sont publiés, qui contient les identifiants des votants ;
- les réglages du serveur : la langue, les limites de procuration, la durée de conservation et la date de son activation, le choix d'afficher ou non ses sondages sur le site, ainsi que la date à laquelle le serveur a retiré le bot (effacée s'il est réinvité).

Discord indique aussi à DOVE la langue choisie par chaque membre. DOVE l'utilise pour répondre dans cette langue et ne l'enregistre pas.

Les bulletins sont associés aux identifiants des votants afin d'empêcher les votes multiples et de permettre à chacun de consulter son bulletin. SQLite utilise le mode WAL : les fichiers `-wal` et `-shm` associés peuvent contenir des données et doivent être protégés avec la base. Pour une sauvegarde cohérente, utiliser une méthode compatible avec SQLite ou arrêter le bot, et conserver ensemble la base et ses fichiers WAL/SHM. Le bot ne chiffre pas ces fichiers ; l'exploitant doit protéger l'accès au serveur, à la base et aux sauvegardes. Le bot n'a besoin d'aucun intent privilégié et le code ne met en place ni publicité, ni profilage, ni suivi analytique. Discord et l'hébergeur peuvent toutefois traiter des données selon leurs propres politiques.

Pour les élections avec une phase de propositions, DOVE conserve l'identifiant Discord de l'auteur avec chaque option soumise. Le créateur du sondage et les membres ayant la permission **Gérer le serveur** peuvent voir qui a fait chaque proposition, qu'elle soit en attente, approuvée, rejetée ou annulée, avec la liste privée des propositions à valider et `/election option_recap` ; `/election candidates` leur indique qui a proposé les options retenues. Les autres membres ne voient pas les auteurs, et le sondage public ne les affiche jamais. La personne qui approuve ou rejette une proposition est nommée publiquement sur le message de la proposition et dans `/election option_recap`. Les descriptions d'options sont publiques via `/election option_info`.

Le créateur du sondage et les membres ayant la permission **Gérer le serveur** peuvent voir qui a donné procuration à qui avec `/election proxies`.

Lorsqu'une procuration est donnée ou révoquée, et à l'ouverture du vote, DOVE envoie au mandataire un message privé Discord contenant le nom affiché du votant, le titre du sondage et un lien vers celui-ci. Si le mandataire ne peut pas être prévenu à l'ouverture, le votant reçoit un message privé contenant le nom affiché du mandataire, le titre du sondage et un lien vers celui-ci. Lorsqu'un mandataire refuse une procuration, le votant reçoit un message privé contenant le nom affiché du mandataire, le titre du sondage et un lien vers celui-ci. DOVE n'envoie pas ces messages à une personne qui ne peut pas voir le sondage, ou si cela n'a pas pu être vérifié. Ces messages ne contiennent aucun bulletin et restent dans Discord ; DOVE n'en conserve pas de copie.

Tant qu'un sondage accepte des votes, le bouton **Retirer mon bulletin**, sous la réponse de « Mon bulletin », supprime le bulletin que vous avez déposé vous-même ; celui qu'un mandataire a déposé pour vous se retire en reprenant votre procuration. Tant qu'une proposition attend sa validation, son auteur peut la retirer avec le bouton de son message : elle est supprimée de la base, et le message, qui reste dans Discord, indique qu'elle a été retirée sans nommer son auteur.

Une fois le sondage clos, le bouton « Mon bulletin » reste sous son message : il montre en privé à chaque votant son bulletin et le numéro de celui-ci dans la liste publiée, et jamais celui d'une autre personne. Après `/privacy erase`, DOVE ne sait plus quel bulletin était le vôtre. Pour les sondages clos par une ancienne version sans ordre de publication enregistré, cet ordre est tiré et enregistré à la première demande.

### Site web facultatif

L'exploitant peut activer un site web, désactivé par défaut. **[Pour cette instance : site activé à l'adresse … / pas de site.]** S'il est activé, les personnes qui gèrent un serveur peuvent le désactiver pour ce serveur avec `/settings website`.

**Connexion.** On s'y connecte avec Discord, qui transmet à DOVE votre identifiant, votre nom, votre langue et la liste de vos serveurs. DOVE en garde votre identifiant, votre nom, la langue du site et, parmi vos serveurs, seulement ceux où il est présent. Il garde aussi ce que vous tapez pour créer un sondage : le titre, les options et les réglages de vos cinq derniers sondages préparés sur le site. Ces données restent dans la mémoire du bot et ne sont jamais écrites dans la base ; `/privacy export` ne les contient donc pas. Elles sont effacées quand vous vous déconnectez, 12 heures après la connexion, après 2 heures sans visite, au redémarrage du bot ou avec `/privacy erase`. L'accès que Discord donne à DOVE pour lire ces informations n'est pas conservé. DOVE ne peut ni lire vos messages ni en publier en votre nom.

**Cookies.** Le site en utilise deux, nécessaires à la connexion : l'un, pendant 10 minutes au plus, vérifie que la connexion a commencé dans votre navigateur ; l'autre, pendant 12 heures au plus, vous garde connecté. Ils ne servent à rien d'autre. Le site ne charge rien depuis d'autres sites et n'a ni publicité ni mesure d'audience.

**Ce que le site montre.** À chaque page, DOVE vérifie auprès de Discord que vous êtes toujours dans le serveur et quels salons et anciens messages vous pouvez voir. Il garde ces réponses, et le nombre de demandes faites pour vous, 60 secondes en mémoire. Il compte aussi, pendant 10 minutes et sans les détailler, les changements que vous demandez depuis le site. Un sondage ouvert montre le nombre de bulletins, jamais qui a voté ni de résultat partiel. Une fois le sondage clos, votre page montre votre bulletin, et ne le montre qu'à vous. Le créateur du sondage et les personnes ayant la permission **Gérer le serveur** peuvent y lire les bulletins sans les noms et télécharger les mêmes fichiers qu'avec `/election export`. Si `public_ballots` a été activé à la création du sondage, certains de ces fichiers associent l'identifiant de chaque votant à son bulletin. Les pages demandent au navigateur de ne pas en garder de copie, mais les fichiers téléchargés restent chez la personne qui les a téléchargés.

**Adresses IP.** DOVE ne lit pas et n'enregistre pas l'adresse IP des visiteurs, ni les pages qu'ils consultent. Le serveur qui fournit le HTTPS devant DOVE et l'hébergeur la reçoivent forcément, et peuvent l'enregistrer : **[à compléter pour l'instance : ce qui est enregistré, par qui, pourquoi et pendant combien de temps]**.

### Finalités et base juridique

Les données servent à créer les sondages, enregistrer, remplacer et retirer les bulletins avant clôture, empêcher les doublons, calculer et afficher les résultats, répondre aux demandes « Mon bulletin », appliquer les réglages du serveur, permettre de consulter les sondages sur le site s'il est activé, et assurer la sécurité et le fonctionnement du bot.

Le responsable du traitement doit documenter, pour son déploiement, la base juridique applicable au titre du RGPD et de la loi française « Informatique et Libertés » (par exemple l'intérêt légitime à organiser un sondage privé et à prévenir les doublons, après mise en balance des droits des participants). La base retenue, les intérêts poursuivis et les modalités d'information doivent être vérifiés par le responsable ; ce modèle ne présume pas qu'une même base convient à tous les serveurs.

### Publication facultative des bulletins

Après clôture, le créateur du sondage ou une personne ayant la permission **Gérer le serveur** peut demander la publication de bulletins anonymisés, même si `public_ballots` n'a pas été activé. Si l'organisateur active `public_ballots` à la création de l'élection, cette personne peut aussi choisir de publier les bulletins accompagnés de l'identité Discord du votant ; les bulletins déposés par procuration sont alors signalés, sans nommer le mandataire. Les identifiants ne sont pas inclus dans le mode anonymisé, mais les préférences individuelles peuvent rester déductibles du contexte ou d'informations externes. Les mêmes personnes peuvent aussi télécharger les bulletins d'un sondage clos avec `/election export`, sans rien publier dans un salon, avec les identifiants des votants si `public_ballots` est activé. La publication nominative est facultative et n'est pas nécessaire au fonctionnement du bot ; l'organisateur doit en informer les participants avant le vote et évaluer les risques. Une publication sur Discord peut être copiée ou conservée par d'autres personnes et le responsable ne peut garantir l'effacement de ces copies.

### Destinataires et transferts

Les données sont accessibles à l'exploitant et aux personnes autorisées à administrer l'hébergement, la base SQLite, ses fichiers WAL/SHM et les sauvegardes. Discord traite les interactions et messages selon ses propres conditions et politiques. Le code du bot utilise whalrus pour effectuer localement les calculs de dépouillement ; il ne transmet pas les bulletins à whalrus.

**Hébergeur, pays d'hébergement, sous-traitants et éventuels transferts hors EEE :** [à compléter pour l'instance]. Le responsable doit vérifier les garanties requises par le RGPD pour tout transfert international.

### Conservation et sécurité — état actuel à vérifier

Par défaut, les sondages clos ou annulés restent dans la base SQLite. `/settings retention` les supprime automatiquement, avec leurs bulletins, un nombre de jours donné après leur fin ; `/election delete` supprime un sondage terminé. Lorsque le bot est retiré d'un serveur, tous les sondages et les réglages de ce serveur sont supprimés après 30 jours, sauf s'il y est réinvité entre-temps. Un sondage endommagé que le bot ne peut pas lire au démarrage reste dans la base : ces suppressions et les commandes `/privacy` ne l'atteignent pas tant que l'exploitant ne l'a pas réparé, et celui-ci doit traiter lui-même les demandes qui le concernent. Avant chaque mise à jour automatique, et chaque fois que `backup.py` est lancé, toute la base est copiée sur le même serveur : les 3 dernières copies sont gardées. Avec le minuteur de mise à jour automatique, aucune n'est gardée plus de 7 jours ; sans lui, les copies de plus de 7 jours ne sont supprimées qu'à la copie suivante, et l'exploitant doit les supprimer lui-même à temps. Ce qui est supprimé ou effacé de la base reste dans ces copies jusqu'à leur suppression. Les fichiers WAL/SHM et les autres sauvegardes de l'hébergeur peuvent également contenir des données et subsister selon la configuration de l'hébergeur. **Avant le déploiement, le responsable doit fixer une durée de conservation justifiée, l'appliquer aux données actives et aux sauvegardes, et documenter la procédure d'effacement.**

### Droits des personnes

Selon les conditions prévues par le RGPD, vous pouvez demander l'accès, la rectification, l'effacement, la limitation du traitement, vous opposer au traitement et, lorsque le droit s'applique, demander la portabilité. Vous pouvez également retirer un consentement lorsqu'un traitement est effectivement fondé sur celui-ci. Envoyez votre demande à **[adresse e-mail de contact]**, en précisant le serveur et l'élection concernés ; seules les informations nécessaires à la vérification de la demande vous seront demandées.

`/privacy export` vous envoie en privé vos données dans tous les sondages. Il nomme la personne à qui vous avez donné procuration, mais pas celles qui vous ont donné la leur ni celles qui ont refusé la vôtre : les bulletins que vous avez déposés pour d'autres sont donnés sans leur nom. `/privacy erase` remplace votre identifiant par un alias aléatoire dans les sondages terminés : vos bulletins restent comptés, sans lien avec vous, pour que les résultats ne changent pas. Si vous participez à des sondages ouverts au vote ou pas encore commencés, la confirmation propose en plus un choix distinct, qui n'est jamais automatique : vous en retirer. Vos bulletins, vos procurations données et reçues et vos propositions en attente y sont alors supprimés, ce qui modifie ces sondages et leurs résultats, et les personnes concernées par les procurations sont prévenues par message privé. Y restent, jusqu'à ce que vous relanciez la commande une fois ces sondages terminés : le nombre de fois où vous avez révoqué votre procuration et les procurations refusées par ou pour vous (pour que les limites restent valables), votre identifiant de créateur et vos propositions déjà validées ou refusées. Sans ce choix, la commande ne modifie pas les sondages en cours. Elle ne modifie pas non plus les sondages illisibles, ni les messages déjà publiés sur Discord, ni les sauvegardes, que le responsable doit traiter. Une demande d'effacement peut affecter le dépouillement ou les obligations de conservation ; toute limitation ou tout refus doit être justifié et expliqué. Vous pouvez introduire une réclamation auprès de la [CNIL](https://www.cnil.fr/fr/plaintes) si vous résidez en France, ou de l'autorité de contrôle compétente.

### Enfants, changements et contact

Le bot ne cible pas les enfants. L'exploitant et l'administrateur doivent respecter les règles d'âge applicables à Discord et au traitement de données des mineurs, et ne pas créer de sondage portant sur des données de mineurs sans base juridique et information appropriées.

Toute modification de cette politique doit être publiée et datée. Contact : **[identité du responsable]**, [adresse postale], [adresse e-mail de contact].

---

## English

**Version:** 1.11 — **Effective date:** 26 December 2026

**Controller(s):** [identity and address of the controller(s), including the server administrator if applicable]

**Privacy contact:** [contact email]

This is a template to be completed for each DOVE deployment. Whether the operator and server administrator act as controllers depends on who actually determines the purposes and means of processing. The operator must establish the roles before deployment and publish the real controller contact details.

### Data processed

To operate elections, DOVE stores data in a SQLite database at the path configured by `BALLOTBOT_DB` (`elections.json` by default). An existing JSON file at that path is migrated automatically on startup. The database contains:

- Discord server, channel, election, creator, voter, and option submitter or reviewer identifiers;
- election title, choices, optional descriptions, rule and parameters, timestamps, status, and identifiers of the poll and suggestion messages;
- ballots (choices, rankings, approvals, grades, or a blank ballot), proxy assignments, how many times each voter revoked theirs, which proxies were declined, and ballots cast by a proxy holder for each voter;
- the role allowed to vote and how many members had it at closing, the reminder setting and the closing time it was last posted for, the random tie-break seed (drawn when voting opens), and the order in which ballots are published, which contains voter identifiers;
- server settings: language, proxy limits, the retention period and the date it was turned on, whether the website shows its polls, and the date when the server removed the bot (cleared if it is invited back).

Discord also tells DOVE the language each member has chosen. DOVE uses it to answer in that language and doesn't store it.

Ballots are associated with voter identifiers to prevent duplicate voting and let users view their own ballot. SQLite uses write-ahead logging (WAL); the related `-wal` and `-shm` files may contain data and must be protected along with the database. For a consistent backup, use a SQLite-aware method or stop the bot, and keep the database and its WAL/SHM files together. The bot does not encrypt these files; the operator must protect access to the server, database, and backups. The bot does not require privileged Discord intents and the code does not implement advertising, profiling, or analytics tracking. Discord and the hosting provider may process data under their own policies.

For elections with an option-submission phase, DOVE stores each submitter's Discord ID with their proposed option. The poll creator and members with **Manage Server** can see who made each suggestion, whether it is pending, approved, rejected, or cancelled, in the private review list and with `/election option_recap`; `/election candidates` shows them who suggested the options in the poll. Other members don't see submitters, and the public poll never displays them. The person who approves or rejects a suggestion is named publicly on the suggestion's message and in `/election option_recap`. Option descriptions are publicly available through `/election option_info`.

The poll creator and members with **Manage Server** can see who gave a proxy to whom with `/election proxies`.

When a proxy is given or revoked, and when voting opens, DOVE sends the holder a Discord direct message with the voter's display name, the poll title, and a link to the poll. If the holder cannot be told when voting opens, the voter receives a direct message with the holder's display name, the poll title, and a link to the poll. When a holder declines a proxy, the voter receives a direct message with the holder's display name, the poll title, and a link to the poll. DOVE does not send these messages to someone who cannot see the poll, or if this could not be checked. These messages never contain ballots and remain in Discord; DOVE does not keep a copy.

While a poll accepts votes, the **Withdraw my ballot** button under the answer to “My ballot” deletes the ballot you cast yourself; a ballot your proxy holder cast for you is removed by taking back your proxy. While a suggestion is waiting for approval, the person who made it can withdraw it with the button on its message: it is deleted from the database, and the message, which stays in Discord, says it was withdrawn without naming them.

Once a poll is closed, the “My ballot” button stays under its message: it privately shows each voter their ballot and its number in the published list, never anyone else's. After `/privacy erase`, DOVE no longer knows which ballot was yours. For polls closed by an older version without a saved publication order, that order is drawn and saved on the first request.

### Optional website

The operator can turn on a website, which is off by default. **[For this deployment: website at … / no website.]** If it is on, people who manage a server can turn it off for that server with `/settings website`.

**Signing in.** You sign in with Discord, which gives DOVE your ID, your name, your language and the list of your servers. Of these, DOVE keeps your ID, your name, the language of the website and, among your servers, only those it is in. It also keeps what you type to create a poll: the title, options and settings of the last five polls you prepared on the website. This stays in the bot's memory and is never written to the database, so `/privacy export` doesn't include it. It is erased when you sign out, 12 hours after signing in, after 2 hours without a visit, when the bot restarts, or with `/privacy erase`. The access that Discord gives DOVE to read this information isn't kept. DOVE can't read your messages or post as you.

**Cookies.** The website uses two, needed for signing in: one, for 10 minutes at most, checks that the sign-in started in your browser; the other, for 12 hours at most, keeps you signed in. They are used for nothing else. The website loads nothing from other sites, and has no advertising or audience measurement.

**What the website shows.** For each page, DOVE checks with Discord that you are still in the server and which channels and old messages you can see. It keeps these answers, and the number of requests made for you, in memory for 60 seconds. It also counts, for 10 minutes and without details, the changes you ask for on the website. An open poll shows the number of ballots, never who voted or a partial result. Once the poll is closed, your page shows your ballot, and shows it only to you. The poll creator and people with **Manage Server** can read the ballots without names there, and download the same files as with `/election export`. If `public_ballots` was enabled when the poll was created, some of these files give each voter's ID with their ballot. Pages ask the browser not to keep a copy, but downloaded files stay with the person who downloaded them.

**IP addresses.** DOVE doesn't read or record visitors' IP addresses, or which pages they open. The server that provides HTTPS in front of DOVE and the hosting provider necessarily receive the address, and may record it: **[complete for this deployment: what is recorded, by whom, why, and for how long]**.

### Purposes and legal basis

Data is used to create polls, record, replace and withdraw ballots before closure, prevent duplicate votes, calculate and display results, answer “My ballot” requests, apply server settings, let people read polls on the website if it is on, and operate and secure the bot.

For each deployment, the controller must document the applicable GDPR and French Data Protection Act (*Loi Informatique et Libertés*) legal basis (for example, legitimate interests in running a private poll and preventing duplicate votes, after balancing participants' rights). The controller must verify the chosen basis, interests, and notices; this template does not assume one basis is appropriate for every server.

### Optional ballot publication

After closure, the poll creator or someone with **Manage Server** permission may request publication of anonymized ballots, whether or not `public_ballots` was enabled. If the organizer enables `public_ballots` at creation, that person may also choose to publish ballots with the voter's Discord identity; ballots cast by proxy are then marked as such, without naming the holder. Identifiers are omitted in anonymized mode, but individual preferences may still be inferred from context or other information. The same people can also download the ballots of a closed poll with `/election export`, without posting anything in a channel, with voter IDs if `public_ballots` is enabled. Identified publication is optional and not required for the bot to work; organizers must notify participants before voting and assess the risks. Discord content may be copied or retained by others, and the controller cannot ensure deletion of those copies.

### Recipients and transfers

Data is accessible to the operator and people authorized to administer the host, SQLite database, its WAL/SHM files, and backups. Discord processes interactions and messages under its own terms and policies. DOVE uses whalrus for local tally calculations; the bot does not send ballots to whalrus.

**Hosting provider, hosting country, processors, and any transfers outside the EEA:** [complete for this deployment]. The controller must verify GDPR safeguards for international transfers.

### Retention and security — current behavior to review

By default, closed or cancelled polls remain in the SQLite database. `/settings retention` deletes them automatically, with their ballots, a given number of days after they end; `/election delete` deletes one finished poll. When the bot is removed from a server, all of that server's polls and settings are deleted after 30 days, unless it is invited back first. A damaged poll that the bot can't read when it starts stays in the database: these deletions and the `/privacy` commands don't reach it until the operator repairs it, and the operator must handle requests about it. Before each automatic update, and each time `backup.py` is run, the whole database is copied on the same host: the last 3 copies are kept. With the automatic update timer, none is kept for more than 7 days; without it, copies older than 7 days are only deleted when the next one is made, and the operator must delete them in time. What is deleted or erased from the database stays in these copies until they are deleted. WAL/SHM files and the host's other backups may also contain data and retain it according to the host configuration. **Before deployment, the controller must set a justified retention period, apply it to active data and backups, and document an erasure process.**

### Individual rights

Subject to GDPR conditions, you may request access, rectification, erasure, restriction, object to processing, and, where applicable, data portability. You may withdraw consent where processing is actually based on consent. Contact **[contact email]**, identifying the server and election; only information needed to verify the request will be requested.

`/privacy export` privately sends you your data from every poll. It names the person you gave your proxy to, but not those who gave you theirs or declined yours: ballots you cast for others are given without their names. `/privacy erase` replaces your ID with a random alias in finished polls: your ballots still count, without any link to you, so that results do not change. If you take part in polls that are taking votes or haven't started, the confirmation also offers a separate choice, never automatic: withdrawing from them. Your ballots, your proxies given and received and your waiting suggestions are then deleted there, which changes those polls and their results, and the people on the other side of those proxies are told by direct message. Until you run the command again once these polls are finished, they keep how many times you revoked your proxy and the proxies declined by or for you (so that the limits still apply), your ID as creator, and your suggestions already approved or rejected. Without that choice, the command does not change polls in progress. It never changes polls the bot can't read, messages already posted on Discord, or backups, which the controller must handle. Erasure may affect a tally or legal retention requirements; any restriction or refusal must be justified and explained. You may complain to your local supervisory authority; people in France may contact the [CNIL](https://www.cnil.fr/fr/plaintes).

### Children, changes, and contact

The bot is not directed at children. The operator and server administrator must follow Discord's applicable age rules and laws governing minors' personal data, and must not create polls involving minors' data without an appropriate legal basis and notice.

Changes to this policy must be published and dated. Contact: **[controller identity]**, [postal address], [contact email].
