from contextlib import asynccontextmanager, contextmanager
from datetime import date, timedelta
from pathlib import Path
import sqlite3
from typing import Iterator

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

DB_PATH = Path(__file__).with_name("manutencao.db")


@contextmanager
def db() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def initialize() -> None:
    with db() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS assets (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            location TEXT NOT NULL,
            UNIQUE(name, location),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS maintenance_plans (
            id INTEGER PRIMARY KEY,
            asset_id INTEGER NOT NULL REFERENCES assets(id),
            task TEXT NOT NULL,
            interval_days INTEGER NOT NULL CHECK(interval_days BETWEEN 1 AND 3650),
            next_due TEXT NOT NULL,
            last_done TEXT,
            active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1))
        );
        CREATE TABLE IF NOT EXISTS maintenance_history (
            id INTEGER PRIMARY KEY,
            plan_id INTEGER NOT NULL REFERENCES maintenance_plans(id),
            completed_on TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_plan_due ON maintenance_plans(active,next_due);
        """)


@asynccontextmanager
async def lifespan(_: FastAPI):
    initialize()
    yield


app = FastAPI(title="Manutenção Preventiva", version="0.1.0", lifespan=lifespan)


class PlanInput(BaseModel):
    asset: str = Field(min_length=2, max_length=120)
    location: str = Field(min_length=2, max_length=120)
    task: str = Field(min_length=4, max_length=200)
    interval_days: int = Field(gt=0, le=3650)
    next_due: date


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def home():
    return PAGE


@app.get("/api/plans")
def plans():
    with db() as conn:
        rows = conn.execute("""
            SELECT p.*, a.name AS asset, a.location
            FROM maintenance_plans p JOIN assets a ON a.id=p.asset_id
            WHERE p.active=1 ORDER BY p.next_due
        """).fetchall()
    return [dict(row) for row in rows]


@app.get("/api/summary")
def summary():
    with db() as conn:
        row = conn.execute("""
            SELECT COUNT(*) AS total,
              SUM(CASE WHEN next_due < ? THEN 1 ELSE 0 END) AS overdue
            FROM maintenance_plans WHERE active=1
        """, (date.today().isoformat(),)).fetchone()
    return {"total": row["total"] or 0, "overdue": row["overdue"] or 0}


@app.post("/api/plans", status_code=201)
def create_plan(payload: PlanInput):
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        asset = conn.execute(
            "SELECT id FROM assets WHERE name=? AND location=?",
            (payload.asset.strip(), payload.location.strip()),
        ).fetchone()
        if asset:
            asset_id = asset["id"]
        else:
            cursor = conn.execute(
                "INSERT INTO assets(name,location) VALUES(?,?)",
                (payload.asset.strip(), payload.location.strip()),
            )
            asset_id = cursor.lastrowid
        plan_cursor = conn.execute(
            "INSERT INTO maintenance_plans(asset_id,task,interval_days,next_due) VALUES(?,?,?,?)",
            (asset_id, payload.task.strip(), payload.interval_days, payload.next_due.isoformat()),
        )
        row = conn.execute("""
            SELECT p.*, a.name AS asset, a.location
            FROM maintenance_plans p JOIN assets a ON a.id=p.asset_id WHERE p.id=?
        """, (plan_cursor.lastrowid,)).fetchone()
    return dict(row)


@app.post("/api/plans/{plan_id}/complete")
def complete_plan(plan_id: int):
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        plan = conn.execute("SELECT * FROM maintenance_plans WHERE id=? AND active=1", (plan_id,)).fetchone()
        if plan is None:
            raise HTTPException(404, "Plano de manutenção não encontrado.")
        completed = date.today()
        next_due = completed + timedelta(days=plan["interval_days"])
        conn.execute("UPDATE maintenance_plans SET last_done=?, next_due=? WHERE id=?", (completed.isoformat(), next_due.isoformat(), plan_id))
        conn.execute("INSERT INTO maintenance_history(plan_id,completed_on) VALUES(?,?)", (plan_id, completed.isoformat()))
        row = conn.execute("""
            SELECT p.*, a.name AS asset, a.location
            FROM maintenance_plans p JOIN assets a ON a.id=p.asset_id WHERE p.id=?
        """, (plan_id,)).fetchone()
    return dict(row)


PAGE = """<!doctype html><html lang='pt-BR'><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'><title>Manutenção Preventiva</title>
<style>body{font:15px system-ui;margin:0;background:#f3f6fa;color:#20314a}main{max-width:1000px;margin:40px auto;padding:0 18px}.muted{color:#718096}.cards{display:flex;gap:12px;margin:22px 0}.card,section{flex:1;background:white;border:1px solid #e2e8f0;border-radius:10px;padding:17px}.value{font-size:24px;font-weight:700}form{display:flex;flex-wrap:wrap;gap:8px;margin:12px 0}input,button{padding:9px;border:1px solid #d9e0e9;border-radius:6px;background:white}button{cursor:pointer;background:#4569df;color:white}table{width:100%;border-collapse:collapse}th,td{text-align:left;padding:11px 8px;border-bottom:1px solid #edf0f4;font-size:12px}.late{color:#bb4949;font-weight:700}@media(max-width:600px){.cards{flex-direction:column}}</style>
<main><h1>Manutenção preventiva</h1><p class='muted'>Programe revisões e acompanhe equipamentos com manutenção vencida.</p><div class='cards'><div class='card'>Planos ativos<div class='value' id='total'>—</div></div><div class='card'>Manutenções vencidas<div class='value' id='overdue'>—</div></div></div><section><h2>Novo plano</h2><form id='form'><input name='asset' placeholder='Equipamento ou ativo' required><input name='location' placeholder='Localização' required><input name='task' placeholder='Serviço previsto' required><input name='interval_days' type='number' min='1' placeholder='Intervalo em dias' required><input name='next_due' type='date' required><button>Cadastrar plano</button></form><table><thead><tr><th>Ativo / local</th><th>Manutenção</th><th>Intervalo</th><th>Próxima data</th><th>Última execução</th><th>Ação</th></tr></thead><tbody id='rows'></tbody></table></section></main>
<script>const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));async function api(u,o){let r=await fetch(u,{...o,headers:{'Content-Type':'application/json',...(o?.headers||{})}}),d=await r.json();if(!r.ok)throw Error(d.detail||'Erro');return d}async function load(){let [a,s]=await Promise.all([api('/api/plans'),api('/api/summary')]);total.textContent=s.total;overdue.textContent=s.overdue;rows.innerHTML=a.map(x=>`<tr><td><b>${esc(x.asset)}</b><br>${esc(x.location)}</td><td>${esc(x.task)}</td><td>${x.interval_days} dias</td><td class='${x.next_due<new Date().toISOString().slice(0,10)?'late':''}'>${x.next_due}</td><td>${x.last_done||'—'}</td><td><button onclick='done(${x.id})'>Registrar execução</button></td></tr>`).join('')||'<tr><td colspan=6>Sem planos cadastrados.</td></tr>'}async function done(id){try{await api('/api/plans/'+id+'/complete',{method:'POST'});load()}catch(e){alert(e.message)}}document.querySelector('#form').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target);try{await api('/api/plans',{method:'POST',body:JSON.stringify({asset:f.get('asset'),location:f.get('location'),task:f.get('task'),interval_days:Number(f.get('interval_days')),next_due:f.get('next_due')})});e.target.reset();load()}catch(err){alert(err.message)}};load();</script></html>"""
