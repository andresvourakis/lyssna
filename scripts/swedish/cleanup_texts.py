"""Test set for the cleanup model test (REPORT-cleanup.md): 50 Swedish and 20 English
dictation-style inputs, written the way a speech model outputs them, each with the ideal
cleaned text. Kinds: filler, restart, correction, list, number, names, question, instruction,
short, long, clean (needs no change).

The 15 real Parakeet v3 outputs on Swedish clips from stage 1 (results/cleanup.json) are added
by the runner, without an ideal text."""

from __future__ import annotations

# (id, kind, input, ideal)
SV: list[tuple[str, str, str, str]] = [
    ("sv01", "filler", "eh jag tror att vi eh behöver mer tid för att bli klara med projektet",
     "Jag tror att vi behöver mer tid för att bli klara med projektet."),
    ("sv02", "question", "eh kan du skicka över presentationen till mig och Johan innan mötet på torsdag eftermiddag",
     "Kan du skicka över presentationen till mig och Johan innan mötet på torsdag eftermiddag?"),
    ("sv03", "filler", "öh kan du kolla om mötet fortfarande är på torsdag",
     "Kan du kolla om mötet fortfarande är på torsdag?"),
    ("sv04", "filler", "alltså jag vet inte riktigt om det där kommer att funka",
     "Jag vet inte riktigt om det där kommer att funka."),
    ("sv05", "filler", "det var liksom väldigt svårt att hitta en tid som passade alla",
     "Det var väldigt svårt att hitta en tid som passade alla."),
    ("sv06", "filler", "vi har typ eh typ inte hunnit börja med det än",
     "Vi har inte hunnit börja med det än."),
    ("sv07", "filler", "så eh ba ja vi tar det på fredag istället",
     "Så vi tar det på fredag istället."),
    ("sv08", "filler", "hon sa att öh rapporten skulle vara klar eh senast på måndag",
     "Hon sa att rapporten skulle vara klar senast på måndag."),
    ("sv09", "restart", "jag skulle vilja jag skulle vilja boka ett möte med hela teamet",
     "Jag skulle vilja boka ett möte med hela teamet."),
    ("sv10", "restart", "kan vi kan vi flytta lanseringen en vecka",
     "Kan vi flytta lanseringen en vecka?"),
    ("sv11", "restart", "vi borde vi måste prata med kunden innan vi skickar offerten",
     "Vi måste prata med kunden innan vi skickar offerten."),
    ("sv12", "correction", "vi ses på tisdag nej onsdag klockan tre",
     "Vi ses på onsdag klockan tre."),
    ("sv13", "correction", "skicka det till Erik nej förlåt till Johan",
     "Skicka det till Johan."),
    ("sv14", "correction", "mötet börjar klockan nio eller nej halv tio",
     "Mötet börjar klockan halv tio."),
    ("sv15", "correction", "beställ fyra nej vänta fem stolar till konferensrummet",
     "Beställ fem stolar till konferensrummet."),
    ("sv16", "correction", "priset är 400 kronor jag menar 450 kronor per person",
     "Priset är 450 kronor per person."),
    ("sv17", "correction", "vi åker till Malmö på fredag eller stryk det vi åker på lördag",
     "Vi åker till Malmö på lördag."),
    ("sv18", "list", "inför mötet behöver vi tre saker för det första agendan för det andra protokollet från förra "
     "veckan och för det tredje budgeten",
     "Inför mötet behöver vi tre saker:\n1. Agendan\n2. Protokollet från förra veckan\n3. Budgeten"),
    ("sv19", "list", "att göra idag punkt ett ringa banken punkt två svara på Lisas mejl punkt tre boka tågbiljetter",
     "Att göra idag:\n1. Ringa banken\n2. Svara på Lisas mejl\n3. Boka tågbiljetter"),
    ("sv20", "list", "handla mjölk ägg och bröd",
     "Handla mjölk, ägg och bröd."),
    ("sv21", "list", "eh det finns två alternativ ett att vi skjuter upp releasen två att vi släpper utan den nya "
     "funktionen",
     "Det finns två alternativ:\n1. Att vi skjuter upp releasen\n2. Att vi släpper utan den nya funktionen"),
    ("sv22", "number", "fakturan på 12 500 kronor ska betalas senast den 30 november",
     "Fakturan på 12 500 kronor ska betalas senast den 30 november."),
    ("sv23", "number", "kostnaden landade på ungefär tre och en halv miljon kronor",
     "Kostnaden landade på ungefär tre och en halv miljon kronor."),
    ("sv24", "number", "tåget går klockan 14.35 från spår 7",
     "Tåget går klockan 14.35 från spår 7."),
    ("sv25", "number", "ring mig på 070 123 45 67 efter klockan fem",
     "Ring mig på 070 123 45 67 efter klockan fem."),
    ("sv26", "number", "försäljningen ökade med 12 procent jämfört med förra året",
     "Försäljningen ökade med 12 procent jämfört med förra året."),
    ("sv27", "names", "jag har delat dokumentet i google drive och skickat länken på slack",
     "Jag har delat dokumentet i Google Drive och skickat länken på Slack."),
    ("sv28", "names", "eh Sarah Johnson från Microsoft vill ha ett möte om vår teams integration",
     "Sarah Johnson från Microsoft vill ha ett möte om vår Teams-integration."),
    ("sv29", "names", "kan du uppdatera presentationen i powerpoint innan mötet med Mark",
     "Kan du uppdatera presentationen i PowerPoint innan mötet med Mark?"),
    ("sv30", "names", "vi har migrerat allt från jira till linear och det fungerar mycket bättre",
     "Vi har migrerat allt från Jira till Linear och det fungerar mycket bättre."),
    ("sv31", "names", "jag lyssnade på en podd med Sam Altman om chatgpt igår",
     "Jag lyssnade på en podd med Sam Altman om ChatGPT igår."),
    ("sv32", "question", "vad är huvudstaden i Norge",
     "Vad är huvudstaden i Norge?"),
    ("sv33", "question", "hur många dagar har vi kvar till deadline",
     "Hur många dagar har vi kvar till deadline?"),
    ("sv34", "question", "vet du om Anna har skickat kontraktet",
     "Vet du om Anna har skickat kontraktet?"),
    ("sv35", "instruction", "skriv ett mejl till Anna och säg att mötet är inställt",
     "Skriv ett mejl till Anna och säg att mötet är inställt."),
    ("sv36", "instruction", "översätt den här texten till engelska",
     "Översätt den här texten till engelska."),
    ("sv37", "instruction", "sammanfatta rapporten i tre punkter",
     "Sammanfatta rapporten i tre punkter."),
    ("sv38", "short", "tack så mycket",
     "Tack så mycket."),
    ("sv39", "short", "ja det låter bra",
     "Ja, det låter bra."),
    ("sv40", "long",
     "eh okej så jag tänkte bara ge en kort uppdatering om projektet vi har nu gjort klart den första delen av "
     "integrationen med Salesforce och testerna ser bra ut men vi har haft lite problem med eh med inloggningen för "
     "vissa användare som använder äldre versioner av Outlook Johan tittar på det och tror att det är löst till på "
     "torsdag nej förlåt till på fredag när det gäller budgeten så har vi använt ungefär 60 procent hittills vilket "
     "är helt enligt plan nästa steg är att boka in en demo med kunden förmodligen i slutet av nästa vecka och sen "
     "börjar vi planera andra fasen hör av er om ni har frågor eller om det är något som är oklart",
     "Okej, så jag tänkte bara ge en kort uppdatering om projektet. Vi har nu gjort klart den första delen av "
     "integrationen med Salesforce och testerna ser bra ut, men vi har haft lite problem med inloggningen för vissa "
     "användare som använder äldre versioner av Outlook. Johan tittar på det och tror att det är löst till på fredag. "
     "När det gäller budgeten så har vi använt ungefär 60 procent hittills, vilket är helt enligt plan. Nästa steg är "
     "att boka in en demo med kunden, förmodligen i slutet av nästa vecka, och sen börjar vi planera andra fasen. Hör "
     "av er om ni har frågor eller om det är något som är oklart."),
    # Ten clean sentences: the ideal is the input itself.
    *[(f"sv{41 + i}", "clean", t, t) for i, t in enumerate([
        "Jag kommer att vara på kontoret hela dagen i morgon.",
        "Kan du skicka över siffrorna innan lunch?",
        "Vi har bestämt oss för att inte förlänga avtalet.",
        "Mötet med styrelsen är flyttat till den 14 maj klockan 13.00.",
        "Tack för ett bra samtal i dag, jag återkommer med ett förslag.",
        "Björn och Åsa ansvarar för översättningen av användarhandboken.",
        "Det är viktigt att alla läser igenom säkerhetsreglerna före första arbetsdagen.",
        "Hyran höjs med 3,5 procent från och med januari.",
        "Sofia jobbar hemifrån på fredagar.",
        "Ärligt talat förstår jag inte varför projektet blev försenat.",
    ])],
]

EN: list[tuple[str, str, str, str]] = [
    ("en01", "filler", "um so i think we should uh move the standup to nine thirty",
     "I think we should move the standup to nine thirty."),
    ("en02", "question", "uh can you send me the slides before the call with the design team on thursday",
     "Can you send me the slides before the call with the design team on Thursday?"),
    ("en03", "restart", "can you can you check whether the build passed",
     "Can you check whether the build passed?"),
    ("en04", "correction", "let's meet on tuesday no wait wednesday at three",
     "Let's meet on Wednesday at three."),
    ("en05", "correction", "the budget is 4000 dollars sorry i meant 5000 dollars",
     "The budget is 5000 dollars."),
    ("en06", "list", "for the offsite we need three things first a venue second catering and third a projector",
     "For the offsite we need three things:\n1. A venue\n2. Catering\n3. A projector"),
    ("en07", "question", "what's the population of canada",
     "What's the population of Canada?"),
    ("en08", "instruction", "write an email to john saying the contract is signed",
     "Write an email to John saying the contract is signed."),
    ("en09", "instruction", "translate this paragraph into spanish",
     "Translate this paragraph into Spanish."),
    ("en10", "names", "i shared the doc on google drive and posted the link in slack",
     "I shared the doc on Google Drive and posted the link in Slack."),
    ("en11", "number", "the invoice for 2,450 dollars is due on march 14",
     "The invoice for 2,450 dollars is due on March 14."),
    ("en12", "filler", "like i don't really know if uh that's going to work",
     "I don't really know if that's going to work."),
    ("en13", "short", "thanks so much",
     "Thanks so much."),
    ("en14", "restart", "we did not we did not approve the new pricing yet",
     "We did not approve the new pricing yet."),
    ("en15", "long",
     "okay so just a quick update on the project um we finished the first part of the salesforce integration and the "
     "tests look good but we've had some trouble with uh with logins for users on older versions of outlook john is "
     "looking into it and thinks it'll be fixed by thursday no sorry by friday on the budget side we've spent about "
     "60 percent so far which is right on plan the next step is to book a demo with the client probably at the end of "
     "next week and then we start planning phase two let me know if you have any questions or if anything is unclear "
     "and um thanks everyone for the hard work this month",
     "Okay, so just a quick update on the project. We finished the first part of the Salesforce integration and the "
     "tests look good, but we've had some trouble with logins for users on older versions of Outlook. John is looking "
     "into it and thinks it'll be fixed by Friday. On the budget side, we've spent about 60 percent so far, which is "
     "right on plan. The next step is to book a demo with the client, probably at the end of next week, and then we "
     "start planning phase two. Let me know if you have any questions or if anything is unclear, and thanks everyone "
     "for the hard work this month."),
    *[(f"en{16 + i}", "clean", t, t) for i, t in enumerate([
        "I'll be working from home on Friday.",
        "Can you review the pull request before lunch?",
        "We decided not to renew the contract with the vendor.",
        "The meeting with Sarah Johnson moved to 2:30 pm on Thursday.",
        "Please make sure everyone reads the safety guidelines before Monday.",
    ])],
]

# Timing inputs (as the app would run them, model loaded): a 15-word and a 120-word dictation.
TIMING = {"short": "sv02", "long": "sv40", "short_en": "en02", "long_en": "en15"}

assert len(SV) == 50 and len(EN) == 20
assert sum(k == "clean" for _, k, _, _ in SV) == 10

# Speed test only (speed_cleanup.py): a 60-word and a 250-word Swedish dictation in the same style.
SPEED_SV60 = (
    "eh hej alla jag ville bara säga att mötet med kunden i morgon är flyttat till klockan två i stället för "
    "klockan tio så ni hinner förbereda presentationen ordentligt eh Lisa tar med sig de nya siffrorna från "
    "försäljningen och jag ordnar med fika om någon inte kan vara med så säg till mig senast i kväll tack"
)
SPEED_SV250 = (
    "okej eh då kör vi en sammanfattning av veckan för hela teamet först det viktigaste vi har äntligen fått "
    "klart avtalet med leverantören i Göteborg och det betyder att leveranserna kan börja redan i januari i "
    "stället för i mars som vi först trodde det är riktigt bra nyheter för hela projektet sen när det gäller "
    "rekryteringen så har vi haft intervjuer med fyra kandidater till tjänsten som utvecklare och två av dem "
    "går vidare till nästa steg Anna och Erik håller i de intervjuerna nästa vecka eh vi har också haft en del "
    "problem med servrarna i början av veckan vilket gjorde att kunderna inte kunde logga in på ungefär tre "
    "timmar på tisdagen vi har gått igenom vad som hände och det berodde på en uppdatering som inte testades "
    "ordentligt innan den gick ut så från och med nu ska alla uppdateringar testas i en separat miljö först "
    "Johan skriver ihop en kort rutin för det budgeten ser fortfarande bra ut vi har använt ungefär sjuttio "
    "procent av årets pengar och det är helt i linje med planen men vi behöver vara lite försiktiga med "
    "konsultkostnaderna under december eftersom de har ökat de senaste månaderna nästa vecka är det också "
    "julfika på fredag eftermiddag klockan tre i stora konferensrummet och alla är välkomna även de som jobbar "
    "hemifrån kan gärna komma in om de har möjlighet till sist vill jag tacka alla för ett riktigt bra jobb "
    "under hösten det har varit mycket att göra men ni har verkligen ställt upp hör av er om ni har frågor "
    "eller funderingar så hörs vi på måndag ha en skön helg"
)
