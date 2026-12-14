"""CPU BGE-M3 precision through real indexing, PostgreSQL, Qdrant, OpenSearch and REST."""
import os
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from qdrant_client.http.exceptions import UnexpectedResponse
from sqlalchemy import text

from app import config, db, indexing, indexing_channels as channels, models, search
from search_files import publish, volumes
from test_indexing_integration import archive_db


# The distractors deliberately share individual terms with the questions.
DOCUMENTS = {
    "Отчётность.md": "Квартальную бюджетную отчётность сдают до пятнадцатого числа следующего месяца.",
    "Огнетушители.md": "Квартальный осмотр огнетушителей проводит инженер по пожарной безопасности.",
    "Ремонт.md": "Сроки ремонта лифта согласуют с подрядчиком после осмотра тросов.",
    "Склад.md": "Ответственный за склад готовит ежедневный отчёт об остатках запасных частей.",
    "Командировки.md": "Расходы на проживание в отеле во время командировки возмещает работодатель.",
    "Ботаника.md": "В субботу в городском парке откроется выставка комнатных растений.",
    "Сеть.md": "Пароль гостевой беспроводной сети выдаёт системный администратор.",
    "График.md": "Заявление на ежегодный оплачиваемый отпуск передают в отдел кадров.",
    "Доступ.md": (
        "При выходе нового сотрудника руководитель подаёт в службу эксплуатации заявку на пропуск. "
        "Дежурный сверяет данные удостоверения личности и регистрирует номер карты в журнале. "
        "Утерянный пропуск блокируют после обращения в службу безопасности. При переводе в другое "
        "подразделение права доступа пересматриваются. После увольнения карту возвращают на проходную."
    ),
}
QUESTIONS = {
    "В какие сроки сдают квартальную бюджетную отчётность?": "Отчётность.md",
    "Кто оплатит гостиницу сотруднику в поездке по работе?": "Командировки.md",
    "Как получить вайфай для посетителей?": "Сеть.md",
    "командировки": "Командировки.md",
    "длывеоруыколерывлкер": None,
    "в и по на": None,
    "Когда начинается отопительный сезон?": None,
}


def test_russian_questions_and_noise_against_one_kb(archive_db, monkeypatch):
    checkpoint = os.getenv("LIBRARIAN_TEST_BGE_PATH")
    if not checkpoint:
        pytest.skip("Set LIBRARIAN_TEST_BGE_PATH to the offline BAAI/bge-m3 snapshot")
    for engine in ("QDRANT", "OPENSEARCH"):
        address = os.getenv(f"LIBRARIAN_TEST_{engine}_URL")
        if not address:
            pytest.skip("Requires isolated Qdrant and OpenSearch services")
        monkeypatch.setenv(f"LIBRARIAN_{engine}_URL", address)
    torch = pytest.importorskip("torch")
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    monkeypatch.setenv("LIBRARIAN_LLM_MODE", "off")
    monkeypatch.setenv("LIBRARIAN_EMBEDDING_MODE", "local")
    monkeypatch.setenv("LIBRARIAN_EMBEDDING_SOURCE", "file")
    monkeypatch.setenv("LIBRARIAN_EMBEDDING_MODEL", str(Path(checkpoint).resolve()))
    monkeypatch.setenv("LIBRARIAN_DEVICE", "cpu")
    roots = volumes(archive_db, monkeypatch)
    kb = str(uuid4())
    with db.tx() as conn:
        conn.execute(text("""INSERT INTO knowledge_bases(id,name,description,source_kind,source_path,status,
                is_public,indexing_settings,created_at,updated_at)
            VALUES (:kb,'Регламенты','','SUBFOLDER','docs','CONVERTING',true,'{}',now(),now())"""), {"kb": kb})
        for filename, paragraph in DOCUMENTS.items():
            archive = publish(roots, kb, "docs", filename, paragraph)
            conn.execute(text("""INSERT INTO documents(id,kb_id,source_path,file_name,format,checksum,size_bytes,
                    status,archive_name,created_at,updated_at)
                VALUES (:id,:kb,:name,:name,'MD','test',:size,'CONVERTED',:archive,now(),now())"""),
                {"id": str(uuid4()), "kb": kb, "name": filename, "size": len(paragraph.encode()), "archive": archive})
    original_threads = torch.get_num_threads()
    try:
        torch.set_num_threads(min(original_threads, 4))
        models._load("embedding", config.settings())
        assert indexing.index_kb(kb)["indexed"] == len(DOCUMENTS)
        api = FastAPI()
        api.include_router(search.router)
        with TestClient(api) as client:
            for fulltext in (True, False):
                with db.tx() as conn:
                    conn.execute(text("""INSERT INTO settings(key,value,updated_at)
                        VALUES ('channels.fulltext.enabled',CAST(:enabled AS jsonb),now())
                        ON CONFLICT (key) DO UPDATE SET value=excluded.value,updated_at=now()"""),
                        {"enabled": "true" if fulltext else "false"})
                for question, expected in QUESTIONS.items():
                    response = client.post("/api/search", json={"question": question, "kb_mode": "ALL", "stream": False})
                    assert response.status_code == 200, response.text
                    block, = response.json()["blocks"]
                    names = [item["document_name"] for item in block["findings"]]
                    assert names == ([expected] if expected else []), (fulltext, question, names)
                    assert block["status"] in ({"found", "partial"} if expected else {"not_found"}), question
    finally:
        torch.set_num_threads(original_threads)
        try:
            for name in channels._vector_collections():
                try:
                    channels._qd().delete_collection(name)
                except UnexpectedResponse:
                    if os.name != "nt" or channels._qd().collection_exists(name):
                        raise
        finally:
            channels._os().indices.delete(index=channels._fulltext_name(), ignore=[404])
