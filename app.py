"""Revisão Espaçada como site: login, dados por usuário, painel de administração.

Rodar local:  pip install -r requirements.txt && python app.py   (http://localhost:5000)
Produção:     gunicorn app:app    (veja as variáveis de ambiente abaixo)

Variáveis de ambiente:
  SECRET_KEY    chave da sessão (obrigatória em produção)
  PRODUCAO=1    ativa cookie seguro (use sempre com HTTPS)
  ADMIN_USER / ADMIN_PASS   conta admin criada no 1º início (senão, a senha é impressa no console)
  SIGNUP_MODE   closed (só o admin cria contas) | code (cadastro com código) | open (aberto)
  SIGNUP_CODE   código exigido quando SIGNUP_MODE=code
  ADS_SNIPPET   código HTML do anúncio (opcional; vazio = sem anúncios)
  DB_PATH       caminho do banco SQLite (padrão: dados.db ao lado do app.py)
"""
import json
import os
import re
import secrets
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from flask import (Flask, abort, flash, g, jsonify, redirect, render_template,
                   request, session)
from jinja2 import DictLoader
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

import revisao as eng  # motor (mesmas regras do app desktop)

BASE = Path(__file__).parent
DB = os.environ.get("DB_PATH", str(BASE / "dados.db"))
TZ = ZoneInfo(os.environ.get("TZ_APP", "America/Sao_Paulo"))
SIGNUP = os.environ.get("SIGNUP_MODE", "closed")
SIGNUP_CODE = os.environ.get("SIGNUP_CODE", "")
ADS = os.environ.get("ADS_SNIPPET", "")
USER_RE = re.compile(r"^[a-z0-9_.-]{3,30}$")

# o motor usa a data de Brasília e não grava arquivo (quem grava é o banco)
eng.hoje = lambda: datetime.now(TZ).date().isoformat()
eng.salvar = lambda S: None

app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)


def _secret():
    k = os.environ.get("SECRET_KEY")
    if k:
        return k
    p = Path(DB).with_name("secret.key")
    if not p.exists():
        p.write_text(secrets.token_hex(32))
    return p.read_text()


app.config.update(SECRET_KEY=_secret(), SESSION_COOKIE_HTTPONLY=True,
                  SESSION_COOKIE_SAMESITE="Lax",
                  SESSION_COOKIE_SECURE=os.environ.get("PRODUCAO") == "1",
                  MAX_CONTENT_LENGTH=64 * 1024)

# ============================ BANCO ============================
def db():
    if "db" not in g:
        g.db = sqlite3.connect(DB)
        g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def _close(_):
    d = g.pop("db", None)
    if d:
        d.close()


def init():
    c = sqlite3.connect(DB)
    c.execute("""CREATE TABLE IF NOT EXISTS users(
        id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, pw TEXT NOT NULL,
        admin INTEGER DEFAULT 0, active INTEGER DEFAULT 1, expires TEXT,
        created TEXT, state TEXT)""")
    if not c.execute("SELECT 1 FROM users").fetchone():
        nome = os.environ.get("ADMIN_USER", "admin").lower()
        senha = os.environ.get("ADMIN_PASS")
        if not senha:
            senha = secrets.token_urlsafe(9)
            print(f"\n>>> Conta admin criada: usuário '{nome}' · senha '{senha}' (troque em /conta)\n")
        c.execute("INSERT INTO users(username,pw,admin,created) VALUES(?,?,1,?)",
                  (nome, generate_password_hash(senha), eng.hoje()))
    c.commit()
    c.close()


# ============================ SEGURANÇA ============================
FALHAS = {}  # (ip, usuário) -> horários das falhas recentes


def csrf():
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(16)
    return session["csrf"]


@app.before_request
def _csrf():
    if request.method in ("POST", "DELETE"):
        t = request.headers.get("X-CSRF") or request.form.get("csrf") or ""
        if not secrets.compare_digest(t, session.get("csrf", "")):
            abort(400)


@app.after_request
def _headers(r):
    r.headers["X-Content-Type-Options"] = "nosniff"
    r.headers["X-Frame-Options"] = "DENY"
    r.headers["Referrer-Policy"] = "same-origin"
    return r


def me():
    uid = session.get("uid")
    if not uid:
        return None
    u = db().execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    if not u or not u["active"] or (u["expires"] and u["expires"] < eng.hoje()):
        session.clear()
        return None
    return u


def exige(admin=False, api=False):
    def deco(f):
        def w(*a, **k):
            u = me()
            if not u:
                return (jsonify(erro="Sessão expirada"), 401) if api else redirect("/login")
            if admin and not u["admin"]:
                abort(403)
            g.u = u
            return f(*a, **k)
        w.__name__ = f.__name__
        return w
    return deco


@app.context_processor
def _ctx():
    return dict(csrf=csrf, ads=ADS, user=me(), modo=SIGNUP)


# ============================ CONTAS ============================
@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        nome = request.form.get("usuario", "").strip().lower()
        senha = request.form.get("senha", "")
        chave, agora = (request.remote_addr, nome), time.time()
        FALHAS[chave] = [t for t in FALHAS.get(chave, []) if agora - t < 900]
        if len(FALHAS[chave]) >= 5:
            flash("Muitas tentativas. Aguarde 15 minutos.")
            return render_template("login.html")
        u = db().execute("SELECT * FROM users WHERE username=?", (nome,)).fetchone()
        if u and check_password_hash(u["pw"], senha):
            if not u["active"] or (u["expires"] and u["expires"] < eng.hoje()):
                flash("Seu acesso está desativado ou expirou. Fale com o administrador.")
            else:
                session.clear()
                session["uid"] = u["id"]
                return redirect("/")
        else:
            FALHAS[chave].append(agora)
            flash("Usuário ou senha incorretos.")
    return render_template("login.html")


@app.route("/cadastro", methods=["GET", "POST"])
def cadastro():
    if SIGNUP == "closed":
        abort(404)
    if request.method == "POST":
        nome = request.form.get("usuario", "").strip().lower()
        senha = request.form.get("senha", "")
        if SIGNUP == "code" and not secrets.compare_digest(request.form.get("codigo", ""), SIGNUP_CODE):
            flash("Código de convite inválido.")
        elif not USER_RE.match(nome):
            flash("Usuário: 3 a 30 caracteres (letras minúsculas, números, . _ -).")
        elif len(senha) < 8:
            flash("A senha precisa ter pelo menos 8 caracteres.")
        elif db().execute("SELECT 1 FROM users WHERE username=?", (nome,)).fetchone():
            flash("Esse usuário já existe.")
        else:
            cur = db().execute("INSERT INTO users(username,pw,created) VALUES(?,?,?)",
                               (nome, generate_password_hash(senha), eng.hoje()))
            db().commit()
            session.clear()
            session["uid"] = cur.lastrowid
            return redirect("/")
    return render_template("cadastro.html")


@app.route("/sair", methods=["POST"])
def sair():
    session.clear()
    return redirect("/login")


@app.route("/conta", methods=["GET", "POST"])
@exige()
def conta():
    if request.method == "POST":
        acao = request.form.get("acao")
        if acao == "senha":
            if not check_password_hash(g.u["pw"], request.form.get("atual", "")):
                flash("Senha atual incorreta.")
            elif len(request.form.get("nova", "")) < 8:
                flash("A nova senha precisa ter pelo menos 8 caracteres.")
            else:
                db().execute("UPDATE users SET pw=? WHERE id=?",
                             (generate_password_hash(request.form["nova"]), g.u["id"]))
                db().commit()
                flash("Senha alterada.")
        elif acao == "excluir" and check_password_hash(g.u["pw"], request.form.get("atual", "")):
            db().execute("DELETE FROM users WHERE id=?", (g.u["id"],))
            db().commit()
            session.clear()
            return redirect("/login")
        else:
            flash("Confirme com a senha atual.")
    return render_template("conta.html")


# ============================ ADMIN ============================
@app.route("/admin")
@exige(admin=True)
def admin():
    us = db().execute("SELECT id,username,admin,active,expires,created FROM users ORDER BY id").fetchall()
    return render_template("admin.html", us=us, hoje=eng.hoje())


@app.route("/admin/criar", methods=["POST"])
@exige(admin=True)
def admin_criar():
    nome = request.form.get("usuario", "").strip().lower()
    senha = request.form.get("senha", "")
    exp = eng.parse_data(request.form["expira"]) if request.form.get("expira") else None
    if not USER_RE.match(nome) or len(senha) < 8:
        flash("Usuário inválido ou senha com menos de 8 caracteres.")
    elif db().execute("SELECT 1 FROM users WHERE username=?", (nome,)).fetchone():
        flash("Esse usuário já existe.")
    else:
        db().execute("INSERT INTO users(username,pw,expires,created) VALUES(?,?,?,?)",
                     (nome, generate_password_hash(senha), exp, eng.hoje()))
        db().commit()
        flash(f"Usuário {nome} criado.")
    return redirect("/admin")


@app.route("/admin/<int:uid>/<acao>", methods=["POST"])
@exige(admin=True)
def admin_acao(uid, acao):
    if uid == g.u["id"] and acao in ("ativo", "excluir"):
        flash("Você não pode fazer isso na própria conta.")
        return redirect("/admin")
    c = db()
    if acao == "ativo":
        c.execute("UPDATE users SET active=1-active WHERE id=?", (uid,))
    elif acao == "expira":
        v = request.form.get("expira", "")
        c.execute("UPDATE users SET expires=? WHERE id=?", (eng.parse_data(v) if v else None, uid))
    elif acao == "senha" and len(request.form.get("senha", "")) >= 8:
        c.execute("UPDATE users SET pw=? WHERE id=?", (generate_password_hash(request.form["senha"]), uid))
    elif acao == "excluir":
        c.execute("DELETE FROM users WHERE id=?", (uid,))
    else:
        flash("Ação inválida (senha: mínimo 8 caracteres).")
    c.commit()
    return redirect("/admin")


# ============================ APP / API ============================
def estado(u):
    S = json.loads(u["state"]) if u["state"] else eng.vazio()
    eng.motor(S)
    return S


def grava(S):
    db().execute("UPDATE users SET state=? WHERE id=?", (json.dumps(S, ensure_ascii=False), g.u["id"]))
    db().commit()


def saida(S):
    h = eng.hoje()
    itens = []
    for it in sorted(S["items"], key=lambda i: eng.prio(S, i, h)):
        itens.append(dict(it, iv=eng.intervalo(it), prova=eng.prova_dias(S, it, h),
                          status=eng.status(it), trilha=eng.TRILHAS[it["k"]][0]))
    return dict(hoje=h, max=eng.MAX_DIA, items=itens, exams=S["exams"],
                trilhas={k: [n, iv] for k, (n, iv) in eng.TRILHAS.items()})


@app.route("/")
@exige()
def home():
    return render_template("app.html")


@app.route("/api/estado")
@exige(api=True)
def api_estado():
    S = estado(g.u)
    grava(S)
    return jsonify(saida(S))


@app.route("/api/item", methods=["POST"])
@exige(api=True)
def api_item():
    j = request.get_json(silent=True) or {}
    t, d, k = str(j.get("t", "")).strip()[:120], str(j.get("d", "")).strip()[:60], j.get("k")
    s = eng.parse_data(str(j.get("s", "")))
    S = estado(g.u)
    if not (t and d and s and k in eng.TRILHAS):
        return jsonify(erro="Preencha título, disciplina, trilha e uma data válida."), 400
    if len(S["items"]) >= 500:
        return jsonify(erro="Limite de 500 conteúdos atingido."), 400
    eng.novo_item(S, t, d, k, s)
    grava(S)
    return jsonify(saida(S))


@app.route("/api/prova", methods=["POST"])
@exige(api=True)
def api_prova():
    j = request.get_json(silent=True) or {}
    d, s = str(j.get("d", "")).strip()[:60], eng.parse_data(str(j.get("s", "")))
    S = estado(g.u)
    if not (d and s) or len(S["exams"]) >= 100:
        return jsonify(erro="Informe disciplina e data válida."), 400
    eng.nova_prova(S, d, s)
    grava(S)
    return jsonify(saida(S))


@app.route("/api/prova/<int:pid>", methods=["DELETE"])
@exige(api=True)
def api_prova_del(pid):
    S = estado(g.u)
    S["exams"] = [e for e in S["exams"] if e["id"] != pid]
    eng.motor(S)
    grava(S)
    return jsonify(saida(S))


@app.route("/api/check", methods=["POST"])
@exige(api=True)
def api_check():
    j = request.get_json(silent=True) or {}
    S = estado(g.u)
    it = next((i for i in S["items"] if i["id"] == j.get("id")), None)
    if not it or it["due"] != eng.hoje() or j.get("nivel") not in ("easy", "effort", "hard"):
        return jsonify(erro="Item inválido para o Check de hoje."), 400
    eng.check(S, it["id"], j["nivel"])
    grava(S)
    return jsonify(saida(S))


# ============================ TEMPLATES ============================
CSS = """
:root{--bg:#f6f5f1;--sf:#fff;--tx:#1d1d1b;--mu:#6b6a64;--bd:#e0ded6;--ac:#2d6a4f;--acb:#d8f0e3;--rd:#b42318;--rdb:#fde7e4;--am:#8a5a00;--amb:#fdf0d2;--bl:#1d4e89;--blb:#dbe9f8}
@media(prefers-color-scheme:dark){:root{--bg:#151614;--sf:#1f201d;--tx:#ecebe6;--mu:#a09f97;--bd:#33342f;--ac:#7fd1a3;--acb:#1d3a2b;--rd:#ff9d90;--rdb:#4a1f1a;--am:#f1c35c;--amb:#43330e;--bl:#8fbdf0;--blb:#18304d}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--tx);font:17px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:1100px;margin:0 auto;padding:20px}h1{font-size:30px;margin:0 0 6px}h2{font-size:21px;margin:0 0 12px}
.mu{color:var(--mu);font-size:15px}.card{background:var(--sf);border:1px solid var(--bd);border-radius:12px;padding:16px;margin-bottom:16px}
.narrow{max-width:420px;margin:40px auto}
button,input,select{font:inherit;color:var(--tx);background:var(--sf);border:1px solid var(--bd);border-radius:8px;padding:10px 14px}
input,select{width:100%}button{cursor:pointer}button:hover{border-color:var(--ac)}.pri{background:var(--ac);color:var(--bg);border-color:var(--ac);font-weight:600}
label{display:block;margin:12px 0 4px;font-size:15px}.bar{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:10px 0 14px}
.bar input,.bar select{width:auto}nav{display:flex;gap:10px;align-items:center;flex-wrap:wrap;padding:12px 20px;border-bottom:1px solid var(--bd);background:var(--sf)}
nav b{flex:1;font-size:19px}nav a{color:var(--ac);text-decoration:none}nav form{margin:0}
.flash{background:var(--amb);color:var(--am);padding:10px 14px;border-radius:8px;margin-bottom:12px}
.tw{overflow-x:auto}table{width:100%;border-collapse:collapse;min-width:520px}th,td{text-align:left;padding:14px 8px;border-bottom:1px solid var(--bd);vertical-align:middle}
th{font-size:14px;color:var(--mu)}.b{display:inline-block;padding:3px 10px;border-radius:99px;font-size:14px;font-weight:600}
.ok{background:var(--acb);color:var(--ac)}.pe{background:var(--rdb);color:var(--rd)}.am{background:var(--amb);color:var(--am)}.bl{background:var(--blb);color:var(--bl)}.ne{background:var(--bd);color:var(--mu)}
.grid{display:grid;grid-template-columns:2fr 1fr;gap:16px}@media(max-width:760px){.grid{grid-template-columns:1fr}}
.pick td{background:var(--bg)}.pick button{margin:4px 8px 4px 0}.ex{display:flex;justify-content:space-between;gap:8px;padding:10px;border-radius:8px;margin-bottom:6px}
.ex.h{background:var(--rdb)}.ex.m{background:var(--amb)}.ex.n{background:var(--acb)}.days{display:flex;gap:6px;flex-wrap:wrap}.days button.on{border-color:var(--ac);background:var(--acb)}
dialog{background:var(--sf);color:var(--tx);border:1px solid var(--bd);border-radius:12px;max-width:400px;width:90%}.ad{text-align:center;margin:16px 0}
"""

BASE_T = """<!doctype html><html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="csrf" content="{{ csrf() }}">
<title>Revisão Espaçada</title><style>""" + CSS + """</style></head><body>
{% if user %}<nav><b>📚 Revisão Espaçada</b><span class="mu">{{ user.username }}</span>
{% if user.admin %}<a href="/admin">Admin</a>{% endif %}<a href="/">Início</a><a href="/conta">Conta</a>
<form method="post" action="/sair"><input type="hidden" name="csrf" value="{{ csrf() }}"><button>Sair</button></form></nav>{% endif %}
<main>{% for m in get_flashed_messages() %}<div class="flash">{{ m }}</div>{% endfor %}
{% block c %}{% endblock %}
{% if ads %}<div class="ad">{{ ads|safe }}</div>{% endif %}</main></body></html>"""

H = '<input type="hidden" name="csrf" value="{{ csrf() }}">'
LOGIN_T = """{% extends "base.html" %}{% block c %}<div class="card narrow"><h1>Entrar</h1>
<form method="post">""" + H + """<label>Usuário</label><input name="usuario" required autofocus autocomplete="username">
<label>Senha</label><input name="senha" type="password" required autocomplete="current-password">
<p><button class="pri">Entrar</button></p></form>
{% if modo != 'closed' %}<p class="mu">Não tem conta? <a href="/cadastro">Cadastre-se</a></p>{% endif %}</div>{% endblock %}"""

CAD_T = """{% extends "base.html" %}{% block c %}<div class="card narrow"><h1>Criar conta</h1>
<form method="post">""" + H + """<label>Usuário</label><input name="usuario" required autocomplete="username">
<label>Senha (mín. 8 caracteres)</label><input name="senha" type="password" minlength="8" required autocomplete="new-password">
{% if modo == 'code' %}<label>Código de convite</label><input name="codigo" required>{% endif %}
<p><button class="pri">Criar conta</button></p></form><p class="mu">Já tem conta? <a href="/login">Entrar</a></p></div>{% endblock %}"""

CONTA_T = """{% extends "base.html" %}{% block c %}<div class="card narrow" style="margin-top:0"><h2>Alterar senha</h2>
<form method="post">""" + H + """<input type="hidden" name="acao" value="senha"><label>Senha atual</label><input name="atual" type="password" required>
<label>Nova senha</label><input name="nova" type="password" minlength="8" required><p><button class="pri">Alterar</button></p></form></div>
<div class="card narrow" style="margin-top:0"><h2>Excluir minha conta</h2><p class="mu">Apaga a conta e todos os seus dados. Não dá para desfazer.</p>
<form method="post">""" + H + """<input type="hidden" name="acao" value="excluir"><label>Confirme com a senha atual</label><input name="atual" type="password" required>
<p><button>Excluir conta</button></p></form></div>{% endblock %}"""

ADMIN_T = """{% extends "base.html" %}{% block c %}<h1>Administração</h1>
<div class="card"><h2>Criar usuário</h2><form method="post" action="/admin/criar" class="bar">""" + H + """
<input name="usuario" placeholder="usuário" required><input name="senha" placeholder="senha (mín. 8)" required minlength="8">
<input name="expira" type="date" title="Acesso até (opcional)"><button class="pri">Criar</button></form>
<p class="mu">“Acesso até” é opcional: depois dessa data a pessoa não consegue mais entrar.</p></div>
<div class="card"><h2>Usuários ({{ us|length }})</h2><div class="tw"><table><tr><th>Usuário</th><th>Situação</th><th>Acesso até</th><th>Nova senha</th><th></th></tr>
{% for u in us %}<tr><td><b>{{ u.username }}</b>{% if u.admin %} <span class="b bl">admin</span>{% endif %}<br><span class="mu">desde {{ u.created }}</span></td>
<td>{% if not u.active %}<span class="b pe">Desativado</span>{% elif u.expires and u.expires < hoje %}<span class="b am">Expirado</span>{% else %}<span class="b ok">Ativo</span>{% endif %}
<form method="post" action="/admin/{{ u.id }}/ativo" style="margin-top:6px">""" + H + """<button>{{ 'Reativar' if not u.active else 'Desativar' }}</button></form></td>
<td><form method="post" action="/admin/{{ u.id }}/expira" class="bar" style="margin:0">""" + H + """<input name="expira" type="date" value="{{ u.expires or '' }}"><button>Salvar</button></form></td>
<td><form method="post" action="/admin/{{ u.id }}/senha" class="bar" style="margin:0">""" + H + """<input name="senha" minlength="8" placeholder="nova senha"><button>Trocar</button></form></td>
<td><form method="post" action="/admin/{{ u.id }}/excluir">""" + H + """<button>Excluir</button></form></td></tr>{% endfor %}</table></div></div>{% endblock %}"""

APP_T = """{% extends "base.html" %}{% block c %}
<div class="mu" id="hoje"></div>
<div class="bar"><button data-a="prev">◀</button><input type="date" id="vd"><button data-a="next">▶</button><button data-a="today">Hoje</button>
<button data-a="newItem" class="pri">+ Conteúdo</button><button data-a="newExam">+ Prova</button></div>
<div class="grid"><div><div class="card"><h2 id="tt"></h2><div class="tw" id="tb"></div></div>
<div class="card"><h2>Próximos 10 dias</h2><div class="days" id="fut"></div></div></div>
<div><div class="card"><h2>Provas</h2><div id="exs"></div></div></div></div>
<dialog id="dI"><form method="dialog" id="fI"><h2>Novo conteúdo</h2><label>Título</label><input name="t" required maxlength="120">
<label>Disciplina</label><input name="d" required maxlength="60"><label>Trilha</label><select name="k"></select>
<label>Estudado em</label><input type="date" name="s" required><p><button class="pri" value="ok">Salvar</button> <button value="x" formnovalidate>Cancelar</button></p></form></dialog>
<dialog id="dE"><form method="dialog" id="fE"><h2>Nova prova</h2><label>Disciplina / título</label><input name="d" required maxlength="60">
<label>Data</label><input type="date" name="s" required><p><button class="pri" value="ok">Salvar</button> <button value="x" formnovalidate>Cancelar</button></p></form></dialog>
<script>
const $=s=>document.querySelector(s),TK=document.querySelector('meta[name=csrf]').content;
const esc=s=>String(s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const P=s=>new Date(s+'T12:00:00'),add=(s,n)=>{const d=P(s);d.setDate(d.getDate()+n);return d.toLocaleDateString('sv')};
const fmt=s=>P(s).toLocaleDateString('pt-BR',{weekday:'short',day:'2-digit',month:'short'}),diff=(a,b)=>Math.round((P(a)-P(b))/864e5);
let E,view,picking=null;
async function api(m,u,b){const r=await fetch(u,{method:m,headers:{'Content-Type':'application/json','X-CSRF':TK},body:b?JSON.stringify(b):undefined});
 if(r.status===401){location='/login';return}
 const j=await r.json().catch(()=>({}));if(!r.ok){alert(j.erro||'Erro');return}E=j;view=view||E.hoje;render()}
const St={'Pendente':'pe','Travei':'am','Realocado':'bl','Em dia':'ne'};
function render(){const h=E.hoje,M=E.max;$('#hoje').textContent='Hoje: '+fmt(h)+' · até '+M+' conteúdos por dia';$('#vd').value=view;
 const L=E.items.filter(i=>i.due===view),isH=view===h;
 $('#tt').textContent=fmt(view)+(isH?' · hoje':'')+'  ('+L.length+'/'+M+')';
 const feitos=E.items.filter(i=>i.done===view);
 let rows=L.map(it=>`<tr><td><b>${esc(it.t)}</b><br><span class="mu">${esc(it.d)} · trilha ${esc(it.trilha)}</span></td><td>Dia ${it.iv}</td><td>${it.ok}✓</td>
 <td><span class="b ${St[it.status]}">${it.status}</span></td><td>${it.prova===9999?'—':`<span class="b ${it.prova<=3?'pe':it.prova<=7?'am':'ok'}">prova em ${it.prova}d</span>`}</td>
 <td>${isH?`<button class="pri" data-a="pick" data-id="${it.id}">Check</button>`:''}</td></tr>`+
 (picking===it.id?`<tr class="pick"><td colspan="6">Como foi a retenção? <button data-a="r" data-r="easy" data-id="${it.id}">😀 Fácil</button><button data-a="r" data-r="effort" data-id="${it.id}">😅 Com esforço</button><button data-a="r" data-r="hard" data-id="${it.id}">😵 Travei / Errei</button><button data-a="r" data-r="easy" data-id="${it.id}">pular</button></td></tr>`:'')).join('');
 $('#tb').innerHTML=(L.length?`<table><tr><th>Conteúdo</th><th>Estágio</th><th>Acertos</th><th>Status</th><th>Prova</th><th></th></tr>${rows}</table>`
  :E.items.length?'<p class="mu">Nada para revisar neste dia. 🎉</p>':'<p>Nenhum conteúdo ainda. Clique em <b>+ Conteúdo</b> para registrar o que você estudou; a primeira revisão aparece no dia seguinte.</p>')
  +(feitos.length?`<p class="mu">Concluídos: ${feitos.map(i=>esc(i.t)+' ('+{easy:'fácil',effort:'esforço',hard:'travei'}[i.last]+')').join(', ')}</p>`:'');
 let f='';for(let i=0;i<10;i++){const d=add(h,i),n=E.items.filter(x=>x.due===d).length;f+=`<button data-a="go" data-d="${d}" class="${d===view?'on':''}">${fmt(d)}<br><b>${n}/${M}</b></button>`}
 $('#fut').innerHTML=f;
 $('#exs').innerHTML=[...E.exams].sort((a,b)=>a.s.localeCompare(b.s)).map(e=>{const n=diff(e.s,h),c=n<0?'n':n<=3?'h':n<=7?'m':'n';
  return `<div class="ex ${c}"><span><b>${esc(e.d)}</b><br><span class="mu">${fmt(e.s)}</span></span><span>${n<0?'passou':n+'d'} <button data-a="delEx" data-id="${e.id}">✕</button></span></div>`}).join('')||'<p class="mu">Sem provas.</p>'}
document.addEventListener('click',e=>{const b=e.target.closest('[data-a]');if(!b)return;const a=b.dataset.a,id=+b.dataset.id;
 if(a==='prev')view=add(view,-1);else if(a==='next')view=add(view,1);else if(a==='today')view=E.hoje;else if(a==='go')view=b.dataset.d;
 else if(a==='pick')picking=picking===id?null:id;
 else if(a==='r'){picking=null;return api('POST','/api/check',{id,nivel:b.dataset.r})}
 else if(a==='delEx')return api('DELETE','/api/prova/'+id);
 else if(a==='newItem'){$('#fI').k.innerHTML=Object.entries(E.trilhas).map(([k,v])=>`<option value="${k}">${esc(v[0])} (${v[1].join('/')})</option>`).join('');$('#fI').s.value=E.hoje;$('#dI').showModal();}
 else if(a==='newExam'){$('#fE').s.value=add(E.hoje,7);$('#dE').showModal();}
 render()});
$('#vd').onchange=e=>{view=e.target.value||view;render()};
$('#dI').addEventListener('close',()=>{if($('#dI').returnValue!=='ok')return;const f=$('#fI');api('POST','/api/item',{t:f.t.value,d:f.d.value,k:f.k.value,s:f.s.value});f.reset()});
$('#dE').addEventListener('close',()=>{if($('#dE').returnValue!=='ok')return;const f=$('#fE');api('POST','/api/prova',{d:f.d.value,s:f.s.value});f.reset()});
api('GET','/api/estado');
</script>{% endblock %}"""

app.jinja_loader = DictLoader({"base.html": BASE_T, "login.html": LOGIN_T, "cadastro.html": CAD_T,
                               "conta.html": CONTA_T, "admin.html": ADMIN_T, "app.html": APP_T})
init()

if __name__ == "__main__":
    app.run(debug=False, port=5000)
