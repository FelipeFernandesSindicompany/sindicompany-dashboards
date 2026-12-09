'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import {
  Calculator, Upload, Loader2, PlayCircle, Download, FileText, FileSpreadsheet, X, AlertTriangle, CheckCircle2,
} from 'lucide-react';
import RevisaoPerfil, { type Revisao } from './RevisaoPerfil';

interface Cenario { nome: string; reajuste: number; resultado: number }
interface Contrato {
  id: string; servico: string; fornecedor: string; conta: string | null; valor_contrato: number | null;
  data_valor: string | null; indice: string | null; mes_aniversario: number | null; documento: string;
}
interface ConfDocs {
  condominio: string;
  bloqueios: { arquivo: string; texto: string }[];
  avisos: { arquivo: string; texto: string }[];
  identificacao: Record<string, string>;
}
interface Resultado {
  nome: string; condominio: string; ano: number; total_ano: number; cenarios: Cenario[];
  pontos_atencao: string[]; documentos: Record<string, string[]>; contratos: Contrato[];
  conferencia_ok: boolean; divergencias: string[]; conferencia_documentos?: ConfDocs;
}
interface Job {
  id: string; estado: 'rodando' | 'concluido' | 'erro' | 'revisao'; revisao?: Revisao; etapa: string; iniciadoEm: string; terminadoEm?: string;
  arquivosEnviados: string[]; log: string[]; erro?: string; resultado?: Resultado; conferencia?: ConfDocs;
}
interface ItemLista {
  id: string; estado: Job['estado']; iniciadoEm: string; erro?: string; condominio?: string; ano?: number;
  total_ano?: number; nome?: string;
}

const TIPOS: Record<string, string> = {
  realizado: 'Demonstrativo do Realizado', rateio: 'Quadro de Rateio',
  previsao_adm: 'Previsão da administradora', contrato: 'Contratos',
};
const MESES = ['jan', 'fev', 'mar', 'abr', 'mai', 'jun', 'jul', 'ago', 'set', 'out', 'nov', 'dez'];

// Valores exatos, nunca arredondados (vão para a assembleia): moeda com centavos, reajuste com 4 casas.
const brl = (v: number) => v.toLocaleString('pt-BR', { style: 'currency', currency: 'BRL' });
const pct = (v: number) => `${(v * 100).toLocaleString('pt-BR', { minimumFractionDigits: 4, maximumFractionDigits: 4 })}%`;
const hora = (iso: string) => new Date(iso).toLocaleString('pt-BR', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' });

export default function PrevisaoPage() {
  const [arquivos, setArquivos] = useState<File[]>([]);
  const [ano, setAno] = useState('');
  const [arrastando, setArrastando] = useState(false);
  const [enviando, setEnviando] = useState(false);
  const [erro, setErro] = useState<string | null>(null);
  const [job, setJob] = useState<Job | null>(null);
  const [lista, setLista] = useState<ItemLista[]>([]);
  const timer = useRef<ReturnType<typeof setInterval> | null>(null);

  const carregarLista = useCallback(() => {
    fetch('/api/previsao/lista').then(r => r.json()).then(d => setLista(d.previsoes ?? [])).catch(() => {});
  }, []);

  const acompanhar = useCallback((id: string) => {
    if (timer.current) clearInterval(timer.current);
    const buscar = async () => {
      const r = await fetch(`/api/previsao/status?id=${id}`);
      if (!r.ok) return;
      const j: Job = await r.json();
      setJob(j);
      if (j.estado !== 'rodando' && timer.current) {
        clearInterval(timer.current);
        timer.current = null;
        carregarLista();
      }
    };
    buscar();
    timer.current = setInterval(buscar, 2000);
  }, [carregarLista]);

  useEffect(() => {
    carregarLista();
    return () => { if (timer.current) clearInterval(timer.current); };
  }, [carregarLista]);

  const adicionar = (fs: FileList | null) => {
    if (!fs) return;
    const novos = Array.from(fs).filter(f => /\.(pdf|xlsx|xlsm|xls)$/i.test(f.name));
    setArquivos(prev => [...prev, ...novos.filter(n => !prev.some(p => p.name === n.name && p.size === n.size))]);
  };

  const gerar = async () => {
    setErro(null);
    setEnviando(true);
    try {
      const fd = new FormData();
      arquivos.forEach(f => fd.append('arquivos', f));
      if (ano) fd.append('ano', ano);
      const r = await fetch('/api/previsao/iniciar', { method: 'POST', body: fd });
      const d = await r.json();
      if (!r.ok) throw new Error(d.error ?? 'Falha ao enviar');
      setArquivos([]);
      acompanhar(d.id);
    } catch (e: any) {
      setErro(e.message);
    } finally {
      setEnviando(false);
    }
  };

  const rodando = job?.estado === 'rodando';
  const res = job?.resultado;

  return (
    <div className="p-4 sm:p-8 page-enter max-w-5xl">
      <div className="mb-5 sm:mb-6">
        <h1 className="text-xl sm:text-2xl font-bold text-text-primary flex items-center gap-2">
          <Calculator size={22} className="text-accent" />
          Previsão Orçamentária
        </h1>
        <p className="text-text-muted text-[12px] sm:text-[13px] mt-1">
          Envie os documentos do condomínio e receba a planilha da previsão pronta: Demonstrativo do Realizado (12 meses),
          Quadro de Rateio, a planilha de previsão da administradora (opcional) e os contratos dos fornecedores.
          O tipo de cada arquivo é reconhecido pelo conteúdo; contratos escaneados são lidos por OCR. Índices vêm do
          Banco Central (Focus) e as tarifas e a CCT, das publicações oficiais.
        </p>
      </div>

      {/* Envio */}
      <div className="card p-4 mb-4 space-y-3">
        <div
          onDragOver={e => { e.preventDefault(); setArrastando(true); }}
          onDragLeave={() => setArrastando(false)}
          onDrop={e => { e.preventDefault(); setArrastando(false); adicionar(e.dataTransfer.files); }}
          className={`rounded-xl border-2 border-dashed p-6 text-center transition-colors ${
            arrastando ? 'border-accent bg-accent/5' : 'border-border'}`}>
          <Upload size={22} className="mx-auto text-text-muted mb-2" />
          <p className="text-[13px] text-text-secondary">Arraste todos os documentos aqui</p>
          <label className="btn-ghost text-[12px] cursor-pointer inline-flex items-center gap-1.5 mt-2">
            ou selecione os arquivos (PDF ou Excel)
            <input type="file" multiple accept=".pdf,.xlsx,.xlsm,.xls" className="hidden"
              onChange={e => { adicionar(e.target.files); e.target.value = ''; }} />
          </label>
        </div>

        {arquivos.length > 0 && (
          <div className="space-y-1">
            {arquivos.map((f, i) => (
              <div key={`${f.name}-${i}`} className="flex items-center gap-2 text-[12px] text-text-secondary">
                {/\.pdf$/i.test(f.name) ? <FileText size={13} className="text-red-400" /> : <FileSpreadsheet size={13} className="text-green-400" />}
                <span className="truncate flex-1">{f.name}</span>
                <button className="text-text-muted hover:text-danger" title="Remover"
                  onClick={() => setArquivos(arquivos.filter((_, k) => k !== i))}><X size={13} /></button>
              </div>
            ))}
          </div>
        )}

        <div className="flex items-center gap-3 flex-wrap">
          <label className="text-[12px] text-text-muted">Ano da previsão</label>
          <input className="input w-28" placeholder="automático" value={ano} inputMode="numeric"
            onChange={e => setAno(e.target.value.replace(/\D/g, '').slice(0, 4))} />
          <span className="text-[11px] text-text-muted">Em branco: o ano seguinte ao último mês do Realizado.</span>
          <button className="btn-primary text-[12px] flex items-center gap-1.5 ml-auto"
            disabled={enviando || rodando || arquivos.length === 0} onClick={gerar}>
            {enviando || rodando ? <Loader2 size={13} className="animate-spin" /> : <PlayCircle size={13} />}
            Gerar previsão
          </button>
        </div>
        {erro && <p className="text-[12px] text-danger">{erro}</p>}
      </div>

      {/* Andamento */}
      {job && rodando && (
        <div className="card p-4 mb-4">
          <p className="text-[13px] font-semibold text-text-primary flex items-center gap-2">
            <Loader2 size={14} className="animate-spin" /> {job.etapa}
          </p>
          <p className="text-[12px] text-text-secondary mt-1">
            Iniciada às {hora(job.iniciadoEm)}. Contratos escaneados levam alguns minutos na primeira leitura;
            esta tela atualiza sozinha.
          </p>
          <div className="font-mono text-[11px] space-y-0.5 max-h-40 overflow-y-auto bg-bg-base rounded-lg p-2 mt-2">
            {job.log.map((l, i) => <p key={i} className="text-text-secondary break-all">{l}</p>)}
          </div>
        </div>
      )}

      {job?.estado === 'revisao' && job.revisao && (
        <RevisaoPerfil key={job.id + (job.terminadoEm ?? '')} id={job.id} rev={job.revisao}
          onConfirmado={() => acompanhar(job.id)} />
      )}

      {job?.estado === 'erro' && (
        <div className="card p-4 mb-4 border border-danger/40">
          <p className="text-[13px] font-semibold text-danger">A previsão não foi gerada</p>
          <p className="text-[12px] text-text-secondary mt-1">{job.erro}</p>
          {job.conferencia && job.conferencia.bloqueios.length > 0 && (
            <div className="mt-3 space-y-1.5">
              <p className="text-[12px] text-text-muted">Documentos que não batem com o {job.conferencia.condominio}:</p>
              {job.conferencia.bloqueios.map((b, i) => (
                <div key={i} className="flex gap-2 text-[12px]">
                  <X size={13} className="text-danger flex-shrink-0 mt-0.5" />
                  <p><span className="font-semibold text-text-primary">{b.arquivo}</span>
                    <span className="text-text-secondary"> — {b.texto}</span></p>
                </div>
              ))}
              {job.conferencia.avisos.map((b, i) => (
                <div key={`a${i}`} className="flex gap-2 text-[12px]">
                  <AlertTriangle size={13} className="text-warning flex-shrink-0 mt-0.5" />
                  <p><span className="font-semibold text-text-primary">{b.arquivo}</span>
                    <span className="text-text-secondary"> — {b.texto}</span></p>
                </div>
              ))}
            </div>
          )}
          {!job.conferencia && job.log.length > 0 && (
            <div className="font-mono text-[11px] space-y-0.5 max-h-40 overflow-y-auto bg-bg-base rounded-lg p-2 mt-2">
              {job.log.map((l, i) => <p key={i} className="text-text-secondary break-all">{l}</p>)}
            </div>
          )}
        </div>
      )}

      {/* Resultado */}
      {res && job?.estado === 'concluido' && (
        <>
          <div className="card p-4 mb-4">
            <div className="flex items-start justify-between gap-3 flex-wrap">
              <div>
                <p className="text-[15px] font-bold text-text-primary">{res.condominio} — Previsão {res.ano}</p>
                <p className="text-[12px] text-text-muted mt-0.5">Despesa prevista no ano: <span className="text-text-primary font-semibold">{brl(res.total_ano)}</span></p>
              </div>
              <a className="btn-primary text-[12px] flex items-center gap-1.5" href={`/api/previsao/arquivo?id=${job.id}`}>
                <Download size={13} /> Baixar planilha
              </a>
            </div>
            <p className={`text-[12px] mt-2 flex items-center gap-1.5 ${res.conferencia_ok ? 'text-success' : 'text-warning'}`}>
              {res.conferencia_ok ? <CheckCircle2 size={13} /> : <AlertTriangle size={13} />}
              {res.conferencia_ok ? 'Planilha recalculada no Excel e conferida com o motor: OK.'
                : `A conferência Excel x motor apontou ${res.divergencias.length} diferença(s).`}
            </p>
            {!res.conferencia_ok && (
              <ul className="text-[11px] text-text-secondary mt-1 list-disc pl-5">
                {res.divergencias.map((d, i) => <li key={i}>{d}</li>)}
              </ul>
            )}
            <table className="w-full text-[12px] mt-3">
              <thead>
                <tr className="text-text-muted text-left">
                  <th className="font-medium py-1">Cenário</th>
                  <th className="font-medium py-1 text-right">Reajuste</th>
                  <th className="font-medium py-1 text-right">Resultado da Ordinária no ano</th>
                </tr>
              </thead>
              <tbody>
                {res.cenarios.map(c => (
                  <tr key={c.nome} className="border-t border-border">
                    <td className="py-1.5 text-text-primary">{c.nome}</td>
                    <td className="py-1.5 text-right font-semibold text-text-primary">{pct(c.reajuste)}</td>
                    <td className={`py-1.5 text-right ${c.resultado < -0.005 ? 'text-danger' : 'text-text-secondary'}`}>{brl(c.resultado)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {(res.conferencia_documentos?.avisos.length ?? 0) > 0 && (
            <div className="card p-4 mb-4 border border-warning/40">
              <p className="text-[13px] font-semibold text-warning mb-2 flex items-center gap-1.5">
                <AlertTriangle size={14} /> Conferir nos documentos enviados
              </p>
              <div className="space-y-1.5">
                {res.conferencia_documentos!.avisos.map((b, i) => (
                  <p key={i} className="text-[12px]"><span className="font-semibold text-text-primary">{b.arquivo}</span>
                    <span className="text-text-secondary"> — {b.texto}</span></p>
                ))}
              </div>
              <p className="text-[11px] text-text-muted mt-2">Estes avisos também entraram nos pontos de atenção da planilha.</p>
            </div>
          )}

          <div className="card p-4 mb-4">
            <p className="text-[13px] font-semibold text-text-primary mb-2">Pontos de atenção</p>
            <ol className="space-y-1.5 text-[12px] text-text-secondary list-decimal pl-5">
              {res.pontos_atencao.map((p, i) => <li key={i}>{p.replace(/^\d+\.\s*/, '')}</li>)}
            </ol>
          </div>

          <div className="card p-4 mb-4 overflow-x-auto">
            <p className="text-[13px] font-semibold text-text-primary mb-1">Contratos lidos dos documentos</p>
            <p className="text-[11px] text-text-muted mb-2">
              Quando o contrato não traz o valor, a data ou o índice, a previsão usa o que foi pago no Realizado e avisa nos pontos de atenção.
            </p>
            <table className="w-full text-[12px] min-w-[640px]">
              <thead>
                <tr className="text-text-muted text-left">
                  <th className="font-medium py-1">Serviço</th>
                  <th className="font-medium py-1">Fornecedor</th>
                  <th className="font-medium py-1">Conta</th>
                  <th className="font-medium py-1 text-right">Valor do contrato</th>
                  <th className="font-medium py-1">Índice</th>
                  <th className="font-medium py-1">Aniversário</th>
                </tr>
              </thead>
              <tbody>
                {res.contratos.map(c => (
                  <tr key={c.id} className="border-t border-border align-top" title={c.documento}>
                    <td className="py-1.5 text-text-primary">{c.servico}</td>
                    <td className="py-1.5 text-text-secondary">{c.fornecedor}</td>
                    <td className="py-1.5 text-text-secondary">{c.conta ?? <span className="text-warning">não achada</span>}</td>
                    <td className="py-1.5 text-right text-text-secondary">
                      {c.valor_contrato != null ? `${brl(c.valor_contrato)}${c.data_valor ? ` (${c.data_valor})` : ''}` : '—'}
                    </td>
                    <td className="py-1.5 text-text-secondary">{c.indice ?? 'sem reajuste'}</td>
                    <td className="py-1.5 text-text-secondary">{c.mes_aniversario ? MESES[c.mes_aniversario - 1] : '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <div className="card p-4 mb-4">
            <p className="text-[13px] font-semibold text-text-primary mb-2">Documentos reconhecidos e condomínio de cada um</p>
            <div className="grid sm:grid-cols-2 gap-2 text-[12px]">
              {Object.entries(res.documentos).filter(([, v]) => v.length).map(([t, v]) => (
                <div key={t}>
                  <p className="text-text-muted">{TIPOS[t] ?? t}</p>
                  {v.map(n => {
                    const ident = res.conferencia_documentos?.identificacao[n];
                    return (
                      <p key={n} className="text-text-secondary truncate" title={n}>
                        {n}
                        {ident && <span className={ident === 'não identificado' ? 'text-warning' : 'text-text-muted'}> · {ident}</span>}
                      </p>
                    );
                  })}
                </div>
              ))}
            </div>
          </div>
        </>
      )}

      {/* Previsões anteriores */}
      {lista.length > 0 && (
        <div className="card p-4">
          <p className="text-[13px] font-semibold text-text-primary mb-2">Previsões geradas</p>
          <div className="space-y-1">
            {lista.map(p => (
              <button key={p.id} onClick={() => acompanhar(p.id)}
                className={`w-full text-left flex items-center gap-3 px-2 py-1.5 rounded-lg hover:bg-bg-hover text-[12px] ${
                  job?.id === p.id ? 'bg-bg-hover' : ''}`}>
                <span className="text-text-muted w-28 flex-shrink-0">{hora(p.iniciadoEm)}</span>
                <span className="flex-1 truncate text-text-primary">
                  {p.condominio ? `${p.condominio} — ${p.ano}` : p.estado === 'rodando' ? 'Em andamento…' : 'Não gerada'}
                </span>
                {p.total_ano != null && <span className="text-text-secondary">{brl(p.total_ano)}</span>}
                {p.estado === 'erro' && <span className="text-danger">erro</span>}
                {p.estado === 'revisao' && <span className="text-warning">aguardando revisão</span>}
                {p.estado === 'rodando' && <Loader2 size={12} className="animate-spin text-text-muted" />}
              </button>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
