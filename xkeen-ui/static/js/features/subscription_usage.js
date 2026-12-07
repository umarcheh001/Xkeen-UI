const BYTE_UNITS = ['Б', 'КиБ', 'МиБ', 'ГиБ', 'ТиБ', 'ПиБ', 'ЭиБ'];
const formatNumber = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 1 });

function formatBytes(bytes) {
  let unit = 0;
  while (bytes >= 1024 && unit < BYTE_UNITS.length - 1) {
    bytes /= 1024;
    unit += 1;
  }
  return `${formatNumber.format(bytes)} ${BYTE_UNITS[unit]}`;
}

export function formatSubscriptionUsage(usage) {
  if (!usage) return '';
  const { upload, download, total, expire } = usage;
  const lines = [];
  if (Number.isFinite(upload) && Number.isFinite(download)) {
    const used = upload + download;
    lines.push(total > 0
      ? `Осталось ${formatBytes(Math.max(0, total - used))} из ${formatBytes(total)}`
      : `Использовано ${formatBytes(used)}`);
  } else {
    if (Number.isFinite(total)) lines.push(`Лимит ${formatBytes(total)}`);
    if (Number.isFinite(download)) lines.push(`Скачано ${formatBytes(download)}`);
    if (Number.isFinite(upload)) lines.push(`Отправлено ${formatBytes(upload)}`);
  }
  if (expire > 0) {
    const now = new Date();
    const date = new Date(expire * 1000);
    const options = { day: 'numeric', month: 'long' };
    if (date.getFullYear() !== now.getFullYear()) options.year = 'numeric';
    lines.push(`${date <= now ? 'Срок истёк' : 'Действует до'} ${date.toLocaleDateString('ru-RU', options)}`);
  }
  return lines.join(' · ');
}
