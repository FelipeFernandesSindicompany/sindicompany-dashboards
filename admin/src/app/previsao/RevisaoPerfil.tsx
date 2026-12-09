'use client';

import { useMemo, useState } from 'react';
import { AlertTriangle, CheckCircle2, ClipboardCheck, Loader2 } from 'lucide-react';

export interface Revisao {
  codigo: string | null;
  condominio: string;
  novo: boolean;
  mudancas: { tipo: string; chave: string; texto: string }[];
  papeis: Record<string, string>;
  papeis_subconta: Record<string, string>;
  subcontas: { nome: string; papel: string; sugerido: string; motivo: string; do_perfil: boolean; mudou: boolean }[];
  contas: {
    codigo: string; nome: string; grupo: string; media: number; papel: string; sugerido: string; motivo: string;
    do_perfil: boolean; mudou: boolean; contrato?: string; destino?: string;
  }[];
  contratos: { id: string; servico: string; fornecedor: string }[];
  confirmado_por?: string | null;
  confirmado_em?: string | null;
}

const brl = (v: number) => v.toLocaleString('pt-BR', { style: 'currency', currency: 'BRL' });

/**
 * Revisão do perfil do condomínio: o papel de cada subconta e de cada conta do Realizado.
 * Na primeira previsão mostra tudo; nas seguintes, só o que mudou (com opção de ver tudo).
 */
export default function RevisaoPerfil({ id, rev, onConfirmado }: { id: string; rev: Revisao; onConfirmado: () => void }) {
  const [sub, setSub] = useState<Record<string, string>>(
    () => Object.fromEntries(rev.subcontas.map(s => [s.nome, s.papel])));
  const [contas, setContas] = useState<Record<string, { papel: string; contrato?: string; destino?: string }>>(
    () => Object.fromEntries(rev.contas.map(c => [c.codigo, { papel: c.papel, contrato: c.contrato, destino: c.destino }])));
  const [todas, setTodas] = useState(rev.novo);
  const [salvando, setSalvando] = useState(false);
  const [erro, setErro] = useState<string | null>(null);

  const grupos = useMemo(() => {
    const g: Record<string, Revisao['contas']> = {};
    rev.contas.filter(c => todas || c.mudou).forEach(c => { (g[c.grupo] ??= []).push(c); });
    return g;
  }, [rev.contas, todas]);
  const subVisiveis = rev.subcontas.filter(s => todas || s.mudou);
  const removidas = rev.mudancas.filter(m => m.tipo === 'conta_sumiu' || m.tipo === 'subconta_sumiu');
  const nOrd = Object.values(sub).filter(p => p === 'ordinaria').length;

  const confirmar = async () => {
    setErro(null);
    if (nOrd !== 1) { setErro('Marque exatamente uma subconta como Ordinária.'); return; }
    setSalvando(true);
    try {
      const payload = {
        id,
        subcontas: sub,
        contas: Object.fromEntries(rev.contas.map(c => [c.codigo, {
          nome: c.nome, grupo: c.grupo, papel: contas[c.codigo].papel,
          contrato: contas[c.codigo].papel === 'contrato' ? contas[c.codigo].contrato : undefined,
          destino: contas[c.codigo].papel === 'incorporada' ? contas[c.codigo].destino : undefined,
        }])),
      };
      const r = await fetch('/api/previsao/perfil', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
      });
      const d = await r.json();
      if (!r.ok) throw new Error(d.error ?? 'Falha ao confirmar');
      onConfirmado();
    } catch (e: any) {
      setErro(e.message);
    } finally {
      setSalvando(false);
    }
  };

  const alterado = (atual: string, sugerido: string) => atual !== sugerido;

  return (
    <div className="card p-4 mb-4 border border-warning/40">
      <p className="text-[13px] font-semibold text-text-primary flex items-center gap-2">
        <ClipboardCheck size={15} className="text-warning" />
        {rev.novo ? 'Primeira previsão deste condomínio: confirme o plano de contas'
          : 'O plano de contas mudou desde o perfil confirmado'}
      </p>
      <p className="text-[12px] text-text-secondary mt-1">
        {rev.condominio}. Cada administradora e cada condomínio têm subcontas e contas próprias: diga o que cada uma é.
        O que for confirmado aqui fica gravado no perfil do condomínio e é usado nas próximas previsões; só o que
        mudar volta a ser perguntado.
        {rev.confirmado_por && ` Perfil atual confirmado por ${rev.confirmado_por}${rev.confirmado_em ? ` em ${new Date(rev.confirmado_em).toLocaleDateString('pt-BR')}` : ''}.`}
      </p>

      {!rev.novo && rev.mudancas.length > 0 && (
        <div className="mt-3 space-y-1">
          {rev.mudancas.map((m, i) => (
            <p key={i} className="text-[12px] flex gap-2">
              <AlertTriangle size={13} className="text-warning flex-shrink-0 mt-0.5" />
              <span className="text-text-secondary">{m.texto}</span>
            </p>
          ))}
          {removidas.length > 0 && (
            <p className="text-[11px] text-text-muted">O que não aparece mais no Realizado sai do perfil ao confirmar.</p>
          )}
        </div>
      )}

      {!rev.novo && (
        <label className="flex items-center gap-2 text-[12px] text-text-muted mt-3 cursor-pointer">
          <input type="checkbox" checked={todas} onChange={e => setTodas(e.target.checked)} />
          Mostrar todas as subcontas e contas (não só as que mudaram)
        </label>
      )}

      {subVisiveis.length > 0 && (
        <>
          <p className="text-[12px] font-semibold text-text-primary mt-4 mb-1">Subcontas do Realizado</p>
          <div className="overflow-x-auto">
            <table className="w-full text-[12px]">
              <tbody>
                {subVisiveis.map(s => (
                  <tr key={s.nome} className={`border-t border-border ${s.mudou ? 'bg-warning/5' : ''}`}>
                    <td className="py-1.5 pr-3 text-text-primary">{s.nome}</td>
                    <td className="py-1.5 pr-3">
                      <select className="input text-[12px] py-1" value={sub[s.nome]}
                        onChange={e => setSub({ ...sub, [s.nome]: e.target.value })}>
                        {Object.entries(rev.papeis_subconta).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
                      </select>
                    </td>
                    <td className="py-1.5 text-text-muted">
                      {alterado(sub[s.nome], s.sugerido) ? `alterado (sugestão: ${rev.papeis_subconta[s.sugerido]})` : s.motivo}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}

      {Object.keys(grupos).length > 0 && (
        <p className="text-[12px] font-semibold text-text-primary mt-4 mb-1">Contas da Ordinária</p>
      )}
      {Object.entries(grupos).map(([g, cs]) => (
        <div key={g} className="mb-3 overflow-x-auto">
          <p className="text-[11px] uppercase tracking-wide text-text-muted mt-2">{g}</p>
          <table className="w-full text-[12px]">
            <tbody>
              {cs.map(c => {
                const sel = contas[c.codigo];
                return (
                  <tr key={c.codigo} className={`border-t border-border align-top ${c.mudou ? 'bg-warning/5' : ''}`}>
                    <td className="py-1.5 pr-3 text-text-primary whitespace-nowrap">
                      <span className="text-text-muted">{c.codigo}</span> {c.nome}
                    </td>
                    <td className="py-1.5 pr-3 text-right text-text-secondary whitespace-nowrap">{brl(c.media)}/mês</td>
                    <td className="py-1.5 pr-3">
                      <select className="input text-[12px] py-1" value={sel.papel}
                        onChange={e => setContas({ ...contas, [c.codigo]: { ...sel, papel: e.target.value } })}>
                        {Object.entries(rev.papeis).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
                      </select>
                      {sel.papel === 'contrato' && (
                        <select className="input text-[12px] py-1 mt-1 block" value={sel.contrato ?? ''}
                          onChange={e => setContas({ ...contas, [c.codigo]: { ...sel, contrato: e.target.value } })}>
                          <option value="">qual contrato?</option>
                          {rev.contratos.map(k => <option key={k.id} value={k.id}>{k.servico} ({k.fornecedor})</option>)}
                        </select>
                      )}
                      {sel.papel === 'incorporada' && (
                        <select className="input text-[12px] py-1 mt-1 block" value={sel.destino ?? ''}
                          onChange={e => setContas({ ...contas, [c.codigo]: { ...sel, destino: e.target.value } })}>
                          <option value="">incorporada em…</option>
                          {rev.contas.filter(o => o.codigo !== c.codigo).map(o =>
                            <option key={o.codigo} value={o.codigo}>{o.codigo} {o.nome}</option>)}
                        </select>
                      )}
                    </td>
                    <td className="py-1.5 text-text-muted">
                      {alterado(sel.papel, c.sugerido) ? `alterado (sugestão: ${rev.papeis[c.sugerido]})` : c.motivo}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      ))}

      {erro && <p className="text-[12px] text-danger mt-2">{erro}</p>}
      <div className="flex items-center gap-3 mt-3">
        <button className="btn-primary text-[12px] flex items-center gap-1.5" disabled={salvando} onClick={confirmar}>
          {salvando ? <Loader2 size={13} className="animate-spin" /> : <CheckCircle2 size={13} />}
          Confirmar perfil e gerar a previsão
        </button>
        <span className="text-[11px] text-text-muted">Só Felipe ou Luciane podem confirmar.</span>
      </div>
    </div>
  );
}
