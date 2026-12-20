import textwrap

from lyssna.text import PAUSE_LINE, PAUSE_PARAGRAPH, PAUSE_TITLE, chunk, clean, plan, prepare


def test_markdown_is_stripped():
    out = clean("# Title\n\nSome **bold** and `code` with a [link](https://x.y).\n\n```py\nx=1\n```")
    assert out == "Title.\n\nSome bold and code with a link.\n\n(code block omitted)"


def test_tables_read_row_by_row():
    assert clean("| a | b |\n|---|---|\n| 1 | 2 |") == "a, b.\n\n1, 2."


def test_abbreviations_dont_split():
    assert prepare("Dr. Smith agreed. So did Mr. Jones.") == ["Dr. Smith agreed. So did Mr. Jones."]


def test_one_sentence_per_chunk():
    text = (
        "The first sentence is long enough to stand alone here. So is the second sentence of this text. "
        "And the third one is as well, naturally."
    )
    assert chunk(text) == [
        "The first sentence is long enough to stand alone here.",
        "So is the second sentence of this text.",
        "And the third one is as well, naturally.",
    ]


def test_trailing_fragment_joins_its_own_paragraph():
    assert chunk("A sentence that is long enough on its own. Short end.") == ["A sentence that is long enough on its own. Short end."]


def test_tiny_sentences_merge_forward_but_not_across_paragraphs():
    text = "Really? Yes. It absolutely does work like that in practice.\n\nOk. Fine."
    assert chunk(text) == ["Really? Yes. It absolutely does work like that in practice.", "Ok. Fine."]


def test_long_sentences_are_cut_at_commas_and_nothing_is_lost():
    text = " ".join(f"clause number {i}," for i in range(120)) + " and the end."
    parts = chunk(text, limit=200)
    assert all(len(p) <= 200 for p in parts)
    assert "".join(parts).replace(" ", "") == text.replace(" ", "")


OUTLINE = """Career Accelerator session: topic outline
Dec 20, 2026 · @Andres Vourakis
Talking points for Tuesday 22 December, in no particular order.
• Confidence from the bootcamp is not the same as knowing how to sell yourself
• Spend your time on how you present yourself, not on another project
• Build the project at work, even if nobody asked
• Your new story: from data scientist to someone who builds AI workflows
• Where the bootcamp goes on the resume: summary, skills, experience, projects, certificate
• LinkedIn headline and featured section
• Which roles this opens up
• Referrals instead of messaging recruiters
• Talking about the project in interviews with confidence and an opinion
• Data quality, semantic layers and tradeoffs as interview topics
• System design and tradeoff questions
• Impact vs. methods when presenting projects (open)
• Using the project to make the case for a promotion or raise
• What the bootcamp changes in a negotiation
• Live resume reviews
• Q&A, including Alejandro’s questions (recruiters, cloud skills, presenting projects)"""


def test_outline_reads_title_date_intro_then_one_bullet_at_a_time():
    chunks, pauses = plan(OUTLINE)
    assert len(chunks) == len(pauses)
    assert chunks[:3] == [
        "Career Accelerator session: topic outline.",
        "Dec 20, 2026, @Andres Vourakis.",
        "Talking points for Tuesday 22 December, in no particular order.",
    ]
    assert chunks[3] == "Confidence from the bootcamp is not the same as knowing how to sell yourself."
    assert "Where the bootcamp goes on the resume: summary, skills, experience, projects, certificate." in chunks
    assert "Impact vs. methods when presenting projects (open)." in chunks
    assert chunks[-1].endswith("presenting projects).")
    for c in chunks:
        assert c[-1] in ".!?:" or c.endswith(").")
        assert not c.startswith(("experience, projects", "vs. methods"))
    assert pauses[0] == pauses[1] == PAUSE_TITLE
    assert all(p == PAUSE_LINE for p in pauses[2:-1])
    assert pauses[-1] == 0.0
    assert prepare(OUTLINE) == chunks


def test_lowercase_bullets_are_split_per_item():
    text = "- first item starting in lowercase here\n- second item also in lowercase now\n- third and last item of the list"
    assert prepare(text) == [
        "first item starting in lowercase here.",
        "second item also in lowercase now.",
        "third and last item of the list.",
    ]


def test_numbered_lists():
    text = "1. Buy the ingredients for the dinner party\n2) Cook everything slowly on a low heat"
    assert prepare(text) == ["Buy the ingredients for the dinner party.", "Cook everything slowly on a low heat."]


def test_hard_wrapped_prose_reads_like_its_unwrapped_form():
    prose = (
        "Hard wrapped text comes from email clients and terminals that break every line at a fixed width "
        "without caring where a sentence ends. Each of those line breaks is only wrapping and must not become "
        "a pause in the middle of a sentence. The listener should hear the same sentences as if the paragraph "
        "had never been wrapped at all, with nothing lost and nothing cut in two."
    )
    wrapped = "\n".join(textwrap.wrap(prose, width=72))
    assert wrapped.count("\n") >= 4
    assert plan(wrapped) == plan(prose)
    assert len(prepare(wrapped)) == 3


def test_indented_continuation_stays_with_its_item():
    assert clean("- a list item that goes on\n  onto a second indented line\n- next item") == (
        "a list item that goes on onto a second indented line.\nnext item."
    )


def test_markdown_heading_without_blank_line_is_its_own_chunk():
    chunks, pauses = plan("# Intro\nThis is the text right under the heading, long enough.")
    assert chunks == ["Intro.", "This is the text right under the heading, long enough."]
    assert pauses == [PAUSE_TITLE, 0.0]


def test_short_final_line_is_not_a_title():
    chunks, pauses = plan("This paragraph is long enough to be a chunk of its own.\nThanks")
    assert chunks == ["This paragraph is long enough to be a chunk of its own. Thanks."]
    assert pauses == [0.0]
    assert plan("Thanks") == (["Thanks."], [0.0])


def test_paragraph_pause_after_a_blank_line():
    chunks, pauses = plan(
        "The first paragraph has a sentence. And it has a second sentence too.\n\n"
        "The second paragraph is here and it is long enough."
    )
    assert chunks == [
        "The first paragraph has a sentence.",
        "And it has a second sentence too.",
        "The second paragraph is here and it is long enough.",
    ]
    assert pauses == [0.0, PAUSE_PARAGRAPH, 0.0]


def test_inline_separators_read_as_commas():
    assert clean("Home | Pricing | Docs") == "Home, Pricing, Docs."


# A selection from web content (Chrome) as one string: no line break before the list items,
# zero-width spaces where the heading and the chips line met.
_LOSSY_WEB = (
    "Career Accelerator session: topic outline\u200bDec 20, 2026 · \u200b@Andres Vourakis\n"
    "Talking points for Tuesday 22 December, in no particular order.• Confidence from the bootcamp is not the same as "
    "knowing how to sell yourself• Spend your time on how you present yourself, not on another project• Build the "
    "project at work, even if nobody asked• Your new story: from data scientist to someone who builds AI workflows• "
    "Where the bootcamp goes on the resume: summary, skills, experience, projects, certificate• LinkedIn headline and "
    "featured section• Which roles this opens up• Referrals instead of messaging recruiters• Talking about the project "
    "in interviews with confidence and an opinion"
)
_LOSSY_BULLETS = [
    "Confidence from the bootcamp is not the same as knowing how to sell yourself",
    "Spend your time on how you present yourself, not on another project",
    "Build the project at work, even if nobody asked",
    "Your new story: from data scientist to someone who builds AI workflows",
    "Where the bootcamp goes on the resume: summary, skills, experience, projects, certificate",
    "LinkedIn headline and featured section",
    "Which roles this opens up",
    "Referrals instead of messaging recruiters",
    "Talking about the project in interviews with confidence and an opinion",
]


def test_glued_bullets_start_their_own_chunks():
    chunks, _ = plan(_LOSSY_WEB)
    assert not any("\u200b" in c for c in chunks)
    assert chunks[1] == "Talking points for Tuesday 22 December, in no particular order."
    bullet_chunks = chunks[2:]
    for bullet in _LOSSY_BULLETS:
        # Each bullet sits whole inside one chunk, at its start or right after a short bullet merged into it.
        holder = [c for c in bullet_chunks if bullet + "." in c]
        assert len(holder) == 1, bullet
    assert "Which roles this opens up. Referrals instead of messaging recruiters." in bullet_chunks
    assert len(bullet_chunks) == len(_LOSSY_BULLETS) - 1
    assert not any("•" in c for c in chunks)


def test_line_separator_characters_split_lines():
    assert clean("First line of text\u2028Second line of text") == "First line of text.\nSecond line of text."
    assert clean("One paragraph here.\u2029Another paragraph here.") == "One paragraph here.\n\nAnother paragraph here."
    assert clean("zero\u200bwidth\ufeff gone") == "zero width gone."  # a zero-width space is a word boundary


def test_spaced_bullet_stays_an_inline_separator():
    assert clean("Home • Pricing • Docs") == "Home, Pricing, Docs."
