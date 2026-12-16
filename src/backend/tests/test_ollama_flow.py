"""Optional real-model smoke test. Uses synthetic data and a temporary database."""
import os

import pymupdf
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app import deps
from app.config import load_settings
from app.db import session_scope
from app.main import create_app
from app.models import ExtractionRevision
from app.services.job_runner import run_process_job
from app.worker import _finish_job, claim_job


@pytest.mark.parametrize("provider", ["offline", pytest.param("ollama", marks=pytest.mark.skipif(
    os.getenv("IMPORTDOC_TEST_OLLAMA") != "1", reason="Requires local Ollama and GPU"))])
async def test_local_pdf_upload_through_extraction(tmp_path, monkeypatch, provider):
    settings = load_settings(environ={
        "IMPORTDOC_LLM_PROVIDER": provider,
        "OLLAMA_BASE_URL": os.getenv("OLLAMA_BASE_URL", ""),
        "OLLAMA_MODEL": os.getenv("OLLAMA_MODEL", ""),
        "DATA_DIR": str(tmp_path / "storage"),
        "DATABASE_URL": f"sqlite+aiosqlite:///{tmp_path / 'local.db'}",
    })
    monkeypatch.setattr(deps, "_state", {})
    app = create_app(settings)
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((60, 65), (
            "COMMERCIAL INVOICE\nInvoice No.: 000123\nInvoice Date: 18-Aug-2026\n"
            "Seller: SAMPLE PAPER CO., LTD\nBuyer: SAMPLE TRADING CO., LTD\n"
            "Incoterms: CIF\nInvoice Amount: USD 1,234.50\n"
        ))
        data = pdf.tobytes()
    async with app.router.lifespan_context(app), AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test/api/v1/"
    ) as client:
        shipment = (await client.post("shipments", json={"code": "LOCAL-TEST"})).raise_for_status().json()
        url = f"shipments/{shipment['id']}"
        response = await client.post(f"{url}/documents", files={"files": ("sample.pdf", data, "application/pdf")})
        assert response.status_code == 201
        job = (await client.post(f"{url}/process", json={})).raise_for_status().json()
        job_id = await claim_job()
        assert job_id == job["job_id"]
        llm = deps.get_llm()
        if provider == "offline":
            assert llm.client is None
            async def blocked(*args, **kwargs):
                pytest.fail("Offline processing called a model")
            monkeypatch.setattr(llm, "complete_json_validated", blocked)
        try:
            ok = await run_process_job(job_id, llm)
            await _finish_job(job_id, failed=not ok)
        finally:
            if llm.client is not None:
                await llm.client.close()
        doc = (await client.get(f"{url}/extractions")).json()["documents"][0]
        assert doc["document"]["status"] == "EXTRACTED", doc["document"]
        assert doc["document"]["doc_type"] == "COMMERCIAL_INVOICE"
        fields = {row["field_key"]: row["raw_value"] for row in doc["fields"]}
        assert fields["document.doc_number"] == "000123"
        assert fields["totals.total_amount"] == "1,234.50"
        assert fields["totals.currency"] == "USD"
        if provider == "offline":
            assert fields["party.seller"] == "SAMPLE PAPER CO., LTD"
            assert fields["party.buyer"] == "SAMPLE TRADING CO., LTD"
        async with session_scope() as session:
            revision = await session.scalar(select(ExtractionRevision))
            assert revision.model_name == settings.llm.extract_model
