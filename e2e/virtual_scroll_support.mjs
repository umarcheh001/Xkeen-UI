// Count direct child changes only. Moving an existing row also counts as a
// removal and insertion, even when its DOM identity survives the move.
export async function scrollOneLogRow(host) {
  return host.evaluate(async el => {
    const painted = () => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    el.scrollTo({ top: 1200, behavior: 'instant' });
    await painted();
    const [first, second] = el.shadowRoot.querySelectorAll('.tr');
    const counts = { added: 0, removed: 0 };
    const observer = new MutationObserver(records => {
      for (const record of records) {
        counts.added += record.addedNodes.length;
        counts.removed += record.removedNodes.length;
      }
    });
    observer.observe(first.parentElement, { childList: true });
    const step = second.getBoundingClientRect().top - first.getBoundingClientRect().top;
    el.scrollBy({ top: step, behavior: 'instant' });
    await painted();
    observer.disconnect();
    return counts;
  });
}
