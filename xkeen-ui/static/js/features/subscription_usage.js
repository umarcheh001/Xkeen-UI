const BYTE_UNITS = ['Б', 'КиБ', 'МиБ', 'ГиБ', 'ТиБ', 'ПиБ', 'ЭиБ'];
const formatNumber = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 1 });

function formatBytes(bytes, compactUnits) {
  let unit = 0;
  while (bytes >= 1024 && unit < BYTE_UNITS.length - 1) {
    bytes /= 1024;
    unit += 1;
  }
  const label = compactUnits && unit === 3 ? 'Гб' : BYTE_UNITS[unit];
  return `${formatNumber.format(bytes)} ${label}`;
}

export function formatSubscriptionUsageParts(usage, { compactUnits = false } = {}) {
  const { upload, download, total, expire } = usage || {};
  const volume = bytes => formatBytes(bytes, compactUnits);
  const traffic = [];
  let percent = null;
  let expiry = '';
  if (Number.isFinite(upload) && Number.isFinite(download)) {
    const used = upload + download;
    if (total > 0) {
      const limit = volume(total);
      const left = volume(Math.max(0, total - used));
      const unit = left.slice(left.lastIndexOf(' '));
      const remaining = compactUnits && limit.endsWith(unit) ? left.slice(0, -unit.length) : left;
      traffic.push(`Осталось ${remaining} из ${limit}`);
      percent = Math.min(100, Math.max(0, used / total * 100));
    } else {
      traffic.push(`Использовано ${volume(used)}`);
    }
  } else {
    if (Number.isFinite(total)) traffic.push(`Лимит ${volume(total)}`);
    if (Number.isFinite(download)) traffic.push(`Скачано ${volume(download)}`);
    if (Number.isFinite(upload)) traffic.push(`Отправлено ${volume(upload)}`);
  }
  if (expire > 0) {
    const now = new Date();
    const date = new Date(expire * 1000);
    const options = { day: 'numeric', month: 'long' };
    if (date.getFullYear() !== now.getFullYear()) options.year = 'numeric';
    expiry = `${date <= now ? 'Срок истёк' : 'Действует до'} ${date.toLocaleDateString('ru-RU', options)}`;
  }
  return { traffic: traffic.join(' · '), expiry, percent };
}

export function formatSubscriptionUsage(usage) {
  const { traffic, expiry } = formatSubscriptionUsageParts(usage);
  return [traffic, expiry].filter(Boolean).join(' · ');
}
