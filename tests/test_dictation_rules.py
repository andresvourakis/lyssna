"""The rules-only cleanup (lyssna.dictation.cleaners.rules.light_clean), ported from the
dictation bake-off. The vocabulary spellings it used to apply now live in the vocabulary."""

import pytest

from lyssna.dictation.cleaners.guard import check
from lyssna.dictation.cleaners.rules import edit_distance, format_lists, light_clean


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # whitespace
        ("  hello   there  ", "Hello there"),
        ("", ""),
        ("   ", ""),
        # filler sounds, with the comma that hugs them
        ("um so i think we should go", "So i think we should go."),
        ("Um, so I was thinking that, uh, we could go.", "So I was thinking that, we could go."),
        ("Tuesday, um, because it is.", "Tuesday, because it is."),
        ("It is late. Um, so we go.", "It is late. So we go."),
        ("I think, um we go", "I think we go."),
        ("UMM we Hmm agree", "We agree"),
        ("er, erm, uhm, uhh mm the plan", "The plan"),
        ("I said uh-huh and mm-hmm", "I said uh-huh and mm-hmm."),
        ("the summer was nice", "The summer was nice."),
        # only fillers
        ("um uh", ""),
        ("Um, uh, hmm.", ""),
        # repeated words and two-word phrases
        ("what's the the capital of france again", "What's the capital of france again."),
        ("we should we should move it", "We should move it."),
        ("I, I think so", "I think so."),
        ("the the the end is near", "The end is near."),
        # repeats that stay
        ("we had had enough", "We had had enough."),
        ("he said that that was fine", "He said that that was fine."),
        ("it was very very good", "It was very very good."),
        ("no no that is wrong", "No no that is wrong."),
        ("bye bye now", "Bye bye now."),
        ("call four four two", "Call four four two."),
        ("room 12 12 please", "Room 12 12 please."),
        ("Go. Go now", "Go. Go now."),
        # capitalization after . ? ! and the final period
        ("hello. how are you? fine! ok", "Hello. How are you? Fine! Ok."),
        ("one two", "One two"),
        ("one two three", "One two three."),
        ("is it ready?", "Is it ready?"),
        ("send it to me,", "Send it to me."),
        ("a list:", "A list:"),
        # no dictionary any more: names are left as written
        ("i use lyssna daily", "I use lyssna daily."),
    ],
)
def test_light_clean(raw: str, expected: str) -> None:
    assert light_clean(raw) == expected


def test_never_empty_unless_only_fillers() -> None:
    assert light_clean("...") == "..."
    assert light_clean("ok") == "Ok"


def test_edit_distance() -> None:
    assert edit_distance("kitten", "sitting") == 3
    assert edit_distance("", "abc") == 3
    assert edit_distance("same", "same") == 0


# -- spoken lists (format_lists) ---------------------------------------------------------------

# Transcripts as Parakeet writes them, after light_clean, and the list each becomes.
SPOKEN_LISTS = [
    pytest.param("Number 1, buy milk. Number 2, call the bank. Number 3, book the flights.",
                 "1. Buy milk.\n2. Call the bank.\n3. Book the flights.", id="number-digits"),
    pytest.param("Number one, buy milk. Number two, call the bank. Number three, book the flights.",
                 "1. Buy milk.\n2. Call the bank.\n3. Book the flights.", id="number-words"),
    pytest.param("First, buy milk. Second, call the bank. Third, book the flights.",
                 "1. Buy milk.\n2. Call the bank.\n3. Book the flights.", id="ordinals"),
    pytest.param("Firstly, buy milk. Secondly, call the bank.",
                 "1. Buy milk.\n2. Call the bank.", id="ordinals-ly"),
    pytest.param("One, buy milk. Two, call the bank. Three, book the flights.",
                 "1. Buy milk.\n2. Call the bank.\n3. Book the flights.", id="bare-words"),
    pytest.param("1. Buy milk. 2. Call the bank. 3. Book the flights.",
                 "1. Buy milk.\n2. Call the bank.\n3. Book the flights.", id="bare-digits-on-one-line"),
    pytest.param("Bullet, buy milk. Bullet, call the bank. Bullet point, book the flights.",
                 "- Buy milk.\n- Call the bank.\n- Book the flights.", id="bullets"),
    pytest.param("Point one, the slides are late. Point two, the budget is over.",
                 "1. The slides are late.\n2. The budget is over.", id="point-one"),
    pytest.param("Point 1, the slides are late. Point 2, the budget is over.",
                 "1. The slides are late.\n2. The budget is over.", id="point-digits"),
    pytest.param("We need three things for the launch. Number one, the slides. Number two, the budget. "
                 "Number three, the guest list.",
                 "We need three things for the launch:\n1. The slides.\n2. The budget.\n3. The guest list.",
                 id="lead-in"),
    pytest.param("So for the trip, number one, passports. Number two, the tickets. Number three, the hotel booking.",
                 "So for the trip:\n1. Passports.\n2. The tickets.\n3. The hotel booking.", id="lead-in-comma"),
    pytest.param("Okay for the launch we need three things. First, the landing page copy. Second, the email "
                 "sequence, and third, the pricing table.",
                 "Okay for the launch we need three things:\n1. The landing page copy.\n2. The email sequence.\n"
                 "3. The pricing table.", id="and-third"),
    pytest.param("Two things. Number one, the invoice. Number two, the contract.",
                 "Two things:\n1. The invoice.\n2. The contract.", id="two-items"),
    pytest.param("Here is my plan. Number one, I want to finish the onboarding flow and get it reviewed by Sara "
                 "before Wednesday. Number two, we should not ship the pricing change until legal signs off.",
                 "Here is my plan:\n1. I want to finish the onboarding flow and get it reviewed by Sara before "
                 "Wednesday.\n2. We should not ship the pricing change until legal signs off.", id="long-items"),
    pytest.param("I have a few notes. Number one, the timeline is tight. Number two, we are missing a budget. "
                 "Let me know what you think.",
                 "I have a few notes:\n1. The timeline is tight.\n2. We are missing a budget.\n"
                 "Let me know what you think.", id="mid-dictation"),
    pytest.param("Number one, buy 2 cartons of milk. Number two, pay the $40 bill.",
                 "1. Buy 2 cartons of milk.\n2. Pay the $40 bill.", id="numbers-inside-items-stay"),
]

# Texts that must stay sentences.
NOT_LISTS = [
    "I need milk, eggs and bread.",
    "Number one priority is the budget.",
    "She came first in the race.",
    "Call me at one or two.",
    "First, I went to the store, and then I went home.",
    "I need a number 2 pencil for the test.",
    "Number one priority is the budget. Number two priority is hiring.",
    "Number 1 is the slides and number 2 is the budget.",
    "Buy milk. Next, call the bank. Next, book the flights.",
    "One, two, three, go.",
    "First, second, third.",
    "Number two, the budget. Number three, the guests.",
    "Number one, the slides. Number three, the guests.",
    "The budget is 1, 200 or so. 2, maybe.",
    "We start at 10. Then lunch at 1. Then home.",
    "1. Buy milk.\n2. Call the bank.",
]


@pytest.mark.parametrize(("text", "expected"), SPOKEN_LISTS)
def test_spoken_list_becomes_lines(text: str, expected: str) -> None:
    assert format_lists(text) == expected


@pytest.mark.parametrize("text", NOT_LISTS)
def test_text_without_a_spoken_list_is_unchanged(text: str) -> None:
    assert format_lists(text) == text


@pytest.mark.parametrize(("text", "expected"), SPOKEN_LISTS)
def test_rules_list_passes_the_guard(text: str, expected: str) -> None:
    # The list only drops the spoken markers: the guard accepts it against what was said.
    assert check(text, format_lists(light_clean(text))).ok
