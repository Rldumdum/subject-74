from subject74.domain import Block
from subject74.ingestion.chunker import chunk_blocks
from subject74.ingestion.parsers import parse_text, segment
from subject74.retrieval import keyword_terms, rrf, split_question


def test_split_question_handles_compound_questions():
    assert split_question("What torque does the M8 bolt need, and what's my car's plate number?") == [
        "What torque does the M8 bolt need",
        "what's my car's plate number?",
    ]
    assert split_question("When is the oil change? Who sold me the car?") == [
        "When is the oil change?",
        "Who sold me the car?",
    ]
    # "and" inside a single question is not a split point
    assert split_question("What are the torque and pressure limits?") == ["What are the torque and pressure limits?"]


def test_segment_splits_paragraphs_and_long_text():
    text = "First para line one\nline two.\n\nSecond para." + "\n\n" + ("Sentence here. " * 120)
    parts = segment(text, max_chars=300)
    assert parts[0] == "First para line one line two."
    assert parts[1] == "Second para."
    assert all(len(p) <= 300 for p in parts)


def test_segment_rejoins_hyphenation():
    assert segment("mainte-\nnance schedule") == ["maintenance schedule"]


def test_chunks_keep_page_per_block_and_overlap():
    blocks = [Block(text=f"para {i} " + "x" * 400, page_index=i // 2, page_label=str(i // 2 + 1)) for i in range(8)]
    chunks = chunk_blocks(blocks, "Manual", target_chars=1000, overlap=1)
    assert len(chunks) > 1
    # overlap: last block of chunk n is first block of chunk n+1
    assert chunks[0].blocks[-1] is chunks[1].blocks[0]
    # every block still carries its own page
    assert {b.page_label for c in chunks for b in c.blocks} == {"1", "2", "3", "4"}
    assert chunks[0].context == "Manual"


def test_chunks_never_span_sections():
    doc = parse_text("# Safety\n\nWear gloves.\n\n# Torque\n\nM8 bolt is 25 Nm.", "Guide", markdown=True)
    chunks = chunk_blocks(doc.blocks, doc.title)
    assert [c.context for c in chunks] == ["Guide › Safety", "Guide › Torque"]
    assert chunks[1].body == "M8 bolt is 25 Nm."


def test_keyword_terms_are_safe_and_drop_stopwords():
    assert keyword_terms("What is the torque for M8 bolts?!") == ["torque", "m8", "bolts"]
    assert keyword_terms('"exact phrase" -negated') == ["exact", "phrase", "negated"]  # no $text operators survive
    assert keyword_terms("is the") == []


def test_rrf_rewards_agreement_between_vector_and_keyword_legs():
    a, b, c, d = ({"_id": i} for i in "abcd")
    fused = [doc["_id"] for doc, _ in rrf([a, b, c], [c, d])]
    assert fused[0] == "c"  # found by both legs beats rank 1 in one leg
    assert set(fused) == {"a", "b", "c", "d"}
