
import os
import sqlite3
from datetime import datetime, timezone
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field
from ddgs import DDGS
from starlette.concurrency import run_in_threadpool

DB_PATH = os.getenv("DB_PATH", "/data/raghuai.db")
API_KEY = os.getenv("RAGHUAI_API_KEY", "")


def verify_key(key):
    if not API_KEY or key != API_KEY:
        raise HTTPException(401, "Invalid API key")


def get_db():
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with get_db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS knowledge (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                content TEXT NOT NULL,
                source_url TEXT DEFAULT '',
                created_at TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_fts
            USING fts5(title, content)
        """)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="RaghuAI Cloud Backend",
    version="1.0.0",
    lifespan=lifespan
)


class SearchRequest(BaseModel):
    query: str = Field(min_length=2, max_length=300)
    max_results: int = Field(default=5, ge=1, le=10)
    save_to_knowledge: bool = False


class KnowledgeRequest(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    content: str = Field(min_length=1, max_length=20000)
    source_url: str = ""


@app.get("/")
def home():
    return {"app": "RaghuAI", "status": "online"}


@app.get("/health")
def health():
    return {"status": "healthy"}


def save_knowledge(title, content, source_url=""):
    now = datetime.now(timezone.utc).isoformat()

    with get_db() as conn:
        cursor = conn.execute("""
            INSERT INTO knowledge
            (title, content, source_url, created_at)
            VALUES (?, ?, ?, ?)
        """, (title, content, source_url, now))

        doc_id = cursor.lastrowid

        conn.execute("""
            INSERT INTO knowledge_fts(rowid, title, content)
            VALUES (?, ?, ?)
        """, (doc_id, title, content))

        return doc_id


@app.post("/search")
async def web_search(
    data: SearchRequest,
    x_api_key: str = Header(default="")
):
    verify_key(x_api_key)

    try:
        results = await run_in_threadpool(
            lambda: DDGS().text(
                data.query,
                region="in-en",
                safesearch="moderate",
                max_results=data.max_results
            )
        )

        output = []

        for item in results:
            result = {
                "title": item.get("title", ""),
                "url": item.get("href", ""),
                "snippet": item.get("body", "")
            }
            output.append(result)

            if data.save_to_knowledge:
                save_knowledge(
                    result["title"],
                    result["snippet"],
                    result["url"]
                )

        return {
            "query": data.query,
            "total": len(output),
            "results": output
        }

    except Exception as e:
        raise HTTPException(502, f"Search failed: {str(e)}")


@app.post("/knowledge/save")
def add_knowledge(
    data: KnowledgeRequest,
    x_api_key: str = Header(default="")
):
    verify_key(x_api_key)

    doc_id = save_knowledge(
        data.title,
        data.content,
        data.source_url
    )

    return {"success": True, "id": doc_id}


@app.get("/knowledge/search")
def search_knowledge(
    q: str,
    limit: int = 5,
    x_api_key: str = Header(default="")
):
    verify_key(x_api_key)

    terms = [word for word in q.split() if word.strip()]
    if not terms:
        return {"results": []}

    match_query = " OR ".join(
        '"' + word.replace('"', '""') + '"'
        for word in terms
    )

    with get_db() as conn:
        rows = conn.execute("""
            SELECT k.id, k.title, k.content,
                   k.source_url, k.created_at
            FROM knowledge_fts f
            JOIN knowledge k ON k.id = f.rowid
            WHERE knowledge_fts MATCH ?
            ORDER BY rank
            LIMIT ?
        """, (match_query, max(1, min(limit, 20)))).fetchall()

    return {"results": [dict(row) for row in rows]}


@app.get("/knowledge")
def list_knowledge(
    x_api_key: str = Header(default="")
):
    verify_key(x_api_key)

    with get_db() as conn:
        rows = conn.execute("""
            SELECT id, title, source_url, created_at
            FROM knowledge ORDER BY id DESC LIMIT 100
        """).fetchall()

    return {"items": [dict(row) for row in rows]}


@app.delete("/knowledge/{doc_id}")
def delete_knowledge(
    doc_id: int,
    x_api_key: str = Header(default="")
):
    verify_key(x_api_key)

    with get_db() as conn:
        row = conn.execute(
            "SELECT id FROM knowledge WHERE id = ?",
            (doc_id,)
        ).fetchone()

        if not row:
            raise HTTPException(404, "Knowledge not found")

        conn.execute(
            "DELETE FROM knowledge_fts WHERE rowid = ?",
            (doc_id,)
        )
        conn.execute(
            "DELETE FROM knowledge WHERE id = ?",
            (doc_id,)
        )

    return {"success": True, "deleted_id": doc_id}
