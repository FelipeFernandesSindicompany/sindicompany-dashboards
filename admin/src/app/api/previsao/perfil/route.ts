import { NextRequest, NextResponse } from 'next/server';
import { validarTokenSessao } from '@/lib/auth';
import { CONFIRMADORES, confirmarPerfil } from '@/lib/previsaoProcessor';

export const dynamic = 'force-dynamic';

/** Confirma o perfil do condomínio (papel de cada subconta e conta) e gera a previsão. */
export async function POST(request: NextRequest) {
  try {
    const token = request.cookies.get('sc_admin_auth')?.value ?? '';
    const usuario = validarTokenSessao(token)?.usuario;
    if (!usuario || !CONFIRMADORES.includes(usuario)) {
      return NextResponse.json({ error: `Só ${CONFIRMADORES.join(' ou ')} podem confirmar o perfil do condomínio.` },
        { status: 403 });
    }
    const { id, subcontas, contas } = await request.json();
    if (typeof id !== 'string' || typeof subcontas !== 'object' || typeof contas !== 'object') {
      return NextResponse.json({ error: 'Dados incompletos' }, { status: 400 });
    }
    const erro = confirmarPerfil(id, usuario, subcontas, contas);
    if (erro) return NextResponse.json({ error: erro }, { status: 400 });
    return NextResponse.json({ ok: true });
  } catch (err: any) {
    return NextResponse.json({ error: err.message ?? 'Erro interno' }, { status: 500 });
  }
}
