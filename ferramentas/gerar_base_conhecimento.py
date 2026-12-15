#!/usr/bin/env python3
"""
Gera a BASE DE CONHECIMENTO dos relatórios da Ouvidoria da ANTAQ.

Lê o deck.js de cada relatório, abre cada slide num navegador sem tela
(com animações desligadas) e grava o conteúdo em formatos simples, que
qualquer agente de IA (Copilot, Gemini Notebook etc.) consegue ler:

  base-conhecimento/index.html          sumário + mapa de temas por período
  base-conhecimento/<relatorio>.html    um relatório inteiro em HTML puro (sem JS)
  base-conhecimento/ouvidoria-2026.md   tudo num arquivo só, em Markdown
  base-conhecimento/ouvidoria-2026.json tudo estruturado (slides, gráficos, enquetes)

Uso (na raiz do repositório):
  pip install playwright beautifulsoup4 && python -m playwright install chromium
  python ferramentas/gerar_base_conhecimento.py

Roda sozinho no deploy (.github/workflows/static.yml). Se a conferência
achar problema, a base NÃO é regravada e a versão anterior continua no ar.

Nada é inventado: o texto sai do HTML dos slides e os números dos gráficos
saem da configuração do Chart.js de cada slide. O script confere se todo
número do HTML estático aparece na saída e para com erro se faltar algum.
"""
from __future__ import annotations

import datetime as dt
import html
import http.server
import json
import re
import sys
import threading
import unicodedata
from functools import partial
from pathlib import Path

from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

RAIZ = Path(__file__).resolve().parent.parent
SAIDA = RAIZ / "base-conhecimento"
SITE = "https://antaq.github.io/relatorios-ouvidoria"

# Ordem e período de cada relatório. Relatório novo = uma linha aqui.
RELATORIOS = [
    {"pasta": "trimestral-1t-2026", "nome": "Relatório do 1º Trimestre de 2026",
     "periodo": "1º trimestre de 2026 (janeiro a março)", "tipo": "trimestral"},
    {"pasta": "semestral-2026", "nome": "Relatório do 1º Semestre de 2026",
     "periodo": "1º semestre de 2026 (janeiro a junho)", "tipo": "semestral"},
    {"pasta": "trimestral-3t-2026", "nome": "Relatório do 3º Trimestre de 2026",
     "periodo": "3º trimestre de 2026 (julho a setembro)", "tipo": "trimestral"},
    {"pasta": "anual-enquetes-2026", "nome": "Relatório Anual de Enquetes do Conselho de Usuários 2026",
     "periodo": "2ª rodada de enquetes, 07/04/2026 a 27/04/2026", "tipo": "enquetes"},
]

# Chart.js falso: não desenha nada, só guarda labels e dados de cada gráfico.
CHART_STUB = r"""
(function () {
  function auto() { return new Proxy({}, { get(t, k) { if (!(k in t)) t[k] = auto(); return t[k]; }, set(t, k, v) { t[k] = v; return true; } }); }
  window.__graficos = [];
  function Chart(el, cfg) {
    var c = typeof el === 'string' ? document.getElementById(el) : (el && el.canvas) || el;
    this.canvas = c; this.config = cfg || {}; this.data = (cfg && cfg.data) || {}; this.options = (cfg && cfg.options) || {};
    window.__graficos.push(this);
  }
  Chart.prototype.update = function () {};
  Chart.prototype.destroy = function () {};
  Chart.prototype.resize = function () {};
  Chart.prototype.getDatasetMeta = function () { return { data: [] }; };
  Chart.register = function () {};
  Chart.defaults = auto();
  Chart.getChart = function () { return null; };
  window.Chart = Chart;
})();
"""

# Roda dentro do slide: marca dados pendentes e devolve texto + gráficos.
EXTRAIR_JS = r"""
() => {
  document.querySelectorAll('.todo-dado').forEach(el => {
    el.insertAdjacentText('afterbegin', '[DADO PENDENTE: ');
    el.insertAdjacentText('beforeend', ']');
  });
  const PULAR = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE', 'CANVAS', 'SVG']);
  const BLOCO = /^(P|DIV|SECTION|ARTICLE|HEADER|FOOTER|MAIN|ASIDE|LI|UL|OL|TR|TABLE|THEAD|TBODY|H[1-6]|FIGURE|FIGCAPTION|BLOCKQUOTE|DT|DD|DL|NAV|BUTTON)$/;
  const partes = [];
  function anda(n) {
    if (n.nodeType === 3) { partes.push(n.textContent.replace(/\s+/g, ' ')); return; }
    if (n.nodeType !== 1 || PULAR.has(n.tagName.toUpperCase())) return;
    if (n.tagName === 'BR') { partes.push(' '); return; }
    if (n.matches('.skip-link, [class*="skip"], .a11y-chart-table')) return;
    const bloco = BLOCO.test(n.tagName.toUpperCase());
    const cel = /^(TD|TH)$/.test(n.tagName);
    if (bloco) partes.push('\n');
    if (!bloco && !cel) partes.push(' ');
    if (/^H[1-6]$/.test(n.tagName)) partes.push('#'.repeat(+n.tagName[1] + 2) + ' ');
    if (n.tagName === 'LI') partes.push('- ');
    for (const f of n.childNodes) anda(f);
    if (cel) partes.push(' | ');
    else if (!bloco) partes.push(' ');   // separa rótulo e número que o CSS punha lado a lado
    if (bloco) partes.push('\n');
  }
  anda(document.body);
  const linhas = [], removidas = [];
  for (let l of partes.join('').split('\n')) {
    l = l.replace(/\s+/g, ' ').trim();
    l = l.replace(/\s+([,.;:%)])/g, '$1').replace(/([(])\s+/g, '$1');
    if (!l || /^#+$/.test(l) || l === '-') continue;
    if (/^CAP[IÍ]TULO \d+$/i.test(l) ||                                          // selo de capítulo
        /^Relat[oó]rio .*(Ag[eê]ncia Nacional de Transportes|– Ouvidoria – ANTAQ)/.test(l)) { removidas.push(l); continue; }  // rodapé
    if (linhas[linhas.length - 1] === l) continue;
    linhas.push(l);
  }
  const graficos = (window.__graficos || []).map((g, i) => {
    const c = g.canvas;
    let titulo = c && (c.getAttribute('aria-label') || c.getAttribute('title'));
    if (!titulo && c) {
      let p = c.parentElement;
      for (let k = 0; p && k < 4 && !titulo; k++, p = p.parentElement) {
        const h = p.querySelector('h1,h2,h3,h4,.titulo,.card-title,.chart-title');
        if (h) titulo = h.textContent.replace(/\s+/g, ' ').trim();
      }
    }
    const d = g.data || {};
    return {
      titulo: titulo || ('Gráfico ' + (i + 1)),
      tipo: (g.config && g.config.type) || '',
      rotulos: Array.isArray(d.labels) ? d.labels.map(x => Array.isArray(x) ? x.join(' ') : String(x)) : [],
      series: (d.datasets || []).map(s => ({ nome: s.label || '', valores: Array.isArray(s.data) ? s.data.map(v => (v && typeof v === 'object') ? (v.y ?? v.v ?? JSON.stringify(v)) : v) : [] })),
    };
  }).filter(g => g.series.some(s => s.valores.length));
  return { titulo: document.title || '', linhas, graficos, removidas };
}
"""

LER_DECK_JS = r"""
() => {
  const R = window.RELATORIO || {};
  const out = { meta: R.meta || {}, blocos: (R.blocos || []).map(b => ({ bloco: b.block, curto: b.short, arquivos: (b.files || []).map(f => typeof f === 'string' ? f : f.file).filter(Boolean) })) };
  if (typeof ENQUETES !== 'undefined') {
    const media = typeof mediaNotas === 'function' ? mediaNotas : (n => { const t = n.reduce((a, b) => a + b, 0); return t ? n.reduce((a, b, i) => a + b * (i + 1), 0) / t : null; });
    const sup = typeof SUPERINTENDENCIAS !== 'undefined' ? SUPERINTENDENCIAS : {};
    out.enquetes = {
      periodo: typeof PERIODO_ENQUETES !== 'undefined' ? PERIODO_ENQUETES : null,
      rodadas: typeof RODADAS !== 'undefined' ? RODADAS : null,
      superintendencias: sup,
      carta_historico: typeof CARTA_HISTORICO !== 'undefined' ? CARTA_HISTORICO : null,
      escala: typeof ESCALA_NOTAS !== 'undefined' ? ESCALA_NOTAS : ['Nota 1', 'Nota 2', 'Nota 3', 'Nota 4', 'Nota 5'],
      itens: ENQUETES.map(e => Object.assign({}, e, {
        superintendencia: (sup[e.sup] || {}).nome || e.sup,
        media_atendimento: e.q3 ? media(e.q3) : null,
        media_tempo: e.q4 ? media(e.q4) : null,
        analise_atendimento: (typeof textoAnalise === 'function' && e.q3) ? String(textoAnalise(e, 3) || '') : '',
        analise_tempo: (typeof textoAnalise === 'function' && e.q4) ? String(textoAnalise(e, 4) || '') : '',
      })),
    };
  }
  return out;
}
"""


# ----------------------------------------------------------------- utilidades
def chave_tema(titulo: str) -> str:
    """'Manifestações Recebidas - Relatório Semestral ...' -> 'manifestacoes recebidas'"""
    t = re.split(r"\s+[—–-]\s+(Relat[óo]rio|Ouvidoria ANTAQ|ANTAQ)\b", titulo)[0]
    t = unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode().lower()
    t = re.sub(r"\b(semestres|trimestres)\b", "periodos", t)
    t = re.sub(r"\b(semestre|trimestre)\b", "periodo", t)
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def titulo_limpo(titulo: str) -> str:
    return re.split(r"\s+[—–-]\s+(Relat[óo]rio|Ouvidoria ANTAQ|ANTAQ)\b", titulo)[0].strip() or titulo


def numeros_estaticos(caminho: Path) -> set[str]:
    """Números visíveis no HTML sem JavaScript (para conferir a extração)."""
    sopa = BeautifulSoup(caminho.read_text(encoding="utf-8"), "lxml")
    for t in sopa(["script", "style", "noscript", "template", "title"]):
        t.decompose()
    texto = sopa.get_text(" ")
    return set(re.findall(r"\d+(?:[.,]\d+)*", texto))


def fmt(v) -> str:
    if isinstance(v, float):
        return f"{v:.2f}".replace(".", ",")
    return "—" if v is None else str(v)


def servidor_local() -> tuple[http.server.ThreadingHTTPServer, str]:
    class Silencioso(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a, **k):
            pass

    handler = partial(Silencioso, directory=str(RAIZ))
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


# ----------------------------------------------------------------- extração
def extrair(base_local: str) -> list[dict]:
    relatorios = []
    with sync_playwright() as p:
        nav = p.chromium.launch()
        ctx = nav.new_context(reduced_motion="reduce", viewport={"width": 1920, "height": 1080}, locale="pt-BR")

        def rota(route):
            url = route.request.url
            if url.startswith(base_local):
                return route.continue_()
            if "chart.js" in url or "chart.umd" in url:
                return route.fulfill(status=200, content_type="application/javascript", body=CHART_STUB)
            if route.request.resource_type == "stylesheet":
                return route.fulfill(status=200, content_type="text/css", body="")
            return route.abort()

        ctx.route("**/*", rota)
        pagina = ctx.new_page()
        erros: list[str] = []
        pagina.on("pageerror", lambda e: erros.append(str(e)))

        for cfg in RELATORIOS:
            pasta = RAIZ / "relatorios" / cfg["pasta"]
            if not (pasta / "deck.js").exists():
                print(f"!! {cfg['pasta']}: deck.js não encontrado, pulando")
                continue
            # Lê o deck.js executando-o (alguns montam a lista de slides em JS).
            scripts = "".join(f'<script src="{n}"></script>' for n in ("dados-enquetes.js", "deck.js") if (pasta / n).exists())
            corpo = f"<!doctype html><meta charset=utf-8>{scripts}"
            pagina.route(f"{base_local}/relatorios/{cfg['pasta']}/__deck.html",
                         (lambda c: (lambda route: route.fulfill(status=200, content_type="text/html", body=c)))(corpo))
            pagina.goto(f"{base_local}/relatorios/{cfg['pasta']}/__deck.html")
            deck = pagina.evaluate(LER_DECK_JS)

            rel = {**cfg, "titulo": deck["meta"].get("titulo", cfg["nome"]),
                   "url": f"{SITE}/relatorios/{cfg['pasta']}/index.html",
                   "pptx": f"{SITE}/relatorios/{cfg['pasta']}/{deck['meta']['arquivoPptx']}" if deck["meta"].get("arquivoPptx") else None,
                   "blocos": [], "enquetes": deck.get("enquetes")}
            n = 0
            for bloco in deck["blocos"]:
                slides = []
                for arq in bloco["arquivos"]:
                    n += 1
                    arquivo = arq.split("?")[0]
                    if arquivo.startswith("capa"):
                        continue  # capas de seção não têm dados
                    erros.clear()
                    pagina.goto(f"{base_local}/relatorios/{cfg['pasta']}/{arq}", wait_until="load")
                    pagina.wait_for_timeout(250)
                    dados = pagina.evaluate(EXTRAIR_JS)
                    texto = "\n".join(dados["linhas"])
                    texto_total = texto + " " + json.dumps(dados["graficos"], ensure_ascii=False) + " " + " ".join(dados["removidas"])
                    faltando = sorted(x for x in numeros_estaticos(pasta / arquivo) if x not in texto_total) if "?" not in arq else []
                    slides.append({
                        "ordem": n, "arquivo": arq, "titulo": titulo_limpo(dados["titulo"]),
                        "tema": chave_tema(dados["titulo"]),
                        "url": f"{SITE}/relatorios/{cfg['pasta']}/{arq}",
                        "texto": texto, "graficos": dados["graficos"],
                        "pendente": "[DADO PENDENTE" in texto,
                        "_faltando": faltando, "_erros": list(erros),
                    })
                rel["blocos"].append({"bloco": bloco["bloco"], "slides": slides})
            total = sum(len(b["slides"]) for b in rel["blocos"])
            print(f"ok {cfg['pasta']}: {total} slides com conteúdo")
            relatorios.append(rel)
        nav.close()
    return relatorios


# ----------------------------------------------------------------- saídas
def md_grafico(g: dict) -> list[str]:
    out = [f"**Gráfico — {g['titulo']}**", ""]
    series = g["series"]
    cab = ["Item"] + [s["nome"] or "Valor" for s in series]
    out += ["| " + " | ".join(cab) + " |", "|" + "---|" * len(cab)]
    n = max(len(g["rotulos"]), *(len(s["valores"]) for s in series))
    for i in range(n):
        rot = g["rotulos"][i] if i < len(g["rotulos"]) else f"#{i + 1}"
        out.append("| " + " | ".join([rot] + [fmt(s["valores"][i]) if i < len(s["valores"]) else "" for s in series]) + " |")
    return out + [""]


def md_enquetes(eq: dict) -> list[str]:
    p = eq.get("periodo") or {}
    out = ["### Dados completos das enquetes", "",
           f"Período: {p.get('inicio')} a {p.get('fim')} ({p.get('dias')} dias) · {p.get('rodada')} · "
           f"{p.get('conselheiros')} conselheiros (posição em {p.get('conselheirosData')}).", "",
           "Notas: escala de 1 a 5 (" + ", ".join(f"{i + 1} = {n}" for i, n in enumerate(eq["escala"])) + "). "
           "Médias calculadas pelo próprio relatório a partir das contagens.", "",
           "| Enquete | Superintendência | Serviço | Respondentes | Já usou (sim/não) | Facilidade de acesso (sim/não) | Média atendimento | Média tempo |",
           "|---|---|---|---|---|---|---|---|"]
    for e in eq["itens"]:
        q1 = f"{e['q1']['sim']}/{e['q1']['nao']}" if e.get("q1") else "—"
        q2 = f"{e['q2']['sim']}/{e['q2']['nao']}" if e.get("q2") else "—"
        out.append(f"| {e['id']} | {e['sup']} | {e['servico']} | {e['respondentes']} de {e.get('base', '—')} | {q1} | {q2} | {fmt(e['media_atendimento'])} | {fmt(e['media_tempo'])} |")
    out.append("")
    for e in eq["itens"]:
        out += [f"#### Enquete {e['id']} — {e['servico']}", "",
                f"- Superintendência: {e['superintendencia']} ({e['sup']}), serviço nº {e.get('num')} da Carta de Serviços",
                f"- Pergunta publicada: {e.get('pergunta', '')}",
                f"- Publicação: {e.get('publicacao', '—')} · Respondentes: {e['respondentes']} de {e.get('base', '—')}"]
        for q, rot in (("q3", "Notas do atendimento"), ("q4", "Notas do tempo de conclusão")):
            if e.get(q):
                out.append(f"- {rot}: " + ", ".join(f"{eq['escala'][i]} {v}" for i, v in enumerate(e[q])))
        for k in ("analise_atendimento", "analise_tempo"):
            if e.get(k):
                out.append(f"- Análise: {re.sub(r'<[^>]+>', '', e[k])}")
        if e.get("sugestoes"):
            out.append("- Sugestões dos conselheiros: " + " / ".join(e["sugestoes"]))
        if e.get("nota"):
            out.append(f"- Observação: {e['nota']}")
        out.append("")
    return out


def md_relatorio(r: dict) -> list[str]:
    out = [f"## {r['nome']}", "",
           f"- **Período coberto:** {r['periodo']}",
           f"- **Apresentação:** {r['url']}"]
    if r.get("pptx"):
        out.append(f"- **Arquivo PowerPoint:** {r['pptx']}")
    out.append("")
    for b in r["blocos"]:
        if not b["slides"]:
            continue
        out += [f"### {b['bloco']}", ""]
        for s in b["slides"]:
            out += [f"#### {s['titulo']}", "",
                    f"*{r['nome']} · {r['periodo']} · slide {s['ordem']} · fonte: {s['url']}*", ""]
            if s["pendente"]:
                out += ["> ⚠️ Este slide tem dado marcado como pendente. Não trate esse valor como definitivo.", ""]
            out += [s["texto"], ""]
            for g in s["graficos"]:
                out += md_grafico(g)
    if r.get("enquetes"):
        out += md_enquetes(r["enquetes"])
    return out


def mapa_temas(rels: list[dict]) -> dict[str, dict]:
    temas: dict[str, dict] = {}
    for r in rels:
        for b in r["blocos"]:
            for s in b["slides"]:
                t = temas.setdefault(s["tema"], {"titulo": s["titulo"], "onde": {}})
                t["onde"].setdefault(r["pasta"], s)
    # só interessa o que aparece em mais de um relatório
    return {k: v for k, v in temas.items() if len(v["onde"]) > 1}


def cabecalho(rels: list[dict], gerado: str) -> list[str]:
    out = ["# Base de conhecimento — Relatórios da Ouvidoria da ANTAQ (2026)", "",
           f"Gerado automaticamente em {gerado} a partir de {SITE}/ .",
           "Conteúdo copiado dos slides publicados; números de gráficos vêm da configuração de cada gráfico.", "",
           "## Como usar esta base", "",
           "- Cada relatório cobre um período diferente. Sempre diga de qual relatório e período é o número.",
           "- O 1º semestre (jan–jun) já inclui o 1º trimestre (jan–mar). Não existe relatório separado do 2º trimestre.",
           "- Até a data de geração, não há relatório do 4º trimestre nem relatório anual da Ouvidoria publicado.",
           "- Trechos marcados [DADO PENDENTE: ...] ainda não foram confirmados pela Ouvidoria.",
           "- Cada slide traz o link da fonte original. Cite esse link na resposta.", "",
           "## Relatórios incluídos", "",
           "| Relatório | Período | Link |", "|---|---|---|"]
    out += [f"| {r['nome']} | {r['periodo']} | {r['url']} |" for r in rels]
    return out + [""]


def secao_comparativo(rels: list[dict]) -> list[str]:
    temas = mapa_temas(rels)
    nomes = {r["pasta"]: r for r in rels}
    out = ["## Mesmo tema em períodos diferentes", "",
           "Slides equivalentes em cada relatório (use para comparar períodos):", ""]
    for t in temas.values():
        out.append(f"- **{t['titulo']}**: " + " · ".join(
            f"[{nomes[p]['periodo'].split(' (')[0]}]({s['url']})" for p, s in t["onde"].items()))
    return out + [""]


# Temas com números: aparecem lado a lado (todos os períodos num lugar só).
TEMAS_INDICADORES = [
    "ouvidoria em numeros", "manifestacoes recebidas", "tipos de manifestacoes", "manifestacoes por canal",
    "fluxo mensal painel resolveu", "manifestacoes que geraram processos administrativos sancionatorios",
    "demandas recorrentes", "perfil de uso fala br", "composicao das demandas recebidas",
    "comparativos entre periodos de anos anteriores", "lai transparencia passiva", "historico de pedidos lai",
    "respostas por unidade", "demandas tramitadas por unidade", "transparencia ativa e dados abertos",
]


def secao_indicadores(rels: list[dict]) -> list[str]:
    por_tema: dict[str, list[tuple[dict, dict]]] = {}
    for r in rels:
        for b in r["blocos"]:
            for s in b["slides"]:
                if s["tema"] in TEMAS_INDICADORES:
                    por_tema.setdefault(s["tema"], []).append((r, s))
    out = ["## Indicadores por período (comparativo)", "",
           "Os mesmos indicadores de cada relatório, juntos. Atenção: trimestre e semestre têm bases diferentes "
           "(o 1º semestre já contém o 1º trimestre).", ""]
    for tema in TEMAS_INDICADORES:
        if tema not in por_tema:
            continue
        out += [f"### {por_tema[tema][0][1]['titulo']}", ""]
        for r, s in por_tema[tema]:
            out += [f"#### {s['titulo']} — {r['periodo']}", "", f"*Fonte: {s['url']}*", "", s["texto"], ""]
            for g in s["graficos"]:
                out += md_grafico(g)
    return out


HTML_CSS = ("body{font-family:system-ui,Arial,sans-serif;max-width:980px;margin:2rem auto;padding:0 1rem;line-height:1.5;color:#103050}"
            "table{border-collapse:collapse;margin:.5rem 0 1rem}td,th{border:1px solid #ccd;padding:.25rem .5rem;text-align:left}"
            "th{background:#eef3f8}.fonte{color:#555;font-size:.9em}.pend{background:#fff4d6;padding:.5rem}section{border-top:1px solid #dde;margin-top:1.5rem}")


def md_para_html(md: str, titulo: str) -> str:
    """Conversor mínimo (títulos, listas, tabelas, links, negrito). Sem JS."""
    out, tabela, lista = [], [], False

    def inline(t):
        t = html.escape(t)
        t = re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)", r'<a href="\2">\1</a>', t)
        t = re.sub(r"(?<![\"=>])(https?://[^\s<|*)]+)", r'<a href="\1">\1</a>', t)
        t = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", t)
        return re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r'<span class="fonte">\1</span>', t)

    def fecha():
        nonlocal tabela, lista
        if out and out[-1].startswith("<p>") and not out[-1].endswith("</p>"):
            out[-1] += "</p>"
        if tabela:
            linhas = [l for l in tabela if not re.fullmatch(r"\|(-+\|)+", l.replace(" ", ""))]
            cels = [[c.strip() for c in l.strip("|").split("|")] for l in linhas]
            out.append("<table><tr>" + "".join(f"<th>{inline(c)}</th>" for c in cels[0]) + "</tr>"
                       + "".join("<tr>" + "".join(f"<td>{inline(c)}</td>" for c in r) + "</tr>" for r in cels[1:]) + "</table>")
            tabela = []
        if lista:
            out.append("</ul>")
            lista = False

    for l in md.split("\n"):
        if l.startswith("|"):
            tabela.append(l)
            continue
        if tabela:
            fecha()
        m = re.match(r"(#{1,6}) (.*)", l)
        if m:
            fecha()
            nivel = min(len(m.group(1)), 6)
            ident = re.sub(r"[^a-z0-9]+", "-", unicodedata.normalize("NFKD", m.group(2)).encode("ascii", "ignore").decode().lower()).strip("-")
            out.append(f'<h{nivel} id="{ident}">{inline(m.group(2))}</h{nivel}>')
        elif l.startswith("- "):
            if not lista:
                out.append("<ul>")
                lista = True
            out.append(f"<li>{inline(l[2:])}</li>")
        elif l.startswith("> "):
            fecha()
            out.append(f'<p class="pend">{inline(l[2:])}</p>')
        elif l.strip():
            if lista:
                fecha()
            if out and out[-1].startswith("<p>") and not out[-1].endswith("</p>"):
                out[-1] += "<br>" + inline(l)
            else:
                out.append("<p>" + inline(l))
        else:
            fecha()
    fecha()
    return (f'<!doctype html><html lang="pt-BR"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f"<title>{html.escape(titulo)}</title><meta name=\"description\" content=\"Versão em texto dos relatórios da Ouvidoria da ANTAQ, para consulta e agentes de IA.\">"
            f"<style>{HTML_CSS}</style></head><body>\n" + "\n".join(out) + "\n</body></html>\n")


def gravar(rels: list[dict]) -> None:
    SAIDA.mkdir(exist_ok=True)
    gerado = dt.datetime.now().strftime("%d/%m/%Y %H:%M")

    # Markdown completo
    md = cabecalho(rels, gerado) + secao_comparativo(rels) + secao_indicadores(rels)
    for r in rels:
        md += md_relatorio(r)
    (SAIDA / "ouvidoria-2026.md").write_text("\n".join(md), encoding="utf-8")

    # Uma página HTML por relatório + índice
    for r in rels:
        pag = cabecalho([r], gerado)[:3] + ["[← Voltar ao índice](index.html)", ""] + md_relatorio(r)
        (SAIDA / f"{r['pasta']}.html").write_text(md_para_html("\n".join(pag), r["nome"] + " — texto"), encoding="utf-8")
    idx = cabecalho(rels, gerado)
    idx[idx.index("| Relatório | Período | Link |") + 2:] = [
        f"| [{r['nome']}]({r['pasta']}.html) | {r['periodo']} | {r['url']} |" for r in rels] + [""]
    idx += ["Comparativo de indicadores entre períodos: [indicadores.html](indicadores.html)", ""]
    idx += ["Arquivo único: [ouvidoria-2026.md](ouvidoria-2026.md) · Dados estruturados: [ouvidoria-2026.json](ouvidoria-2026.json)", ""]
    idx += secao_comparativo(rels)
    idx_html = md_para_html("\n".join(idx), "Base de conhecimento — Ouvidoria da ANTAQ 2026")
    (SAIDA / "index.html").write_text(idx_html.replace('href="ouvidoria-2026.md"', 'href="ouvidoria-2026.md"'), encoding="utf-8")

    ind = cabecalho(rels, gerado)[:3] + ["[← Voltar ao índice](index.html)", ""] + secao_indicadores(rels)
    (SAIDA / "indicadores.html").write_text(md_para_html("\n".join(ind), "Indicadores da Ouvidoria da ANTAQ por período — 2026"), encoding="utf-8")

    # sitemap (ajuda o Bing — que o Copilot usa — a achar as páginas)
    paginas = ["index.html", "indicadores.html"] + [f"{r['pasta']}.html" for r in rels] + ["ouvidoria-2026.md"]
    hoje = dt.date.today().isoformat()
    (SAIDA / "sitemap.xml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        + "".join(f"  <url><loc>{SITE}/base-conhecimento/{p}</loc><lastmod>{hoje}</lastmod></url>\n" for p in paginas)
        + "</urlset>\n", encoding="utf-8")

    # JSON
    limpo = [{**r, "blocos": [{**b, "slides": [{k: v for k, v in s.items() if not k.startswith("_")} for s in b["slides"]]} for b in r["blocos"]]} for r in rels]
    (SAIDA / "ouvidoria-2026.json").write_text(json.dumps({"gerado_em": gerado, "fonte": SITE, "relatorios": limpo}, ensure_ascii=False, indent=1), encoding="utf-8")


def conferir(rels: list[dict]) -> int:
    problemas = 0
    for r in rels:
        for b in r["blocos"]:
            for s in b["slides"]:
                if s["_faltando"]:
                    problemas += 1
                    print(f"!! {r['pasta']}/{s['arquivo']}: números do HTML que não saíram na base: {', '.join(s['_faltando'][:12])}")
                if s["_erros"]:
                    print(f"   aviso {r['pasta']}/{s['arquivo']}: erro de JS no slide: {s['_erros'][0][:120]}")
                if not s["texto"].strip() and not s["graficos"]:
                    problemas += 1
                    print(f"!! {r['pasta']}/{s['arquivo']}: slide saiu vazio")
    return problemas


def main() -> int:
    srv, base = servidor_local()
    try:
        rels = extrair(base)
    finally:
        srv.shutdown()
    problemas = conferir(rels)
    if problemas and "--forcar" not in sys.argv:
        print(f"{problemas} problema(s) de conferência: base NÃO atualizada (a versão anterior continua valendo). "
              "Corrija os slides acima ou rode com --forcar.")
        return 1
    gravar(rels)
    print(f"base gravada em {SAIDA.relative_to(RAIZ)}/ — {problemas} problema(s) de conferência")
    return 0


if __name__ == "__main__":
    sys.exit(main())
