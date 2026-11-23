/* 交割单：左 K 线 + 右按股票分组；原月度图表/报告收在下方折叠 */
import { h, clear, fmt } from '../util.js?v=20261106bg';
import { API } from '../api.js?v=20261106bg';
import { WorkspaceView } from './workspace.js?v=20261106bg';

const MONTH_ALL = '__all__';
const money = (v) => `${Number(v) >= 0 ? '+' : ''}${fmt(Number(v || 0), 2)}`;

function svgCurve(points) {
    if (!points || !points.length) return '<div class="jgd-empty">暂无数据</div>';
    const W = 620, H = 190, pad = 26;
    const vals = points.map((p) => Number(p.cum));
    const min = Math.min(0, ...vals), max = Math.max(0, ...vals);
    const span = max - min || 1;
    const x = (i) => pad + (i / Math.max(1, points.length - 1)) * (W - pad * 2);
    const y = (v) => pad + (1 - (v - min) / span) * (H - pad * 2);
    const line = points.map((p, i) => `${x(i).toFixed(1)},${y(p.cum).toFixed(1)}`).join(' ');
    const zeroY = y(0).toFixed(1);
    const last = vals[vals.length - 1];
    return `<svg viewBox="0 0 ${W} ${H}" class="jgd-svg" preserveAspectRatio="none">
      <line x1="${pad}" y1="${zeroY}" x2="${W - pad}" y2="${zeroY}" stroke="#475569" stroke-dasharray="4 4"/>
      <polyline points="${line}" fill="none" stroke="${last >= 0 ? '#ef4444' : '#22c55e'}" stroke-width="2"/>
      <text x="${pad}" y="14" fill="#64748b" font-size="10">${money(max)}</text>
      <text x="${pad}" y="${H - 6}" fill="#64748b" font-size="10">${money(min)}</text>
    </svg>`;
}

function svgMonthly(rows) {
    if (!rows || !rows.length) return '<div class="jgd-empty">暂无数据</div>';
    const W = 620, H = 210, pad = 28;
    const vals = rows.map((r) => Number(r.pnl) || 0);
    const maxAbs = Math.max(1, ...vals.map((v) => Math.abs(v)));
    const zero = H / 2;
    const bw = (W - pad * 2) / Math.max(1, rows.length) * 0.62;
    const step = (W - pad * 2) / Math.max(1, rows.length);
    let bars = '';
    rows.forEach((r, i) => {
        const v = Number(r.pnl) || 0;
        const hgt = (Math.abs(v) / maxAbs) * (H / 2 - 26);
        const cx = pad + step * i + step / 2;
        const y = v >= 0 ? zero - hgt : zero;
        bars += `<rect x="${(cx - bw / 2).toFixed(1)}" y="${y.toFixed(1)}" width="${bw.toFixed(1)}" height="${Math.max(1, hgt).toFixed(1)}" fill="${v >= 0 ? '#ef4444' : '#22c55e'}" opacity=".85"><title>${r.label} ${money(v)}</title></rect>`;
        if (rows.length <= 14 || i % Math.ceil(rows.length / 8) === 0) {
            bars += `<text x="${cx.toFixed(1)}" y="${H - 4}" fill="#64748b" font-size="9" text-anchor="middle">${r.label.slice(2)}</text>`;
        }
    });
    return `<svg viewBox="0 0 ${W} ${H}" class="jgd-svg" preserveAspectRatio="none">
      <line x1="${pad}" y1="${zero}" x2="${W - pad}" y2="${zero}" stroke="#475569"/>${bars}</svg>`;
}

function svgHistogram(rows) {
    if (!rows || !rows.length) return '<div class="jgd-empty">暂无数据</div>';
    const W = 620, H = 190, pad = 24;
    const max = Math.max(1, ...rows.map((r) => Number(r.count) || 0));
    const bw = (W - pad * 2) / rows.length * 0.62;
    const step = (W - pad * 2) / rows.length;
    let bars = '';
    rows.forEach((r, i) => {
        const n = Number(r.count) || 0;
        const hgt = (n / max) * (H - 58);
        const cx = pad + step * i + step / 2;
        const y = H - 26 - hgt;
        bars += `<rect x="${(cx - bw / 2).toFixed(1)}" y="${y.toFixed(1)}" width="${bw.toFixed(1)}" height="${Math.max(1, hgt).toFixed(1)}" fill="#60a5fa" opacity=".8"><title>${r.label}: ${n}</title></rect>`;
        bars += `<text x="${cx.toFixed(1)}" y="${H - 10}" fill="#64748b" font-size="9" text-anchor="middle">${r.label.replace('%', '')}</text>`;
        bars += `<text x="${cx.toFixed(1)}" y="${(y - 3).toFixed(1)}" fill="#94a3b8" font-size="9" text-anchor="middle">${n || ''}</text>`;
    });
    return `<svg viewBox="0 0 ${W} ${H}" class="jgd-svg" preserveAspectRatio="none">${bars}</svg>`;
}

const pad2 = (n) => String(n).padStart(2, '0');
const ymdOf = (date, delta = 0) => {
    const s = String(date || '').replace(/-/g, '');
    if (s.length !== 8) return '';
    const d = new Date(Date.UTC(+s.slice(0, 4), +s.slice(4, 6) - 1, +s.slice(6, 8) + delta));
    return `${d.getUTCFullYear()}${pad2(d.getUTCMonth() + 1)}${pad2(d.getUTCDate())}`;
};
const tradeTs = (t) => {
    const d = String(t.date || '').replace(/-/g, '');
    if (d.length !== 8) return null;
    const hm = String(t.time || '00:00:00').split(':');
    return Date.UTC(+d.slice(0, 4), +d.slice(4, 6) - 1, +d.slice(6, 8),
        +(hm[0] || 0), +(hm[1] || 0), +(hm[2] || 0)) / 1000;
};

function svgBucketBars(rows, valueKey, titleFmt) {
    if (!rows || !rows.length) return '<div class="jgd-empty">暂无数据</div>';
    const W = 620, H = 180, pad = 30;
    const vals = rows.map((r) => Number(r[valueKey]) || 0);
    const maxAbs = Math.max(1, ...vals.map((v) => Math.abs(v)));
    const zero = H / 2;
    const step = (W - pad * 2) / rows.length;
    const bw = step * 0.58;
    let bars = '';
    rows.forEach((r, i) => {
        const v = Number(r[valueKey]) || 0;
        const hgt = (Math.abs(v) / maxAbs) * (H / 2 - 28);
        const cx = pad + step * i + step / 2;
        const y = v >= 0 ? zero - hgt : zero;
        bars += `<rect x="${(cx - bw / 2).toFixed(1)}" y="${y.toFixed(1)}" width="${bw.toFixed(1)}" height="${Math.max(1, hgt).toFixed(1)}" fill="${v >= 0 ? '#ef4444' : '#22c55e'}" opacity=".82"><title>${r.label} ${titleFmt(r)}</title></rect>`;
        bars += `<text x="${cx.toFixed(1)}" y="${H - 5}" fill="#94a3b8" font-size="9" text-anchor="middle">${r.label}</text>`;
        bars += `<text x="${cx.toFixed(1)}" y="${(v >= 0 ? y - 3 : y + hgt + 11).toFixed(1)}" fill="${v >= 0 ? '#fca5a5' : '#86efac'}" font-size="8.5" text-anchor="middle">${v >= 0 ? '+' : ''}${v.toFixed(v % 1 ? 2 : 0)}</text>`;
    });
    return `<svg viewBox="0 0 ${W} ${H}" class="jgd-svg" preserveAspectRatio="none">
      <line x1="${pad}" y1="${zero}" x2="${W - pad}" y2="${zero}" stroke="#475569"/>${bars}</svg>`;
}

function svgWeekday(rows) {
    if (!rows || !rows.length) return '<div class="jgd-empty">暂无数据</div>';
    const W = 620, H = 180, pad = 30;
    const step = (W - pad * 2) / rows.length;
    const bw = step * 0.55;
    const maxPnl = Math.max(1, ...rows.map((r) => Math.abs(Number(r.pnl) || 0)));
    let bars = '';
    rows.forEach((r, i) => {
        const wr = Number(r.winRate) || 0;
        const pnl = Number(r.pnl) || 0;
        const hgt = (wr / 100) * (H - 66);
        const cx = pad + step * i + step / 2;
        const y = H - 32 - hgt;
        bars += `<rect x="${(cx - bw / 2).toFixed(1)}" y="${y.toFixed(1)}" width="${bw.toFixed(1)}" height="${Math.max(1, hgt).toFixed(1)}" fill="#60a5fa" opacity=".78"><title>${r.label} 胜率 ${wr.toFixed(1)}% / ${pnl >= 0 ? '+' : ''}${pnl.toFixed(0)}元</title></rect>`;
        bars += `<text x="${cx.toFixed(1)}" y="${(y - 4).toFixed(1)}" fill="#94a3b8" font-size="9" text-anchor="middle">${wr.toFixed(0)}%</text>`;
        bars += `<text x="${cx.toFixed(1)}" y="${(H - 6)}" fill="#94a3b8" font-size="9" text-anchor="middle">${r.label}</text>`;
        bars += `<text x="${cx.toFixed(1)}" y="${(H - 19)}" fill="${pnl >= 0 ? '#fca5a5' : '#86efac'}" font-size="8" text-anchor="middle">${pnl >= 0 ? '+' : ''}${(pnl / 1000).toFixed(1)}k</text>`;
    });
    return `<svg viewBox="0 0 ${W} ${H}" class="jgd-svg" preserveAspectRatio="none">${bars}</svg>`;
}

function svgHold(rows) {
    return svgBucketBars(rows, 'pnl', (r) => `${r.rounds}回合 ${r.pnl >= 0 ? '+' : ''}${r.pnl.toFixed(0)}元`);
}

export class JgdView {
    constructor(root, ctx) {
        this.root = root;
        this.ctx = ctx;
        this.data = null;
        this.month = MONTH_ALL;
        this.sort = 'recent';
        this._monthInit = false;
        this.selectedCode = null;
        this.selectedName = '';
        this.ws = null;
        this._built = false;
        this._groups = [];
    }

    mount() {
        if (!this._built) { this._built = true; this._build(); }
        this.load();
    }

    _build() {
        clear(this.root);
        this.monthSel = h('select', { class: 'sel', onchange: () => { this.month = this.monthSel.value; this._renderGroups(); } });
        this.refreshBtn = h('button', { class: 'btn btn-xs ghost', onclick: () => this.load(true) }, '刷新');
        this.metricsEl = h('div', { class: 'jgd-metrics' });
        this.noteEl = h('div', { class: 'jgd-note' });
        this.klineHost = h('div', { class: 'jgd-kline-host' });
        this.klineTip = h('div', { class: 'jgd-kline-tip', hidden: true });
        this.groupHost = h('div', { class: 'jgd-group-body' });
        this.groupMeta = h('div', { class: 'jgd-group-meta' });
        this.sortBtns = {
            recent: h('button', { class: 'btn btn-xs btn-primary', onclick: () => this._setSort('recent') }, '最近成交'),
            pnl: h('button', { class: 'btn btn-xs ghost', onclick: () => this._setSort('pnl') }, '按盈亏'),
        };
        this.monthlyEl = h('div', { class: 'jgd-chart-body' });
        this.curveEl = h('div', { class: 'jgd-chart-body' });
        this.histEl = h('div', { class: 'jgd-chart-body' });
        this.topEl = h('div', { class: 'jgd-top-body' });
        this.reportEl = h('div', { class: 'jgd-report' });
        this.metricsFold = h('details', { class: 'jgd-metrics-fold' },
            h('summary', {}, '原指标卡（9项，点击展开）'), this.metricsEl);
        this.ultraDiagEl = h('div', { class: 'jgd-ultra-diag' });
        this.ultraChartsEl = h('div', { class: 'jgd-ultra-charts' });
        this.ultraRulesEl = h('div', { class: 'jgd-ultra-rules' });
        this.ultraEl = h('div', { class: 'panel-block jgd-ultra-panel' },
            h('div', { class: 'panel-head' }, '超短线作战诊断', h('span', { class: 'hint' }, '按买卖时点 / 持有天数 / 星期 / 行为统计，规则化推断')),
            h('div', { class: 'jgd-ultra-body' },
                this.ultraDiagEl, this.ultraChartsEl, this.ultraRulesEl));
        this.patternTableEl = h('div', { class: 'jgd-pattern-scroll' });
        this.goodEl = h('div', { class: 'jgd-pattern-list good' });
        this.badEl = h('div', { class: 'jgd-pattern-list bad' });
        this.diagEl = h('div', { class: 'jgd-pattern-list diag' });
        this.patternEl = h('div', { class: 'panel-block jgd-pattern-panel' },
            h('div', { class: 'panel-head' }, '交易模式表现（规则化推断）',
                h('span', { class: 'hint' }, '买入时点 × 买入日涨幅 × 区间位置 × 持有期 × 加仓/摊平 × 同股重复')),
            h('div', { class: 'jgd-pattern-body' },
                h('div', { class: 'jgd-pattern-main' }, this.patternTableEl),
                h('div', { class: 'jgd-pattern-side' }, this.goodEl, this.badEl, this.diagEl)));
        this.extraEl = h('details', { class: 'jgd-extra' },
            h('summary', {}, '原月度图表（历史保留，展开）'),
            h('div', { class: 'jgd-extra-body' },
                h('div', { class: 'jgd-grid' },
                    h('div', { class: 'panel-block jgd-chart-panel' },
                        h('div', { class: 'panel-head' }, '月度盈亏（毛收益）'), this.monthlyEl),
                    h('div', { class: 'panel-block jgd-chart-panel' },
                        h('div', { class: 'panel-head' }, '累计实现盈亏曲线'), this.curveEl),
                    h('div', { class: 'panel-block jgd-chart-panel' },
                        h('div', { class: 'panel-head' }, '单笔收益分布'), this.histEl),
                    h('div', { class: 'panel-block jgd-side-panel' },
                        h('div', { class: 'panel-head' }, 'Top 10 盈利 / 亏损回合'), this.topEl))));
        this.pageEl = h('div', { class: 'view-pad jgd-page' },
            h('div', { class: 'page-head' },
                h('div', {}, h('div', { class: 'page-title' }, '交割单'),
                    h('div', { class: 'page-sub' }, '超短线作战视角 · 毛收益（无手续费） · 左K线买卖点 · 右按股票分组 · 规则化推断（时点/持有/行为）')),
                h('div', { class: 'spacer' }),
                h('div', { class: 'jgd-controls' }, h('span', { class: 'tool-label' }, '月份'), this.monthSel, this.refreshBtn)),
            this.noteEl, this.metricsFold,
            h('div', { class: 'jgd-kline-split' },
                h('div', { class: 'panel-block jgd-kline-panel' },
                    h('div', { class: 'panel-head' }, 'K 线（买 B↑ 红 / 卖 S↓ 绿）', h('span', { class: 'hint' }, '默认 5m 最近约 10 个交易日 · 可切 1D')),
                    h('div', { class: 'panel-body jgd-kline-body' }, this.klineHost, this.klineTip)),
                h('div', { class: 'panel-block jgd-group-panel' },
                    h('div', { class: 'panel-head' }, '按股票分组',
                        h('span', { class: 'hint' }, '点组头切股 · 点成交定位'),
                        h('div', { class: 'jgd-sort' }, this.sortBtns.recent, this.sortBtns.pnl)),
                    this.groupMeta, this.groupHost)),
            this.ultraEl,
            this.extraEl);
        this.root.appendChild(this.pageEl);
    }

    _setSort(kind) {
        this.sort = kind;
        this.sortBtns.recent.className = 'btn btn-xs ' + (kind === 'recent' ? 'btn-primary' : 'ghost');
        this.sortBtns.pnl.className = 'btn btn-xs ' + (kind === 'pnl' ? 'btn-primary' : 'ghost');
        this._renderGroups();
    }

    async load(refresh = false) {
        this.noteEl.className = 'jgd-note loading';
        this.noteEl.textContent = '加载中…';
        try {
            const d = await API.jgd(!!refresh);
            if (!d || !d.ok) throw new Error((d && d.error) || '交割单解析失败');
            this.data = d;
            this.noteEl.className = 'jgd-note';
            this.noteEl.textContent = `毛收益（无手续费）· 实际成交 ${d.summary.tradeCount} 笔（买 ${d.summary.buyCount} / 卖 ${d.summary.sellCount}）· FIFO 回合 ${d.summary.roundCount} 个 · 撤单 ${d.summary.cancelCount} / 废单 ${d.summary.wasteCount}`;
            const months = d.monthly || [];
            clear(this.monthSel);
            this.monthSel.appendChild(h('option', { value: MONTH_ALL }, '全部月份'));
            for (const m of [...months].reverse()) this.monthSel.appendChild(h('option', { value: m.month }, m.label));
            if (!this._monthInit && months.length) { this.month = months[months.length - 1].month; this._monthInit = true; }
            this.monthSel.value = this.month;
            this._renderMetrics();
            this._renderCharts();
            this._renderPatterns();
            this._renderUltra();
            this._renderReport();
            this._renderGroups();
            this._ensureWorkspace();
        } catch (e) {
            this.noteEl.className = 'jgd-note error';
            this.noteEl.textContent = `加载失败：${e && e.message ? e.message : e}`;
        }
    }

    _ensureWorkspace() {
        if (!this.ws) {
            this.ws = new WorkspaceView(this.klineHost, this.ctx);
            this.ws.pageKey = 'jgd';
            this.ws.forceSingle = true;
            this.ws.showSentiment = false;
            this.ws.hideLastPriceLine = true;
            this.ws.markersFor = (panel) => this._markersFor(panel);
            this.ws.mount();
            const p = this.ws.panels[0];
            if (p && p.periodSel) {
                const keep = [];
                for (const opt of [...p.periodSel.options]) {
                    if (!['5m', '1d'].includes(opt.value)) opt.remove();
                    else keep.push(opt);
                }
                keep.sort((a, b) => (a.value === '5m' ? -1 : 1));
                for (const opt of keep) p.periodSel.appendChild(opt);
            }
        }
        const groups = this._groups;
        let g = groups.find((x) => x.code === this.selectedCode);
        if (!g) g = groups[0];
        if (g) this._selectStock(g);
    }

    _groupsForMonth() {
        if (!this.data) return [];
        const month = this.month;
        const map = new Map();
        for (const t of (this.data.trades || [])) {
            if (month !== MONTH_ALL && !t.date.startsWith(month)) continue;
            let g = map.get(t.code);
            if (!g) {
                g = { code: t.code, name: t.name, trades: [], buyQty: 0, buyAmt: 0, sellQty: 0, sellAmt: 0, pnl: 0, rounds: 0, latest: '' };
                map.set(t.code, g);
            }
            g.trades.push(t);
            if (t.side === '买') { g.buyQty += t.qty; g.buyAmt += t.qty * t.price; }
            else { g.sellQty += t.qty; g.sellAmt += t.qty * t.price; }
            const stamp = `${t.date} ${t.time}`;
            if (stamp > g.latest) g.latest = stamp;
        }
        for (const r of (this.data.rounds || [])) {
            if (month !== MONTH_ALL && r.month !== month) continue;
            let g = map.get(r.code);
            if (!g) {
                g = { code: r.code, name: r.name, trades: [], buyQty: 0, buyAmt: 0, sellQty: 0, sellAmt: 0, pnl: 0, rounds: 0, latest: '' };
                map.set(r.code, g);
            }
            g.pnl += r.pnl; g.rounds += 1;
        }
        const arr = [...map.values()];
        for (const g of arr) {
            g.buyAvg = g.buyQty ? g.buyAmt / g.buyQty : null;
            g.sellAvg = g.sellQty ? g.sellAmt / g.sellQty : null;
            g.pnlPct = g.buyAmt ? (g.pnl / g.buyAmt) * 100 : null;
            g.latestDate = (g.latest || '').slice(0, 8);
        }
        arr.sort((a, b) => this.sort === 'pnl' ? (b.pnl - a.pnl) : b.latest.localeCompare(a.latest));
        return arr;
    }

    _renderGroups() {
        if (!this.data) return;
        const prevCode = this.selectedCode;
        this._groups = this._groupsForMonth();
        if (!this._groups.some((g) => g.code === this.selectedCode)) {
            this.selectedCode = this._groups[0] ? this._groups[0].code : null;
            this.selectedName = this._groups[0] ? this._groups[0].name : '';
        }
        if (this.ws && this.selectedCode && this.selectedCode !== prevCode && this._groups[0]) this._selectStock(this._groups[0]);
        clear(this.groupHost);
        this.groupMeta.textContent = `${this._groups.length} 只股票 · ${this._groups.reduce((n, g) => n + g.trades.length, 0)} 笔成交 · 点击组头切股`;
        for (const g of this._groups) {
            const selected = g.code === this.selectedCode;
            const details = h('details', { class: 'jgd-group' + (selected ? ' sel' : ''), open: selected });
            const summary = h('summary', { class: 'jgd-group-head', onclick: () => { if (this.selectedCode !== g.code) this._selectStock(g); } },
                h('div', { class: 'jgd-g-line1' },
                    h('b', {}, g.code), h('span', {}, g.name || ''),
                    h('span', { class: 'jgd-g-pnl ' + (g.pnl > 0 ? 'up' : g.pnl < 0 ? 'down' : '') },
                        `${money(g.pnl)}${g.pnlPct == null ? '' : ` (${g.pnlPct >= 0 ? '+' : ''}${g.pnlPct.toFixed(2)}%)`}`),
                    h('span', { class: 'jgd-g-count' }, `${g.trades.length}笔`)),
                h('div', { class: 'jgd-g-line2' },
                    h('span', {}, `买 ${g.buyQty} @${g.buyAvg == null ? '—' : fmt(g.buyAvg, 3)}`),
                    h('span', {}, `卖 ${g.sellQty} @${g.sellAvg == null ? '—' : fmt(g.sellAvg, 3)}`),
                    h('span', {}, `回合 ${g.rounds}`)));
            details.appendChild(summary);
            for (const t of g.trades.slice().sort((a, b) => `${a.date} ${a.time}`.localeCompare(`${b.date} ${b.time}`))) {
                const row = h('div', { class: 'jgd-trade-row', onclick: (ev) => { ev.preventDefault(); ev.stopPropagation(); this._selectStock(g, t); } },
                    h('span', { class: 't' }, `${t.date} ${t.time}`),
                    h('span', { class: t.side === '买' ? 'side buy' : 'side sell' }, t.side === '买' ? 'B 买' : 'S 卖'),
                    h('span', { class: 'num' }, `${t.qty} @${fmt(t.price, 3)}`),
                    h('span', { class: 'num amt' }, fmt(t.qty * t.price, 2)));
                details.appendChild(row);
            }
            // open details selection
            if (selected) details.open = true;
            this.groupHost.appendChild(details);
        }
    }

    _selectStock(group, focusTrade) {
        this.selectedCode = group.code;
        this.selectedName = group.name;
        if (group.code !== this.selectedCode || !focusTrade) {
            for (const d of this.groupHost.querySelectorAll('.jgd-group')) {
                const code = d.querySelector('.jgd-g-line1 b');
                d.classList.toggle('sel', !!code && code.textContent === group.code);
            }
        }
        const p = this.ws && this.ws.panels[0];
        if (!p) return;
        const sym = /^\d{6}$/.test(group.code)
            ? (group.code[0] === '6' || group.code[0] === '9' ? group.code + '.SH'
                : (group.code[0] === '4' || group.code[0] === '8' ? group.code + '.BJ' : group.code + '.SZ'))
            : group.code;
        p.setState({ ...p.state, code: sym, name: group.name || '' });
        if (p.periodSel) p.periodSel.value = p.state.period;
        if (p.state.period === '1d') {
            this.ws.rangeStart = null; this.ws.rangeEnd = null;
        } else {
            const latest = (focusTrade && focusTrade.date) || group.latestDate || ymdOf(new Date().toISOString().slice(0, 10));
            this.ws.rangeStart = ymdOf(latest, -15);
            this.ws.rangeEnd = latest;
        }
        Promise.resolve(p.load()).then(() => {
            this._bindKlineHover(p);
            if (focusTrade) this._focusTrade(p, focusTrade);
        }).catch(() => {});
        // 更新列表选中 group 样式，不重绘整表（保留展开）
        for (const d of this.groupHost.querySelectorAll('.jgd-group')) {
            const code = d.querySelector('.jgd-g-line1 b');
            d.classList.toggle('sel', !!code && code.textContent === group.code);
        }
    }

    _bindKlineHover(panel) {
        if (!panel.chart || !panel.chart.chart) return;
        const chart = panel.chart.chart;
        chart.subscribeCrosshairMove((param) => {
            if (!this.selectedCode || !param || param.time == null) { this.klineTip.hidden = true; return; }
            const trades = (this.data.trades || []).filter((t) => t.code === this.selectedCode);
            const hit = trades.find((t) => this._tradeMarkerTime(panel, t) === param.time);
            if (!hit) { this.klineTip.hidden = true; return; }
            const hostRect = this.klineHost.getBoundingClientRect();
            const x = param.point ? param.point.x : 10;
            const y = param.point ? param.point.y : 10;
            this.klineTip.innerHTML = `<div class="t">${hit.date} ${hit.time}</div>`
                + `<div class="r"><span>方向</span><span class="${hit.side === '买' ? 'up' : 'down'}">${hit.side}${hit.side === '买' ? '入' : '出'}</span></div>`
                + `<div class="r"><span>数量</span><span>${hit.qty}</span></div>`
                + `<div class="r"><span>成交价</span><span>${fmt(hit.price, 3)}</span></div>`
                + `<div class="r"><span>金额</span><span>${fmt(hit.qty * hit.price, 2)}</span></div>`;
            this.klineTip.style.left = `${Math.min(hostRect.width - 160, Math.max(6, x + 12))}px`;
            this.klineTip.style.top = `${Math.max(6, y - 60)}px`;
            this.klineTip.hidden = false;
        });
        this.klineHost.addEventListener('mouseleave', () => { this.klineTip.hidden = true; });
    }

    _tradeMarkerTime(panel, trade) {
        if (!panel.bars || !panel.bars.length) return null;
        const d = String(trade.date || '').replace(/-/g, '');
        if (panel.state.period === '1d') {
            const ts = Date.UTC(+d.slice(0, 4), +d.slice(4, 6) - 1, +d.slice(6, 8)) / 1000;
            return panel.bars.some((b) => Number(b.time) === ts) ? ts : null;
        }
        const target = tradeTs(trade);
        if (!target) return null;
        let best = null, bestD = Infinity;
        for (const b of panel.bars) {
            const bt = Number(b.time);
            const day = new Date(bt * 1000).toISOString().slice(0, 10).replace(/-/g, '');
            if (day !== d) continue;
            const dd = Math.abs(bt - target);
            if (dd < bestD) { bestD = dd; best = bt; }
        }
        return bestD <= 300 ? best : null;
    }

    _markersFor(panel) {
        if (!this.data || !this.selectedCode || !panel.bars) return [];
        const out = [];
        for (const t of (this.data.trades || [])) {
            if (t.code !== this.selectedCode) continue;
            const time = this._tradeMarkerTime(panel, t);
            if (time == null) continue;
            const buy = t.side === '买';
            out.push({
                time, position: buy ? 'belowBar' : 'aboveBar',
                color: buy ? '#ef4444' : '#22c55e',
                shape: buy ? 'arrowUp' : 'arrowDown',
                text: `${buy ? 'B' : 'S'} ${t.qty} @${fmt(t.price, 2)}`,
            });
        }
        return out;
    }

    _focusTrade(panel, trade) {
        const ts = this._tradeMarkerTime(panel, trade);
        if (ts == null || !panel.chart) return;
        try { panel.chart.setVisibleByTime(ts - 3600, ts + 3600); } catch (e) { /* ignore */ }
    }

    _renderUltra() {
        const u = (this.data && this.data.ultra) || {};
        clear(this.ultraDiagEl);
        const cards = u.diagnosis || [];
        cards.slice(0, 3).forEach((c, i) => {
            this.ultraDiagEl.appendChild(h('div', { class: 'jgd-ultra-card ' + (c.tone || 'bad') },
                h('div', { class: 'num' }, `0${i + 1}`),
                h('div', { class: 'body' },
                    h('div', { class: 'title' }, c.title),
                    h('div', { class: 'evidence' }, c.evidence))));
        });
        clear(this.ultraChartsEl);
        const chart = (title, sub, svg) => h('div', { class: 'jgd-ultra-chart' },
            h('div', { class: 'jgd-ultra-chart-title' }, title, h('span', {}, sub)),
            h('div', { class: 'jgd-ultra-chart-body', html: svg }));
        this.ultraChartsEl.appendChild(chart('买入时点 vs 平均收益', '按买入成交时间', svgBucketBars(u.buyTime, 'avgPct', (r) => `${r.rounds}回合 均${r.avgPct.toFixed(2)}%`)));
        this.ultraChartsEl.appendChild(chart('卖出时点 vs 平均收益', '按卖出成交时间', svgBucketBars(u.sellTime, 'avgPct', (r) => `${r.rounds}回合 均${r.avgPct.toFixed(2)}%`)));
        this.ultraChartsEl.appendChild(chart('持有天数 vs 累计盈亏', '按 FIFO 回合', svgHold(u.hold || [])));
        this.ultraChartsEl.appendChild(chart('星期 vs 胜率 / 收益', '蓝柱=胜率，数字=盈亏(千元)', svgWeekday(u.weekday || [])));
        clear(this.ultraRulesEl);
        const rules = u.rules || [];
        this.ultraRulesEl.appendChild(h('div', { class: 'jgd-ultra-rules-title' }, '可执行规则（每条附实际效果）'));
        for (const r of rules) {
            this.ultraRulesEl.appendChild(h('div', { class: 'jgd-ultra-rule ' + (r.tone || '') },
                h('span', { class: 'a' }, '•'), h('b', {}, r.action), h('span', { class: 'e' }, r.effect)));
        }
        if (u.behavior) {
            const b = u.behavior;
            this.ultraRulesEl.appendChild(h('div', { class: 'jgd-ultra-behavior' },
                `行为指标：盘中买入占比 ${b.intradayRatio.toFixed(1)}%（${b.intradayRounds}回合/${b.intradayPnl >= 0 ? '+' : ''}${b.intradayPnl.toFixed(0)}元） · 追高 ${b.chaseRounds}回合(${b.chasePnl >= 0 ? '+' : ''}${b.chasePnl.toFixed(0)}元) · 亏损摊平 ${b.avgDownRounds}回合(${b.avgDownPnl.toFixed(0)}元) · 撤单率 ${b.cancelRate.toFixed(1)}% · 日均成交 ${b.avgTradesPerDay}笔 / 最大 ${b.maxTradesPerDay}笔`));
        }
    }

    _renderPatterns() {
        const d = this.data || {};
        const patterns = d.patterns || [];
        clear(this.patternTableEl);
        const total = patterns.reduce((n, p) => n + (p.rounds || 0), 0);
        this.patternTableEl.appendChild(h('div', { class: 'jgd-pattern-table-hint' },
            `${patterns.length} 类模式 · 合计 ${total} 回合 · 规则化推断（时间/涨幅/持有期/补仓，非主观标签），样本<3 回合的模式仅作参考`));
        const table = h('table', { class: 'jgd-pattern-table' },
            h('thead', {}, h('tr', {},
                h('th', {}, '模式'), h('th', {}, '回合'), h('th', {}, '胜率'),
                h('th', {}, '平均收益'), h('th', {}, '累计盈亏'), h('th', {}, '盈亏比'),
                h('th', {}, '平均持有'), h('th', {}, '最大单笔亏损'))));
        const tb = h('tbody');
        for (const p of patterns) {
            tb.appendChild(h('tr', {},
                h('td', { class: 'mode', title: p.name }, p.name),
                h('td', { class: 'num' }, String(p.rounds)),
                h('td', { class: 'num' }, `${Number(p.winRate || 0).toFixed(1)}%`),
                h('td', { class: 'num ' + (p.avgPct >= 0 ? 'up' : 'down') }, `${p.avgPct >= 0 ? '+' : ''}${Number(p.avgPct).toFixed(2)}%`),
                h('td', { class: 'num ' + (p.pnl >= 0 ? 'up' : 'down') }, money(p.pnl)),
                h('td', { class: 'num' }, Number(p.profitFactor || 0).toFixed(2)),
                h('td', { class: 'num' }, p.avgHold == null ? '—' : `${Number(p.avgHold).toFixed(1)}天`),
                h('td', { class: 'num down' }, money(p.maxLoss))));
        }
        table.appendChild(tb);
        this.patternTableEl.appendChild(table);

        const list = (el, title, rows) => {
            clear(el);
            el.appendChild(h('div', { class: 'jgd-pattern-title' }, title));
            if (!rows || !rows.length) { el.appendChild(h('div', { class: 'jgd-pattern-empty' }, '暂无达到3回合的显著模式')); return; }
            el.appendChild(h('ul', {}, ...rows.map((x) => h('li', {}, x))));
        };
        list(this.goodEl, '用得好的模式', d.goodEvidence || []);
        list(this.badEl, '用得差的模式', d.badEvidence || []);
        clear(this.diagEl);
        this.diagEl.appendChild(h('div', { class: 'jgd-pattern-title' }, '模式诊断与建议'));
        this.diagEl.appendChild(h('ul', {}, ...(d.diagnosis || []).map((x) => h('li', {}, x))));
        if (d.suggestions && d.suggestions.length) {
            this.diagEl.appendChild(h('div', { class: 'jgd-sugg-title' }, '改进建议'));
            this.diagEl.appendChild(h('ol', {}, ...d.suggestions.slice(0, 5).map((x) => h('li', {}, x))));
        }
    }

    _renderMetrics() {
        const s = this.data.summary;
        const cards = [
            ['成交笔数', `${s.tradeCount}`, `买 ${s.buyCount} / 卖 ${s.sellCount}`],
            ['FIFO 回合', `${s.roundCount}`, `胜 ${s.winCount} / 负 ${s.lossCount}`],
            ['胜率', `${s.winRate.toFixed(2)}%`, '按回合'],
            ['盈亏比', (s.avgLoss ? Math.abs(s.avgWin / s.avgLoss) : 0).toFixed(2), '均盈 / 均亏'],
            ['盈利因子', s.profitFactor.toFixed(2), '总盈 / 总亏'],
            ['累计实现盈亏', money(s.totalPnl), '毛收益 · 元'],
            ['最大回撤', fmt(s.maxDrawdown, 2), '按回合累计'],
            ['最大单笔', `${money(s.maxWin)} / ${money(s.maxLoss)}`, '最赚 / 最亏'],
            ['撤单 / 废单', `${s.cancelCount} / ${s.wasteCount}`, `占委托 ${s.cancelRatio.toFixed(1)}%`],
        ];
        clear(this.metricsEl);
        for (const [k, v, sub] of cards) {
            const cls = typeof v === 'string' && v.startsWith('+') ? 'up' : (typeof v === 'string' && v.startsWith('-') ? 'down' : '');
            this.metricsEl.appendChild(h('div', { class: 'jgd-metric' },
                h('div', { class: 'k' }, k), h('div', { class: 'v ' + cls }, v), h('div', { class: 's' }, sub)));
        }
    }

    _renderCharts() {
        const d = this.data;
        this.monthlyEl.innerHTML = svgMonthly(d.monthly);
        this.curveEl.innerHTML = svgCurve(d.curve);
        this.histEl.innerHTML = svgHistogram(d.histogram);
        const top = (rows, cls) => {
            if (!rows || !rows.length) return null;
            return h('div', { class: 'jgd-top-list' },
                h('div', { class: 'jgd-top-head' }, cls === 'up' ? '最赚回合' : '最亏回合'),
                ...rows.slice(0, 10).map((r, i) => h('div', { class: 'jgd-top-row' },
                    h('span', { class: 'rank' }, String(i + 1)),
                    h('span', { class: 'code' }, `${r.code} ${r.name || ''}`),
                    h('span', { class: 'muted' }, `${r.buyDate}→${r.sellDate} ×${r.qty}`),
                    h('span', { class: 'num ' + (r.pnl >= 0 ? 'up' : 'down') }, money(r.pnl)))));
        };
        clear(this.topEl);
        const a = top(d.topWins, 'up'), b = top(d.topLosses, 'down');
        if (a) this.topEl.appendChild(a);
        if (b) this.topEl.appendChild(b);
    }

    _renderReport() {
        clear(this.reportEl);
        for (const line of (this.data.report || [])) this.reportEl.appendChild(h('p', {}, line));
        if (this.data.suggestions && this.data.suggestions.length) {
            this.reportEl.appendChild(h('div', { class: 'jgd-sugg-title' }, '建议'));
            this.reportEl.appendChild(h('ul', {}, ...this.data.suggestions.map((x) => h('li', {}, x))));
        }
    }
}
