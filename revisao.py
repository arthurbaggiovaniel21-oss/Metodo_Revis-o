#!/usr/bin/env python3
"""Revisão Espaçada: tabela diária (máx. 7), retenção após o Check,
pendências determinísticas, realocação e calendário de provas.

Uso:   python revisao.py            (abre a janela)
       python revisao.py --hoje 2026-12-20   (simula outra data, para testes)
Dados: salvos em revisao_dados.json, na mesma pasta do script.
Requer Python 3.8+ com tkinter (já vem com o Python no Windows/macOS).
"""
import argparse
import json
from datetime import date, timedelta
from pathlib import Path

try:
    import tkinter as tk
    from tkinter import ttk, messagebox
    from tkinter import font as tkfont
except ImportError:  # permite usar/testar o motor sem interface
    tk = None

# ============================ CONFIGURAÇÃO ============================
MAX_DIA = 7
# Trilhas: intervalos (dias desde o estudo) de cada estágio
TRILHAS = {
    "A": ("Padrão", [1, 2, 4, 7, 14, 30]),
    "B": ("Estendida", [1, 4, 7, 14, 30, 60, 90]),
}
# Pendência: (mín, máx) de dias a partir de hoje, por intervalo do estágio.
# Intervalos >= 30 usam a linha 30.
PEND = {1: (0, 0), 2: (0, 0), 4: (0, 1), 7: (0, 2), 14: (1, 5), 30: (1, 10)}
ARQUIVO = Path(__file__).with_name("revisao_dados.json")
DIAS = ["seg", "ter", "qua", "qui", "sex", "sáb", "dom"]
HOJE_FIXO = None  # preenchido por --hoje

# ============================== DATAS ================================
def hoje():
    return HOJE_FIXO or date.today().isoformat()

def add(s, n):
    return (date.fromisoformat(s) + timedelta(days=n)).isoformat()

def diff(a, b):
    return (date.fromisoformat(a) - date.fromisoformat(b)).days

def fmt(s):
    d = date.fromisoformat(s)
    return f"{DIAS[d.weekday()]}, {d:%d/%m}"

def parse_data(txt):
    """Aceita AAAA-MM-DD ou DD/MM/AAAA; devolve ISO ou None."""
    try:
        if "/" in txt:
            d, m, a = txt.split("/")
            return date(int(a), int(m), int(d)).isoformat()
        return date.fromisoformat(txt).isoformat()
    except ValueError:
        return None

# ============================== MOTOR ================================
def vazio():
    return {"next": 1, "items": [], "exams": []}

def intervalo(it):
    return TRILHAS[it["k"]][1][it["st"]]

def prova_dias(S, it, h):
    ds = [diff(e["s"], h) for e in S["exams"]
          if e["d"].lower() == it["d"].lower() and e["s"] >= h]
    return min(ds) if ds else 9999

def prio(S, it, h):
    """Menor = mais prioritário. Tier 0: início da trilha, pendente ou 'Travei'.
    Depois: menos revisões ok (menos estável) > prova mais próxima > id."""
    tier = 0 if (it["last"] == "hard" or it["pend"] or it["st"] <= 1) else 1
    return (tier, it["ok"], prova_dias(S, it, h), it["id"])

def regra_pend(iv):
    return PEND[30 if iv >= 30 else iv]

def recalc_pend(S):
    """Item com due < hoje vira Pendente; nova data determinística:
    hoje + clamp(mín + atraso - 1, mín, máx), com [mín, máx] vindo de PEND."""
    h = hoje()
    for it in S["items"]:
        if it["due"] < h:
            it["orig"] = it["orig"] or it["due"]
            it["pend"] = True
            atraso = diff(h, it["orig"])
            mn, mx = regra_pend(intervalo(it))
            it["due"] = add(h, max(mn, min(mx, mn + atraso - 1)))

def realoca(S):
    """Percorre os dias em ordem; mantém os MAX_DIA mais prioritários e
    empurra o excedente para o próximo dia com vaga."""
    h = hoje()
    por_dia, ultimo = {}, h
    for it in S["items"]:
        por_dia.setdefault(it["due"], []).append(it)
        ultimo = max(ultimo, it["due"])
    pool, d, limite = [], h, add(ultimo, 90)
    while d <= limite and (pool or d <= ultimo):
        pool += por_dia.get(d, [])
        pool.sort(key=lambda it: prio(S, it, h))
        for it in pool[:MAX_DIA]:
            if it["due"] != d:
                it["mv"], it["due"] = it["due"], d
        pool = pool[MAX_DIA:]
        d = add(d, 1)

def motor(S):
    recalc_pend(S)
    realoca(S)
    salvar(S)

def check(S, item_id, nivel):
    """nivel: 'easy' | 'effort' | 'hard'"""
    it = next(x for x in S["items"] if x["id"] == item_id)
    h = hoje()
    iv = TRILHAS[it["k"]][1]
    ult = len(iv) - 1
    salto = iv[it["st"] + 1] - iv[it["st"]] if it["st"] < ult else iv[ult] - iv[ult - 1]
    if nivel == "hard":
        it["st"] = max(0, it["st"] - 1)
        it["due"] = add(h, 2 if it["hs"] >= 1 else 1)
        it["hs"] += 1
        it["ok"] //= 2
    else:
        it["hs"] = 0
        it["ok"] += 1
        it["st"] = min(ult, it["st"] + 1)
        it["due"] = add(h, max(1, salto // 2) if nivel == "effort" else salto)
    it.update(last=nivel, pend=False, orig=None, mv=None, done=h)
    motor(S)

def novo_item(S, titulo, disc, trilha, estudado):
    S["items"].append({"id": S["next"], "t": titulo, "d": disc, "k": trilha,
                       "st": 0, "due": add(estudado, 1), "ok": 0, "pend": False,
                       "orig": None, "last": None, "hs": 0, "done": None, "mv": None})
    S["next"] += 1
    motor(S)

def nova_prova(S, disc, data):
    S["exams"].append({"id": S["next"], "d": disc, "s": data})
    S["next"] += 1
    motor(S)

def exemplo():
    """Dados de teste: >7 itens no mesmo dia, pendências, 'Travei' e provas."""
    h, S = hoje(), vazio()
    base = [  # (título, disciplina, trilha, estágio, due±dias, ok, last, hs)
        ("Limites e continuidade", "Matemática", "A", 0, 0, 0, None, 0),
        ("Funções do 2º grau", "Matemática", "A", 1, 0, 1, None, 0),
        ("Derivadas: regras", "Matemática", "A", 3, 0, 3, None, 0),
        ("Mitose e meiose", "Biologia", "A", 2, 0, 2, None, 0),
        ("Genética mendeliana", "Biologia", "B", 4, 0, 4, None, 0),
        ("Revolução Francesa", "História", "B", 3, 0, 3, None, 0),
        ("Era Vargas", "História", "A", 4, 0, 4, None, 0),
        ("Leis de Newton", "Física", "A", 5, 0, 5, None, 0),
        ("Termodinâmica", "Física", "B", 5, 0, 6, None, 0),
        ("Equilíbrio químico", "Química", "A", 2, 0, 1, "hard", 1),
        ("Estequiometria", "Química", "A", 1, 0, 0, "hard", 1),
        ("Probabilidade", "Matemática", "A", 2, -1, 2, None, 0),
        ("Ecologia", "Biologia", "A", 3, -3, 3, None, 0),
        ("Imperialismo", "História", "B", 4, -6, 4, None, 0),
        ("Óptica", "Física", "A", 4, -8, 4, None, 0),
        ("Química orgânica", "Química", "B", 5, -10, 5, None, 0),
        ("Trigonometria", "Matemática", "B", 2, 1, 2, None, 0),
        ("Citologia", "Biologia", "A", 1, 2, 1, None, 0),
        ("Cinemática", "Física", "A", 3, 4, 3, None, 0),
    ]
    for t, d, k, st, off, ok, last, hs in base:
        S["items"].append({"id": S["next"], "t": t, "d": d, "k": k, "st": st,
                           "due": add(h, off), "ok": ok, "pend": False, "orig": None,
                           "last": last, "hs": hs, "done": None, "mv": None})
        S["next"] += 1
    for d, n in (("Matemática", 2), ("Biologia", 6), ("História", 20)):
        nova_prova(S, d, add(h, n))
    return S

def salvar(S):
    try:
        ARQUIVO.write_text(json.dumps(S, ensure_ascii=False, indent=1), "utf-8")
    except OSError:
        pass

def carregar():
    try:
        return json.loads(ARQUIVO.read_text("utf-8"))
    except (OSError, ValueError):
        return vazio()

def status(it):
    if it["pend"]:
        return "Pendente"
    if it["last"] == "hard":
        return "Travei"
    return "Realocado" if it["mv"] else "Em dia"

# ============================ INTERFACE ==============================
class App:
    def __init__(self):
        self.S = carregar()
        motor(self.S)
        self.view = hoje()
        r = self.root = tk.Tk()
        r.title("Revisão Espaçada")
        r.geometry("1180x700")
        for nome in ("TkDefaultFont", "TkTextFont", "TkMenuFont"):
            tkfont.nametofont(nome).configure(size=13)
        st = ttk.Style()
        st.configure("Treeview", rowheight=36, font=(None, 13))
        st.configure("Treeview.Heading", font=(None, 12, "bold"))
        st.configure("TButton", padding=6)
        self.armado = False
        self._montar()
        self.render()

    def _montar(self):
        r = self.root
        top = ttk.Frame(r, padding=10)
        top.pack(fill="x")
        self.lbl_hoje = ttk.Label(top, font=(None, 18, "bold"))
        self.lbl_hoje.pack(side="left")
        bar = ttk.Frame(r, padding=(10, 0))
        bar.pack(fill="x")
        for txt, cmd in (("◀", lambda: self.ir(-1)), ("▶", lambda: self.ir(1)),
                         ("Hoje", self.ir_hoje), ("+ Conteúdo", self.dlg_item),
                         ("+ Prova", self.dlg_prova), ("Carregar exemplo", self.demo)):
            ttk.Button(bar, text=txt, command=cmd).pack(side="left", padx=3, pady=4)
        self.btn_limpar = ttk.Button(bar, text="Limpar tudo", command=self.limpar)
        self.btn_limpar.pack(side="right")

        corpo = ttk.Frame(r, padding=10)
        corpo.pack(fill="both", expand=True)
        esq = ttk.Frame(corpo)
        esq.pack(side="left", fill="both", expand=True)
        self.lbl_dia = ttk.Label(esq, font=(None, 15, "bold"))
        self.lbl_dia.pack(anchor="w", pady=(0, 6))
        cols = ("t", "d", "est", "ok", "sts", "prova")
        self.tree = ttk.Treeview(esq, columns=cols, show="headings", height=8, selectmode="browse")
        for c, n, w in (("t", "Conteúdo", 260), ("d", "Disciplina", 120), ("est", "Estágio", 80),
                        ("ok", "Acertos", 70), ("sts", "Status", 100), ("prova", "Prova", 110)):
            self.tree.heading(c, text=n)
            self.tree.column(c, width=w, anchor="w")
        self.tree.pack(fill="both", expand=True)
        self.tree.tag_configure("pend", background="#fde7e4", foreground="#7a1a10")
        self.tree.tag_configure("hard", background="#fdf0d2", foreground="#6b4500")
        self.tree.tag_configure("mv", background="#dbe9f8", foreground="#12365f")
        self.tree.bind("<Double-1>", lambda e: self.dlg_check())
        self.btn_check = ttk.Button(esq, text="✔ Check no item selecionado", command=self.dlg_check)
        self.btn_check.pack(anchor="w", pady=8)
        self.lbl_feitos = ttk.Label(esq, wraplength=700, foreground="#666")
        self.lbl_feitos.pack(anchor="w")
        ttk.Label(esq, text="Próximos 10 dias", font=(None, 15, "bold")).pack(anchor="w", pady=(12, 4))
        self.fut = ttk.Frame(esq)
        self.fut.pack(anchor="w")

        dir_ = ttk.Frame(corpo, padding=(14, 0, 0, 0))
        dir_.pack(side="right", fill="y")
        ttk.Label(dir_, text="Provas", font=(None, 15, "bold")).pack(anchor="w")
        self.ex = ttk.Treeview(dir_, columns=("d", "s", "n"), show="headings", height=8, selectmode="browse")
        for c, n, w in (("d", "Disciplina", 110), ("s", "Data", 90), ("n", "Faltam", 70)):
            self.ex.heading(c, text=n)
            self.ex.column(c, width=w)
        self.ex.tag_configure("h", background="#fde7e4", foreground="#7a1a10")
        self.ex.tag_configure("m", background="#fdf0d2", foreground="#6b4500")
        self.ex.tag_configure("n", background="#d8f0e3", foreground="#1d4a35")
        self.ex.pack(fill="x", pady=6)
        ttk.Button(dir_, text="Remover prova selecionada", command=self.del_prova).pack(anchor="w")

    # ---------- renderização ----------
    def render(self):
        h = hoje()
        self.lbl_hoje.config(text=f"📚 Hoje: {fmt(h)} · até {MAX_DIA} conteúdos por dia")
        lista = sorted((i for i in self.S["items"] if i["due"] == self.view),
                       key=lambda i: prio(self.S, i, h))
        self.lbl_dia.config(text=f"{fmt(self.view)}{' · hoje' if self.view == h else ''}   ({len(lista)}/{MAX_DIA})")
        self.tree.delete(*self.tree.get_children())
        for it in lista:
            n = prova_dias(self.S, it, h)
            sts = status(it)
            tag = "pend" if it["pend"] else "hard" if it["last"] == "hard" else "mv" if it["mv"] else ""
            self.tree.insert("", "end", iid=str(it["id"]), tags=(tag,), values=(
                it["t"], it["d"], f"Dia {intervalo(it)}", f"{it['ok']}✓", sts,
                "—" if n == 9999 else f"em {n}d"))
        self.btn_check.state(["!disabled"] if self.view == h else ["disabled"])
        nomes = {"easy": "fácil", "effort": "esforço", "hard": "travei"}
        feitos = [f"{i['t']} ({nomes[i['last']]})" for i in self.S["items"] if i["done"] == self.view]
        if feitos:
            self.lbl_feitos.config(text="Concluídos: " + ", ".join(feitos))
        elif not self.S["items"]:
            self.lbl_feitos.config(text="Nenhum conteúdo ainda. Clique em “+ Conteúdo” para registrar "
                                        "o que você estudou; a primeira revisão aparece no dia seguinte.")
        else:
            self.lbl_feitos.config(text="")
        for w in self.fut.winfo_children():
            w.destroy()
        for k in range(10):
            d = add(h, k)
            n = sum(1 for i in self.S["items"] if i["due"] == d)
            ttk.Button(self.fut, text=f"{date.fromisoformat(d):%d/%m}\n{n}/{MAX_DIA}", width=7,
                       command=lambda d=d: self.ir_data(d)).grid(row=0, column=k, padx=2)
        self.ex.delete(*self.ex.get_children())
        for e in sorted(self.S["exams"], key=lambda e: e["s"]):
            n = diff(e["s"], h)
            tag = "n" if n < 0 or n > 7 else "h" if n <= 3 else "m"
            self.ex.insert("", "end", iid=str(e["id"]), tags=(tag,), values=(
                e["d"], f"{date.fromisoformat(e['s']):%d/%m}", "passou" if n < 0 else f"{n}d"))
        self.btn_limpar.config(text="Confirmar: apagar tudo" if self.armado else "Limpar tudo")

    # ---------- navegação ----------
    def ir(self, n):
        self.view = add(self.view, n); self.armado = False; self.render()

    def ir_hoje(self):
        self.ir_data(hoje())

    def ir_data(self, d):
        self.view = d; self.armado = False; self.render()

    # ---------- diálogos ----------
    def form(self, titulo, campos):
        w = tk.Toplevel(self.root)
        w.title(titulo); w.transient(self.root); w.grab_set()
        vs = {}
        for i, (k, rot, pad, op) in enumerate(campos):
            ttk.Label(w, text=rot).grid(row=i, column=0, sticky="w", padx=12, pady=7)
            vs[k] = tk.StringVar(value=pad)
            (ttk.Combobox(w, textvariable=vs[k], values=op, state="readonly", width=30) if op
             else ttk.Entry(w, textvariable=vs[k], width=32)).grid(row=i, column=1, padx=12, pady=7)
        res = {}

        def ok():
            d = {k: v.get().strip() for k, v in vs.items()}
            if not all(d.values()):
                return messagebox.showwarning("Atenção", "Preencha todos os campos.", parent=w)
            for k in ("s",):
                if k in d:
                    d[k] = parse_data(d[k])
                    if not d[k]:
                        return messagebox.showwarning("Data inválida", "Use AAAA-MM-DD ou DD/MM/AAAA.", parent=w)
            res.update(d); w.destroy()
        b = ttk.Frame(w); b.grid(row=len(campos), column=0, columnspan=2, pady=10)
        ttk.Button(b, text="Salvar", command=ok).pack(side="left", padx=6)
        ttk.Button(b, text="Cancelar", command=w.destroy).pack(side="left", padx=6)
        self.root.wait_window(w)
        return res or None

    def dlg_item(self):
        ops = [f"{k} - {n} ({'/'.join(map(str, iv))})" for k, (n, iv) in TRILHAS.items()]
        r = self.form("Novo conteúdo", [("t", "Título", "", None), ("d", "Disciplina", "", None),
                                         ("k", "Trilha", ops[0], ops), ("s", "Estudado em", hoje(), None)])
        if r:
            novo_item(self.S, r["t"], r["d"], r["k"][0], r["s"]); self.render()

    def dlg_prova(self):
        r = self.form("Nova prova", [("d", "Disciplina / título", "", None), ("s", "Data", add(hoje(), 7), None)])
        if r:
            nova_prova(self.S, r["d"], r["s"]); self.render()

    def dlg_check(self):
        sel = self.tree.selection()
        if not sel or self.view != hoje():
            return messagebox.showinfo("Check", "Selecione um item da tabela de hoje.")
        iid = int(sel[0])
        w = tk.Toplevel(self.root)
        w.title("Retenção"); w.transient(self.root); w.grab_set()
        ttk.Label(w, text="Como foi a retenção?", font=(None, 15, "bold")).pack(padx=20, pady=12)

        def pick(n):
            w.destroy(); check(self.S, iid, n); self.render()
        for txt, n in (("😀 Fácil", "easy"), ("😅 Com esforço", "effort"), ("😵 Travei / Errei", "hard")):
            ttk.Button(w, text=txt, command=lambda n=n: pick(n)).pack(fill="x", padx=20, pady=4)
        ttk.Button(w, text="Pular (conta como Fácil)", command=lambda: pick("easy")).pack(fill="x", padx=20, pady=(4, 16))

    def del_prova(self):
        sel = self.ex.selection()
        if sel:
            self.S["exams"] = [e for e in self.S["exams"] if e["id"] != int(sel[0])]
            motor(self.S); self.render()

    def demo(self):
        self.S = exemplo(); motor(self.S); self.view = hoje(); self.render()

    def limpar(self):
        if self.armado:
            self.S = vazio(); self.armado = False; motor(self.S); self.view = hoje()
        else:
            self.armado = True
        self.render()


def main():
    global HOJE_FIXO
    ap = argparse.ArgumentParser(description="Revisão Espaçada")
    ap.add_argument("--hoje", help="simula a data de hoje (AAAA-MM-DD)")
    a = ap.parse_args()
    if a.hoje:
        HOJE_FIXO = parse_data(a.hoje)
    if tk is None:
        raise SystemExit("tkinter não está instalado neste Python.")
    App().root.mainloop()


if __name__ == "__main__":
    main()
