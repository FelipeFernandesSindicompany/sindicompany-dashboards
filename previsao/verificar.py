"""Conferência dos documentos enviados antes de montar a previsão.

O Demonstrativo do Realizado define o condomínio (código e nome) e o período. Os demais documentos
precisam bater com ele:
  - BLOQUEIO (nada é gerado): documento de outro condomínio, Rateio de outro mês ou que não fecha com a
    emissão do Realizado, planilha da administradora de outro condomínio ou de outro ano, Realizado sem 12 meses.
  - AVISO (a planilha sai, e o aviso entra nos pontos de atenção): contrato que não identifica o condomínio,
    planilha da administradora sem o código, dois contratos para o mesmo serviço, contrato vencido.
"""
from __future__ import annotations

import re
import unicodedata
from pathlib import Path

import fitz
import openpyxl

GENERICAS = {"CONDOMINIO", "COND", "EDIFICIO", "ED", "RESIDENCIAL", "CONJUNTO", "DE", "DO", "DA", "DOS", "DAS", "E",
             "THE", "CLUB", "SP"}
MESES = ["JAN", "FEV", "MAR", "ABR", "MAI", "JUN", "JUL", "AGO", "SET", "OUT", "NOV", "DEZ"]
_PAL = r"[A-ZÀ-Ú0-9][\wÀ-ú'’&.-]*"
_COND = re.compile(r"\b(?i:COND(?:OM[IÍ]NIO)?\.?\s+(?:(?:ED(?:IF[IÍ]CIO)?|RESIDENCIAL|CONJUNTO)\.?\s+)?)"
                   rf"({_PAL}(?:[ \t]+(?:{_PAL}|de|do|da|dos|das|e)){{0,5}})")
# palavras que seguem "condomínio" sem ser nome próprio
NAO_NOME = {"CONTRATANTE", "LOCATARIA", "LOCATARIO", "TOMADOR", "TOMADORA", "SINDICO", "ESTE", "ESSE", "ACIMA",
            "REFERIDO", "MENCIONADO", "OBJETO", "CONTRATADA", "PARTE", "PARTES", "JANEIRO", "FEVEREIRO", "MARCO",
            "ABRIL", "MAIO", "JUNHO", "JULHO", "AGOSTO", "SETEMBRO", "OUTUBRO", "NOVEMBRO", "DEZEMBRO", "POR", "PARA"}


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().upper()
    return re.sub(r"\s+", " ", s)


class Conferencia:
    def __init__(self, real: dict):
        m = re.match(r"\s*(\d+)\s*-\s*(.+)", real.get("condominio", ""))
        self.codigo = m.group(1) if m else None
        self.nome = (m.group(2) if m else real.get("condominio", "")).strip()
        self.chaves = [w for w in re.findall(r"[A-Z0-9]+", norm(self.nome)) if w not in GENERICAS and len(w) > 1]
        self.rotulo = f"{self.codigo} - {self.nome}" if self.codigo else self.nome
        self.meses = real["meses"]
        self.bloqueios: list[dict] = []
        self.avisos: list[dict] = []
        self.identificacao: dict[str, str] = {}

    # ------------------------------------------------------------------ util
    def cita(self, texto: str) -> bool:
        t = " " + re.sub(r"[^A-Z0-9]+", " ", norm(texto)) + " "
        return bool(self.chaves) and all(f" {k} " in t for k in self.chaves)

    def bloquear(self, arquivo: str, texto: str):
        self.bloqueios.append({"arquivo": arquivo, "texto": texto})

    def avisar(self, arquivo: str, texto: str):
        self.avisos.append({"arquivo": arquivo, "texto": texto})

    # ------------------------------------------------------------------ documentos
    def realizado(self, arquivo: str):
        self.identificacao[arquivo] = self.rotulo
        if len(self.meses) != 12:
            self.bloquear(arquivo, f"O Demonstrativo do Realizado tem {len(self.meses)} meses "
                                   f"({self.meses[0]} a {self.meses[-1]}); a previsão precisa de 12.")

    def rateio(self, caminho: Path):
        texto = "".join(p.get_text() for p in fitz.open(caminho))
        nome = caminho.name
        if self.cita(texto):
            self.identificacao[nome] = self.rotulo
        else:
            outro = self._outro_condominio(texto)
            self.identificacao[nome] = outro or "não identificado"
            self.bloquear(nome, f"O Quadro de Rateio não é do {self.rotulo}"
                                + (f": é do {outro}." if outro else ": o nome do condomínio não aparece nele."))
        m = re.search(r"referente\s+ao\s+(\d{1,2})/(\d{4})", texto, re.I)
        if m:
            ref = f"{MESES[int(m.group(1)) - 1]}/{m.group(2)}"
            if ref != self.meses[-1]:
                self.bloquear(nome, f"O Quadro de Rateio é de {ref.lower()}, mas o Realizado termina em "
                                    f"{self.meses[-1].lower()}: envie o rateio do último mês do Realizado.")
        else:
            self.avisar(nome, "Não deu para ler o mês do Quadro de Rateio; conferir se é o do último mês do Realizado.")

    def rateio_emissao(self, arquivo: str, erro: Exception):
        self.bloquear(arquivo, f"O Quadro de Rateio não fecha com a emissão do Realizado ({erro}). "
                               "Provavelmente é de outro mês ou de outro condomínio.")

    def previsao_adm(self, caminho: Path, ano: int):
        nome = caminho.name
        try:
            ws = openpyxl.load_workbook(caminho, data_only=True, read_only=True).active
            topo = [str(c) for r in ws.iter_rows(max_row=12, values_only=True) for c in r if c is not None]
        except Exception as e:                               # noqa: BLE001
            self.bloquear(nome, f"Não deu para abrir a planilha da administradora ({type(e).__name__}).")
            return
        txt = " | ".join(topo)
        m = re.search(r"Condom[ií]nio\s*:\s*(\d+)\s*-\s*([^|]+)", txt, re.I)
        if m:
            self.identificacao[nome] = f"{m.group(1)} - {m.group(2).strip()}"
            if self.codigo and m.group(1) != self.codigo:
                self.bloquear(nome, f"A planilha da administradora é do condomínio {m.group(1)} - {m.group(2).strip()}, "
                                    f"não do {self.rotulo}.")
        elif self.cita(txt):
            self.identificacao[nome] = self.rotulo
        else:
            self.identificacao[nome] = "não identificado"
            self.avisar(nome, "A planilha da administradora não traz o código do condomínio: conferir se é do "
                              f"{self.rotulo}.")
        anos = {int(a) for a in re.findall(r"PREVIS[ÃA]O\s+(\d{4})", txt, re.I)}
        anos |= {int(a) for a in re.findall(r"\bJAN/(\d{4})\b", txt, re.I)}
        if anos and ano not in anos:
            self.bloquear(nome, f"A planilha da administradora é da previsão de {', '.join(map(str, sorted(anos)))}, "
                                f"não de {ano}.")

    def contrato(self, arquivo: str, texto: str):
        if self.cita(texto):
            self.identificacao[arquivo] = self.rotulo
            return
        outro = self._outro_condominio(texto)
        if outro:
            self.identificacao[arquivo] = outro
            self.bloquear(arquivo, f"O contrato é de outro condomínio ({outro}), não do {self.rotulo}.")
        else:
            self.identificacao[arquivo] = "não identificado"
            self.avisar(arquivo, f"O contrato não cita o condomínio (nome não encontrado no texto): conferir se é do "
                                 f"{self.rotulo}.")

    def contratos_consolidados(self, contratos: list[dict], lidos: list[dict], ano: int):
        por_serv: dict[str, list[dict]] = {}
        for d in lidos:
            por_serv.setdefault(d["servico_id"], []).append(d)
        for sid, docs in por_serv.items():
            forn = {}
            for d in docs:
                if d.get("fornecedor") and d.get("valor_contrato") is not None:
                    chave = set(re.findall(r"[A-Z]{3,}", norm(d["fornecedor"]))) - {"LTDA", "EIRELI", "COMERCIAL"}
                    if not any(chave & k for k in forn.values()):
                        forn[d["fornecedor"]] = chave
            if len(forn) > 1:
                self.avisar(", ".join(d["arquivo"] for d in docs),
                            f"Dois contratos com valor para {docs[0]['servico'].split(' (')[0].lower()} "
                            f"({' e '.join(forn)}): conferir qual está vigente (usado o mais recente).")
        for c in contratos:
            fim = c.get("fim")
            if fim and c.get("data_valor"):
                m = re.match(r"(\d+)\s*meses", fim)
                if m:
                    mv, av = map(int, c["data_valor"].split("/"))
                    total = av * 12 + mv - 1 + int(m.group(1))
                    a_fim, m_fim = divmod(total, 12)
                    if (a_fim, m_fim + 1) < (ano, 12):
                        self.avisar(c["documento"], f"O contrato de {c['servico'].split(' (')[0].lower()} "
                                                    f"({c['fornecedor']}) vence em {MESES[m_fim].lower()}/{a_fim}, "
                                                    f"antes do fim de {ano}: confirmar renovação e valor.")

    # ------------------------------------------------------------------ interno
    def _outro_condominio(self, texto: str) -> str | None:
        """Nome de outro condomínio citado no texto (o primeiro que não é este)."""
        for m in _COND.finditer(texto):
            nome = re.split(r"\s{2,}|,|\n| CNPJ| SITUAD| LOCALIZAD| INSCRIT| NA RUA| À RUA|\s+\S+:", m.group(1),
                            flags=re.I)[0]
            nome = re.sub(r"\s+(Local|Data|Endere[çc]o|Cidade)$", "", nome.strip(), flags=re.I)
            chaves = [w for w in re.findall(r"[A-Z0-9]+", norm(nome)) if w not in GENERICAS and len(w) > 2]
            if (chaves and chaves[0] not in NAO_NOME and any(len(w) >= 4 and not w.isdigit() for w in chaves)
                    and not self.cita(nome)):
                return "Condomínio " + nome.strip().title()
        return None

    def resultado(self) -> dict:
        return {"condominio": self.rotulo, "bloqueios": self.bloqueios, "avisos": self.avisos,
                "identificacao": self.identificacao}
