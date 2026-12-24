function shortcuts() {
  const search = document.querySelector('.filters input');
  const buttons = document.querySelectorAll('.filters button');
  const sheet = document.querySelector('.keys');
  const rows = Array.from(sheet.querySelectorAll('tr'), row => ({row, text: row.textContent.toLowerCase()}));
  function filter() {
    const scope = document.querySelector('.filters [aria-pressed=true]').value;
    const term = search.value.trim().toLowerCase();
    let count = 0;
    for (const {row, text} of rows) {
      row.hidden = (scope !== '' && row.dataset.scope !== scope) || !text.includes(term);
      if (!row.hidden) count++;
    }
    sheet.hidden = count === 0;
    document.getElementById('empty').hidden = count !== 0;
  }
  search.oninput = filter;
  for (const item of buttons) item.onclick = () => {
    for (const button of buttons) button.setAttribute('aria-pressed', button === item);
    filter();
  };
}

shortcuts();
