import io

from fpdf import FPDF
from PIL import Image, ImageDraw, ImageFont

from conftest import chat
from jarvis.ingestion.ocr import OcrLine, group_lines
from jarvis.ingestion.parsers import find_boilerplate, strip_boilerplate


def text_image(lines: list[str], size=(1700, 2200), font_size=56) -> Image.Image:
    img = Image.new("L", size, 255)
    draw = ImageDraw.Draw(img)
    font = ImageFont.load_default(size=font_size)
    y = 180
    for line in lines:
        draw.text((150, y), line, fill=0, font=font)
        y += int(font_size * 1.6)
    return img


def png_bytes(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_boilerplate_headers_and_page_numbers_are_removed():
    words = "alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu".split()
    pages = [
        f"Unit I Module {i % 3 + 1}   {i}\nUP Open University\nThe {words[i - 1]} section explains memos.\n"
        f"Write {words[-i]} clearly.\n{i}"
        for i in range(1, 13)
    ]
    boiler = find_boilerplate(pages)
    cleaned = strip_boilerplate(pages[4], boiler)
    assert cleaned.strip() == "The epsilon section explains memos.\nWrite theta clearly."
    # a short page whose body happens to look like a header line is not emptied
    assert strip_boilerplate("Real content line\nUP Open University", boiler).strip() == "Real content line"
    # OCR variants of the same headers still match (misread numerals, glued page numbers, spacing)
    from jarvis.ingestion.parsers import _is_boilerplate

    even = [
        f"{i}    English 157: English for the Professions\nBody {words[i % 12]}.\nMore about {words[-(i % 12)]}.\nEnd {i}."
        for i in range(2, 30, 2)
    ]
    boiler2 = find_boilerplate(even + pages)
    assert _is_boilerplate("Unit Il Module 363", boiler2)
    assert _is_boilerplate("76English 157:English forthe Professions", boiler2)
    assert not _is_boilerplate("English for the Professions is a course about memos.", boiler2)


def test_templated_pages_are_not_mistaken_for_headers():
    # Every page is one line with the same wording except numbers (a worksheet, a form, slides).
    pages = [f"Page {i}. Maintenance interval for unit {i} is {i * 10} hours." for i in range(1, 41)]
    boiler = find_boilerplate(pages)
    assert strip_boilerplate(pages[5], boiler) == pages[5]
    # Even if a bogus signature slipped into the set, a page is never stripped of most of its text.
    from jarvis.ingestion.parsers import _norm_line

    assert strip_boilerplate(pages[5], {_norm_line(pages[5])}) == pages[5]


def test_group_lines_keeps_paragraphs_together_and_columns_apart():
    h = 0.02
    lines = [
        OcrLine("Planning", 0.99, (0.10, 0.10, 0.25, 0.10 + h)),  # three boxes on one row, far apart
        OcrLine("Drafting", 0.99, (0.45, 0.10, 0.60, 0.10 + h)),
        OcrLine("Revising", 0.99, (0.75, 0.10, 0.90, 0.10 + h)),
        OcrLine("The memo should state its purpose in the first", 0.98, (0.10, 0.40, 0.90, 0.40 + h)),
        OcrLine("para-", 0.98, (0.10, 0.425, 0.20, 0.425 + h)),
        OcrLine("graph and stay concise.", 0.98, (0.10, 0.45, 0.60, 0.45 + h)),
    ]
    blocks = group_lines(lines)
    assert [b.text for b in blocks] == [
        "Planning",
        "Drafting",
        "Revising",
        "The memo should state its purpose in the first paragraph and stay concise.",
    ]
    assert blocks[3].box[1] == 0.40 and blocks[3].box[3] == 0.45 + h


async def test_scanned_pdf_page_is_ocrd_stored_and_citable(client, container, account):
    _, h = account
    scan = text_image(["MEMORANDUM", "To: All department heads", "The quarterly budget review", "is moved to Friday 14 March."])
    pdf = FPDF()
    pdf.set_font("Helvetica", size=12)
    pdf.add_page()
    pdf.multi_cell(0, 10, "Cover page. This module covers business writing for professionals.")
    pdf.add_page()  # page 2 is only an image: a scan with no text layer
    pdf.image(io.BytesIO(png_bytes(scan)), x=0, y=0, w=210, h=297)
    r = await client.post("/api/sources", files={"file": ("module.pdf", bytes(pdf.output()))}, headers=h)
    src_id = r.json()["id"]
    await container.worker.drain()

    src = (await client.get(f"/api/sources/{src_id}", headers=h)).json()
    assert src["status"] == "ready", src
    assert src["meta"]["ocr_pages"] == [1] and src["meta"]["needs_ocr_pages"] == []
    assert src["meta"]["images"] == 1 and src["meta"]["ocr_chunks"] >= 1

    # The OCR'd text is in the vector store and answers carry the exact region on page 2.
    done, _, _ = await chat(client, h, "When is the quarterly budget review moved to?")
    cite = done["citations"][0]
    assert cite["ocr"] is True and cite["pages"] == ["2"] and cite["page_indexes"] == [1]
    assert "Friday" in cite["cited_text"]
    region = cite["regions"][0]
    assert region["page_index"] == 1 and 0 <= region["bbox"][0] < region["bbox"][2] <= 1

    # The scanned page image is stored and served through a signed link.
    assets = (await client.get(f"/api/sources/{src_id}/assets", headers=h)).json()
    assert len(assets) == 1 and assets[0]["kind"] == "page_scan" and "budget" in assets[0]["ocr_text"].lower()
    img = await client.get(assets[0]["url"])
    assert img.status_code == 200 and img.headers["content-type"] == "image/jpeg"
    assert (await client.get(assets[0]["url"].replace("sig=", "sig=0"))).status_code == 403

    # Reindex is idempotent: same counts, old images cleaned up.
    assert (await client.post(f"/api/sources/{src_id}/reindex", headers=h)).status_code == 202
    await container.worker.drain()
    again = (await client.get(f"/api/sources/{src_id}", headers=h)).json()
    assert again["meta"]["images"] == 1 and again["meta"]["chunks"] == src["meta"]["chunks"]
    assert len((await client.get(f"/api/sources/{src_id}/assets", headers=h)).json()) == 1


async def test_uploaded_photo_is_ocrd(client, container, account):
    _, h = account
    photo = text_image(["Wifi network: Casa-Guest", "Password: mango-forty-two"], size=(1400, 700), font_size=64)
    r = await client.post("/api/sources", files={"file": ("router.png", png_bytes(photo))}, headers=h)
    assert r.status_code == 202 and r.json()["kind"] == "image"
    await container.worker.drain()
    hits = (await client.post("/api/search", json={"query": "guest wifi password"}, headers=h)).json()
    assert hits and hits[0]["kind"] == "image" and "mango" in hits[0]["snippet"].lower()
