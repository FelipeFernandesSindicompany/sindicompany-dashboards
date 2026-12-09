"""Previsão Orçamentária de ponta a ponta: pasta com os documentos → planilha pronta.

    python -m previsao.processar <pasta> [--ano 2027] [--saida <pasta>]

A pasta recebe tudo de uma vez (é o que a tela do admin envia): Demonstrativo do Realizado,
Quadro de Rateio, planilha de previsão da administradora (opcional) e os contratos (PDF, com texto
ou escaneados). O tipo de cada arquivo é reconhecido pelo conteúdo. Os contratos são lidos a cada
previsão (não há cadastro fixo); índices vêm do BCB/Focus e as tarifas de referencias_<ano>.json.

Grava na pasta de saída: contratos_lidos.json, cadastro.json e a planilha. A última linha impressa é
"RESULTADO: {json}" para a tela do admin.
"""
from __future__ import annotations

import argparse
import json
import sys
import traceback
from pathlib import Path
from types import SimpleNamespace

from . import excel, gerar, montar, motor, perfil as perfilmod, spec as specmod
from .leitores import contrato, rateio_webware, realizado_webware
from .verificar import Conferencia

RAIZ = Path(__file__).resolve().parent.parent
NOMES_TIPO = {"realizado": "Demonstrativo do Realizado", "rateio": "Quadro de Rateio",
              "previsao_adm": "Previsão da administradora", "contrato": "Contrato"}


def etapa(txt: str) -> None:
    print(f"ETAPA: {txt}", flush=True)


def processar(pasta: Path, ano: int | None, saida: Path, forcar_revisao: bool = False) -> dict:
    saida.mkdir(parents=True, exist_ok=True)
    arquivos = sorted(p for p in pasta.iterdir() if p.is_file() and p.suffix.lower() in (".pdf", ".xlsx", ".xlsm", ".xls"))
    if not arquivos:
        raise SystemExit("Nenhum PDF ou planilha na pasta enviada.")

    etapa(f"Reconhecendo {len(arquivos)} arquivo(s)")
    tipos: dict[str, list[Path]] = {t: [] for t in contrato.TIPOS_DOC}
    for p in arquivos:
        t = contrato.classificar(p)
        tipos[t].append(p)
        print(f"  {p.name}: {NOMES_TIPO[t]}", flush=True)
    for t in ("realizado", "rateio"):
        if not tipos[t]:
            raise SystemExit(f"Falta o {NOMES_TIPO[t]} (PDF da administradora).")
        if len(tipos[t]) > 1:
            raise SystemExit(f"Mais de um {NOMES_TIPO[t]} enviado: {', '.join(p.name for p in tipos[t])}.")
    if len(tipos["previsao_adm"]) > 1:
        raise SystemExit("Mais de uma planilha de previsão da administradora enviada.")

    try:
        real = realizado_webware.ler(str(tipos["realizado"][0]))
    except Exception as e:                                  # noqa: BLE001
        raise SystemExit(f"Não consegui ler o Demonstrativo do Realizado ({tipos['realizado'][0].name}): {e}")
    if not real["meses"] or not real["contas"]:
        raise SystemExit(f"Não consegui ler o Demonstrativo do Realizado ({tipos['realizado'][0].name}"
                         + (f", {real['condominio']}" if real.get("condominio") else "")
                         + "): o layout é diferente do que o leitor conhece. Envie o Demonstrativo do Realizado "
                           "de 12 meses no formato padrão ou peça a inclusão deste formato.")
    if ano is None:
        ano = int(real["meses"][-1][4:]) + 1
    ref = RAIZ / "config" / "previsao" / f"referencias_{ano}.json"
    if not ref.exists():
        raise SystemExit(f"Não há tabela de valores oficiais para {ano} (config/previsao/referencias_{ano}.json): "
                         "pesquisar CCT e tarifas do ano antes de montar.")

    etapa("Conferindo se os documentos são do mesmo condomínio e do mesmo período")
    conf = Conferencia(real)
    salvo = perfilmod.carregar(conf.codigo) if conf.codigo else None
    ord_nome = next((k for k, v in (salvo or {}).get("subcontas", {}).items() if v.get("papel") == "ordinaria"), None)
    if ord_nome not in real["contas"]:
        ord_nome = next((k for k in real["contas"] if montar.sugerir_subconta(k)[0] == "ordinaria"), None)
    if ord_nome is None:
        raise SystemExit(f"Não achei a subconta Ordinária no Demonstrativo do Realizado ({tipos['realizado'][0].name}).")
    conf.realizado(tipos["realizado"][0].name)
    conf.rateio(tipos["rateio"][0])
    try:
        rateio_webware.ler(str(tipos["rateio"][0]), real["contas"][ord_nome]["emissoes"]["PREVISTO"]["COTAS DO MES"][-1])
    except ValueError as e:
        conf.rateio_emissao(tipos["rateio"][0].name, e)
    if tipos["previsao_adm"]:
        conf.previsao_adm(tipos["previsao_adm"][0], ano)

    lidos = []
    for i, p in enumerate(tipos["contrato"], 1):
        etapa(f"Lendo contrato {i} de {len(tipos['contrato'])}: {p.name}")
        texto = contrato.texto_pdf(p)
        conf.contrato(p.name, texto)
        lidos.append(contrato.ler(p, texto))
    for b in conf.bloqueios:
        print(f"  BLOQUEIO {b['arquivo']}: {b['texto']}", flush=True)
    for a_ in conf.avisos:
        print(f"  AVISO {a_['arquivo']}: {a_['texto']}", flush=True)
    if conf.bloqueios:
        print("CONFERENCIA: " + json.dumps(conf.resultado(), ensure_ascii=False), flush=True)
        n = len(conf.bloqueios)
        raise SystemExit(f"{n} documento{'s' if n > 1 else ''} não {'batem' if n > 1 else 'bate'} com o "
                         f"{conf.rotulo}. Nada foi gerado: troque ou retire o(s) arquivo(s) e envie de novo.")
    cad = contrato.consolidar(lidos, real)
    conf.contratos_consolidados(cad["contratos"], lidos, ano)
    arq_contratos = saida / "contratos_lidos.json"
    json.dump(cad, open(arq_contratos, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    for c in cad["contratos"]:
        print(f"  {c['servico']} ({c['fornecedor']}): conta {c['conta'] or '—'}, "
              f"valor {montar.moeda(c['valor_contrato']) if c['valor_contrato'] else '—'}, índice {c['indice'] or '—'}",
              flush=True)

    etapa("Montando a previsão (Realizado, rateio, contratos, índices oficiais)")
    a = SimpleNamespace(realizado=str(tipos["realizado"][0]), rateio=str(tipos["rateio"][0]),
                        contratos=str(arq_contratos),
                        previsao_adm=str(tipos["previsao_adm"][0]) if tipos["previsao_adm"] else None,
                        decisoes=None, referencias=str(ref), ano=ano, perfil=salvo)
    sp = montar.montar(a)

    # perfil do condomínio: sem perfil ou com mudança no plano de contas, para e pede revisão (nada é suposto)
    mudancas = perfilmod.comparar(salvo, sp["perfil_usado"])
    if mudancas or forcar_revisao or not conf.codigo:
        rev = perfilmod.para_revisao(sp["perfil_usado"], salvo, mudancas)
        rev["codigo"] = conf.codigo
        rev["contratos"] = [{"id": c["id"], "servico": c["servico"], "fornecedor": c["fornecedor"]}
                            for c in cad["contratos"]]
        json.dump(rev, open(saida / "revisao.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        etapa("Aguardando a revisão do plano de contas" if mudancas else "Revisão do perfil pedida")
        return {"revisao": rev, "conferencia_documentos": conf.resultado(),
                "documentos": {t: [p.name for p in ps] for t, ps in tipos.items()}}
    sp.pop("perfil_usado", None)
    if conf.avisos:                                     # avisos dos documentos vão para os pontos de atenção
        sp.setdefault("pontos_atencao", []).append(
            "Documentos enviados: " + "; ".join(f"{x['texto']} ({x['arquivo']})" for x in conf.avisos))
    arq_cad = saida / "cadastro.json"
    json.dump(sp, open(arq_cad, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    etapa("Gerando a planilha")
    sp = specmod.carregar(str(arq_cad))
    destino = (saida / gerar.nome_arquivo(sp)).resolve()
    mapa = excel.gerar(specmod.carregar(str(arq_cad)), str(destino))
    res = motor.calcular(sp)

    etapa("Recalculando no Excel e conferindo com o motor")
    erros = []
    for _ in range(3):
        gerar.recalcular(destino)
        erros = gerar.conferir(destino, sp, mapa)
        if not any("Excel=None" in e for e in erros):
            break
    return {
        "arquivo": str(destino), "nome": destino.name, "condominio": sp["condominio"], "ano": sp["ano"],
        "total_ano": res["total_ano"],
        "cenarios": [{"nome": c["nome"], "reajuste": c["reajuste"], "resultado": c["resultado"]}
                     for c in res["cenarios"].values()],
        "pontos_atencao": sp.get("pontos_atencao", []),
        "documentos": {t: [p.name for p in ps] for t, ps in tipos.items()},
        "contratos": cad["contratos"],
        "conferencia_ok": not erros, "divergencias": erros[:20],
        "conferencia_documentos": conf.resultado(),
        "perfil": {"confirmado_por": salvo.get("confirmado_por"), "confirmado_em": salvo.get("confirmado_em")},
    }


def main(argv=None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("pasta")
    ap.add_argument("--ano", type=int)
    ap.add_argument("--saida")
    ap.add_argument("--revisar", action="store_true", help="para na revisão do perfil mesmo sem mudanças")
    a = ap.parse_args(argv)
    pasta = Path(a.pasta)
    saida = Path(a.saida) if a.saida else pasta / "saida"
    try:
        r = processar(pasta, a.ano, saida, a.revisar)
    except SystemExit as e:
        print(f"ERRO: {e}", flush=True)
        return 2
    except Exception as e:                                   # noqa: BLE001
        traceback.print_exc()
        print(f"ERRO: {type(e).__name__}: {e}", flush=True)
        return 1
    if "revisao" in r:
        print("REVISAO: " + json.dumps(r, ensure_ascii=False), flush=True)
        return 3
    print("RESULTADO: " + json.dumps(r, ensure_ascii=False), flush=True)
    return 0 if r["conferencia_ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
