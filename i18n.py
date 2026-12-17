"""Small per-server message catalog for the bot's supported languages."""

import re


_FR = {
    "Nominations are open. Use `/election nominate` to add yourself; an administrator will start voting when the list is ready.": "Les candidatures sont ouvertes. Utilisez `/election nominate` pour vous présenter ; un administrateur lancera le vote lorsque la liste sera prête.",
    "No candidates have been nominated yet.": "Aucune candidature pour le moment.",
    "Provide candidates or enable open nominations.": "Indiquez les options ou ouvrez les candidatures.",
    "Leave candidates blank when opening nominations.": "Laissez les options vides lorsque vous ouvrez les candidatures.",
    "This election is not accepting nominations.": "Cette élection n'accepte pas les candidatures.",
    "Your server display name can't be used as a candidate name: {error}": "Votre nom d'affichage sur le serveur ne peut pas servir de nom de candidature : {error}",
    "That candidate name is already in use. Ask an administrator to update your nickname.": "Ce nom de candidature est déjà utilisé. Demandez à un administrateur de modifier votre surnom.",
    "You have already nominated yourself.": "Vous vous êtes déjà présenté à cette élection.",
    "This election already has the maximum of 25 candidates.": "Cette élection a déjà atteint le maximum de 25 candidatures.",
    "You are nominated as **{candidate}**.": "Votre candidature sous le nom **{candidate}** est enregistrée.",
    "No member nominations have been recorded.": "Aucune candidature de membre n'a été enregistrée.",
    "At least two candidates are required before voting can start.": "Il faut au moins deux options pour lancer le vote.",
    "Voting has started.": "Le vote a commencé.",
    "Voting has not started yet; use `/election start` after nominations.": "Le vote n'a pas encore commencé ; utilisez `/election start` après les candidatures.",
    "Nominations are still open; results are not available yet.": "Les candidatures sont toujours ouvertes ; les résultats ne sont pas encore disponibles.",
    "Candidates": "Options",
    "Candidates (continued)": "Options (suite)",
    "Voting rule": "Règle de vote",
    " (points: {points})": " (points : {points})",
    "Closes": "Clôture",
    "Poll #{id} • Ballots: {count}": "Sondage n°{id} • Bulletins : {count}",
    "This election was cancelled.": "Ce sondage a été annulé.",
    "Select one candidate to support.": "Sélectionnez une option à soutenir.",
    "Select one candidate to veto.": "Sélectionnez une option à écarter.",
    "Select every candidate you approve.": "Sélectionnez toutes les options que vous approuvez.",
    "Give each candidate a grade from **0** (lowest) to **{max_grade}** (highest).": "Attribuez à chaque option une note de **0** (minimum) à **{max_grade}** (maximum).",
    " This method requires a **complete, strict** ranking (use `>` only).": " Cette méthode exige un classement **complet et strict** (utilisez uniquement `>`).",
    " Use `=` for ties. Unlisted candidates rank below those you list.": " Utilisez `=` pour indiquer les ex æquo. Les options omises sont classées après celles indiquées.",
    "Rank candidates from most to least preferred, e.g. `2 > 1 = 3 > 4` (numbers or names).": "Classez les options par ordre de préférence, par ex. `2 > 1 = 3 > 4` (numéros ou noms).",
    " • Anonymous ballots may be released after tally; identified publication is also permitted.": " • Les bulletins anonymisés peuvent être publiés après dépouillement ; la publication nominative est également autorisée.",
    " • Anonymous ballots may be released after tally; voter IDs are not included.": " • Les bulletins anonymisés peuvent être publiés après dépouillement ; les identifiants des votants ne sont pas inclus.",
    "Only anonymized ballots can be published with `/election ballots`.": "Seuls les bulletins anonymisés peuvent être publiés avec `/election ballots`.",
    "Only the poll creator or someone with **Manage Server** can publish ballots.": "Le créateur du sondage ou une personne ayant la permission **Gérer le serveur** peut publier les bulletins.",
    "Identified ballots can only be published when the election was configured as public.": "La publication nominative n'est possible que si elle a été autorisée à la création du sondage.",
    "Anonymous ballots can be published with `/election ballots`. Identified publication is available if enabled at creation.": "Les bulletins anonymisés sont publiables avec `/election ballots`. La publication nominative est possible si elle a été autorisée à la création.",
    " — no result": " — aucun résultat",
    "Result: **{winner}**": "Résultat : **{winner}**",
    "Tie between {winners}.": "Égalité entre {winners}.",
    "There are no ballots to compare.": "Aucun bulletin à comparer.",
    "No methods returned a result.": "Aucune méthode n'a produit de résultat.",
    "Full ranking": "Classement complet",
    "Rule": "Règle",
    "Ballots": "Bulletins",
    "Ballot publication": "Publication des bulletins",
    "Tally error: {error}": "Erreur de dépouillement : {error}",
    "error": "erreur",
    " *(tied)*": " *(ex æquo)*",
    " (tie)": " (égalité)",
    "Rule options": "Paramètres de la règle",
    "Only someone with **Manage Server** can change this setting.": "Seule une personne disposant de la permission **Gérer le serveur** peut modifier ce paramètre.",
    "Rank: {title}": "Classement : {title}",
    "Grade: {title}": "Notes : {title}",
    "Results": "Résultats",
    "All tied winners are shown.": "Tous les gagnants ex æquo sont indiqués.",
    "Comparison of voting methods: {title}": "Comparaison des méthodes de vote : {title}",
    "All methods produce the same result.": "Toutes les méthodes donnent le même résultat.",
    "**{count}** different outcomes across the methods:": "**{count}** résultats différents selon la méthode :",
    "Vote": "Voter",
    "My ballot": "Mon bulletin",
    "Close & tally": "Clôturer et dépouiller",
    "Select a candidate to veto…": "Choisissez une option à écarter…",
    "Select a candidate to support…": "Choisissez une option à soutenir…",
    "Select every candidate you approve of…": "Sélectionnez toutes les options que vous approuvez…",
    "Preference order; = for ties": "Ordre de préférence ; = pour les ex æquo",
    "Grade each candidate 0–{grade}": "Notez chaque option de 0 à {grade}",
    "e.g.  2 > 1 = 3 > 4": "ex. 2 > 1 = 3 > 4",
    "Veto: **{choice}**": "Veto exercé sur : **{choice}**",
    "Vote: **{choice}**": "Vote : **{choice}**",
    "Approved: {choices}": "Options approuvées : {choices}",
    "*nobody*": "*aucune*",
    "✅ Recorded. {ballot}\n*You can change it by pressing Vote again.*": "✅ Enregistré. {ballot}\n*Vous pouvez modifier votre choix en cliquant de nouveau sur Voter.*",
    "✅ Recorded. {ballot}\n*Use the menu again to change it.*": "✅ Enregistré. {ballot}\n*Utilisez de nouveau le menu pour le modifier.*",
    "✅ Recorded.\n{ballot}": "✅ Enregistré.\n{ballot}",
    "❌ {error}\nExample: `{example}`": "❌ {error}\nExemple : `{example}`",
    "Pick one:": "Choisissez une option :",
    "Your current choice: **{choice}**. Pick again to change it:": "Votre choix actuel : **{choice}**. Choisissez de nouveau pour le modifier :",
    "Select all candidates you approve of:": "Sélectionnez toutes les options que vous approuvez :",
    "Election not found.": "Sondage introuvable.",
    "This election is closed.": "Ce sondage est clôturé.",
    "You haven't voted yet.": "Vous n'avez pas encore voté.",
    "Already closed (or not found).": "Déjà clôturé (ou introuvable).",
    "Only the creator or someone with **Manage Server** can close this.": "Le créateur ou une personne ayant la permission **Gérer le serveur** peut clôturer ce sondage.",
    "Poll closed.": "Sondage clôturé.",
    "Election #{id} cancelled.": "Sondage n°{id} annulé.",
    "No election #{id} on this server.": "Aucun sondage n°{id} sur ce serveur.",
    "Only the creator or someone with **Manage Server** can do that.": "Le créateur ou une personne ayant la permission **Gérer le serveur** peut effectuer cette action.",
    "That election is already finished.": "Ce sondage est déjà terminé.",
    "That election was cancelled.": "Ce sondage a été annulé.",
    "Results stay hidden until the election is closed (`/election close`).": "Les résultats restent masqués jusqu'à la clôture du sondage (`/election close`).",
    "Comparison is only available for ranked elections, because those ballots contain enough information to run most rules.": "La comparaison est disponible uniquement pour les sondages avec classement, dont les bulletins permettent d'appliquer la plupart des méthodes.",
    "No elections yet. Try `/election create`.": "Aucun sondage pour le moment. Essayez `/election create`.",
    "Ballot number {number}": "Bulletin n°{number}",
    "Ballots can only be released after the election is closed.": "Les bulletins ne peuvent être publiés qu'après la clôture du sondage.",
    "No ballots were cast.": "Aucun bulletin n'a été déposé.",
    "Public ballots for election #{id}": "Bulletins publics du sondage n°{id}",
    " (continued)": " (suite)",
    "Available voting rules": "Règles de vote disponibles",
    "Ballot type is shown in brackets. Powered by the *whalrus* library.": "Le format du bulletin figure entre crochets. Dépouillement assuré par la bibliothèque *whalrus*.",
    "pick one": "un choix",
    "veto one": "un veto",
    "ranking": "classement",
    "approve any": "approbations multiples",
    "grades": "notes",
    "An unexpected error occurred. Please try again.": "Une erreur inattendue s'est produite. Veuillez réessayer.",
    "Server language updated to **{language}**.": "Langue du serveur définie sur **{language}**.",
    "English": "Anglais",
    "French": "Français",
    "Selected voting rule": "Règle de vote choisie",
    "Rundown": "Présentation",
    "Ballot format": "Format du bulletin",
    "Example": "Exemple",
    "Wikipedia article": "Article Wikipédia",
    "Wikipedia": "Wikipédia",
    "Everyone picks one candidate.": "Chaque personne choisit une option.",
    "Everyone vetoes one candidate.": "Chaque personne oppose son veto à une option.",
    "Approve as many candidates as you like.": "Approuvez autant d'options que vous le souhaitez.",
    "Give every candidate a grade from 0 to the configured maximum.": "Attribuez une note à chaque option, de 0 à la note maximale définie.",
    "Rank candidates best to worst with `>`; use `=` or `~` for ties.": "Classez les options de la meilleure à la moins bonne avec `>` ; utilisez `=` ou `~` pour les ex æquo.",
}


def language_for(store, guild_id: int | None) -> str:
    if guild_id is None:
        return "en"
    return store.guild_setting(guild_id, "language", "en")


def tr(store, guild_id: int | None, text: str, **values) -> str:
    translated = _FR.get(text, text) if language_for(store, guild_id) == "fr" else text
    return translated.format(**values) if values else translated


def ballot_error(error: Exception, language: str) -> str:
    """Translate parser validation messages while preserving candidate names."""
    if language != "fr":
        return str(error)
    text = str(error)
    exact = {
        "Your ranking is empty.": "Votre classement est vide.",
        "Points must be whole numbers like `5,3,1`.": "Les points doivent être des nombres entiers, par ex. `5,3,1`.",
        "Give at least one number, e.g. `5,3,1`.": "Indiquez au moins un nombre, par ex. `5,3,1`.",
        "More point values than candidates.": "Il y a plus de valeurs de points que d'options.",
        "Points must be non-negative and non-increasing, e.g. `5,3,1`.": "Les points doivent être positifs ou nuls et décroissants, par ex. `5,3,1`.",
        "Empty candidate name.": "Le nom de l'option est vide.",
        "Candidates can't contain `> = ~ : ; ,`.": "Les options ne peuvent pas contenir `> = ~ : ; ,`.",
        "Provide candidates or enable open nominations.": "Indiquez les options ou ouvrez les candidatures.",
        "Leave candidates blank when opening nominations.": "Laissez les options vides lorsque vous ouvrez les candidatures.",
    }
    if text in exact:
        return exact[text]
    patterns = (
        (r"^No candidate number \*\*(.+?)\*\* \(valid: (.+?)\)\.$", r"Numéro d'option **\1** invalide (numéros valides : \2)."),
        (r"^“(.+?)” is ambiguous: (.+?)\.$", r"« \1 » est ambiguë : \2."),
        (r"^Unknown candidate “(.+?)”\.$", r"Option inconnue : « \1 »."),
        (r"^\*\*(.+?)\*\* appears twice in your ranking\.$", r"**\1** apparaît deux fois dans votre classement."),
        (r"^This rule needs a strict ranking: separate candidates with `>` only \(no `=`\)\.$", "Cette méthode exige un classement strict : séparez les options uniquement avec `>` (pas de `=`)."),
        (r"^This rule needs a \*\*complete\*\* ranking\. Missing: (.+)$", r"Cette méthode exige un classement **complet**. Options manquantes : \1"),
        (r"^Couldn't read “(.+?)”\. Use `name: grade`\.$", r"Impossible de lire « \1 ». Utilisez `nom : note`."),
        (r"^Grade for \*\*(.+?)\*\* must be between 0 and (\d+)\.$", r"La note de **\1** doit être comprise entre 0 et \2."),
        (r"^\*\*(.+?)\*\* is graded twice\.$", r"**\1** a reçu une note deux fois."),
        (r"^Please grade every candidate\. Missing: (.+)$", r"Veuillez noter chaque option. Options manquantes : \1"),
        (r"^Give between 2 and 25 candidates, separated by commas\.$", "Indiquez de 2 à 25 options, séparées par des virgules."),
        (r"^k must be smaller than the number of candidates \((\d+)\)\.$", r"k doit être inférieur au nombre d'options (\1)."),
        (r"^“(.+?)…” is too long \(max 60 characters\)\.$", r"« \1… » est trop longue (60 caractères maximum)."),
        (r"^“(.+?)”: candidate names can't be purely numeric \(numbers are used as shortcuts when voting\)\.$", r"« \1 » : le nom d'une option ne peut pas être uniquement numérique (les numéros servent de raccourcis pour voter)."),
        (r"^“(.+?)” contains a reserved character \((.+?)\)\. Candidates can't contain `> = ~ : ; ,`\.$", r"« \1 » contient un caractère réservé (\2). Les options ne peuvent pas contenir `> = ~ : ; ,`."),
        (r"^Duplicate candidate: (.+)\.$", r"Option en double : \1."),
    )
    for pattern, replacement in patterns:
        if re.match(pattern, text):
            return re.sub(pattern, replacement, text)
    return "Le bulletin n'est pas valide. Vérifiez le format et réessayez."
