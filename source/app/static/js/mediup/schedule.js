/** 재접수 예약을 취소하기 위한 일회 용도 자격. 이 탭에만 보관한다. */
import { t } from '../i18n.js';

const prefix = 'mu.cancelSchedule.';

export function newProof(prior, attempt) {
    const key = prefix + prior;
    let saved;
    try { saved = JSON.parse(sessionStorage.getItem(key) || '{}'); }
    catch { throw new Error(t('mediup.schedule.storage_required')); }
    if (saved.attempt === attempt && /^[0-9a-f]{64}$/.test(saved.proof)) return saved.proof;
    const bytes = crypto.getRandomValues(new Uint8Array(32));
    const proof = Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
    try { sessionStorage.setItem(key, JSON.stringify({ attempt, proof })); }
    catch { throw new Error(t('mediup.schedule.storage_required')); }
    return proof;
}

export function keepProof(prior, successor, proof) {
    try {
        sessionStorage.setItem(prefix + prior + '.' + successor, proof);
        sessionStorage.removeItem(prefix + prior);
    } catch { /* 접수 응답 전에 저장한 예약 해제 자격으로 계속 취소할 수 있다. */ }
}

export function cancellationProof(prior, successor) {
    try {
        return sessionStorage.getItem(prefix + prior + '.' + successor) ||
            JSON.parse(sessionStorage.getItem(prefix + prior) || '{}').proof || null;
    } catch { return null; }
}

export function forgetProof(prior, successor) {
    try {
        sessionStorage.removeItem(prefix + prior + '.' + successor);
        sessionStorage.removeItem(prefix + prior);
    } catch { /* 서버에서 해제된 자격은 다시 예약을 실행할 수 없다. */ }
}
