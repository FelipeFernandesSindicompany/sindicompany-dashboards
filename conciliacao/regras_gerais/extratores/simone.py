"""
Extrator das regras gerais — Condomínio Edifício Simone (administradora Robotton, PDF "Prestação de Contas MM.AAAA").

Mesmo software ContasData da Manager ADM (Dueto/Fatto Morumbi): Demonstrativo de Despesas com "Nº lancto." de 4 dígitos, hierarquia
conta > rubrica > lançamento, "Comprovante de Despesa" (uma página de cabeçalho + imagem do comprovante) por lançamento, Resumo
Financeiro Contábil depois das Posições Financeiras, Demonstrativo de Receitas com um recibo por linha. A leitura é a da
`ExtratorManagerAdm`; as particularidades do Simone ficam registradas aqui conforme forem sendo conferidas contra o arquivo.
"""
from conciliacao.regras_gerais.extratores.fatto_morumbi import ExtratorManagerAdm


class Extrator(ExtratorManagerAdm):
    pass
