"""Perfil do condomínio para a Previsão Orçamentária.

Um arquivo por condomínio em config/previsao/perfis/<codigo>.json, confirmado por uma pessoa na tela do
admin. Guarda o papel de cada subconta do Realizado (Ordinária, Provisão 13º, Fundo de Reserva...) e de
cada conta da Ordinária (folha, encargo, contrato, consumo, eventual...). O leitor do formato só copia as
contas como estão no arquivo; quem decide o que cada uma é, é o perfil.

Fluxo:
  - sem perfil: o montador sugere os papéis, a geração para e a tela pede a revisão completa;
  - com perfil: os documentos novos são comparados com ele; se apareceu conta/subconta nova, sumiu
    alguma ou mudou de nome, para e pede revisão só do que mudou; se tudo bate, gera direto.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from .montar import PAPEIS, PAPEIS_SUBCONTA, norm

PASTA = Path(__file__).resolve().parent.parent / "config" / "previsao" / "perfis"


def caminho(codigo: str) -> Path:
    cod = "".join(ch for ch in str(codigo) if ch.isalnum())
    if not cod:
        raise ValueError("código do condomínio vazio")
    return PASTA / f"{cod}.json"


def carregar(codigo: str) -> dict | None:
    p = caminho(codigo)
    return json.load(open(p, encoding="utf-8")) if p.exists() else None


def comparar(salvo: dict | None, usado: dict) -> list[dict]:
    """O que mudou entre o perfil salvo e o que os documentos novos trazem.
    Cada item: {tipo, chave, texto}. Lista vazia = pode gerar sem revisão."""
    if not salvo:
        return [{"tipo": "perfil_novo", "chave": "", "texto": "Primeira previsão deste condomínio: revisar todas as "
                                                              "subcontas e contas antes de gerar."}]
    mud = []
    s_sub, u_sub = salvo.get("subcontas", {}), usado.get("subcontas", {})
    for k in u_sub:
        if k not in s_sub:
            mud.append({"tipo": "subconta_nova", "chave": k,
                        "texto": f"Subconta nova no Realizado: {k} (sugerido: {PAPEIS_SUBCONTA[u_sub[k]['sugerido']]})."})
    for k in s_sub:
        if k not in u_sub:
            mud.append({"tipo": "subconta_sumiu", "chave": k, "texto": f"A subconta {k} não aparece mais no Realizado."})
    s_c, u_c = salvo.get("contas", {}), usado.get("contas", {})
    for cod, u in u_c.items():
        s = s_c.get(cod)
        if s is None:
            mud.append({"tipo": "conta_nova", "chave": cod,
                        "texto": f"Conta nova: {cod} {u['nome']} ({u['grupo']}), sugerido: {PAPEIS[u['sugerido']]}."})
        elif norm(s.get("nome", "")) != norm(u["nome"]):
            mud.append({"tipo": "conta_renomeada", "chave": cod,
                        "texto": f"A conta {cod} mudou de nome: era {s.get('nome')}, agora {u['nome']}."})
    for cod, s in s_c.items():
        if cod not in u_c:
            mud.append({"tipo": "conta_sumiu", "chave": cod,
                        "texto": f"A conta {cod} {s.get('nome', '')} não aparece mais no Realizado."})
    return mud


def para_revisao(usado: dict, salvo: dict | None, mudancas: list[dict]) -> dict:
    """O que a tela mostra para revisão: tudo, com o papel atual (do perfil ou sugerido) e o que mudou."""
    marcadas = {m["chave"] for m in mudancas}
    s_sub = (salvo or {}).get("subcontas", {})
    s_c = (salvo or {}).get("contas", {})
    return {
        "condominio": usado.get("condominio", ""),
        "novo": salvo is None,
        "mudancas": mudancas,
        "papeis": PAPEIS, "papeis_subconta": PAPEIS_SUBCONTA,
        "subcontas": [{"nome": k, **v, "do_perfil": k in s_sub, "mudou": k in marcadas}
                      for k, v in usado["subcontas"].items()],
        "contas": [{"codigo": k, **v, "do_perfil": k in s_c, "mudou": k in marcadas}
                   for k, v in usado["contas"].items()],
        "confirmado_por": (salvo or {}).get("confirmado_por"),
        "confirmado_em": (salvo or {}).get("confirmado_em"),
    }


def salvar(codigo: str, condominio: str, subcontas: dict, contas: dict, usuario: str) -> Path:
    """Grava o perfil confirmado. subcontas: {nome: papel}; contas: {codigo: {papel, nome, grupo, contrato?, destino?}}."""
    for k, p in subcontas.items():
        if p not in PAPEIS_SUBCONTA:
            raise ValueError(f"papel de subconta inválido em {k}: {p}")
    if sum(1 for p in subcontas.values() if p == "ordinaria") != 1:
        raise ValueError("marque exatamente uma subconta como Ordinária")
    for k, c in contas.items():
        if c.get("papel") not in PAPEIS:
            raise ValueError(f"papel inválido na conta {k}: {c.get('papel')}")
    anterior = carregar(codigo) or {}
    dados = {
        "codigo": codigo, "condominio": condominio,
        "confirmado_por": usuario, "confirmado_em": datetime.now().isoformat(timespec="seconds"),
        "subcontas": {k: {"papel": p} for k, p in subcontas.items()},
        "contas": {k: {kk: vv for kk, vv in c.items() if kk in ("papel", "nome", "grupo", "contrato", "destino") and vv}
                   for k, c in contas.items()},
    }
    # histórico curto de quem confirmou (o git guarda o resto)
    dados["historico"] = (anterior.get("historico", []) + [{"por": usuario, "em": dados["confirmado_em"]}])[-20:]
    PASTA.mkdir(parents=True, exist_ok=True)
    p = caminho(codigo)
    json.dump(dados, open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return p


def main(argv=None) -> int:
    """python -m previsao.perfil salvar <arquivo_confirmacao.json> — usado pelo admin ao confirmar a revisão."""
    import sys
    sys.stdout.reconfigure(encoding="utf-8")
    argv = argv if argv is not None else sys.argv[1:]
    if len(argv) != 2 or argv[0] != "salvar":
        print("uso: python -m previsao.perfil salvar <confirmacao.json>")
        return 2
    c = json.load(open(argv[1], encoding="utf-8"))
    try:
        p = salvar(c["codigo"], c["condominio"], c["subcontas"], c["contas"], c["usuario"])
    except (KeyError, ValueError) as e:
        print(f"ERRO: {e}")
        return 2
    print(f"OK: {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
