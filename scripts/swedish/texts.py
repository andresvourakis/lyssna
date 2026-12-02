"""Fixed texts for Parts 2 to 4: the read-aloud passages with the words each must get across, the
made-up Swedish dictations for the cleanup test, and the language-detection test set."""

from __future__ import annotations

# -- Part 3: passages to read aloud ----------------------------------------------------------
# key: (language, text, key items). A key item is a list of accepted spellings in the
# round-trip transcript (compared after normalisation, digits with their spaces removed).
PASSAGES: dict[str, tuple[str, str, list[list[str]]]] = {
    "a-email": ("sv",
                "Hej Anna! Tack för ditt mejl i går. Jag har läst igenom förslaget och tycker att det ser bra ut, "
                "men vi behöver nog prata om tidsplanen innan vi skickar det vidare. Hör av dig när du har en stund "
                "över, så bokar vi ett kort möte.",
                [["anna"], ["mejl", "mail"], ["förslaget"], ["tidsplanen"], ["skickar"], ["bokar"], ["möte"]]),
    "b-numbers": ("sv",
                  "Mötet med leverantören är flyttat till tisdagen den 14 mars klockan 13.30. Offerten landade på "
                  "24 500 kronor exklusive moms, vilket är ungefär 12 procent mer än förra året. Fakturan ska vara "
                  "betald senast den 31 mars.",
                  [["leverantören"], ["tisdagen", "tisdag"], ["14", "fjortonde", "fjorton"], ["mars"],
                   ["1330", "halv två", "tretton och trettio", "tretton trettio"],
                   ["24500", "tjugofyratusen femhundra", "tjugofyra tusen femhundra"], ["kronor", "kr"],
                   ["moms"], ["12", "tolv"], ["procent"], ["31", "trettioförsta", "trettioett"]]),
    "c-names": ("sv",
                "I morse pratade jag med Sarah Johnson från Microsoft om vår nya Teams-integration. Hon tycker att "
                "vi ska testa Google Workspace och Slack parallellt innan vi bestämmer oss. Mark Thompson skickar "
                "en sammanfattning i Notion efter lunch.",
                [["sarah", "sara"], ["johnson", "jonson"], ["microsoft"], ["teams"], ["google"], ["workspace"],
                 ["slack"], ["mark"], ["thompson", "tompson"], ["notion"]]),
    "d-news": ("sv",
               "Regeringen presenterade i dag en ny klimatanpassningsstrategi för kommunernas vattenförsörjning. "
               "Enligt Naturvårdsverket behöver arbetsmarknadsdepartementet och länsstyrelserna samordna sina "
               "beredskapsplaner bättre. Förslaget skickas nu ut på remiss till samtliga myndigheter.",
               [["klimatanpassningsstrategi"], ["vattenförsörjning"], ["naturvårdsverket"],
                ["arbetsmarknadsdepartementet"], ["länsstyrelserna"], ["beredskapsplaner"], ["remiss"],
                ["myndigheter"]]),
    "e-english": ("en",
                  "Hi Anna, thanks for your email yesterday. I have read through the proposal and it looks good, but "
                  "we should talk about the timeline before we send it on. The meeting is now on Tuesday, March 14 "
                  "at 1:30 pm, and the quote came in at 2,450 dollars.",
                  [["anna"], ["proposal"], ["timeline"], ["tuesday"], ["march"], ["14", "fourteenth"],
                   ["130", "one thirty"], ["2450", "two thousand four hundred and fifty", "two thousand four hundred fifty"],
                   ["dollars"]]),
}

# -- Part 2: made-up Swedish dictations with fillers and restarts ----------------------------
DICTATIONS: list[str] = [
    "eh jag tänkte att vi kanske eh kanske borde flytta mötet till torsdag nej förlåt fredag klockan tio",
    "alltså det är så att vi har inte fått fakturan än så eh betala den inte förrän jag har kollat",
    "kan du skicka kan du skicka rapporten till Åsa innan lunch hon behöver den till styrelsemötet",
    "okej så för lanseringen behöver vi tre saker först eh webbsidan sen nyhetsbrevet och sist alltså prislistan",
    "vi ses på kontoret i Göteborg på måndag eh eller nej vi kör på Teams i stället det blir enklare",
]

# -- Part 4: language of a text ---------------------------------------------------------------
# (text, expected): "sv", "en", or "any" when either voice would be fine (numbers only etc.).
LANG_TEXTS: list[tuple[str, str]] = [
    # Swedish
    ("Hej, kan du skicka rapporten innan lunch?", "sv"),
    ("Mötet är flyttat till torsdag eftermiddag.", "sv"),
    ("Jag har läst igenom förslaget och det ser bra ut.", "sv"),
    ("Tack för hjälpen, vi hörs i morgon!", "sv"),
    ("Fakturan ska vara betald senast den sista mars.", "sv"),
    ("Kommer du ihåg vad vi bestämde förra veckan?", "sv"),
    ("Regeringen presenterade en ny strategi i dag.", "sv"),
    ("Det blir lite sent, jag är där om tio minuter.", "sv"),
    ("Kan vi boka ett kort möte på fredag?", "sv"),
    ("Våra kunder är nöjda med den nya tjänsten.", "sv"),
    ("Glöm inte att uppdatera kalendern.", "sv"),
    ("Jag sitter i ett möte, ringer dig sen.", "sv"),
    ("Projektet är försenat med två veckor.", "sv"),
    ("Hur går det med budgeten för nästa år?", "sv"),
    ("Sammanfattningen finns i den delade mappen.", "sv"),
    ("Styrelsen godkände förslaget enhälligt.", "sv"),
    ("Vi behöver fler testare innan lanseringen.", "sv"),
    ("Skicka gärna en påminnelse till alla deltagare.", "sv"),
    ("Hon jobbar hemifrån resten av veckan.", "sv"),
    ("Priset höjs med fem procent från januari.", "sv"),
    # English
    ("Hi, can you send the report before lunch?", "en"),
    ("The meeting has been moved to Thursday afternoon.", "en"),
    ("I have read through the proposal and it looks good.", "en"),
    ("Thanks for your help, talk to you tomorrow!", "en"),
    ("The invoice must be paid by the end of March.", "en"),
    ("Do you remember what we decided last week?", "en"),
    ("The government presented a new strategy today.", "en"),
    ("Running a bit late, I will be there in ten minutes.", "en"),
    ("Can we book a short meeting on Friday?", "en"),
    ("Our customers are happy with the new service.", "en"),
    ("Don't forget to update the calendar.", "en"),
    ("I'm in a meeting, I'll call you later.", "en"),
    ("The project is delayed by two weeks.", "en"),
    ("How is the budget for next year coming along?", "en"),
    ("The summary is in the shared folder.", "en"),
    ("The board approved the proposal unanimously.", "en"),
    ("We need more testers before the launch.", "en"),
    ("Please send a reminder to all participants.", "en"),
    ("She is working from home for the rest of the week.", "en"),
    ("The price goes up by five percent from January.", "en"),
    # Mixed or tricky
    ("Hej", "sv"),
    ("Thanks", "en"),
    ("Tack", "sv"),
    ("Okej", "sv"),
    ("Sarah Johnson, Microsoft", "any"),
    ("Anna Lindqvist", "any"),
    ("14:30", "any"),
    ("24 500", "any"),
    ("Vi kan ta det sen", "sv"),  # Swedish without å ä ö
    ("Det var bra idag", "sv"),
    ("Jag kommer in senare", "sv"),
    ("Kan du ringa mig", "sv"),
    ("Vi testar Google Workspace och Slack parallellt.", "sv"),  # Swedish with English names
    ("Kolla in den nya dashboarden i Notion.", "sv"),
    ("Mark Thompson skickar en sammanfattning efter lunch.", "sv"),
    ("Please book Göteborg for the offsite.", "en"),  # English with a Swedish name
    ("The team in Malmö will join remotely.", "en"),
    ("Send it to Åsa before Friday.", "en"),
    ("Deadline: fredag", "sv"),
    ("Agenda: budget, team, roadmap", "any"),  # these words are used in both languages
]
