/**
 * 의료진 검색 선택 칸(03.02 ②, 03.01 ⑭ 넘겨받을 의료진, 03.02b ⑩). 검색 입력칸과 선택 상자를 한 칸(role=combobox)으로 쓴다.
 * 초점은 늘 입력칸에 두고 목록에서 고른 자리는 aria-activedescendant 로 알린다.
 * 이름 · 진료과로 좁히고, 이미 고른 사람은 검색어와 맞지 않아도 목록에 남긴다(12-16 PO).
 */

import { t } from '../i18n.js';
import { h, icon } from './ui.js';

/**
 * personCombo({ id, describedBy, optional, onChange, onQuery })
 * optional: 칸을 비우고 떠나면 고른 사람을 푼다. onQuery: 입력할 때마다 서버에서 좁혀 받는 화면이 setItems 를 다시 부른다.
 */
export function personCombo({ id, describedBy, optional = false, onChange, onQuery }) {
    let items = null;
    let chosen = null;
    let words = '';
    let active = -1;
    const listId = `${id}-listbox`;
    const text = (person) => t('clinician.intake.assignee_option', { name: person.name, dept: person.dept || '' });
    const list = h('ul', { id: listId, role: 'listbox', class: 'cl-intake__assignee-list', 'aria-label': t('clinician.intake.assignee_search') });
    list.hidden = true;
    const input = h('input', {
        class: 'field__input', id, type: 'text', maxlength: '40', autocomplete: 'off',
        role: 'combobox', 'aria-expanded': 'false', 'aria-haspopup': 'listbox', 'aria-autocomplete': 'list',
        'aria-controls': listId, 'aria-describedby': describedBy, placeholder: t('clinician.intake.assignee_search'),
    });
    const node = h('div', { class: 'cl-intake__combobox' }, input, icon('chevron-down'), list);

    const shown = () => {
        const found = (items || []).filter((person) => person.ref === chosen?.ref || !words || `${person.name} ${person.dept || ''}`.toLowerCase().includes(words));
        return chosen && !found.some((person) => person.ref === chosen.ref) ? [chosen, ...found] : found;
    };
    const options = () => [...list.children];
    function mark(index) {
        const all = options();
        active = all.length ? (index + all.length) % all.length : -1;
        for (const [i, option] of all.entries()) option.classList.toggle('is-active', i === active);
        if (active < 0) { input.removeAttribute('aria-activedescendant'); return; }
        input.setAttribute('aria-activedescendant', all[active].id);
        all[active].scrollIntoView({ block: 'nearest' });
    }
    function draw() {
        list.replaceChildren(...shown().map((person) => {
            const option = h('li', {
                role: 'option', id: `${id}-option-${person.ref}`, dataset: { ref: person.ref },
                'aria-selected': person.ref === chosen?.ref ? 'true' : 'false',
            }, text(person));
            // 입력칸이 초점을 잃기 전에 고르기가 먼저 일어나게 mousedown 에서 처리한다
            option.addEventListener('mousedown', (event) => { event.preventDefault(); choose(person); });
            return option;
        }));
        active = -1;
        input.removeAttribute('aria-activedescendant');
    }
    function open() {
        if (!items) return;
        draw();
        list.hidden = false;
        input.setAttribute('aria-expanded', 'true');
    }
    function close() {
        list.hidden = true;
        input.setAttribute('aria-expanded', 'false');
        input.removeAttribute('aria-activedescendant');
        words = '';
        input.value = chosen ? text(chosen) : '';
    }
    function choose(person) {
        const changed = person?.ref !== chosen?.ref;
        chosen = person;
        close();
        if (changed) onChange?.(chosen?.ref || '');
    }
    input.addEventListener('focus', () => { open(); input.select(); });
    input.addEventListener('click', () => { if (list.hidden) open(); });
    input.addEventListener('input', () => {
        words = input.value.trim().toLowerCase();
        open();
        onQuery?.();
    });
    // 고르지 않고 떠나면 칸 값은 지금 고른 사람으로 되돌린다. 비워 두면 풀리는 칸(optional)은 비운 채로 둔다
    input.addEventListener('blur', () => { if (optional && chosen && !input.value.trim()) choose(null); else close(); });
    input.addEventListener('keydown', (event) => {
        if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
            event.preventDefault();
            if (list.hidden) open();
            mark(active < 0 ? (event.key === 'ArrowDown' ? 0 : -1) : active + (event.key === 'ArrowDown' ? 1 : -1));
        }
        if (event.key === 'Enter' && !list.hidden) {
            event.preventDefault();
            const option = options()[active < 0 ? 0 : active];
            const person = option && shown().find((one) => one.ref === option.dataset.ref);
            if (person) choose(person);
        }
        // 목록이 열려 있을 때 Esc 는 목록만 닫는다(대화상자는 그대로)
        if (event.key === 'Escape' && !list.hidden) { event.preventDefault(); close(); }
    });

    return {
        node,
        input,
        value: () => chosen?.ref || '',
        /** 지금 입력 중인 검색어. 목록이 닫혀 있으면 빈 글자 */
        query: () => (list.hidden ? '' : words),
        /** 목록을 바꾼다. 값이 null 이면 아직 불러오지 못한 상태 */
        setItems(next) {
            items = next;
            if (!next) { list.replaceChildren(); return; }
            if (chosen) chosen = next.find((person) => person.ref === chosen.ref) || chosen;
            if (list.hidden && document.activeElement === input) open();
            else draw();
        },
        /** 처음 값(의료진 본인). onChange 는 부르지 않는다 */
        set(ref) {
            chosen = (items || []).find((person) => person.ref === ref) || null;
            if (list.hidden) input.value = chosen ? text(chosen) : '';
        },
        fail(failed) { if (failed) input.setAttribute('aria-invalid', 'true'); else input.removeAttribute('aria-invalid'); },
    };
}
