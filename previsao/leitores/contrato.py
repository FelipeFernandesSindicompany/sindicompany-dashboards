"""Leitura automática de contratos de fornecedores (PDF com texto ou escaneado).

Os contratos são anexados a cada previsão (decisão do Felipe, 09/12/2026): não há cadastro fixo.
De cada PDF sai: fornecedor, serviço, valor mensal, data do valor, índice de reajuste, mês de aniversário,
piso (dissídio), prazo e o trecho da cláusula. Documentos do mesmo fornecedor (contrato + aditivo +
propostas) viram um contrato só: vale o valor do documento mais recente que traz valor.
A conta do Realizado é achada pelo valor (mensalidade lançada igual ao contrato) ou pelo nome do serviço.

O que não sai do documento fica None: o montador trata (usa o Realizado e avisa).
"""
from __future__ import annotations

import re
import sys
import unicodedata
from pathlib import Path

import fitz

RAIZ = Path(__file__).resolve().parents[2]

MESES = {"jan": 1, "fev": 2, "mar": 3, "abr": 4, "mai": 5, "jun": 6, "jul": 7, "ago": 8, "set": 9, "out": 10,
         "nov": 11, "dez": 12}
_M = ("janeiro|fevereiro|março|marco|abril|maio|junho|julho|agosto|setembro|outubro|novembro|dezembro|"
      "jan|fev|mar|abr|mai|jun|jul|ago|set|out|nov|dez")
_DATA = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b"
                   r"|\b\d{1,2}\s*(?:de\s+)?(" + _M + r")\.?\s*(?:de\s+)?(\d{4})\b"
                   r"|\b(" + _M + r")\s*/\s*(\d{4})\b", re.I)
_RS = re.compile(r"R\s?\$\s*\.?\s*(\d{1,3}(?:\.\d{3})*,\s?\d{2})")

# serviço → (nome, palavras no texto, palavras no nome da conta do Realizado)
SERVICOS = [
    ("adm", "Administração", ("administracao de condominio", "taxa de administracao", "administracao do contratante",
                              "administradora"), ("ADMINISTRACAO",)),
    ("elevador", "Elevadores (conservação)", ("elevador",), ("ELEVADOR",)),
    ("bomba", "Bombas hidráulicas (manutenção)", ("bomba",), ("BOMBA",)),
    ("jardim", "Jardinagem", ("jardin", "jardim"), ("JARDIM", "JARDINAGEM")),
    ("acesso", "Controle de acesso / portões (manutenção)", ("controle de acesso", "portao", "eletroima", "leitores faciais"),
     ("PORTOES", "PORTAO", "CONTROLE DE ACESSO", "CFTV")),
    ("academia", "Locação de equipamentos da academia", ("academia", "fitness", "esteira", "locacao de equipamentos"),
     ("ACADEMIA",)),
    ("limpeza", "Limpeza (terceirizada)", ("servicos de limpeza", "asseio"), ("LIMPEZA TERC",)),
    ("portaria", "Portaria (terceirizada)", ("portaria", "controlador de acesso"), ("PORTARIA",)),
    ("seguranca", "Segurança / vigilância", ("vigilancia", "seguranca patrimonial"), ("SEGURANCA", "VIGILANCIA")),
    ("cftv", "CFTV / câmeras", ("cftv", "cameras"), ("CFTV",)),
    ("piscina", "Piscina (manutenção)", ("piscina",), ("PISCINA",)),
    ("dedetizacao", "Dedetização", ("dedetiza", "controle de pragas"), ("DEDETIZ",)),
    ("gerador", "Gerador (manutenção)", ("gerador",), ("GERADOR",)),
    ("incendio", "Prevenção contra incêndio", ("extintor", "incendio"), ("INCENDIO",)),
    ("software", "Software / sistema", ("licenca de uso", "software"), ("SOFTWARE",)),
]
# contas que acompanham o contrato da administradora (serviços cobrados por ela)
VINCULADAS_ADM = ("PROCEDIMENTO FISCAL", "OBRIGACOES ACESSORIAS")

INDICES = [("IPCA", r"\bIPC\s*-?\s*A\b|Pre[çc]os ao Consumidor Amplo"), ("IGP-M", r"\bIGP\s*-?\s*M\b"), ("IGP-DI", r"\bIGP\s*-?\s*DI\b"), ("INPC", r"\bINPC\b"),
           ("IPC-FGV", r"\bIPC\b[^.]{0,40}\bFGV\b"), ("IPC-FIPE", r"\bIPC\b[^.]{0,40}\bFIPE\b")]

TIPOS_DOC = ("realizado", "rateio", "previsao_adm", "contrato")


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", s).lower()


def texto_pdf(caminho: str | Path) -> str:
    """Texto do PDF; páginas sem texto (escaneadas) passam pelo OCR da Validação (com cache)."""
    caminho = Path(caminho)
    doc = fitz.open(caminho)
    pags = [p.get_text() for p in doc]
    falt = [i for i, t in enumerate(pags) if len(t.strip()) < 200]
    if falt:
        sys.path.insert(0, str(RAIZ))
        from conciliacao.ocr import ocr_paginas
        lidos = ocr_paginas(caminho, falt, dpi=300, rotacao=True)
        for i in falt:
            if len(lidos.get(i, "").strip()) > len(pags[i].strip()):
                pags[i] = lidos[i]
    return "\n\f".join(pags)


def classificar(caminho: str | Path) -> str:
    """Tipo do documento enviado, pelo conteúdo (não pelo nome do arquivo)."""
    caminho = Path(caminho)
    if caminho.suffix.lower() in (".xlsx", ".xlsm", ".xls"):
        return "previsao_adm"
    doc = fitz.open(caminho)
    ini = norm("".join(p.get_text() for p in list(doc)[:2]))
    if "demonstrativo do realizado" in ini:
        return "realizado"
    if "rateio" in ini and "recebimentos referente" in ini:
        return "rateio"
    return "contrato"


def _br(s: str) -> float:
    return float(s.replace(" ", "").replace(".", "").replace(",", "."))


def _datas(t: str) -> list[tuple[int, int, int, int]]:
    """(posição, dia, mês, ano) de cada data do texto."""
    res = []
    for m in _DATA.finditer(t):
        antes = norm(t[max(0, m.start() - 45):m.start()])
        if any(k in antes for k in ("emissao do relatorio", "emitido em", "consulta", "ultima atualizacao")):
            continue
        if m.group(1):
            d, mes, a = int(m.group(1)), int(m.group(2)), int(m.group(3))
        elif m.group(4):
            d, mes, a = 1, MESES[norm(m.group(4))[:3]], int(m.group(5))
        else:
            d, mes, a = 1, MESES[norm(m.group(6))[:3]], int(m.group(7))
        if 1 <= mes <= 12 and 1950 <= a <= 2100:
            res.append((m.start(), d, mes, a))
    return res


def _fornecedor(t: str) -> str | None:
    pads = [r"\"([^\"\n]{4,80}?(?:LTDA|S/?A|EIRELI)\.?)\"\s*,?\s*doravante",
            r"(?:CONTRATADA|LOCADORA|PRESTADORA DE SERVI[ÇC]OS)\s*:\s*\"?([^,\n\"]{4,90})",
            r"prestadora de servi[çc]os,\s*([^,\n]{4,90}?(?:Ltda|LTDA)\.?)"]
    for p in pads:
        m = re.search(p, t, re.I)
        if m:
            nome = re.sub(r"\s+", " ", m.group(1)).strip(" .,-")
            return re.sub(r",?\s*(?:CNPJ|inscrit|com sede|localizad).*$", "", nome, flags=re.I).strip(" .,-")
    for marca in ("Atlas Schindler", "Schindler", "Otis", "ThyssenKrupp", "TK Elevator", "Atlas"):
        if re.search(rf"\b{marca}\b", t):
            return marca
    return None


def _servico(t: str) -> tuple[str, str, tuple]:
    inicio = norm(t[:4000])
    tudo = norm(t)
    melhor = None
    for sid, nome, chaves, contas in SERVICOS:
        n_ini = sum(inicio.count(k) for k in chaves)
        n = sum(tudo.count(k) for k in chaves)
        pont = n_ini * 3 + n
        if pont and (melhor is None or pont > melhor[0]):
            melhor = (pont, sid, nome, contas)
    return (melhor[1], melhor[2], melhor[3]) if melhor else ("outro", "Outro serviço", ())


def _valor(t: str) -> tuple[float | None, int | None]:
    """Valor mensal: o R$ citado junto de mensal/mensalidade/aluguel/taxa mensal."""
    for m in _RS.finditer(t):
        antes = norm(t[max(0, m.start() - 130):m.start()])
        depois = norm(t[m.end():m.end() + 90])
        if any(k in antes[-40:] for k in ("parcela", "implanta", "instala")) and "aluguel" not in antes[-40:]:
            continue
        if any(k in antes for k in ("mensa", "aluguel", "por mes", "ao mes", "quantia de")) or \
                re.search(r"^[^.]{0,80}(mensa|por mes|ao mes)", depois):
            try:
                return _br(m.group(1)), m.start()
            except ValueError:
                continue
    return None, None


def _indice(t: str) -> tuple[str | None, str | None]:
    """Índice de reajuste: o primeiro citado depois de 'reajust' (ignora correção de pagamento em atraso)."""
    for m in re.finditer(r"reajust", t, re.I):
        trecho = t[m.start():m.start() + 450]
        if re.search(r"atraso|mora\b|multa", norm(trecho[:160])):
            continue
        achados = [(re.search(p, trecho, re.I), nome) for nome, p in INDICES]
        achados = sorted((a.start(), nome) for a, nome in achados if a)
        if achados:
            ini = t.rfind(".", 0, m.start()) + 1
            fim = t.find(".", m.start() + achados[0][0] + 4)
            return achados[0][1], re.sub(r"\s+", " ", t[ini:fim + 1 if fim > 0 else None]).strip()[:350]
    return None, None


def _nao_cobrar(t: str) -> list[str]:
    """Itens que o contrato da administradora proíbe cobrar do condomínio (ex.: tarifas bancárias)."""
    m = re.search(r"compromete\s+a\s+n[ãa]o\s+cobrar[^:]*:", t, re.I)
    if not m:
        return []
    itens, aberto = [], False                    # aberto: a linha anterior terminou no meio da frase
    for ln in t[m.end():m.end() + 1500].splitlines():
        ln = ln.strip()
        if not ln:
            continue
        if ln.startswith(("-", "•", "—")):
            itens.append(ln.lstrip("-•— ").rstrip(";.,-"))
        elif itens and aberto:
            itens[-1] = (itens[-1] + ("" if raw_ant.endswith("-") else " ") + ln).rstrip(";.,-")
        elif itens or re.match(r"^(CL[ÁA]USULA|AL[ÍI]NEA|PAR[ÁA]GRAFO)", ln, re.I):
            break
        raw_ant = ln
        aberto = ln.endswith(("-", ","))
    return itens


def ler(caminho: str | Path, texto: str | None = None) -> dict:
    """Um documento de contrato → campos lidos (None quando o documento não traz)."""
    t = texto if texto is not None else texto_pdf(caminho)
    sid, servico, contas_kw = _servico(t)
    valor, pos_valor = _valor(t)
    indice, clausula = _indice(t)
    datas = _datas(t)
    data = None
    for pos, d, m, a in datas:                       # data de início/vigência citada no texto
        if re.search(r"in[ií]cio|a partir|vig[eê]ncia|ref\.? ao m[eê]s", t[max(0, pos - 60):pos], re.I):
            data = (m, a)
            break
    if data is None and pos_valor is not None:       # a mais próxima do valor
        perto = [x for x in datas if abs(x[0] - pos_valor) < 600]
        if perto:
            data = (perto[0][2], perto[0][3])
    if data is None and datas:
        data = (datas[0][2], datas[0][3])            # data do documento (assinatura/emissão)
    nt = norm(t)
    piso = "dissidio_adm" if sid == "adm" and "inferior ao dissidio" in nt else None
    fim = None
    mf = re.search(r"durante\s+(\d+)\s+meses|vig[eê]ncia de\s+(\d+)\s*\(", t, re.I)
    if mf and sid == "academia":
        fim = f"{mf.group(1) or mf.group(2)} meses"
    if not clausula and valor is not None:
        ini = t.rfind(".", 0, pos_valor) + 1
        clausula = re.sub(r"\s+", " ", t[ini:t.find(".", pos_valor + 12) + 1]).strip()[:350]
    return {
        "nao_cobrar": _nao_cobrar(t) if sid == "adm" else [],
        "arquivo": Path(caminho).name,
        "servico_id": sid, "servico": servico, "contas_kw": list(contas_kw),
        "fornecedor": _fornecedor(t),
        "valor_contrato": valor,
        "data_valor": f"{data[0]:02d}/{data[1]}" if data else None,
        "ano_doc": data[1] if data else None,
        "indice": indice, "piso": piso, "fim": fim,
        "clausula": clausula or "",
    }


def _chave_forn(c: dict) -> str:
    f = norm(c.get("fornecedor") or "")
    f = re.sub(r"\b(ltda|s/?c|s/?a|me|eireli|comercial|e|de|do|da)\b", " ", f)
    return c["servico_id"] if c["servico_id"] != "outro" else (f.split() or ["?"])[0]


_MIN = {"e", "de", "da", "do", "das", "dos"}


def _titulo(nome: str) -> str:
    """Nome em caixa alta → título (Habitacional Comercial e Administradora Ltda); o resto fica como veio."""
    if not nome or nome != nome.upper():
        return nome
    pal = []
    for i, w in enumerate(nome.lower().split()):
        pal.append(w if (i and w in _MIN) else w.upper() if w in ("me", "s/a", "s.a.", "s/c") else w.capitalize())
    return " ".join(pal)


def _resumo(c: dict, docs: list[dict]) -> str:
    """Resumo limpo do contrato para a planilha (o trecho bruto do documento, às vezes lido por OCR, fica no JSON)."""
    forn = _titulo(c["fornecedor"]).split(" - ")[0]
    partes = []
    if c["valor_contrato"] is not None:
        partes.append(f"{_moeda(c['valor_contrato'])}/mês" + (f" em {c['data_valor']}" if c["data_valor"] else ""))
    else:
        partes.append("valor não consta do documento")
    if c["indice"]:
        partes.append(f"reajuste anual pelo {c['indice']}" + (", com piso no dissídio da categoria" if c["piso"] else ""))
    else:
        partes.append("sem cláusula de reajuste")
    if c.get("fim"):
        partes.append(f"prazo de {c['fim']}")
    arqs = ", ".join(d["arquivo"] for d in docs)
    return f"Contrato {forn}: {'; '.join(partes)} ({arqs})."


def _moeda(x: float) -> str:
    return "R$ " + f"{x:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def consolidar(lidos: list[dict], realizado: dict | None = None) -> dict:
    """Documentos lidos → cadastro de contratos no formato do montador (config/previsao/contratos/*.json)."""
    grupos: dict[str, list[dict]] = {}
    for c in lidos:
        grupos.setdefault(_chave_forn(c), []).append(c)
    linhas = []
    if realizado:
        for g in realizado["contas"]["ORDINARIA"]["despesas"]:
            for l in g["linhas"]:
                linhas.append(l)
    contratos, usados = [], set()
    for docs in grupos.values():
        docs.sort(key=lambda c: (c["valor_contrato"] is not None, c["ano_doc"] or 0))
        base = docs[-1]                                    # o mais recente que traz valor
        c = {
            "id": base["servico_id"],
            "conta": None,
            "servico": base["servico"],
            "fornecedor": next((d["fornecedor"] for d in reversed(docs) if d["fornecedor"]), None) or "—",
            "documento": " + ".join(d["arquivo"] for d in docs),
            "valor_contrato": base["valor_contrato"],
            "data_valor": base["data_valor"] if base["valor_contrato"] is not None else None,
            "indice": next((d["indice"] for d in reversed(docs) if d["indice"]), None),
            "piso": next((d["piso"] for d in docs if d["piso"]), None),
            "clausula": " | ".join(dict.fromkeys(d["clausula"] for d in reversed(docs) if d["clausula"])),
            "lido_automaticamente": True,
            "nao_cobrar": next((d["nao_cobrar"] for d in docs if d.get("nao_cobrar")), []),
        }
        if c["indice"] and c["data_valor"]:
            c["mes_aniversario"] = int(c["data_valor"].split("/")[0])
        else:
            c["mes_aniversario"] = None
        if base["fim"]:
            c["fim"] = base["fim"]
        c["fornecedor"] = _titulo(c["fornecedor"])
        c["resumo"] = _resumo(c, docs)
        # conta: 1) mensalidade igual ao contrato lançada no Realizado; 2) nome do serviço no nome da conta
        if linhas:
            cand = []
            if c["valor_contrato"]:
                cand = [l for l in linhas if l["codigo"] not in usados
                        and sum(abs(x - c["valor_contrato"]) < 0.005 for x in l["valores"]) >= 2]
            if not cand:
                cand = [l for l in linhas if l["codigo"] not in usados
                        and any(k in norm(l["conta"]).upper() for k in base["contas_kw"])]
            if len(cand) >= 1:
                c["conta"] = cand[0]["codigo"]
                usados.add(c["conta"])
            if c["id"] == "adm":
                vinc = [l["codigo"] for l in linhas if any(k in norm(l["conta"]).upper() for k in VINCULADAS_ADM)]
                if vinc:
                    c["contas_vinculadas"] = vinc
                    c["vinculadas_nota"] = ("Serviços cobrados pela administradora: seguem o reajuste da taxa.")
        contratos.append(c)
    # ids únicos
    vistos: dict[str, int] = {}
    for c in contratos:
        n = vistos.get(c["id"], 0)
        vistos[c["id"]] = n + 1
        if n:
            c["id"] = f"{c['id']}{n + 1}"
    return {"nota": "Contratos lidos automaticamente dos documentos anexados.", "contratos": contratos}


if __name__ == "__main__":
    import json
    sys.stdout.reconfigure(encoding="utf-8")
    lidos = [ler(p) for p in sys.argv[1:]]
    print(json.dumps(consolidar(lidos), ensure_ascii=False, indent=1))
