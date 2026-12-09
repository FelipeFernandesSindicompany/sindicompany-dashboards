import { spawn, spawnSync } from 'child_process';
import { existsSync, mkdirSync, readdirSync, readFileSync, writeFileSync } from 'fs';
import path from 'path';
import { randomUUID } from 'crypto';
import { DATA_DIR, PROJECT_ROOT } from './paths';

/**
 * Previsão Orçamentária: os documentos enviados vão para data/previsao/envios/<id>/entrada e o
 * `python -m previsao.processar` monta a planilha em .../saida (Realizado, rateio, previsão da adm.
 * e contratos lidos a cada envio). O estado em andamento fica em globalThis; o resultado final é
 * gravado em saida/resultado.json, para a lista de previsões sobreviver a reinícios.
 */
export const PREVISAO_DIR = path.join(DATA_DIR, 'previsao', 'envios');

export interface ResultadoPrevisao {
  arquivo: string;
  nome: string;
  condominio: string;
  ano: number;
  total_ano: number;
  cenarios: { nome: string; reajuste: number; resultado: number }[];
  pontos_atencao: string[];
  documentos: Record<string, string[]>;
  contratos: {
    id: string; servico: string; fornecedor: string; conta: string | null; valor_contrato: number | null;
    data_valor: string | null; indice: string | null; mes_aniversario: number | null; documento: string;
  }[];
  conferencia_ok: boolean;
  divergencias: string[];
  conferencia_documentos?: ConferenciaDocumentos;
}

export interface ConferenciaDocumentos {
  condominio: string;
  bloqueios: { arquivo: string; texto: string }[];
  avisos: { arquivo: string; texto: string }[];
  identificacao: Record<string, string>;
}

export interface ItemRevisao {
  papel: string; sugerido: string; motivo: string; do_perfil: boolean; mudou: boolean;
}
export interface RevisaoPerfil {
  codigo: string | null;
  condominio: string;
  novo: boolean;
  mudancas: { tipo: string; chave: string; texto: string }[];
  papeis: Record<string, string>;
  papeis_subconta: Record<string, string>;
  subcontas: (ItemRevisao & { nome: string })[];
  contas: (ItemRevisao & { codigo: string; nome: string; grupo: string; media: number; contrato?: string; destino?: string })[];
  contratos: { id: string; servico: string; fornecedor: string }[];
  confirmado_por?: string | null;
  confirmado_em?: string | null;
}

/** Quem pode confirmar o perfil de um condomínio (decisão de 09/12/2026: Felipe e Luciane). */
export const CONFIRMADORES = (process.env.PREVISAO_CONFIRMADORES ?? 'felipe,luciane').split(',').map(s => s.trim());

export interface JobPrevisao {
  id: string;
  estado: 'rodando' | 'concluido' | 'erro' | 'revisao';
  ano?: number;
  revisao?: RevisaoPerfil;
  etapa: string;
  iniciadoEm: string;
  terminadoEm?: string;
  arquivosEnviados: string[];
  log: string[];
  erro?: string;
  resultado?: ResultadoPrevisao;
  conferencia?: ConferenciaDocumentos;   // quando a conferência dos documentos bloqueou a geração
}

const jobs: Map<string, JobPrevisao> = ((globalThis as any).__jobsPrevisao ??= new Map<string, JobPrevisao>());

export function pastaEnvio(id: string) {
  if (!/^[0-9a-f-]{36}$/.test(id)) throw new Error('id inválido');
  return path.join(PREVISAO_DIR, id);
}

export function novoEnvio(): { id: string; entrada: string } {
  const id = randomUUID();
  const entrada = path.join(pastaEnvio(id), 'entrada');
  mkdirSync(entrada, { recursive: true });
  return { id, entrada };
}

function gravarEstado(job: JobPrevisao) {
  try {
    writeFileSync(path.join(pastaEnvio(job.id), 'estado.json'), JSON.stringify({ ...job, log: job.log.slice(-200) }), 'utf-8');
  } catch { /* ignore */ }
}

export function jobPrevisao(id: string): JobPrevisao | null {
  const vivo = jobs.get(id);
  if (vivo) return vivo;
  const arq = path.join(pastaEnvio(id), 'estado.json');
  if (!existsSync(arq)) return null;
  const salvo: JobPrevisao = JSON.parse(readFileSync(arq, 'utf-8'));
  if (salvo.estado === 'rodando') {           // processo perdido num reinício do admin
    salvo.estado = 'erro';
    salvo.erro = 'O processamento foi interrompido (reinício do sistema). Envie os documentos de novo.';
  }
  return salvo;
}

export function listarPrevisoes(): JobPrevisao[] {
  if (!existsSync(PREVISAO_DIR)) return [];
  return readdirSync(PREVISAO_DIR)
    .filter(id => /^[0-9a-f-]{36}$/.test(id))
    .map(id => jobPrevisao(id))
    .filter((j): j is JobPrevisao => !!j)
    .sort((a, b) => b.iniciadoEm.localeCompare(a.iniciadoEm));
}

export function iniciarPrevisao(args: { id: string; ano?: number; arquivos: string[] }) {
  const job: JobPrevisao = {
    id: args.id, estado: 'rodando', etapa: 'Iniciando', iniciadoEm: new Date().toISOString(),
    arquivosEnviados: args.arquivos, log: [], ano: args.ano,
  };
  jobs.set(args.id, job);
  gravarEstado(job);

  const base = pastaEnvio(args.id);
  const cli = ['-m', 'previsao.processar', path.join(base, 'entrada'), '--saida', path.join(base, 'saida'),
    ...(args.ano ? ['--ano', String(args.ano)] : [])];
  const child = spawn('python', cli, {
    cwd: PROJECT_ROOT, windowsHide: true, env: { ...process.env, PYTHONUTF8: '1' },
  });

  let resto = '';
  const linha = (raw: string) => {
    const l = raw.trim();
    if (!l || l.includes('FontBBox')) return;
    if (l.startsWith('RESULTADO: ')) {
      try { job.resultado = JSON.parse(l.slice(11)); } catch { /* ignore */ }
      return;
    }
    if (l.startsWith('REVISAO: ')) {
      try {
        const r = JSON.parse(l.slice(9));
        job.revisao = r.revisao;
        job.conferencia = r.conferencia_documentos;
      } catch { /* ignore */ }
      return;
    }
    if (l.startsWith('CONFERENCIA: ')) {
      try { job.conferencia = JSON.parse(l.slice(13)); } catch { /* ignore */ }
      return;
    }
    if (l.startsWith('ETAPA: ')) job.etapa = l.slice(7);
    if (l.startsWith('ERRO: ')) job.erro = l.slice(6);
    job.log.push(l);
    if (job.log.length > 400) job.log.splice(0, job.log.length - 400);
  };
  const chunk = (d: Buffer) => {
    const partes = (resto + d.toString('utf-8')).split('\n');
    resto = partes.pop() ?? '';
    partes.forEach(linha);
    gravarEstado(job);
  };
  child.stdout.on('data', chunk);
  child.stderr.on('data', chunk);

  // Leitura de contratos escaneados (OCR) pode levar alguns minutos na primeira vez; teto de 30 min.
  const timeout = setTimeout(() => { try { child.kill(); } catch { /* ignore */ } job.erro = 'Tempo limite de 30 minutos excedido'; }, 1_800_000);

  child.on('close', code => {
    clearTimeout(timeout);
    if (resto) linha(resto);
    job.terminadoEm = new Date().toISOString();
    if (job.revisao && !job.resultado) {
      job.estado = 'revisao';
      job.etapa = 'Aguardando a revisão do plano de contas';
    } else if (job.resultado) {
      job.estado = 'concluido';
      if (!job.resultado.conferencia_ok) job.erro = 'A conferência entre Excel e motor apontou diferenças (ver lista).';
    } else {
      job.estado = 'erro';
      job.erro ??= `Processo encerrado com código ${code}`;
    }
    gravarEstado(job);
  });
  child.on('error', err => {
    job.estado = 'erro'; job.erro = err.message; job.terminadoEm = new Date().toISOString();
    gravarEstado(job);
  });
}

/**
 * Grava o perfil confirmado (config/previsao/perfis/<codigo>.json, via python -m previsao.perfil) e
 * gera a previsão de novo com os mesmos documentos.
 */
export function confirmarPerfil(id: string, usuario: string,
  subcontas: Record<string, string>, contas: Record<string, Record<string, string | undefined>>): string | null {
  const job = jobPrevisao(id);
  if (!job || job.estado !== 'revisao' || !job.revisao) return 'Esta previsão não está aguardando revisão.';
  if (!job.revisao.codigo) return 'O código do condomínio não foi encontrado no Realizado; não dá para gravar o perfil.';
  const arq = path.join(pastaEnvio(id), 'saida', 'confirmacao.json');
  writeFileSync(arq, JSON.stringify({
    codigo: job.revisao.codigo, condominio: job.revisao.condominio, usuario, subcontas, contas,
  }), 'utf-8');
  const r = spawnSync('python', ['-m', 'previsao.perfil', 'salvar', arq], {
    cwd: PROJECT_ROOT, windowsHide: true, env: { ...process.env, PYTHONUTF8: '1' }, encoding: 'utf-8',
  });
  const saida = `${r.stdout ?? ''}${r.stderr ?? ''}`;
  if (r.status !== 0) return (saida.match(/ERRO: (.*)/)?.[1] ?? saida.trim()) || 'Falha ao gravar o perfil.';
  iniciarPrevisao({ id, ano: job.ano, arquivos: job.arquivosEnviados });
  return null;
}
