from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..audit import record_audit
from ..deps import get_session
from ..models import AuditEvent, Document, ExtractedField, Shipment

router = APIRouter(tags=["shipments"])


class ShipmentCreate(BaseModel):
    code: str = Field(min_length=1, max_length=64)
    customer_name: str | None = None


def _summary(shipment: Shipment, doc_count: int, extracted: int, failed: int, critical_open: int) -> dict:
    return {
        "id": shipment.id,
        "code": shipment.code,
        "customer_name": shipment.customer_name,
        "status": shipment.status,
        "created_at": shipment.created_at,
        "document_count": doc_count,
        "extracted_count": extracted,
        "failed_count": failed,
        "critical_unreviewed": critical_open,
    }


@router.post("/shipments", status_code=201)
async def create_shipment(body: ShipmentCreate, session: AsyncSession = Depends(get_session)):
    existing = (await session.execute(select(Shipment).where(Shipment.code == body.code))).scalars().first()
    if existing is not None:
        raise HTTPException(409, f"Shipment {body.code} đã tồn tại")
    shipment = Shipment(code=body.code, customer_name=body.customer_name, status="DRAFT")
    session.add(shipment)
    await session.flush()
    record_audit(session, "shipment", shipment.id, "CREATED", payload={"code": body.code})
    await session.commit()
    return {"id": shipment.id, "code": shipment.code, "status": shipment.status}


def _open_critical_filters():
    return (
        ExtractedField.critical.is_(True),
        ExtractedField.review_status.in_(["UNREVIEWED", "NEEDS_REVIEW"]),
        ExtractedField.grounding_verified.is_(False),
    )


async def _open_critical_count(session: AsyncSession, shipment_id: int) -> int:
    return (
        await session.execute(
            select(func.count())
            .select_from(ExtractedField)
            .join(Document, ExtractedField.document_id == Document.id)
            .where(
                Document.shipment_id == shipment_id,
                *_open_critical_filters(),
            )
        )
    ).scalar_one()


async def _duplicate_documents(session: AsyncSession, docs: list[Document]) -> dict:
    by_id = {str(doc.id): doc for doc in docs}
    uploads = {}
    version_actions = {}
    if by_id:
        events = await session.scalars(select(AuditEvent).where(
            AuditEvent.entity == "document", AuditEvent.entity_id.in_(list(by_id)),
            AuditEvent.action.in_(["DUPLICATE_UPLOAD_IGNORED", "POTENTIAL_DUPLICATE", "DUPLICATE_RESOLVED"]),
        ).order_by(AuditEvent.id.desc()))
        for event in events:
            doc = by_id[event.entity_id]
            # A deleted SQLite row's ID can be reused for a later upload.
            if event.created_at < doc.created_at:
                continue
            if event.action == "DUPLICATE_UPLOAD_IGNORED":
                filename = (event.payload or {}).get("filename") or doc.filename
                uploads.setdefault((doc.id, filename), {
                    "document_id": doc.id, "filename": filename, "existing_filename": doc.filename,
                })
            else:
                version_actions.setdefault(doc.id, event.action)
    versions = [
        {"document_id": doc.id, "filename": doc.filename, "existing_filename": by_id[str(doc.duplicate_of_id)].filename}
        for doc in docs if (doc.status == "IS_DUPLICATE_OF" or
                            (doc.status == "EXTRACTED" and version_actions.get(doc.id) == "POTENTIAL_DUPLICATE"))
        and str(doc.duplicate_of_id) in by_id
        and version_actions.get(doc.id) != "DUPLICATE_RESOLVED"
    ]
    return {"ignored_uploads": list(uploads.values()), "possible_versions": versions}


@router.get("/shipments")
async def list_shipments(
    q: str | None = None,
    status: str | None = None,
    session: AsyncSession = Depends(get_session),
):
    # Count fields separately so a document with many fields still counts once.
    open_fields = (
        select(func.count(ExtractedField.id))
        .where(ExtractedField.document_id == Document.id, *_open_critical_filters())
        .correlate(Document)
        .scalar_subquery()
    )
    stmt = (
        select(
            Shipment,
            func.count(Document.id),
            func.count(Document.id).filter(Document.status == "EXTRACTED"),
            func.count(Document.id).filter(Document.status == "FAILED"),
            func.sum(open_fields),
        )
        .outerjoin(Document, Document.shipment_id == Shipment.id)
        .where(Shipment.status != "DELETED")
        .group_by(Shipment.id)
        .order_by(Shipment.created_at.desc())
    )
    if q:
        stmt = stmt.where(Shipment.code.ilike(f"%{q}%") | Shipment.customer_name.ilike(f"%{q}%"))
    if status:
        stmt = stmt.where(Shipment.status == status)
    return [_summary(*row) for row in await session.execute(stmt)]


@router.get("/shipments/{shipment_id}")
async def get_shipment(shipment_id: int, session: AsyncSession = Depends(get_session)):
    shipment = await session.get(Shipment, shipment_id)
    if shipment is None:
        raise HTTPException(404, "Không tìm thấy shipment")
    docs = (await session.execute(select(Document).where(Document.shipment_id == shipment.id))).scalars().all()
    return {
        **_summary(shipment, len(docs), sum(d.status == "EXTRACTED" for d in docs),
                   sum(d.status == "FAILED" for d in docs), await _open_critical_count(session, shipment.id)),
        "document_duplicates": await _duplicate_documents(session, docs),
        "documents": [
            {
                "id": d.id,
                "filename": d.filename,
                "doc_type": d.doc_type,
                "doc_type_source": d.doc_type_source,
                "classification_confidence": float(d.classification_confidence) if d.classification_confidence else None,
                "status": d.status,
                "page_count": d.page_count,
                "has_text_layer": d.has_text_layer,
                "duplicate_of_id": d.duplicate_of_id,
                "version_note": d.version_note,
                "error": d.error,
                "created_at": d.created_at,
            }
            for d in docs
        ],
    }


@router.delete("/shipments/{shipment_id}", status_code=204)
async def delete_shipment(shipment_id: int, session: AsyncSession = Depends(get_session)):
    result = await session.execute(
        update(Shipment)
        .where(Shipment.id == shipment_id, Shipment.status.not_in(["PROCESSING", "DELETED"]))
        .values(status="DELETED")
    )
    if not result.rowcount:
        shipment = await session.get(Shipment, shipment_id)
        if shipment is None or shipment.status == "DELETED":
            raise HTTPException(404, "Không tìm thấy lô hàng")
        raise HTTPException(409, "Hãy chờ lô hàng xử lý xong rồi xóa.")
    record_audit(session, "shipment", shipment_id, "DELETED")
    await session.commit()
