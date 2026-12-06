// Shared Chart.js helpers. Series colors come from the --s1..--s8 CSS slots so
// light/dark mode and the "color follows the meter" rule hold on every page.
const EH = (() => {
  const css = name => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  const fmt = (v, digits) => v.toLocaleString('bg-BG', {minimumFractionDigits: digits, maximumFractionDigits: digits});

  function base(unit, digits, stacked, legend, opts = {}) {
    return {
      maintainAspectRatio: false, animation: false,
      interaction: {mode: 'index', intersect: false},
      scales: {
        x: {stacked, grid: {display: false}, ticks: {color: css('--text-2'), maxRotation: 0, autoSkipPadding: 12}},
        y: {stacked, grid: {color: css('--grid')}, border: {display: false}, beginAtZero: opts.zero !== false,
            ticks: {color: css('--text-2'), callback: v => opts.percent ? v + '%' : v.toLocaleString('bg-BG')}},
      },
      plugins: {
        legend: {display: legend, position: 'top', align: 'start',
                 labels: {color: css('--text'), boxWidth: 12, boxHeight: 12, useBorderRadius: true, borderRadius: 3}},
        tooltip: {
          backgroundColor: css('--surface'), titleColor: css('--text'), bodyColor: css('--text'),
          borderColor: css('--border'), borderWidth: 1, padding: 10, boxPadding: 4,
          filter: i => i.raw != null,
          callbacks: {
            label: c => ` ${c.dataset.label}: ${fmt(c.raw, digits)} ${unit}`,
            footer: items => stacked && items.length > 1
              ? 'Общо: ' + fmt(items.reduce((s, i) => s + (i.raw || 0), 0), digits) + ' ' + unit
              : '',
          },
        },
      },
    };
  }

  // datasets: [{label, slot, data}]; `color` (a CSS var name) overrides the slot,
  // e.g. '--muted' for de-emphasised series
  const color = d => css(d.color || '--s' + d.slot);

  function bar(id, labels, datasets, unit, digits) {
    const surface = css('--surface');
    return new Chart(document.getElementById(id), {
      type: 'bar',
      data: {
        labels,
        datasets: datasets.map(d => ({
          label: d.label, data: d.data,
          backgroundColor: color(d),
          borderColor: surface, borderWidth: {top: datasets.length > 1 ? 2 : 0},
          borderRadius: 4, borderSkipped: 'start', maxBarThickness: 28,
        })),
      },
      options: base(unit, digits, true, datasets.length > 1),
    });
  }

  function line(id, labels, datasets, unit, digits, opts = {}) {
    const surface = css('--surface');
    return new Chart(document.getElementById(id), {
      type: 'line',
      data: {
        labels,
        datasets: datasets.map(d => ({
          label: d.label, data: d.data,
          borderColor: color(d), backgroundColor: color(d),
          borderWidth: 2, borderDash: d.dash || [], tension: 0, spanGaps: false,
          pointRadius: d.points ? 3 : 0, pointHoverRadius: 5, pointHoverBorderColor: surface, pointHoverBorderWidth: 2,
          stepped: d.stepped ? 'before' : false,
        })),
      },
      options: base(unit, digits, false, datasets.length > 1, opts),
    });
  }

  // Range selector: buttons with data-n (0 = all) inside #range; redraw(n) on change
  function range(initial, redraw) {
    let n = initial;
    document.querySelectorAll('#range button').forEach(b => b.addEventListener('click', () => {
      document.querySelectorAll('#range button').forEach(x => x.classList.toggle('on', x === b));
      n = +b.dataset.n;
      redraw(n);
    }));
    matchMedia('(prefers-color-scheme: dark)').addEventListener('change', () => redraw(n));
    redraw(n);
  }

  const slice = (arr, n) => n ? arr.slice(-n) : arr;

  return {css, bar, line, range, slice};
})();
