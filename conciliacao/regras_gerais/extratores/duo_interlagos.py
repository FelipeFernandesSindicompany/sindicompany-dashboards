"""
Extrator das regras gerais — Duo Interlagos (Villa Nova Assessoria, sistema GCONT/HSA).

O cadastro diz `villa_nova_assessoria` (sem extrator próprio); o PDF é o relatório "W0xx" do GCONT/HSA, lido em `extratores/gcont.py`
(mesmo formato do I-Gloo Alphaville). Este módulo só faz o despacho por id.
"""
from conciliacao.regras_gerais.extratores.gcont import Extrator as _Gcont


class Extrator(_Gcont):
    pass
