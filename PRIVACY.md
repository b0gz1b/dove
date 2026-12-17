# DOVE — Politique de confidentialité / Privacy Policy

## Français

**Version :** 1.1 — **Date d'entrée en vigueur :** 17 décembre 2026  
**Responsable(s) du traitement :** [identité et adresse du ou des responsables du traitement, y compris l'administrateur du serveur si applicable]

**Contact pour les données personnelles :** [adresse e-mail de contact]

Cette politique est un modèle à compléter pour chaque déploiement de DOVE. Le rôle de responsable du traitement de l'exploitant et celui de l'administrateur du serveur dépendent de qui détermine effectivement les finalités et moyens du traitement. L'exploitant doit les établir avant la mise en service et publier les coordonnées réelles du ou des responsables.

### Données traitées

Pour faire fonctionner les élections, DOVE enregistre dans un fichier JSON (par défaut `elections.json`, configurable par l'exploitant) :

- l'identifiant Discord du serveur, du salon, de l'élection, de son créateur et des votants ;
- le titre de l'élection, les options, les descriptions facultatives, les identifiants Discord des auteurs de propositions, la règle et ses paramètres, les dates, l'état et l'identifiant du message de sondage ;
- le bulletin de chaque votant (choix, classement, approbations ou notes) et les paramètres de langue du serveur.

Les identifiants des votants sont conservés avec les bulletins pour empêcher les votes multiples et permettre à chacun de consulter son bulletin. Le bot n'a besoin d'aucun intent privilégié et le code ne met en place ni publicité, ni profilage, ni suivi analytique. Discord et l'hébergeur peuvent toutefois traiter des données selon leurs propres politiques.

Pour les élections avec une phase de propositions, DOVE conserve l'identifiant Discord de l'auteur avec chaque option soumise. Les identifiants des propositions en attente sont visibles uniquement dans la liste privée accessible au créateur du sondage et aux membres ayant la permission **Gérer le serveur** ; après approbation, l'identité reste consultable par ces personnes via `/election candidates`. Le sondage public n'affiche jamais ces identifiants. Les descriptions d'options sont publiques via `/election option_info`.

### Finalités et base juridique

Les données servent à créer les sondages, enregistrer et remplacer les bulletins avant clôture, empêcher les doublons, calculer et afficher les résultats, répondre aux demandes « Mon bulletin », appliquer les réglages du serveur et assurer la sécurité et le fonctionnement du bot.

Le responsable du traitement doit documenter, pour son déploiement, la base juridique applicable au titre du RGPD et de la loi française « Informatique et Libertés » (par exemple l'intérêt légitime à organiser un sondage privé et à prévenir les doublons, après mise en balance des droits des participants). La base retenue, les intérêts poursuivis et les modalités d'information doivent être vérifiés par le responsable ; ce modèle ne présume pas qu'une même base convient à tous les serveurs.

### Publication facultative des bulletins

Après clôture, le créateur du sondage ou une personne ayant la permission **Gérer le serveur** peut demander la publication de bulletins anonymisés, même si `public_ballots` n'a pas été activé. Si l'organisateur active `public_ballots` à la création de l'élection, cette personne peut aussi choisir de publier les bulletins accompagnés de l'identité Discord du votant. Les identifiants ne sont pas inclus dans le mode anonymisé, mais les préférences individuelles peuvent rester déductibles du contexte ou d'informations externes. La publication nominative est facultative et n'est pas nécessaire au fonctionnement du bot ; l'organisateur doit en informer les participants avant le vote et évaluer les risques. Une publication sur Discord peut être copiée ou conservée par d'autres personnes et le responsable ne peut garantir l'effacement de ces copies.

### Destinataires et transferts

Les données sont accessibles à l'exploitant et aux personnes autorisées à administrer l'hébergement et le fichier de stockage. Discord traite les interactions et messages selon ses propres conditions et politiques. Le code du bot utilise whalrus pour effectuer localement les calculs de dépouillement ; il ne transmet pas les bulletins à whalrus.  
**Hébergeur, pays d'hébergement, sous-traitants et éventuels transferts hors EEE :** [à compléter pour l'instance]. Le responsable doit vérifier les garanties requises par le RGPD pour tout transfert international.

### Conservation et sécurité — état actuel à vérifier

Le bot ne supprime pas automatiquement les élections closes ou annulées : les données restent dans `elections.json` jusqu'à leur suppression par l'exploitant. Les copies de sauvegarde peuvent également subsister selon la configuration de l'hébergeur. **Avant le déploiement, le responsable doit fixer une durée de conservation justifiée, l'appliquer aux fichiers actifs et aux sauvegardes, et documenter la procédure d'effacement.** Le stockage JSON n'est pas chiffré par le bot ; l'exploitant doit protéger l'accès au serveur, au fichier et aux sauvegardes.

### Droits des personnes

Selon les conditions prévues par le RGPD, vous pouvez demander l'accès, la rectification, l'effacement, la limitation du traitement, vous opposer au traitement et, lorsque le droit s'applique, demander la portabilité. Vous pouvez également retirer un consentement lorsqu'un traitement est effectivement fondé sur celui-ci. Envoyez votre demande à **[adresse e-mail de contact]**, en précisant le serveur et l'élection concernés ; seules les informations nécessaires à la vérification de la demande vous seront demandées.

Le bot n'offre pas actuellement de commande d'export ou d'effacement individuel. Le responsable doit traiter les demandes manuellement dans le fichier de données et vérifier les sauvegardes. Une demande d'effacement peut affecter le dépouillement ou les obligations de conservation ; toute limitation ou tout refus doit être justifié et expliqué. Vous pouvez introduire une réclamation auprès de la [CNIL](https://www.cnil.fr/fr/plaintes) si vous résidez en France, ou de l'autorité de contrôle compétente.

### Enfants, changements et contact

Le bot ne cible pas les enfants. L'exploitant et l'administrateur doivent respecter les règles d'âge applicables à Discord et au traitement de données des mineurs, et ne pas créer de sondage portant sur des données de mineurs sans base juridique et information appropriées.

Toute modification de cette politique doit être publiée et datée. Contact : **[identité du responsable]**, [adresse postale], [adresse e-mail de contact].

---

## English

**Version:** 1.1 — **Effective date:** 17 December 2026  
**Controller(s):** [identity and address of the controller(s), including the server administrator if applicable]

**Privacy contact:** [contact email]

This is a template to be completed for each DOVE deployment. Whether the operator and server administrator act as controllers depends on who actually determines the purposes and means of processing. The operator must establish the roles before deployment and publish the real controller contact details.

### Data processed

To operate elections, DOVE stores the following in a JSON file (`elections.json` by default; the operator can configure another path):

- Discord server, channel, election, creator, and voter identifiers;
- election title, choices, optional descriptions, Discord IDs of option submitters, rule and parameters, timestamps, status, and poll-message identifier;
- each voter's ballot (choice, ranking, approvals, or grades) and the server language setting.

Voter identifiers are stored with ballots to prevent duplicate voting and let users view their own ballot. The bot does not require privileged Discord intents and the code does not implement advertising, profiling, or analytics tracking. Discord and the hosting provider may process data under their own policies.

For elections with an option-submission phase, DOVE stores each submitter's Discord ID with their proposed option. IDs for pending submissions are visible only in the private review list available to the poll creator and members with **Manage Server**; after approval, those administrators can still look up submitter IDs with `/election candidates`. The public poll never displays submitter IDs. Option descriptions are publicly available through `/election option_info`.

### Purposes and legal basis

Data is used to create polls, record and replace ballots before closure, prevent duplicate votes, calculate and display results, answer “My ballot” requests, apply server settings, and operate and secure the bot.

For each deployment, the controller must document the applicable GDPR and French Data Protection Act (*Loi Informatique et Libertés*) legal basis (for example, legitimate interests in running a private poll and preventing duplicate votes, after balancing participants' rights). The controller must verify the chosen basis, interests, and notices; this template does not assume one basis is appropriate for every server.

### Optional ballot publication

After closure, the poll creator or someone with **Manage Server** permission may request publication of anonymized ballots, whether or not `public_ballots` was enabled. If the organizer enables `public_ballots` at creation, that person may also choose to publish ballots with the voter's Discord identity. Identifiers are omitted in anonymized mode, but individual preferences may still be inferred from context or other information. Identified publication is optional and not required for the bot to work; organizers must notify participants before voting and assess the risks. Discord content may be copied or retained by others, and the controller cannot ensure deletion of those copies.

### Recipients and transfers

Data is accessible to the operator and people authorized to administer the host and storage file. Discord processes interactions and messages under its own terms and policies. DOVE uses whalrus for local tally calculations; the bot does not send ballots to whalrus.  
**Hosting provider, hosting country, processors, and any transfers outside the EEA:** [complete for this deployment]. The controller must verify GDPR safeguards for international transfers.

### Retention and security — current behavior to review

The bot does not automatically delete closed or cancelled elections: data remains in `elections.json` until the operator deletes it. Backups may also retain it according to the host configuration. **Before deployment, the controller must set a justified retention period, apply it to active files and backups, and document an erasure process.** The bot does not encrypt the JSON file; the operator must protect access to the server, data file, and backups.

### Individual rights

Subject to GDPR conditions, you may request access, rectification, erasure, restriction, object to processing, and, where applicable, data portability. You may withdraw consent where processing is actually based on consent. Contact **[contact email]**, identifying the server and election; only information needed to verify the request will be requested.

The bot currently has no individual export or erasure command. The controller must handle requests manually in the data file and check backups. Erasure may affect a tally or legal retention requirements; any restriction or refusal must be justified and explained. You may complain to your local supervisory authority; people in France may contact the [CNIL](https://www.cnil.fr/fr/plaintes).

### Children, changes, and contact

The bot is not directed at children. The operator and server administrator must follow Discord's applicable age rules and laws governing minors' personal data, and must not create polls involving minors' data without an appropriate legal basis and notice.

Changes to this policy must be published and dated. Contact: **[controller identity]**, [postal address], [contact email].
