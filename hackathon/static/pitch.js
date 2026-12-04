(() => {
  const clients = document.getElementById('vq-clients');
  if (!clients) return;
  const price = document.getElementById('vq-price');
  const cases = document.getElementById('vq-cases');
  const format = new Intl.NumberFormat('zh-TW', { maximumFractionDigits: 0 });
  function update() {
    if (![clients, price, cases].every(input => input.value !== '' && input.checkValidity())) return;
    const n = Number(clients.value), p = Number(price.value), q = Number(cases.value);
    const perClient = p + Math.max(q - 1000, 0) * 5;
    const revenue = n * perClient, cost = 135000 + n * q * 2;
    const contribution = perClient - q * 2;
    document.getElementById('vq-revenue').textContent = format.format(revenue) + ' 元';
    document.getElementById('vq-cost').textContent = format.format(cost) + ' 元';
    document.getElementById('vq-profit').textContent = format.format(revenue - cost) + ' 元';
    document.getElementById('vq-breakeven').textContent = contribution > 0 ? format.format(Math.ceil(135000 / contribution)) + ' 家' : '無法損平';
  }
  [clients, price, cases].forEach(input => input.addEventListener('input', update));
  update();
})();
