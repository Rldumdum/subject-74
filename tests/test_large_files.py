import asyncio
import io
import os

from fpdf import FPDF
from PIL import Image

from jarvis.ingestion.parsers import ParseOptions, parse_pdf
from jarvis.jobs import enqueue


def big_pdf(pages: int, image_mb: float = 0) -> bytes:
    """A text PDF made large the way real ones are: an embedded high-resolution (incompressible) image."""
    pdf = FPDF()
    pdf.set_font("Helvetica", size=11)
    for i in range(pages):
        pdf.add_page()
        pdf.multi_cell(0, 8, f"Page {i + 1}. Maintenance interval for unit {i} is {i * 10} hours.")
        if i == 0 and image_mb:
            side = int((image_mb * 1024 * 1024 / 3) ** 0.5)
            noise = Image.frombytes("RGB", (side, side), os.urandom(side * side * 3))
            buf = io.BytesIO()
            noise.save(buf, format="PNG")
            pdf.image(buf, x=10, y=40, w=60)  # small on the page: a figure, not a scan
    return bytes(pdf.output())


async def test_upload_streams_and_enforces_the_size_limit(client, container, account):
    _, h = account
    old = container.settings.max_upload_mb
    container.settings.max_upload_mb = 2
    try:
        too_big = big_pdf(3, image_mb=3)
        r = await client.post("/api/sources", files={"file": ("huge.pdf", too_big)}, headers=h)
        assert r.status_code == 413 and "2 MB" in r.json()["detail"]
        incoming = container.blobs.root / ".incoming"
        assert not incoming.exists() or not any(incoming.iterdir()), "rejected upload left a temp file"

        ok = big_pdf(40, image_mb=1.2)  # >1 MB, streamed in 1 MB pieces
        first = (await client.post("/api/sources", files={"file": ("manual.pdf", ok)}, headers=h)).json()
        again = (await client.post("/api/sources", files={"file": ("copy.pdf", ok)}, headers=h)).json()
        assert again["duplicate"] and again["id"] == first["id"]
        assert first["meta"]["bytes"] == len(ok)
    finally:
        container.settings.max_upload_mb = old

    await container.worker.drain()
    src = (await client.get(f"/api/sources/{first['id']}", headers=h)).json()
    assert src["status"] == "ready" and src["meta"]["pages"] == 40, src["error"]
    assert "progress" not in src["meta"]  # cleared once finished
    hits = (await client.post("/api/search", json={"query": "maintenance interval unit 37"}, headers=h)).json()
    assert any("37" in x["pages"] for x in hits)  # page 37 says "unit 36"


def test_parser_reports_progress(tmp_path):
    path = tmp_path / "doc.pdf"
    path.write_bytes(big_pdf(12))
    events: list[tuple[str, int, int]] = []
    parse_pdf(path, "doc", ParseOptions(progress=lambda s, d, t: events.append((s, d, t))))
    assert events[0] == ("reading", 1, 12)
    assert ("reading", 12, 12) in events and events[-1] == ("pages", 12, 12)


async def test_heartbeat_keeps_long_jobs_from_being_requeued(container, account):
    user, _ = account
    async with container.db.tenant(user.tenant_id) as conn:
        job_id = await enqueue(conn, user.tenant_id, "noop", {})
    async with container.db.system() as conn:
        await conn.execute("update jobs set status = 'running', locked_at = now() - interval '1 hour' where id = $1", job_id)
    task = asyncio.create_task(container.worker._heartbeat(job_id, every=0.05))
    age = 3600.0
    try:
        for _ in range(200):  # wait for a beat to land (busy machines can be slow), up to ~10 s
            await asyncio.sleep(0.05)
            async with container.db.system() as conn:
                age = await conn.fetchval("select extract(epoch from now() - locked_at) from jobs where id = $1", job_id)
            if age < 60:
                break
    finally:
        task.cancel()
        async with container.db.system() as conn:
            await conn.execute("update jobs set status = 'done' where id = $1", job_id)
    assert age < 60  # refreshed from an hour ago, so the 15-minute stale check won't re-queue it
