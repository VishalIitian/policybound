"""Help-page search: BM25 over the sections of each business's help pages."""

from pathlib import Path

import pytest

from policybound.business import load_business
from policybound.help import HelpIndex, parse_page, tokens

KITEBIRD = load_business("kitebird").help
GLOWLEAF = load_business("glowleaf").help


def test_tokens_stem_and_drop_filler_words():
    assert tokens("Shipping, shipped and ships") == ["ship", "ship", "ship"]
    assert tokens("delivery delivered deliveries") == ["deliv"] * 3
    assert tokens("Can I pay COD?") == ["pay", "cash", "deliv"]  # COD means cash on delivery


def test_pages_split_into_sections(tmp_path: Path):
    page = tmp_path / "returns-help.md"
    page.write_text("# Returns help\n\nIntro text is ignored.\n\n## Labels\nWe email a label.\n\n## Empty\n\n"
                    "## Pickups\nA courier collects it.\nWithin 2 days.\n")
    sections = parse_page(page)
    assert [(s.page, s.heading, s.text) for s in sections] == [
        ("Returns help", "Labels", "We email a label."),
        ("Returns help", "Pickups", "A courier collects it. Within 2 days.")]
    assert sections[0].source == "Returns help › Labels" and sections[0].slug == "returns-help"


@pytest.mark.parametrize("index,question,source", [
    (KITEBIRD, "Can I pay cash on delivery?", "Payments › Cash on delivery"),
    (KITEBIRD, "how long is the warranty on headphones", "Warranty › What's covered"),
    (KITEBIRD, "can I get gift wrap added to my order", "Gift wrap and gift messages › Gift wrap"),
    (KITEBIRD, "when will my refund show in my bank", "Payments › When will I get my refund?"),
    (KITEBIRD, "how much is shipping on a small order", "Shipping and delivery › Shipping charges"),
    (KITEBIRD, "can I change my delivery address", "Shipping and delivery › Changing the delivery address"),
    (GLOWLEAF, "Is COD available and is there a fee?", "Cash on delivery › Is cash on delivery available?"),
    (GLOWLEAF, "can I exchange my lipstick shade", "Shades and exchanges › Shade exchanges"),
    (GLOWLEAF, "how long does the moisturiser last after opening", "Expiry and storage › Shelf life"),
    (GLOWLEAF, "how do I get my refund for a cash on delivery order",
     "Cash on delivery › Refunds for cash on delivery orders"),
    (GLOWLEAF, "is shipping free", "Shipping and delivery › Shipping charges"),
])
def test_questions_find_the_right_section(index: HelpIndex, question, source):
    assert index.search(question)[0]["source"] == source


@pytest.mark.parametrize("index,question", [
    (KITEBIRD, "where is my order"),
    (KITEBIRD, "do you sell concert tickets"),
    (GLOWLEAF, "are your products vegan"),
    (GLOWLEAF, "is your sunscreen safe during pregnancy"),
])
def test_questions_the_pages_dont_cover_find_nothing(index: HelpIndex, question):
    assert index.search(question) == []


def test_results_close_to_the_best_only():
    results = GLOWLEAF.search("Is COD available and is there a fee?")
    assert len(results) <= 3 and all(r["score"] >= results[0]["score"] / 2 for r in results)


def test_an_empty_help_folder_finds_nothing(tmp_path: Path):
    assert HelpIndex.from_dir(tmp_path / "missing").search("anything") == []
